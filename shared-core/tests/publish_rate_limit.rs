//! Issue #22 — publish rate-limit protection as the single source in the shared core:
//! * read-only preflight (hit reason, remaining minutes, local earliest publish time);
//! * explicit decisions `reject` (default) / `override` / `wait`;
//! * scheduled tasks skip the current cooldown at creation and return
//!   `needs_decision` (never `blocked`) when the limit hits right before submission;
//! * local-time rendering fixes the legacy UTC hint.

use mixfleet_core::publish::{
    self, EngineOutcome, FakePublishEngine, PublishEngine, PublishRequest, PublishRunOptions,
    RateLimitDecision,
};
use mixfleet_core::settings;
use mixfleet_core::storage::{self, TaskLogWriter};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(tag: &str) -> Self {
        let n = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let path = std::env::temp_dir().join(format!("mixfleet_ratelimit_{tag}_{}_{}", std::process::id(), n));
        fs::create_dir_all(&path).expect("create temp dir");
        Self { path }
    }
    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

#[derive(Default)]
struct RecordingEngine {
    calls: Vec<PublishRequest>,
}

impl PublishEngine for RecordingEngine {
    fn login(&mut self, _platform: &str, _alias: &str) -> bool {
        true
    }
    fn publish(&mut self, request: &PublishRequest) -> EngineOutcome {
        self.calls.push(request.clone());
        EngineOutcome {
            status: "success",
            returncode: 0,
            output: "upload submitted".to_string(),
            message: "upload submitted".to_string(),
        }
    }
}

fn add_valid_account(state: &mut Value, platform: &str, alias: &str) -> String {
    let account = publish::add_account(state, platform, alias).unwrap();
    let id = account["id"].as_str().unwrap().to_string();
    publish::start_login(state, &id).unwrap();
    id
}

fn seed_settings() -> Value {
    let mut value = settings::defaults();
    value["min_interval_minutes"] = json!(0);
    value["max_per_account_per_day"] = json!(50);
    value
}

fn rate_settings(min_interval_minutes: i64, max_per_account_per_day: i64) -> Value {
    let mut value = settings::defaults();
    value["min_interval_minutes"] = json!(min_interval_minutes);
    value["max_per_account_per_day"] = json!(max_per_account_per_day);
    value
}

fn task_payload(account_id: &str, platform: &str, extra: Value) -> Value {
    let mut payload = json!({
        "video_task_id": "mix_seed",
        "video_index": 1,
        "targets": [{"platform": platform, "account_id": account_id}],
        "title": "测试视频"
    });
    if let Some(extra_obj) = extra.as_object() {
        for (key, value) in extra_obj {
            payload[key] = value.clone();
        }
    }
    payload
}

/// Seed one successful publish attempt at `at` (injectable clock) using wide-open limits.
fn seed_attempt_at(state: &mut Value, log: &mut TaskLogWriter, account_id: &str, platform: &str, at: &str) -> String {
    let open = seed_settings();
    let task = publish::create_publish_task(state, &task_payload(account_id, platform, json!({})), &open, at).unwrap();
    let id = task["id"].as_str().unwrap().to_string();
    let mut engine = RecordingEngine::default();
    let options = PublishRunOptions { now: at.to_string(), settings: Some(open), ..Default::default() };
    let finished = publish::run_publish_task_with_options(state, log, &id, &mut engine, &options).unwrap();
    assert_eq!(finished["status"], json!("completed"), "seed attempt at {at} should succeed");
    id
}

fn log_events(tmp: &TempDir) -> Vec<Value> {
    fs::read_to_string(tmp.path().join(storage::TASK_LOG_FILE))
        .unwrap_or_default()
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| serde_json::from_str::<Value>(line).unwrap())
        .collect()
}

fn preflight(state: &Value, settings_value: &Value, account_id: &str, now: &str) -> Value {
    publish::rate_limit_preflight(state, settings_value, &json!({"account_id": account_id}), now, None).unwrap()
}

