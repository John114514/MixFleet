//! Issue #25 — scheduled publish support in the shared core:
//! * create a publish task without submitting it (`publish.create_task`): a
//!   schedule skips the current cooldown, persists `queued` + `schedule`;
//! * cancel a queued scheduled task (`publish.cancel_task` → `cancelled`);
//! * schedule bounds (2h～14d) report the earliest AND latest settable local time;
//! * the task overview exposes `schedule` + real device `accounts` for hosts.

use mixfleet_core::call;
use mixfleet_core::publish::{
    self, EngineOutcome, PublishEngine, PublishRequest, PublishRunOptions,
};
use mixfleet_core::settings;
use mixfleet_core::storage::{self, TaskLogWriter};
use mixfleet_core::tasks;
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
        let path = std::env::temp_dir().join(format!(
            "mixfleet_schedule_{tag}_{}_{}",
            std::process::id(),
            n
        ));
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

fn seed_state(dir: &Path) -> (String, Value) {
    let mut state = storage::empty_state();
    let account = publish::add_account(&mut state, "douyin", "主号").unwrap();
    let id = account["id"].as_str().unwrap().to_string();
    publish::start_login(&mut state, &id).unwrap();
    // Persist default settings (10 min interval / 5 per day) like a real device.
    let mut settings_value = settings::defaults();
    if let Some(obj) = settings_value.as_object_mut() {
        obj.entry("min_interval_minutes".to_string()).or_insert(json!(10));
    }
    if let Some(obj) = state.as_object_mut() {
        obj.insert("settings".to_string(), settings_value.clone());
    }
    storage::save_state(dir, &state).unwrap();
    (id, settings_value)
}

fn create_payload(dir: &Path, alias: &str, schedule: &str, now: &str) -> Value {
    json!({
        "data_dir": dir.to_string_lossy(),
        "platform": "douyin",
        "alias": alias,
        "video_task_id": "mix_0001",
        "video_index": 1,
        "video_path": "/tmp/out/mix_0001/slice_001.mp4",
        "title": "MixFleet 安卓端发布测试",
        "desc": "通过 Android 前台任务宿主发布",
        "tags": "安卓,测试",
        "schedule": schedule,
        "now": now,
        "tz_offset_minutes": 480,
    })
}

fn seed_attempt_at(dir: &Path, account_id: &str, at: &str) -> String {
    let mut state = storage::load_state(dir);
    let mut log = TaskLogWriter::open(dir).unwrap();
    let mut open = settings::defaults();
    open["min_interval_minutes"] = json!(0);
    open["max_per_account_per_day"] = json!(50);
    let payload = json!({
        "video_task_id": "mix_seed",
        "video_index": 1,
        "targets": [{"platform": "douyin", "account_id": account_id}],
        "title": "已有发布",
    });
    let task = publish::create_publish_task(&mut state, &payload, &open, at).unwrap();
    let id = task["id"].as_str().unwrap().to_string();
    let mut engine = RecordingEngine::default();
    let options = PublishRunOptions {
        now: at.to_string(),
        tz_offset_minutes: Some(480),
        settings: Some(open),
        ..Default::default()
    };
    let finished = publish::run_publish_task_with_options(&mut state, &mut log, &id, &mut engine, &options).unwrap();
    assert_eq!(finished["status"], json!("completed"));
    storage::save_state(dir, &state).unwrap();
    id
}