#[test]
fn preflight_reports_hit_remaining_and_local_earliest_time() {
    let tmp = TempDir::new("preflight");
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = storage::empty_state();
    let account_id = add_valid_account(&mut state, "douyin", "主号");
    let defaults = settings::defaults();

    // No attempts yet: not limited, earliest is now.
    let clean = preflight(&state, &defaults, &account_id, "2026-12-22T20:00:00+08:00");
    assert_eq!(clean["hit"], json!(false));
    assert_eq!(clean["reason"], json!(""));
    assert_eq!(clean["remaining_minutes"], json!(0));
    assert_eq!(clean["interval_hit"], json!(false));
    assert_eq!(clean["daily_hit"], json!(false));
    assert_eq!(clean["earliest_at"], json!("2026-12-22 20:00"));

    seed_attempt_at(&mut state, &mut log, &account_id, "douyin", "2026-12-22T20:00:00+08:00");

    // Interval hit: 20:00 attempt + 10 min cooldown → allowed at 20:10 local.
    let hit = preflight(&state, &defaults, &account_id, "2026-12-22T20:04:00+08:00");
    assert_eq!(hit["hit"], json!(true));
    assert_eq!(hit["reason"], json!("interval"));
    assert_eq!(hit["blocking_reasons"], json!(["interval"]));
    assert_eq!(hit["remaining_minutes"], json!(6));
    assert_eq!(hit["interval_remaining_minutes"], json!(6));
    assert_eq!(hit["earliest_at"], json!("2026-12-22 20:10"));
    assert_eq!(hit["earliest_hms"], json!("20:10"));
    assert_eq!(hit["daily_count"], json!(1));
    assert_eq!(hit["daily_limit"], json!(5));
    assert_eq!(hit["tz_offset_minutes"], json!(480));
    assert_eq!(hit["options"], json!(["override", "wait"]));
    assert!(hit["message"].as_str().unwrap().contains("频率保护"));
    assert!(hit["message"].as_str().unwrap().contains("不足 10 分钟"));
    assert!(hit["hint"].as_str().unwrap().contains("20:10"), "hint must show local time: {hit}");
    assert!(hit["decision_hint"].as_str().unwrap().contains("2026-12-22 20:10"));
    assert!(hit["decision_hint"].as_str().unwrap().contains("本地时间"));

    // Seconds are rounded up: 20:09:30 is still inside the cooldown, earliest stays 20:10.
    let edge = preflight(&state, &defaults, &account_id, "2026-12-22T20:09:30+08:00");
    assert_eq!(edge["hit"], json!(true));
    assert_eq!(edge["remaining_minutes"], json!(1));
    assert_eq!(edge["earliest_at"], json!("2026-12-22 20:10"));

    // Cooldown expired exactly at 20:10 local.
    let expired = preflight(&state, &defaults, &account_id, "2026-12-22T20:10:00+08:00");
    assert_eq!(expired["hit"], json!(false));
    assert_eq!(expired["reason"], json!(""));
    assert_eq!(expired["remaining_minutes"], json!(0));
    assert_eq!(expired["interval_remaining_minutes"], json!(0));

    // Settings stay adjustable: shorter interval → allowed; longer → new earliest/remaining.
    let shorter = preflight(&state, &rate_settings(3, 5), &account_id, "2026-12-22T20:04:00+08:00");
    assert_eq!(shorter["hit"], json!(false));
    let longer = preflight(&state, &rate_settings(30, 5), &account_id, "2026-12-22T20:04:00+08:00");
    assert_eq!(longer["hit"], json!(true));
    assert_eq!(longer["remaining_minutes"], json!(26));
    assert_eq!(longer["earliest_at"], json!("2026-12-22 20:30"));

    // Legacy UTC-stored attempts must be rendered as local time, never UTC.
    // 12:00Z == 20:00+08:00 → earliest local 20:10 (the old bug printed 12:10).
    let mut utc_state = storage::empty_state();
    let utc_account = add_valid_account(&mut utc_state, "douyin", "UTC号");
    utc_state["publish_tasks"] = json!([{
        "id": "pub_utc",
        "status": "completed",
        "items": [{
            "id": "rcpt_001",
            "platform": "douyin",
            "platform_name": "抖音",
            "account_id": utc_account,
            "alias": "UTC号",
            "status": "success",
            "attempts": [{
                "started_at": "2026-12-22T12:00:00Z",
                "finished_at": "2026-12-22T12:00:05Z",
                "status": "success",
                "returncode": 0,
                "message": "ok"
            }]
        }]
    }]);
    let with_offset = mixfleet_core::call(
        "publish.rate_limit_preflight",
        &json!({
            "state": utc_state,
            "settings": defaults,
            "account_id": utc_account,
            "now": "2026-12-22T20:04:00+08:00"
        }),
    )
    .unwrap();
    assert_eq!(with_offset["hit"], json!(true));
    assert_eq!(with_offset["remaining_minutes"], json!(6));
    assert_eq!(with_offset["earliest_at"], json!("2026-12-22 20:10"));
    assert_eq!(with_offset["earliest_hms"], json!("20:10"));
    assert!(with_offset["hint"].as_str().unwrap().contains("20:10"));
    assert!(!with_offset["hint"].as_str().unwrap().contains("12:10"));
    // Explicit tz_offset_minutes wins even when `now` is a UTC timestamp.
    let tz_explicit = mixfleet_core::call(
        "publish.rate_limit_preflight",
        &json!({
            "state": utc_state,
            "settings": defaults,
            "account_id": utc_account,
            "now": "2026-12-22T12:04:00Z",
            "tz_offset_minutes": 480
        }),
    )
    .unwrap();
    assert_eq!(tz_explicit["remaining_minutes"], json!(6));
    assert_eq!(tz_explicit["earliest_at"], json!("2026-12-22 20:10"));
    assert!(tz_explicit["hint"].as_str().unwrap().contains("20:10"));
}

#[test]
fn preflight_daily_limit_release_and_cross_day_boundaries() {
    let tmp = TempDir::new("daily");
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = storage::empty_state();
    let account_id = add_valid_account(&mut state, "douyin", "日限号");
    for at in [
        "2026-12-22T09:00:00+08:00",
        "2026-12-22T10:00:00+08:00",
        "2026-12-22T11:00:00+08:00",
        "2026-12-22T12:00:00+08:00",
        "2026-12-22T13:00:00+08:00",
    ] {
        seed_attempt_at(&mut state, &mut log, &account_id, "douyin", at);
    }
    let daily = rate_settings(0, 5);

    // 14:00 local: interval is out of the way, 24h cap hit; earliest = oldest + 24h.
    let hit = preflight(&state, &daily, &account_id, "2026-12-22T14:00:00+08:00");
    assert_eq!(hit["hit"], json!(true));
    assert_eq!(hit["reason"], json!("daily_limit"));
    assert_eq!(hit["blocking_reasons"], json!(["daily_limit"]));
    assert_eq!(hit["interval_hit"], json!(false));
    assert_eq!(hit["daily_hit"], json!(true));
    assert_eq!(hit["daily_count"], json!(5));
    assert_eq!(hit["daily_limit"], json!(5));
    assert_eq!(hit["earliest_at"], json!("2026-12-23 09:00"));
    assert_eq!(hit["earliest_hms"], json!("09:00"));
    assert_eq!(hit["remaining_minutes"], json!(19 * 60));
    assert_eq!(hit["daily_remaining_minutes"], json!(19 * 60));
    assert!(hit["message"].as_str().unwrap().contains("5 次"));
    assert!(hit["message"].as_str().unwrap().contains("每日上限 5 次"));
    assert!(hit["hint"].as_str().unwrap().contains("09:00"), "daily hint must carry local earliest: {hit}");

    // One minute before release: still hit, remaining 1.
    let before = preflight(&state, &daily, &account_id, "2026-12-23T08:59:00+08:00");
    assert_eq!(before["hit"], json!(true));
    assert_eq!(before["remaining_minutes"], json!(1));
    assert_eq!(before["earliest_at"], json!("2026-12-23 09:00"));

    // Exactly when the oldest attempt ages out of the 24h window: released.
    let released = preflight(&state, &daily, &account_id, "2026-12-23T09:00:00+08:00");
    assert_eq!(released["hit"], json!(false));
    assert_eq!(released["reason"], json!(""));
    assert_eq!(released["daily_count"], json!(4));
    assert_eq!(released["remaining_minutes"], json!(0));

    // Cross-day boundary: 5 attempts straddle local midnight; release is 23:30 the next day.
    let mut cross = storage::empty_state();
    let cross_account = add_valid_account(&mut cross, "douyin", "跨日号");
    for at in [
        "2026-12-22T23:30:00+08:00",
        "2026-12-22T23:40:00+08:00",
        "2026-12-22T23:50:00+08:00",
        "2026-12-23T00:00:00+08:00",
        "2026-12-23T00:10:00+08:00",
    ] {
        seed_attempt_at(&mut cross, &mut log, &cross_account, "douyin", at);
    }
    let cross_hit = preflight(&cross, &daily, &cross_account, "2026-12-23T00:20:00+08:00");
    assert_eq!(cross_hit["hit"], json!(true));
    assert_eq!(cross_hit["reason"], json!("daily_limit"));
    assert_eq!(cross_hit["daily_count"], json!(5));
    assert_eq!(cross_hit["earliest_at"], json!("2026-12-23 23:30"));
    assert_eq!(cross_hit["remaining_minutes"], json!(23 * 60 + 10));
    let cross_released = preflight(&cross, &daily, &cross_account, "2026-12-23T23:30:00+08:00");
    assert_eq!(cross_released["hit"], json!(false));
    assert_eq!(cross_released["daily_count"], json!(4));

    // Cancelled attempts never count toward the 24h cap.
    let mut cancelled = storage::empty_state();
    let cancelled_account = add_valid_account(&mut cancelled, "douyin", "取消号");
    for at in [
        "2026-12-22T09:00:00+08:00",
        "2026-12-22T10:00:00+08:00",
        "2026-12-22T11:00:00+08:00",
        "2026-12-22T12:00:00+08:00",
        "2026-12-22T13:00:00+08:00",
    ] {
        seed_attempt_at(&mut cancelled, &mut log, &cancelled_account, "douyin", at);
    }
    for task in cancelled["publish_tasks"].as_array_mut().unwrap() {
        for receipt in task["items"].as_array_mut().unwrap() {
            if receipt["account_id"] == json!(cancelled_account) {
                for attempt in receipt["attempts"].as_array_mut().unwrap() {
                    attempt["status"] = json!("cancelled");
                }
            }
        }
    }
    let ignored = preflight(&cancelled, &daily, &cancelled_account, "2026-12-22T14:00:00+08:00");
    assert_eq!(ignored["hit"], json!(false));
    assert_eq!(ignored["daily_count"], json!(0));
}