#[test]
fn scheduled_create_skips_current_cooldown_and_persists_queued_task() {
    let tmp = TempDir::new("create");
    let (account_id, _) = seed_state(tmp.path());
    // A real publish 1 minute ago → the account is inside the 10-minute cooldown.
    seed_attempt_at(tmp.path(), &account_id, "2026-12-23T10:00:00+08:00");

    // Immediate publish at 10:01 is still rejected with rate_limited.
    let immediate = call(
        "publish.create_task",
        &create_payload(tmp.path(), "主号", "", "2026-12-23T10:01:00+08:00"),
    )
    .expect_err("immediate publish should still hit the cooldown");
    assert_eq!(immediate.code, "rate_limited");

    // Scheduled creation at 10:01 for 12:01 (inside 2h～14d) is NOT blocked by the cooldown.
    let created = call(
        "publish.create_task",
        &create_payload(tmp.path(), "主号", "2026-12-23 12:01", "2026-12-23T10:01:00+08:00"),
    )
    .expect("scheduled create must skip the current cooldown");
    let task = &created["task"];
    let task_id = created["task_id"].as_str().unwrap();
    assert_eq!(task["status"], json!("queued"));
    assert_eq!(task["schedule"], json!("2026-12-23 12:01"));
    assert_eq!(task["items"][0]["status"], json!("pending"));
    assert_eq!(task["items"][0]["alias"], json!("主号"));
    assert_eq!(task["items"][0]["attempts"], json!([]));
    assert_eq!(task["video_path"], json!("/tmp/out/mix_0001/slice_001.mp4"));
    assert_eq!(task["video_task_id"], json!("mix_0001"));

    // Persisted across restarts: state.json + task-log carry the queued scheduled task.
    let state = storage::load_state(tmp.path());
    let tasks_arr = state["publish_tasks"].as_array().unwrap();
    assert_eq!(tasks_arr.len(), 2);
    assert_eq!(tasks_arr[1]["id"], json!(task_id));
    assert_eq!(tasks_arr[1]["status"], json!("queued"));
    assert_eq!(tasks_arr[1]["schedule"], json!("2026-12-23 12:01"));
    let log_text = fs::read_to_string(tmp.path().join("task-log.v1.jsonl")).unwrap();
    assert!(log_text.contains("task.created"));
    assert!(log_text.contains("2026-12-23 12:01"));

    // Overview exposes the schedule and the real device account.
    let overview = tasks::workflow_overview(&state);
    let pending_task = overview["publish_tasks"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["id"] == json!(task_id))
        .expect("scheduled task in overview");
    assert_eq!(pending_task["status"], json!("queued"));
    assert_eq!(pending_task["schedule"], json!("2026-12-23 12:01"));
    assert_eq!(pending_task["receipts"][0]["status"], json!("pending"));
    // 待发布 waits for its due time: it must NOT appear as a resumable in-flight
    // task, otherwise opening the app (auto resume) would submit it early.
    assert_eq!(pending_task["resumable"], json!(false));
    assert!(overview["resumable"].as_array().unwrap().is_empty(), "overview={}", overview["resumable"]);
    assert!(tasks::in_flight_publish_ids(&state).is_empty());
    assert_eq!(overview["accounts"][0]["alias"], json!("主号"));
    assert_eq!(overview["accounts"][0]["status"], json!("valid"));
}

#[test]
fn schedule_bounds_report_earliest_and_latest_local_times() {
    let now = "2026-12-23T10:00:00+08:00";
    let early = call(
        "publish.validate_schedule",
        &json!({"platform": "douyin", "value": "2026-12-23 11:30", "now": now}),
    )
    .expect_err("1.5h ahead is too soon");
    assert!(early.message.contains("太近"), "message={}", early.message);
    assert!(early.hint.contains("最早可设为 2026-12-23 12:00"), "hint={}", early.hint);
    assert!(early.hint.contains("最晚可设为 2027-01-06 10:00"), "hint={}", early.hint);

    let late = call(
        "publish.validate_schedule",
        &json!({"platform": "douyin", "value": "2027-01-07 10:01", "now": now}),
    )
    .expect_err("15 days ahead is too far");
    assert!(late.message.contains("太远"), "message={}", late.message);
    assert!(late.hint.contains("最晚可设为 2027-01-06 10:00"), "hint={}", late.hint);
    assert!(late.hint.contains("最早可设为 2026-12-23 12:00"), "hint={}", late.hint);

    // Boundary values are accepted and normalized to `YYYY-MM-DD HH:MM`.
    let exact_early = call(
        "publish.validate_schedule",
        &json!({"platform": "douyin", "value": "2026-12-23T12:00:00", "now": now}),
    )
    .unwrap();
    assert_eq!(exact_early, json!("2026-12-23 12:00"));
    let exact_late = call(
        "publish.validate_schedule",
        &json!({"platform": "douyin", "value": "2027-01-06 10:00", "now": now}),
    )
    .unwrap();
    assert_eq!(exact_late, json!("2027-01-06 10:00"));
}

#[test]
fn cancel_queued_scheduled_task_marks_it_cancelled_and_logs_event() {
    let tmp = TempDir::new("cancel");
    let _ = seed_state(tmp.path());
    let created = call(
        "publish.create_task",
        &create_payload(tmp.path(), "主号", "2026-12-23 20:00", "2026-12-23T10:00:00+08:00"),
    )
    .unwrap();
    let task_id = created["task_id"].as_str().unwrap().to_string();

    let cancelled = call(
        "publish.cancel_task",
        &json!({"data_dir": tmp.path().to_string_lossy(), "task_id": task_id}),
    )
    .expect("queued scheduled task can be cancelled");
    let task = &cancelled["task"];
    assert_eq!(task["status"], json!("cancelled"));
    assert_eq!(task["items"][0]["status"], json!("cancelled"));
    assert_eq!(task["items"][0]["message"], json!("用户已取消定时发布。"));
    assert!(task["finished_at"].is_string());

    let log_text = fs::read_to_string(tmp.path().join("task-log.v1.jsonl")).unwrap();
    assert!(log_text.contains("task.cancelled"));
    assert!(log_text.contains("用户取消定时发布"));

    // The persisted state reflects the cancellation and no receipt was ever attempted.
    let state = storage::load_state(tmp.path());
    let stored = state["publish_tasks"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["id"] == json!(task_id))
        .unwrap();
    assert_eq!(stored["status"], json!("cancelled"));
    assert_eq!(stored["items"][0]["attempts"], json!([]));

    // Cancelling an already cancelled task (or a finished immediate task) is rejected.
    let again = call(
        "publish.cancel_task",
        &json!({"data_dir": tmp.path().to_string_lossy(), "task_id": task_id}),
    )
    .expect_err("cancelled task cannot be cancelled twice");
    assert!(again.message.contains("待发布"), "message={}", again.message);
}