fn push_legacy_immediate_task(state: &mut Value, account_id: &str, alias: &str) -> String {
    let next = state["publish_tasks"].as_array().map(|arr| arr.len()).unwrap_or(0) + 1;
    let id = format!("pub_legacy_{next:04}");
    state["publish_tasks"].as_array_mut().unwrap().push(json!({
        "id": id,
        "kind": "publish",
        "created_at": "2026-12-22T20:00:00+08:00",
        "started_at": null,
        "finished_at": null,
        "status": "queued",
        "video_task_id": "mix_seed",
        "video_index": 1,
        "video_path": "",
        "title": "旧任务",
        "desc": "",
        "tags": [],
        "schedule": "",
        "items": [{
            "id": "rcpt_001",
            "platform": "douyin",
            "platform_name": "抖音",
            "account_id": account_id,
            "alias": alias,
            "status": "pending",
            "message": "",
            "hint": "",
            "schedule": "",
            "returncode": null,
            "outcome_unknown": false,
            "attempts": [],
            "started_at": null,
            "finished_at": null
        }]
    }));
    id
}

#[test]
fn scheduled_create_skips_cooldown_and_submit_hit_needs_decision_not_blocked() {
    let tmp = TempDir::new("scheduled");
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = storage::empty_state();
    let account_id = add_valid_account(&mut state, "douyin", "定时号");
    seed_attempt_at(&mut state, &mut log, &account_id, "douyin", "2026-12-22T20:00:00+08:00");
    let defaults = settings::defaults();

    // Creating a scheduled task at 20:05 (inside the 10 min cooldown) must succeed.
    let task = publish::create_publish_task(
        &mut state,
        &task_payload(&account_id, "douyin", json!({"schedule": "2026-12-22 23:30"})),
        &defaults,
        "2026-12-22T20:05:00+08:00",
    )
    .expect("scheduled creation must skip the current cooldown");
    let task_id = task["id"].as_str().unwrap().to_string();
    assert_eq!(task["status"], json!("queued"));
    assert_eq!(task["schedule"], json!("2026-12-22 23:30"));
    assert_eq!(task["items"][0]["status"], json!("pending"));

    // Submitting while still inside the cooldown: needs_decision, NOT blocked, port not called.
    let mut engine = RecordingEngine::default();
    let options = PublishRunOptions {
        now: "2026-12-22T20:05:00+08:00".to_string(),
        ..Default::default()
    };
    let finished =
        publish::run_publish_task_with_options(&mut state, &mut log, &task_id, &mut engine, &options).unwrap();
    assert_eq!(finished["status"], json!("needs_decision"));
    let receipt = &finished["items"][0];
    assert_eq!(receipt["status"], json!("needs_decision"));
    assert_eq!(receipt["attempts"], json!([]), "no attempt may be written before the user decides");
    assert_eq!(receipt["rate_limit"]["reason"], json!("interval"));
    assert_eq!(receipt["rate_limit"]["remaining_minutes"], json!(5));
    assert_eq!(receipt["rate_limit"]["earliest_at"], json!("2026-12-22 20:10"));
    assert_eq!(receipt["rate_limit"]["options"], json!(["override", "wait"]));
    let hint = receipt["hint"].as_str().unwrap();
    assert!(hint.contains("20:10") && hint.contains("本地时间"), "hint: {hint}");
    assert!(hint.contains("现在仍要发") && hint.contains("到点自动发"), "hint: {hint}");
    assert!(finished["error"].as_str().unwrap().contains("需要用户决策"));
    assert!(engine.calls.is_empty(), "publish port must not be called when the limit hits");
    let events: Vec<String> = log_events(&tmp)
        .iter()
        .filter(|e| e["task_id"] == json!(task_id))
        .filter_map(|e| e["event"].as_str().map(|s| s.to_string()))
        .collect();
    assert!(events.contains(&"rate_limit.needs_decision".to_string()), "events: {events:?}");
    assert!(events.contains(&"task.needs_decision".to_string()), "events: {events:?}");
    assert!(!events.contains(&"step.started".to_string()), "events: {events:?}");
    assert!(!events.contains(&"step.blocked".to_string()), "events: {events:?}");

    // Default `reject` on immediate creation still returns 409 rate_limited with local hint.
    let err = publish::create_publish_task(
        &mut state,
        &task_payload(&account_id, "douyin", json!({})),
        &defaults,
        "2026-12-22T20:05:00+08:00",
    )
    .expect_err("default immediate create must still reject on a hit");
    assert_eq!(err.code, "rate_limited");
    assert!(err.message.contains("频率保护"));
    assert!(err.hint.contains("20:10"), "hint: {}", err.hint);

    // Legacy default `reject` on immediate submit still marks the receipt blocked.
    let legacy_id = push_legacy_immediate_task(&mut state, &account_id, "定时号");
    let mut engine = RecordingEngine::default();
    let blocked = publish::run_publish_task_with_options(&mut state, &mut log, &legacy_id, &mut engine, &options)
        .unwrap();
    assert_eq!(blocked["items"][0]["status"], json!("blocked"));
    assert_eq!(blocked["status"], json!("failed"));
    assert_eq!(blocked["items"][0]["attempts"], json!([]));
    assert!(blocked["items"][0]["hint"].as_str().unwrap().contains("20:10"));
    assert!(engine.calls.is_empty());
}

#[test]
fn override_skips_interception_counts_attempt_and_writes_explicit_event() {
    let tmp = TempDir::new("override");
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = storage::empty_state();
    let account_id = add_valid_account(&mut state, "douyin", "覆盖号");
    seed_attempt_at(&mut state, &mut log, &account_id, "douyin", "2026-12-22T20:00:00+08:00");
    let defaults = settings::defaults();

    // Create immediate task at 20:05 while limited, with explicit override decision.
    let task = publish::create_publish_task(
        &mut state,
        &task_payload(
            &account_id,
            "douyin",
            json!({
                "rate_limit_decision": "override",
                "rate_limit_source": "android",
                "rate_limit_reason": "用户点了现在仍要发"
            }),
        ),
        &defaults,
        "2026-12-22T20:05:00+08:00",
    )
    .expect("override must be allowed through creation");
    let task_id = task["id"].as_str().unwrap().to_string();
    assert_eq!(task["rate_limit_decision"], json!("override"));
    assert_eq!(task["rate_limit_override"]["reason"], json!("interval"));
    assert_eq!(task["rate_limit_override"]["source"], json!("android"));

    // Legacy runner honors the decision stored on the task; injectable clock for determinism.
    let mut engine = RecordingEngine::default();
    let options = PublishRunOptions {
        now: "2026-12-22T20:05:00+08:00".to_string(),
        ..Default::default()
    };
    let finished =
        publish::run_publish_task_with_options(&mut state, &mut log, &task_id, &mut engine, &options).unwrap();
    assert_eq!(finished["status"], json!("completed"));
    assert_eq!(engine.calls.len(), 1, "override must submit normally");
    let receipt = &finished["items"][0];
    assert_eq!(receipt["status"], json!("success"));
    assert_eq!(receipt["attempts"][0]["started_at"], json!("2026-12-22T20:05:00+08:00"));

    // Explicit override event with source/reason and original cooldown info.
    let override_event = log_events(&tmp)
        .into_iter()
        .find(|e| e["event"] == json!("rate_limit.overridden"))
        .expect("rate_limit.overridden event missing");
    assert_eq!(override_event["task_id"], json!(task_id));
    assert_eq!(override_event["step_key"], json!(format!("publish:{task_id}:receipt:rcpt_001")));
    assert_eq!(override_event["attempt"], json!(1));
    assert_eq!(override_event["data"]["action"], json!("explicit_override"));
    assert_eq!(override_event["data"]["reason"], json!("用户显式覆盖频率保护"));
    assert_eq!(override_event["data"]["message"], json!("用户显式覆盖频率保护"));
    assert_eq!(override_event["data"]["rate_limit_reason"], json!("interval"));
    assert_eq!(override_event["data"]["remaining_minutes"], json!(5));
    assert_eq!(override_event["data"]["source"], json!("android"));
    assert_eq!(override_event["data"]["user_reason"], json!("用户点了现在仍要发"));

    // Attempt counts toward the 24h cap and resets the cooldown from 20:05 → 20:15.
    let after = preflight(&state, &defaults, &account_id, "2026-12-22T20:06:00+08:00");
    assert_eq!(after["hit"], json!(true));
    assert_eq!(after["reason"], json!("interval"));
    assert_eq!(after["remaining_minutes"], json!(9));
    assert_eq!(after["earliest_at"], json!("2026-12-22 20:15"));
    assert_eq!(after["daily_count"], json!(2));

    // Submit-time explicit decision: scheduled task hits needs_decision → retry with override.
    let mut second = storage::empty_state();
    let second_account = add_valid_account(&mut second, "douyin", "覆盖号2");
    seed_attempt_at(&mut second, &mut log, &second_account, "douyin", "2026-12-22T20:00:00+08:00");
    let scheduled = publish::create_publish_task(
        &mut second,
        &task_payload(&second_account, "douyin", json!({"schedule": "2026-12-22 23:30"})),
        &defaults,
        "2026-12-22T20:05:00+08:00",
    )
    .unwrap();
    let scheduled_id = scheduled["id"].as_str().unwrap().to_string();
    let mut engine = RecordingEngine::default();
    let at_2005 = PublishRunOptions {
        now: "2026-12-22T20:05:00+08:00".to_string(),
        ..Default::default()
    };
    let pending_decision =
        publish::run_publish_task_with_options(&mut second, &mut log, &scheduled_id, &mut engine, &at_2005).unwrap();
    assert_eq!(pending_decision["status"], json!("needs_decision"));
    publish::retry_publish_task(&mut second, &mut log, &scheduled_id).unwrap();
    let override_now = PublishRunOptions {
        now: "2026-12-22T20:06:00+08:00".to_string(),
        decision: Some(RateLimitDecision::Override),
        source: "desktop".to_string(),
        reason: "用户点了现在仍要发".to_string(),
        ..Default::default()
    };
    let done = publish::run_publish_task_with_options(&mut second, &mut log, &scheduled_id, &mut engine, &override_now)
        .unwrap();
    assert_eq!(done["status"], json!("completed"));
    assert_eq!(engine.calls.len(), 1);
    let last_override = log_events(&tmp)
        .into_iter()
        .filter(|e| e["event"] == json!("rate_limit.overridden"))
        .last()
        .expect("submit-time override event missing");
    assert_eq!(last_override["data"]["source"], json!("desktop"));
    assert_eq!(last_override["data"]["user_reason"], json!("用户点了现在仍要发"));
}