#[test]
fn due_time_run_submits_the_existing_scheduled_task() {
    let tmp = TempDir::new("due");
    let (_, _) = seed_state(tmp.path());
    let created = call(
        "publish.create_task",
        &create_payload(tmp.path(), "主号", "2026-12-23 20:00", "2026-12-23T10:00:00+08:00"),
    )
    .unwrap();
    let task_id = created["task_id"].as_str().unwrap().to_string();

    let mut state = storage::load_state(tmp.path());
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut engine = RecordingEngine::default();
    let options = PublishRunOptions {
        now: "2026-12-23T20:00:05+08:00".to_string(),
        tz_offset_minutes: Some(480),
        ..Default::default()
    };
    let finished = publish::run_publish_task_with_options(&mut state, &mut log, &task_id, &mut engine, &options).unwrap();
    assert_eq!(engine.calls.len(), 1, "due scheduled task reached the publish port once");
    assert_eq!(engine.calls[0].account, "主号");
    assert_eq!(engine.calls[0].schedule, "2026-12-23 20:00");
    assert_eq!(engine.calls[0].video_path, "/tmp/out/mix_0001/slice_001.mp4");
    assert_eq!(finished["status"], json!("completed"));
    assert_eq!(finished["items"][0]["status"], json!("success"));
    assert_eq!(finished["items"][0]["attempts"].as_array().unwrap().len(), 1);
    storage::save_state(tmp.path(), &state).unwrap();

    // Overview: no longer listed as queued/pending.
    let overview = tasks::workflow_overview(&storage::load_state(tmp.path()));
    let row = overview["publish_tasks"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["id"] == json!(task_id))
        .unwrap();
    assert_eq!(row["status"], json!("completed"));
    assert_eq!(row["receipts"][0]["status"], json!("success"));
}

#[test]
fn due_time_hit_returns_needs_decision_not_blocked() {
    let tmp = TempDir::new("needdecision");
    let (account_id, _) = seed_state(tmp.path());
    let created = call(
        "publish.create_task",
        &create_payload(tmp.path(), "主号", "2026-12-23 20:00", "2026-12-23T10:00:00+08:00"),
    )
    .unwrap();
    let task_id = created["task_id"].as_str().unwrap().to_string();
    // Another publish happened 5 minutes before the due time → cooldown active at 20:00.
    seed_attempt_at(tmp.path(), &account_id, "2026-12-23T19:55:00+08:00");

    let mut state = storage::load_state(tmp.path());
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut engine = RecordingEngine::default();
    let options = PublishRunOptions {
        now: "2026-12-23T20:00:00+08:00".to_string(),
        tz_offset_minutes: Some(480),
        ..Default::default()
    };
    let finished = publish::run_publish_task_with_options(&mut state, &mut log, &task_id, &mut engine, &options).unwrap();
    assert!(engine.calls.is_empty(), "rate-limit hit must not call the publish port");
    assert_eq!(finished["status"], json!("needs_decision"));
    assert_eq!(finished["items"][0]["status"], json!("needs_decision"));
    assert_eq!(finished["items"][0]["attempts"], json!([]));
    assert!(finished["items"][0]["rate_limit"]["hit"].as_bool().unwrap());
}

#[test]
fn remove_account_is_blocked_by_pending_schedule_then_succeeds_after_cancel() {
    let tmp = TempDir::new("remove_account");
    let (account_id, _) = seed_state(tmp.path());
    let created = call(
        "publish.create_task",
        &create_payload(tmp.path(), "主号", "2026-12-23 20:00", "2026-12-23T10:00:00+08:00"),
    )
    .unwrap();
    let task_id = created["task_id"].as_str().unwrap().to_string();

    // A 待发布 task still targets the account → deletion is refused.
    let err = call(
        "publish.remove_account",
        &json!({"data_dir": tmp.path().to_string_lossy(), "account_id": account_id}),
    )
    .unwrap_err();
    assert_eq!(err.code, "account_in_use");

    call("publish.cancel_task", &json!({"data_dir": tmp.path().to_string_lossy(), "task_id": task_id})).unwrap();
    let removed = call(
        "publish.remove_account",
        &json!({"data_dir": tmp.path().to_string_lossy(), "account_id": account_id}),
    )
    .unwrap();
    assert_eq!(removed["account"]["removed"], json!(true));
    assert_eq!(removed["account"]["alias"], json!("主号"));

    let overview = tasks::workflow_overview(&storage::load_state(tmp.path()));
    assert!(overview["accounts"].as_array().unwrap().is_empty());
    // Deleting a missing account is a clear not_found error.
    let again = call(
        "publish.remove_account",
        &json!({"data_dir": tmp.path().to_string_lossy(), "account_id": account_id}),
    )
    .unwrap_err();
    assert_eq!(again.code, "not_found");
}