#[test]
fn wait_registers_booking_and_submits_when_due() {
    let tmp = TempDir::new("wait");
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = storage::empty_state();
    let account_id = add_valid_account(&mut state, "douyin", "预约号");
    seed_attempt_at(&mut state, &mut log, &account_id, "douyin", "2026-12-22T20:00:00+08:00");
    let defaults = settings::defaults();

    // Create immediate task at 20:05 while limited with explicit `wait` decision.
    let task = publish::create_publish_task(
        &mut state,
        &task_payload(&account_id, "douyin", json!({"rate_limit_decision": "wait"})),
        &defaults,
        "2026-12-22T20:05:00+08:00",
    )
    .expect("wait booking must be created");
    let task_id = task["id"].as_str().unwrap().to_string();
    assert_eq!(task["status"], json!("queued"));
    assert_eq!(task["rate_limit_decision"], json!("wait"));
    assert_eq!(task["wait_until"], json!("2026-12-22 20:10"));
    assert_eq!(task["items"][0]["status"], json!("pending"));
    assert_eq!(task["items"][0]["wait_until"], json!("2026-12-22 20:10"));
    assert!(task["items"][0]["message"].as_str().unwrap().contains("20:10"));

    // Before due: stays queued/pending, no attempt, no engine call.
    let mut engine = RecordingEngine::default();
    let before_due = PublishRunOptions {
        now: "2026-12-22T20:06:00+08:00".to_string(),
        ..Default::default()
    };
    let waiting =
        publish::run_publish_task_with_options(&mut state, &mut log, &task_id, &mut engine, &before_due).unwrap();
    assert_eq!(waiting["status"], json!("queued"));
    assert_eq!(waiting["items"][0]["status"], json!("pending"));
    assert_eq!(waiting["items"][0]["attempts"], json!([]));
    assert!(engine.calls.is_empty(), "booking must not call the publish port before due");
    let events: Vec<String> = log_events(&tmp)
        .iter()
        .filter(|e| e["task_id"] == json!(task_id))
        .filter_map(|e| e["event"].as_str().map(|s| s.to_string()))
        .collect();
    assert!(events.contains(&"rate_limit.wait_registered".to_string()), "events: {events:?}");
    assert!(events.contains(&"task.waiting".to_string()), "events: {events:?}");
    assert!(!events.contains(&"step.started".to_string()), "events: {events:?}");

    // At due time: cooldown expired → submits normally and succeeds.
    let due = PublishRunOptions {
        now: "2026-12-22T20:10:00+08:00".to_string(),
        ..Default::default()
    };
    let done = publish::run_publish_task_with_options(&mut state, &mut log, &task_id, &mut engine, &due).unwrap();
    assert_eq!(done["status"], json!("completed"));
    assert_eq!(done["items"][0]["status"], json!("success"));
    assert_eq!(engine.calls.len(), 1);
    assert_eq!(done["items"][0]["attempts"][0]["started_at"], json!("2026-12-22T20:10:00+08:00"));

    // Due time reached but still limited (another publish happened at 20:08):
    // re-prompt (needs_decision), never silently postpone or block.
    let mut second = storage::empty_state();
    let second_account = add_valid_account(&mut second, "douyin", "预约号2");
    seed_attempt_at(&mut second, &mut log, &second_account, "douyin", "2026-12-22T20:00:00+08:00");
    let second_task = publish::create_publish_task(
        &mut second,
        &task_payload(&second_account, "douyin", json!({"rate_limit_decision": "wait"})),
        &defaults,
        "2026-12-22T20:05:00+08:00",
    )
    .unwrap();
    let second_id = second_task["id"].as_str().unwrap().to_string();
    seed_attempt_at(&mut second, &mut log, &second_account, "douyin", "2026-12-22T20:08:00+08:00");
    let mut engine = RecordingEngine::default();
    let at_due = PublishRunOptions {
        now: "2026-12-22T20:10:00+08:00".to_string(),
        ..Default::default()
    };
    let re_prompt =
        publish::run_publish_task_with_options(&mut second, &mut log, &second_id, &mut engine, &at_due).unwrap();
    assert_eq!(re_prompt["status"], json!("needs_decision"));
    assert_eq!(re_prompt["items"][0]["status"], json!("needs_decision"));
    assert_eq!(re_prompt["items"][0]["rate_limit"]["earliest_at"], json!("2026-12-22 20:18"));
    assert!(re_prompt["items"][0]["hint"].as_str().unwrap().contains("20:18"));
    assert!(engine.calls.is_empty(), "still limited at due time must not call the port");

    // User picks "wait" again at the prompt: retry + run with decision=wait registers a new booking.
    publish::retry_publish_task(&mut second, &mut log, &second_id).unwrap();
    let wait_again = PublishRunOptions {
        now: "2026-12-22T20:10:00+08:00".to_string(),
        decision: Some(RateLimitDecision::Wait),
        source: "android".to_string(),
        ..Default::default()
    };
    let rebooked =
        publish::run_publish_task_with_options(&mut second, &mut log, &second_id, &mut engine, &wait_again).unwrap();
    assert_eq!(rebooked["status"], json!("queued"));
    assert_eq!(rebooked["wait_until"], json!("2026-12-22 20:18"));
    assert!(engine.calls.is_empty());
    let at_new_due = PublishRunOptions {
        now: "2026-12-22T20:18:00+08:00".to_string(),
        ..Default::default()
    };
    let done = publish::run_publish_task_with_options(&mut second, &mut log, &second_id, &mut engine, &at_new_due)
        .unwrap();
    assert_eq!(done["status"], json!("completed"));
    assert_eq!(engine.calls.len(), 1);
    assert_eq!(engine.calls[0].platform, "douyin");
}

#[test]
fn legacy_run_wrapper_still_defaults_to_reject_and_success_without_history() {
    let tmp = TempDir::new("legacy");
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = storage::empty_state();
    let account_id = add_valid_account(&mut state, "douyin", "老接口号");
    let defaults = settings::defaults();
    let task = publish::create_publish_task(
        &mut state,
        &task_payload(&account_id, "douyin", json!({})),
        &defaults,
        "2026-12-22T20:00:00+08:00",
    )
    .unwrap();
    let id = task["id"].as_str().unwrap().to_string();
    let mut engine = FakePublishEngine::default();
    let finished = publish::run_publish_task(&mut state, &mut log, &id, &mut engine).unwrap();
    assert_eq!(finished["status"], json!("completed"));
    assert_eq!(finished["items"][0]["status"], json!("success"));
    assert_eq!(engine.calls.len(), 1);
}