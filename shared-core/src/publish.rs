//! Publish port, receipt state machine and fake engine (vertical slice).
//! Mirrors the desktop legacy flow in `mixfleet/publishing.py` closely enough
//! for the shared contract (field/schedule validation, rate limit, receipts,
//! `outcome_unknown`, retry-only-failed) while keeping all platform I/O behind
//! the `PublishEngine` port.

use crate::error::{CoreError, CoreResult};
use crate::platforms::{self, py_text};
use crate::settings;
use crate::states;
use crate::storage::{ceil_to_minute, iso_now, parse_instant, ParsedInstant, TaskLogWriter};
use serde_json::{json, Map, Value};

#[derive(Debug, Clone)]
pub struct PublishRequest {
    pub platform: String,
    pub account: String,
    pub video_path: String,
    pub title: String,
    pub desc: String,
    pub tags: Vec<String>,
    pub schedule: String,
}

#[derive(Debug, Clone)]
pub struct EngineOutcome {
    pub status: &'static str, // "success" | "failed"
    pub returncode: i32,
    pub output: String,
    pub message: String,
}

/// Port for the publish backend (`sau` CLI on desktop, native uploader on Android).
pub trait PublishEngine {
    fn login(&mut self, platform: &str, alias: &str) -> bool;
    fn publish(&mut self, request: &PublishRequest) -> EngineOutcome;
}

/// Deterministic fake engine used by the prototype vertical slice.
pub struct FakePublishEngine {
    pub fail_platform: Option<String>,
    pub calls: Vec<PublishRequest>,
}

impl Default for FakePublishEngine {
    fn default() -> Self {
        Self { fail_platform: None, calls: Vec::new() }
    }
}

impl FakePublishEngine {
    pub fn failing(platform: &str) -> Self {
        Self { fail_platform: Some(platform.to_string()), calls: Vec::new() }
    }
}

impl PublishEngine for FakePublishEngine {
    fn login(&mut self, _platform: &str, _alias: &str) -> bool {
        true
    }

    fn publish(&mut self, request: &PublishRequest) -> EngineOutcome {
        self.calls.push(request.clone());
        if self.fail_platform.as_deref() == Some(request.platform.as_str()) {
            return EngineOutcome {
                status: "failed",
                returncode: 1,
                output: "video format not accepted".to_string(),
                message: String::new(),
            };
        }
        EngineOutcome {
            status: "success",
            returncode: 0,
            output: "upload submitted".to_string(),
            message: "upload submitted".to_string(),
        }
    }
}

pub fn publish_error(code: &str, message: impl Into<String>, hint: impl Into<String>) -> CoreError {
    CoreError::new(code, message, hint)
}

fn pv_error(message: impl Into<String>, hint: impl Into<String>) -> CoreError {
    CoreError::new("publish_validation_error", message, hint)
}

fn tasks_array<'a>(state: &'a mut Value, key: &str) -> &'a mut Vec<Value> {
    if !state.get(key).map(|v| v.is_array()).unwrap_or(false) {
        if let Some(obj) = state.as_object_mut() {
            obj.insert(key.to_string(), json!([]));
        }
    }
    state.get_mut(key).and_then(|v| v.as_array_mut()).expect("array")
}

fn next_id(prefix: &str, existing: usize) -> String {
    format!("{prefix}{:04}", existing + 1)
}

fn now_or_default(now: &str) -> String {
    if now.is_empty() {
        iso_now()
    } else {
        now.to_string()
    }
}

/// Explicit rate-limit decision attached to publish task creation / submission.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RateLimitDecision {
    /// Default: keep the legacy 409 `rate_limited` (create) / `blocked` (submit) behaviour.
    Reject,
    /// "现在仍要发": skip this interception, write the attempt normally (counts
    /// toward the 24h cap and resets the cooldown) and record an explicit override event.
    Override,
    /// "到点自动发": register a booking for the earliest allowed local time and
    /// submit normally once that time arrives.
    Wait,
}

impl RateLimitDecision {
    pub fn as_str(self) -> &'static str {
        match self {
            RateLimitDecision::Reject => "reject",
            RateLimitDecision::Override => "override",
            RateLimitDecision::Wait => "wait",
        }
    }

    pub fn parse(text: &str) -> Option<Self> {
        match text.trim() {
            "reject" => Some(RateLimitDecision::Reject),
            "override" => Some(RateLimitDecision::Override),
            "wait" => Some(RateLimitDecision::Wait),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Default)]
struct RateLimitDecisionMeta {
    source: String,
    reason: String,
}

fn parse_decision_from_payload(payload: &Value) -> CoreResult<(RateLimitDecision, RateLimitDecisionMeta)> {
    let nested = payload.get("rate_limit");
    let raw = payload
        .get("rate_limit_decision")
        .and_then(|v| v.as_str())
        .or_else(|| nested.and_then(|v| v.get("decision")).and_then(|v| v.as_str()));
    let source = payload
        .get("rate_limit_source")
        .and_then(|v| v.as_str())
        .or_else(|| nested.and_then(|v| v.get("source")).and_then(|v| v.as_str()))
        .unwrap_or("")
        .trim()
        .to_string();
    let reason = payload
        .get("rate_limit_reason")
        .and_then(|v| v.as_str())
        .or_else(|| nested.and_then(|v| v.get("reason")).and_then(|v| v.as_str()))
        .unwrap_or("")
        .trim()
        .to_string();
    let decision = match raw {
        None | Some("") => RateLimitDecision::Reject,
        Some(text) => RateLimitDecision::parse(text).ok_or_else(|| {
            pv_error(
                format!("未知的频率保护决策：{text}"),
                "决策只能是 reject / override / wait。",
            )
        })?,
    };
    Ok((decision, RateLimitDecisionMeta { source, reason }))
}

fn tz_offset_from_payload(payload: &Value) -> Option<i64> {
    payload
        .get("tz_offset_minutes")
        .and_then(|v| v.as_i64())
        .or_else(|| payload.get("utc_offset_minutes").and_then(|v| v.as_i64()))
        .or_else(|| {
            payload
                .get("rate_limit")
                .and_then(|v| v.get("tz_offset_minutes"))
                .and_then(|v| v.as_i64())
        })
}

fn resolve_tz_offset(explicit: Option<i64>, instant: &ParsedInstant) -> i64 {
    explicit.or(instant.offset_minutes).unwrap_or(0)
}

fn local_ymdhm(epoch_seconds: i64, tz_offset_minutes: i64) -> String {
    platforms::format_ymdhm(epoch_seconds.div_euclid(60) + tz_offset_minutes)
}

fn hms_of(ymdhm: &str) -> String {
    ymdhm.get(11..16).unwrap_or("").to_string()
}

fn attempt_starts_for(state: &Value, account_id: &str, platform: &str) -> Vec<i64> {
    let mut starts: Vec<i64> = Vec::new();
    if let Some(tasks) = state.get("publish_tasks").and_then(|v| v.as_array()) {
        for task in tasks {
            if let Some(items) = task.get("items").and_then(|v| v.as_array()) {
                for receipt in items {
                    if receipt.get("account_id").and_then(|v| v.as_str()) != Some(account_id)
                        || receipt.get("platform").and_then(|v| v.as_str()) != Some(platform)
                    {
                        continue;
                    }
                    if let Some(attempts) = receipt.get("attempts").and_then(|v| v.as_array()) {
                        for attempt in attempts {
                            // Cancelled attempts never count toward cooldown / daily cap.
                            if attempt.get("status").and_then(|v| v.as_str()) == Some("cancelled") {
                                continue;
                            }
                            if let Some(started) = attempt.get("started_at").and_then(|v| v.as_str()) {
                                if let Some(instant) = parse_instant(started) {
                                    starts.push(instant.epoch_seconds);
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    starts.sort_unstable();
    starts
}

/// Core single-source publish rate-limit snapshot (interval + 24h daily cap).
///
/// `now` is an ISO timestamp (injectable clock); all human-readable times in the
/// result (`earliest_at`, `hint`, `decision_hint`) are rendered in the local
/// timezone given by `tz_offset_minutes` (falling back to the offset embedded in
/// `now`, then UTC). `remaining_minutes` is rounded up to whole minutes.
fn rate_limit_snapshot(
    state: &Value,
    account: &Value,
    settings: &Value,
    now: &str,
    tz_offset_minutes: Option<i64>,
) -> CoreResult<Value> {
    let instant = parse_instant(now).ok_or_else(|| CoreError::internal(format!("invalid now value: {now}")))?;
    let tz = resolve_tz_offset(tz_offset_minutes, &instant);
    let now_sec = instant.epoch_seconds;
    let settings = settings::coerce(settings);
    let minutes = settings.get("min_interval_minutes").and_then(|v| v.as_i64()).unwrap_or(10);
    let daily_max = settings.get("max_per_account_per_day").and_then(|v| v.as_i64()).unwrap_or(5);
    let account_id = account.get("id").and_then(|v| v.as_str()).unwrap_or("");
    let platform = account.get("platform").and_then(|v| v.as_str()).unwrap_or("");
    let alias = account.get("alias").and_then(|v| v.as_str()).unwrap_or("");
    let starts = attempt_starts_for(state, account_id, platform);

    // Rule 1: minimum interval since the last non-cancelled attempt.
    let mut interval_hit = false;
    let mut interval_earliest: Option<i64> = None;
    if !starts.is_empty() && minutes > 0 {
        let last = *starts.iter().max().unwrap();
        let earliest = last + minutes * 60;
        if now_sec < earliest {
            interval_hit = true;
            interval_earliest = Some(earliest);
        }
    }
    // Rule 2: 24h rolling window (`now-24h < started_at <= now+1min`), default max 5.
    let window_start = now_sec - 86400;
    let recent: Vec<i64> = starts
        .iter()
        .copied()
        .filter(|&s| s > window_start && s <= now_sec + 60)
        .collect();
    let daily_count = recent.len() as i64;
    let mut daily_hit = false;
    let mut daily_earliest: Option<i64> = None;
    if daily_max > 0 && daily_count >= daily_max {
        daily_hit = true;
        // Publishing becomes allowed once the oldest `daily_count - daily_max + 1`
        // attempts have aged out of the 24h window.
        let idx = (daily_count - daily_max) as usize;
        daily_earliest = Some(recent[idx] + 86400);
    }
    let hit = interval_hit || daily_hit;
    let reason = if interval_hit {
        "interval"
    } else if daily_hit {
        "daily_limit"
    } else {
        ""
    };
    let minutes_until = |epoch_sec: Option<i64>| -> i64 {
        match epoch_sec {
            Some(target_exact) => {
                let target = ceil_to_minute(target_exact);
                let diff = (target - now_sec).max(0);
                ((diff + 59).div_euclid(60)).max(1)
            }
            None => 0,
        }
    };
    let interval_remaining = minutes_until(interval_earliest);
    let daily_remaining = minutes_until(daily_earliest);
    let earliest_exact = match (interval_earliest, daily_earliest) {
        (Some(a), Some(b)) => Some(a.max(b)),
        (Some(a), None) => Some(a),
        (None, Some(b)) => Some(b),
        (None, None) => None,
    };
    let earliest_epoch = if hit {
        ceil_to_minute(earliest_exact.unwrap_or(now_sec))
    } else {
        now_sec.div_euclid(60) * 60
    };
    let remaining_minutes = if hit {
        interval_remaining.max(daily_remaining)
    } else {
        0
    };
    let earliest_at = local_ymdhm(earliest_epoch, tz);
    let earliest_hms = hms_of(&earliest_at);
    let now_local = local_ymdhm(now_sec, tz);

    let (message, hint) = if interval_hit {
        (
            format!("频率保护：账号「{alias}」距上次发布不足 {minutes} 分钟。"),
            format!(
                "请约 {earliest_hms} 后（约 {remaining_minutes} 分钟后）再发布该账号；可在「设置」里调整间隔。"
            ),
        )
    } else if daily_hit {
        (
            format!(
                "频率保护：账号「{alias}」24 小时内已尝试发布 {daily_count} 次，达到每日上限 {daily_max} 次。"
            ),
            format!(
                "请约 {earliest_hms} 后（约 {remaining_minutes} 分钟后）再发布该账号；不建议频繁批量发布，确有需要可在「设置」里调整上限。"
            ),
        )
    } else {
        (String::new(), String::new())
    };
    let decision_hint = if hit {
        format!(
            "账号「{alias}」还在频率保护，约 {remaining_minutes} 分钟后（{earliest_at}，本地时间）可再发；可选择「现在仍要发」或「到点自动发」。"
        )
    } else {
        String::new()
    };
    let mut blocking_reasons: Vec<&str> = Vec::new();
    if interval_hit {
        blocking_reasons.push("interval");
    }
    if daily_hit {
        blocking_reasons.push("daily_limit");
    }
    Ok(json!({
        "account_id": account_id,
        "platform": platform,
        "alias": alias,
        "hit": hit,
        "reason": reason,
        "blocking_reasons": blocking_reasons,
        "remaining_minutes": remaining_minutes,
        "earliest_at": earliest_at,
        "earliest_hms": earliest_hms,
        "earliest_epoch_seconds": earliest_epoch,
        "interval_hit": interval_hit,
        "interval_remaining_minutes": interval_remaining,
        "daily_hit": daily_hit,
        "daily_count": daily_count,
        "daily_limit": daily_max,
        "daily_remaining_minutes": daily_remaining,
        "min_interval_minutes": minutes,
        "max_per_account_per_day": daily_max,
        "message": message,
        "hint": hint,
        "decision_hint": decision_hint,
        "options": if hit { json!(["override", "wait"]) } else { json!([]) },
        "now": now,
        "now_local": now_local,
        "tz_offset_minutes": tz,
    }))
}

fn find_account_by_lookup<'a>(state: &'a Value, lookup: &Value) -> Option<&'a Value> {
    if let Some(account_id) = lookup
        .get("account_id")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
    {
        return find_account(state, account_id);
    }
    let platform = lookup.get("platform").and_then(|v| v.as_str()).unwrap_or("");
    let alias = lookup.get("alias").and_then(|v| v.as_str()).unwrap_or("");
    if platform.is_empty() || alias.is_empty() {
        return None;
    }
    state
        .get("accounts")
        .and_then(|v| v.as_array())
        .and_then(|arr| {
            arr.iter().find(|a| {
                a.get("platform").and_then(|v| v.as_str()) == Some(platform)
                    && a.get("alias").and_then(|v| v.as_str()) == Some(alias)
            })
        })
}

/// Read-only rate-limit preflight for one account at a target time.
///
/// Input: `state` (for attempt history), `settings` (defaults applied), `lookup`
/// (`account_id` or `platform` + `alias`), `now` (ISO timestamp, injectable
/// clock) and `tz_offset_minutes` (local display offset, optional).
pub fn rate_limit_preflight(
    state: &Value,
    settings: &Value,
    lookup: &Value,
    now: &str,
    tz_offset_minutes: Option<i64>,
) -> CoreResult<Value> {
    let now = now_or_default(now);
    let Some(account) = find_account_by_lookup(state, lookup) else {
        return Err(CoreError::not_found("账号不存在。"));
    };
    rate_limit_snapshot(state, account, settings, &now, tz_offset_minutes)
}

/// Add an account after validating alias + platform.
pub fn add_account(state: &mut Value, platform: &str, alias: &str) -> CoreResult<Value> {
    let spec = platforms::get_platform(platform)?;
    let alias = platforms::validate_alias(platform, alias)?;
    let accounts = tasks_array(state, "accounts");
    if accounts.iter().any(|a| {
        a.get("platform").and_then(|v| v.as_str()) == Some(platform)
            && a.get("alias").and_then(|v| v.as_str()) == Some(alias.as_str())
    }) {
        return Err(pv_error(
            format!("「{}」下已存在别名「{alias}」。", spec.name),
            "同一平台下账号别名需要唯一，请换一个别名。",
        ));
    }
    let id = next_id("acc_", accounts.len());
    let account = json!({
        "id": id,
        "platform": platform,
        "alias": alias,
        "status": "unknown",
        "status_message": "",
        "last_checked": null,
        "created_at": iso_now(),
    });
    accounts.push(account.clone());
    Ok(account)
}

/// Find an account by platform + alias, or add it (host adapters call this
/// before recording a login/check result so the account exists in state.v1).
pub fn ensure_account(state: &mut Value, platform: &str, alias: &str) -> CoreResult<Value> {
    if let Some(existing) = state
        .get("accounts")
        .and_then(|v| v.as_array())
        .and_then(|arr| {
            arr.iter().find(|a| {
                a.get("platform").and_then(|v| v.as_str()) == Some(platform)
                    && a.get("alias").and_then(|v| v.as_str()) == Some(alias)
            })
        })
        .cloned()
    {
        return Ok(existing);
    }
    add_account(state, platform, alias)
}

/// Remove an account record from `state.accounts` (issue #25 follow-up: the
/// Android account manager lets the user delete a device account). Refuses when
/// a queued/running publish task still targets the account, so a 待发布 entry
/// never points at a deleted account.
pub fn remove_account(state: &mut Value, account_id: &str) -> CoreResult<Value> {
    let Some(idx) = tasks_array(state, "accounts")
        .iter()
        .position(|a| a.get("id").and_then(|v| v.as_str()) == Some(account_id))
    else {
        return Err(CoreError::not_found("账号不存在。"));
    };
    let account = tasks_array(state, "accounts")[idx].clone();
    let platform = account.get("platform").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let alias = account.get("alias").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let active_statuses = ["queued", "running", "pending"];
    let blocking = state
        .get("publish_tasks")
        .and_then(|v| v.as_array())
        .map(|tasks| {
            tasks.iter().any(|t| {
                let status = t.get("status").and_then(|v| v.as_str()).unwrap_or("");
                if !active_statuses.contains(&status) {
                    return false;
                }
                let matches_ref = |v: &Value| -> bool {
                    v.get("account_id").and_then(|x| x.as_str()) == Some(account_id)
                        || (v.get("platform").and_then(|x| x.as_str()) == Some(platform.as_str())
                            && v.get("alias").and_then(|x| x.as_str()) == Some(alias.as_str()))
                };
                t.get("targets").and_then(|v| v.as_array()).map(|arr| arr.iter().any(matches_ref)).unwrap_or(false)
                    || t.get("items").and_then(|v| v.as_array()).map(|arr| arr.iter().any(matches_ref)).unwrap_or(false)
            })
        })
        .unwrap_or(false);
    if blocking {
        return Err(CoreError::new(
            "account_in_use",
            "该账号还有待发布或进行中的发布任务。",
            "请先取消待发布任务或等待发布结束后再删除账号。",
        ));
    }
    tasks_array(state, "accounts").remove(idx);
    Ok(json!({
        "id": account_id,
        "platform": platform,
        "alias": alias,
        "removed": true,
    }))
}

/// Record a host adapter's login / session-check verdict (`valid`, `expired`,
/// `error`, `unknown`) on the account and persistable state document.
pub fn record_account_status(
    state: &mut Value,
    platform: &str,
    alias: &str,
    status: &str,
    message: &str,
) -> CoreResult<Value> {
    let status = match status {
        "valid" | "expired" | "error" | "unknown" => status,
        other => {
            return Err(pv_error(
                format!("未知的账号状态：{other}"),
                "账号状态只能是 valid / expired / error / unknown。",
            ))
        }
    };
    // Ensure the account exists first (creates it with status unknown on demand).
    ensure_account(state, platform, alias)?;
    let accounts = state
        .get_mut("accounts")
        .and_then(|v| v.as_array_mut())
        .ok_or_else(|| CoreError::internal("state.accounts 必须是数组"))?;
    for account in accounts.iter_mut() {
        if account.get("platform").and_then(|v| v.as_str()) == Some(platform)
            && account.get("alias").and_then(|v| v.as_str()) == Some(alias)
        {
            if let Some(obj) = account.as_object_mut() {
                obj.insert("status".to_string(), json!(status));
                obj.insert("status_message".to_string(), json!(message));
                if status != "unknown" {
                    obj.insert("last_checked".to_string(), json!(iso_now()));
                }
            }
            return Ok(account.clone());
        }
    }
    Err(CoreError::not_found("账号不存在。"))
}

/// Does a failed publish output look like a login/session problem?
/// Mirrors the first category of `platforms::publish_failure_hint`.
pub fn looks_like_login_failure(output: &str) -> bool {
    let lowered = output.to_lowercase();
    ["cookie", "login", "expired", "invalid", "扫码", "登录"].iter().any(|w| lowered.contains(w))
}

/// Fake QR login: sets account valid and records a succeeded login result.
pub fn start_login(state: &mut Value, account_id: &str) -> CoreResult<Value> {
    let Some(accounts) = state.get_mut("accounts").and_then(|v| v.as_array_mut()) else {
        return Err(CoreError::not_found("账号不存在。"));
    };
    for account in accounts.iter_mut() {
        if account.get("id").and_then(|v| v.as_str()) == Some(account_id) {
            if let Some(obj) = account.as_object_mut() {
                obj.insert("status".to_string(), json!("valid"));
                obj.insert("status_message".to_string(), json!("登录成功"));
                obj.insert("last_checked".to_string(), json!(iso_now()));
            }
            return Ok(account.clone());
        }
    }
    Err(CoreError::not_found("账号不存在。"))
}

fn find_account<'a>(state: &'a Value, account_id: &str) -> Option<&'a Value> {
    state
        .get("accounts")
        .and_then(|v| v.as_array())
        .and_then(|arr| arr.iter().find(|a| a.get("id").and_then(|v| v.as_str()) == Some(account_id)))
}


/// Create a publish task with one receipt per target (legacy flow semantics).
///
/// Optional rate-limit decision payload fields: `rate_limit_decision` (or
/// `rate_limit.decision`) = `reject` (default) | `override` | `wait`; optional
/// `rate_limit_source` / `rate_limit_reason` metadata, and `tz_offset_minutes`
/// for local-time rendering. Tasks created with `schedule` skip the current
/// cooldown check — it runs again right before submission.
pub fn create_publish_task(
    state: &mut Value,
    payload: &Value,
    settings: &Value,
    now: &str,
) -> CoreResult<Value> {
    let now = now_or_default(now);
    let instant = parse_instant(&now).ok_or_else(|| CoreError::internal("invalid now"))?;
    let tz_offset = resolve_tz_offset(tz_offset_from_payload(payload), &instant);
    let (decision, decision_meta) = parse_decision_from_payload(payload)?;
    let settings = settings::coerce(settings);
    let video_task_id = payload.get("video_task_id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let video_index = payload.get("video_index").and_then(|v| v.as_i64()).unwrap_or(1);
    let video_path = payload.get("video_path").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let title_raw = payload.get("title").cloned().unwrap_or(Value::Null);
    let desc_raw = payload.get("desc").cloned().unwrap_or(Value::Null);
    let tags_raw = payload.get("tags").cloned().unwrap_or(Value::Null);
    let schedule_raw = payload.get("schedule").cloned().unwrap_or(Value::Null);
    let targets = payload
        .get("targets")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    if targets.is_empty() {
        return Err(pv_error("请选择至少一个发布账号。", "发布任务需要至少一个目标账号。"));
    }

    // Validate fields + schedule per target platform before creating anything.
    let mut normalized_fields: Vec<(String, String, Vec<String>)> = Vec::new();
    let mut schedule_value = String::new();
    for target in &targets {
        let platform = target.get("platform").and_then(|v| v.as_str()).unwrap_or("");
        let spec = platforms::get_platform(platform)?;
        let (title, desc, tags) = platforms::validate_publish_fields(
            spec,
            Some(&title_raw),
            Some(&desc_raw),
            Some(&tags_raw),
        )?;
        normalized_fields.push((title, desc, tags));
        let sched = platforms::validate_schedule(spec, Some(&schedule_raw), &now)?;
        if !sched.is_empty() {
            schedule_value = sched;
        }
    }
    let is_scheduled = !schedule_value.is_empty();
    // Rate-limit each target account. Scheduled tasks skip the current cooldown:
    // the check runs again right before the actual submission.
    let mut lifted_targets: Vec<Value> = Vec::new();
    let mut hit_snapshot: Option<Value> = None;
    for target in &targets {
        let platform = target.get("platform").and_then(|v| v.as_str()).unwrap_or("");
        let account_id = target.get("account_id").and_then(|v| v.as_str()).unwrap_or("");
        let Some(account) = find_account(state, account_id) else {
            return Err(CoreError::not_found("账号不存在，无法发布。"));
        };
        if account.get("platform").and_then(|v| v.as_str()) != Some(platform) {
            return Err(pv_error("目标账号与平台不匹配。", "请重新选择账号。"));
        }
        let mut receipt_extras = Map::new();
        if !is_scheduled {
            let snapshot = rate_limit_snapshot(state, account, &settings, &now, Some(tz_offset))?;
            if snapshot.get("hit").and_then(|v| v.as_bool()).unwrap_or(false) {
                match decision {
                    RateLimitDecision::Reject => {
                        let message = snapshot.get("message").and_then(|v| v.as_str()).unwrap_or("").to_string();
                        let hint = snapshot.get("hint").and_then(|v| v.as_str()).unwrap_or("").to_string();
                        return Err(publish_error("rate_limited", message, hint));
                    }
                    RateLimitDecision::Override => {
                        receipt_extras.insert("rate_limit".to_string(), snapshot.clone());
                        hit_snapshot = Some(snapshot);
                    }
                    RateLimitDecision::Wait => {
                        let earliest_at = snapshot.get("earliest_at").and_then(|v| v.as_str()).unwrap_or("").to_string();
                        let earliest_epoch = snapshot.get("earliest_epoch_seconds").and_then(|v| v.as_i64()).unwrap_or(0);
                        receipt_extras.insert("rate_limit".to_string(), snapshot.clone());
                        receipt_extras.insert("wait_until".to_string(), json!(earliest_at));
                        receipt_extras.insert("wait_until_epoch_seconds".to_string(), json!(earliest_epoch));
                        receipt_extras.insert(
                            "message".to_string(),
                            json!(format!("已登记到点自动发布：将于 {earliest_at}（本地时间）自动提交。")),
                        );
                        hit_snapshot = Some(snapshot);
                    }
                }
            }
        }
        lifted_targets.push(json!({
            "platform": platform,
            "account_id": account_id,
            "alias": account.get("alias").cloned().unwrap_or(Value::Null),
            "platform_name": platforms::get_platform(platform)?.name,
            "extras": Value::Object(receipt_extras),
        }));
    }
    let (title, desc, tags) = normalized_fields[0].clone();
    let tasks = tasks_array(state, "publish_tasks");
    let task_id = next_id("pub_", tasks.len());
    let mut receipts: Vec<Value> = Vec::new();
    for (i, target) in lifted_targets.iter().enumerate() {
        let mut receipt = json!({
            "id": format!("rcpt_{:03}", i + 1),
            "platform": target.get("platform").cloned().unwrap_or(Value::Null),
            "platform_name": target.get("platform_name").cloned().unwrap_or(Value::Null),
            "account_id": target.get("account_id").cloned().unwrap_or(Value::Null),
            "alias": target.get("alias").cloned().unwrap_or(Value::Null),
            "status": "pending",
            "message": "",
            "hint": "",
            "schedule": schedule_value,
            "returncode": null,
            "outcome_unknown": false,
            "attempts": [],
            "started_at": null,
            "finished_at": null,
        });
        if let (Some(extras), Some(obj)) = (target.get("extras").and_then(|v| v.as_object()), receipt.as_object_mut()) {
            for (key, value) in extras {
                obj.insert(key.clone(), value.clone());
            }
        }
        receipts.push(receipt);
    }
    let mut task_map = Map::new();
    task_map.insert("id".to_string(), json!(task_id));
    task_map.insert("kind".to_string(), json!("publish"));
    task_map.insert("created_at".to_string(), json!(now));
    task_map.insert("started_at".to_string(), Value::Null);
    task_map.insert("finished_at".to_string(), Value::Null);
    task_map.insert("status".to_string(), json!("queued"));
    task_map.insert("video_task_id".to_string(), json!(video_task_id));
    task_map.insert("video_index".to_string(), json!(video_index));
    task_map.insert("video_path".to_string(), json!(video_path));
    task_map.insert("title".to_string(), json!(title));
    task_map.insert("desc".to_string(), json!(desc));
    task_map.insert("tags".to_string(), json!(tags));
    task_map.insert("schedule".to_string(), json!(schedule_value));
    task_map.insert("items".to_string(), json!(receipts));
    task_map.insert("rate_limit_decision".to_string(), json!(decision.as_str()));
    task_map.insert("tz_offset_minutes".to_string(), json!(tz_offset));
    if !decision_meta.source.is_empty() {
        task_map.insert("rate_limit_source".to_string(), json!(decision_meta.source));
    }
    if let Some(snapshot) = hit_snapshot {
        match decision {
            RateLimitDecision::Override => {
                task_map.insert(
                    "rate_limit_override".to_string(),
                    json!({
                        "source": decision_meta.source,
                        "user_reason": decision_meta.reason,
                        "reason": snapshot.get("reason").cloned().unwrap_or(Value::Null),
                        "remaining_minutes": snapshot.get("remaining_minutes").cloned().unwrap_or(Value::Null),
                        "earliest_at": snapshot.get("earliest_at").cloned().unwrap_or(Value::Null),
                        "message": snapshot.get("message").cloned().unwrap_or(Value::Null),
                        "snapshot": snapshot.clone(),
                    }),
                );
                task_map.insert("rate_limit".to_string(), snapshot);
            }
            RateLimitDecision::Wait => {
                task_map.insert("wait_until".to_string(), snapshot.get("earliest_at").cloned().unwrap_or(Value::Null));
                task_map.insert(
                    "wait_until_epoch_seconds".to_string(),
                    snapshot.get("earliest_epoch_seconds").cloned().unwrap_or(Value::Null),
                );
                task_map.insert("rate_limit".to_string(), snapshot);
            }
            RateLimitDecision::Reject => {}
        }
    }
    let task = Value::Object(task_map);
    tasks.push(task.clone());
    Ok(task)
}

fn task_index(state: &Value, task_id: &str) -> Option<usize> {
    state
        .get("publish_tasks")
        .and_then(|v| v.as_array())
        .and_then(|arr| arr.iter().position(|t| t.get("id").and_then(|v| v.as_str()) == Some(task_id)))
}

fn set_task_status_at(task: &mut Value, status: &str, stamp: &str) {
    if let Some(obj) = task.as_object_mut() {
        obj.insert("status".to_string(), json!(status));
        if status == "running" && matches!(obj.get("started_at"), None | Some(Value::Null)) {
            obj.insert("started_at".to_string(), json!(stamp));
        }
        if ["completed", "partial", "failed", "cancelled", "interrupted"].contains(&status) {
            obj.insert("finished_at".to_string(), json!(stamp));
        }
    }
}

fn set_task_status(task: &mut Value, status: &str) {
    let stamp = iso_now();
    set_task_status_at(task, status, &stamp);
}

/// Options for submitting a publish task: injectable clock, local timezone,
/// settings override and an explicit rate-limit decision.
#[derive(Debug, Clone, Default)]
pub struct PublishRunOptions {
    /// ISO timestamp used as "now"; empty → system UTC clock.
    pub now: String,
    /// Local timezone offset in minutes (`+08:00` → 480). None → task's stored
    /// offset, then the offset embedded in `now`, then UTC.
    pub tz_offset_minutes: Option<i64>,
    /// Overrides the task's stored `rate_limit_decision` when set.
    pub decision: Option<RateLimitDecision>,
    pub source: String,
    pub reason: String,
    /// Settings override; None → state.settings → defaults.
    pub settings: Option<Value>,
}

fn run_settings(state: &Value, options: &PublishRunOptions) -> Value {
    if let Some(value) = &options.settings {
        return settings::coerce(value);
    }
    if let Some(value) = state.get("settings").filter(|v| v.is_object()) {
        return settings::coerce(value);
    }
    settings::defaults()
}

fn mark_receipt_blocked(receipt: &mut Value, snapshot: &Value, stamp: &str) {
    if let Some(obj) = receipt.as_object_mut() {
        obj.insert("status".to_string(), json!("blocked"));
        obj.insert("message".to_string(), snapshot.get("message").cloned().unwrap_or(json!("")));
        obj.insert("hint".to_string(), snapshot.get("hint").cloned().unwrap_or(json!("")));
        obj.insert("rate_limit".to_string(), snapshot.clone());
        obj.insert("outcome_unknown".to_string(), json!(false));
        obj.insert("finished_at".to_string(), json!(stamp));
    }
}

fn mark_receipt_needs_decision(receipt: &mut Value, snapshot: &Value) {
    if let Some(obj) = receipt.as_object_mut() {
        obj.insert("status".to_string(), json!("needs_decision"));
        obj.insert("message".to_string(), snapshot.get("message").cloned().unwrap_or(json!("")));
        obj.insert("hint".to_string(), snapshot.get("decision_hint").cloned().unwrap_or(json!("")));
        obj.insert("rate_limit".to_string(), snapshot.clone());
        obj.insert("outcome_unknown".to_string(), json!(false));
        obj.insert("finished_at".to_string(), Value::Null);
    }
}

fn mark_receipt_wait_booking(receipt: &mut Value, wait_until: &str, wait_epoch: i64, snapshot: &Value) {
    if let Some(obj) = receipt.as_object_mut() {
        obj.insert("status".to_string(), json!("pending"));
        obj.insert(
            "message".to_string(),
            json!(format!("已登记到点自动发布：将于 {wait_until}（本地时间）自动提交。")),
        );
        obj.insert(
            "hint".to_string(),
            snapshot.get("decision_hint").cloned().unwrap_or(json!("")),
        );
        obj.insert("rate_limit".to_string(), snapshot.clone());
        obj.insert("wait_until".to_string(), json!(wait_until));
        obj.insert("wait_until_epoch_seconds".to_string(), json!(wait_epoch));
    }
}

/// Execute a queued publish task: queued → running → completed/partial/failed
/// (or `needs_decision` / back to `queued` when waiting for the rate-limit cooldown).
pub fn run_publish_task(
    state: &mut Value,
    log: &mut TaskLogWriter,
    task_id: &str,
    engine: &mut dyn PublishEngine,
) -> CoreResult<Value> {
    run_publish_task_with_persist_and_options(
        state,
        log,
        task_id,
        engine,
        &mut |_| Ok(()),
        &PublishRunOptions::default(),
    )
}

/// Same as [`run_publish_task`], but invokes `persist(state)` after every
/// critical transition — in particular AFTER the receipt is marked `running`
/// and BEFORE `engine.publish` is called. Hosts pass a closure that atomically
/// saves `state.json`, so a force-stop while the platform call is in flight is
/// recovered as `failed + outcome_unknown` and is never auto-republished.
pub fn run_publish_task_with_persist(
    state: &mut Value,
    log: &mut TaskLogWriter,
    task_id: &str,
    engine: &mut dyn PublishEngine,
    persist: &mut dyn FnMut(&Value) -> CoreResult<()>,
) -> CoreResult<Value> {
    run_publish_task_with_persist_and_options(
        state,
        log,
        task_id,
        engine,
        persist,
        &PublishRunOptions::default(),
    )
}

/// [`run_publish_task`] with an injectable clock / timezone / explicit decision.
pub fn run_publish_task_with_options(
    state: &mut Value,
    log: &mut TaskLogWriter,
    task_id: &str,
    engine: &mut dyn PublishEngine,
    options: &PublishRunOptions,
) -> CoreResult<Value> {
    run_publish_task_with_persist_and_options(state, log, task_id, engine, &mut |_| Ok(()), options)
}

/// Full publish-task runner: persistence callback + injectable clock / timezone
/// / settings / rate-limit decision. Rate-limit checks run right before each
/// actual submission (never for receipts that will not call the publish port).
pub fn run_publish_task_with_persist_and_options(
    state: &mut Value,
    log: &mut TaskLogWriter,
    task_id: &str,
    engine: &mut dyn PublishEngine,
    persist: &mut dyn FnMut(&Value) -> CoreResult<()>,
    options: &PublishRunOptions,
) -> CoreResult<Value> {
    let Some(idx) = task_index(state, task_id) else {
        return Err(CoreError::not_found("发布任务不存在。"));
    };
    let effective_now = now_or_default(options.now.trim());
    let now_instant = parse_instant(&effective_now)
        .ok_or_else(|| CoreError::internal(format!("invalid now value: {effective_now}")))?;
    let now_sec = now_instant.epoch_seconds;
    let settings_value = run_settings(state, options);
    let task_kind_id = task_id.to_string();
    log.append(&task_kind_id, "publish", "task.started", None, None, None, None)?;
    {
        let tasks = tasks_array(state, "publish_tasks");
        let task = &mut tasks[idx];
        set_task_status_at(task, "running", &effective_now);
    }
    // Task is now `running` on disk: a crash before any receipt starts leaves
    // receipts `pending` (nothing was submitted, resume may submit once).
    persist(state)?;
    let targets: Vec<(usize, Value, String)> = {
        let tasks = tasks_array(state, "publish_tasks");
        let task = &tasks[idx];
        task.get("items")
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .enumerate()
                    .filter(|(_, rc)| rc.get("status").and_then(|v| v.as_str()) == Some("pending"))
                    .map(|(i, rc)| (i, rc.clone(), rc.get("platform").and_then(|v| v.as_str()).unwrap_or("").to_string()))
                    .collect()
            })
            .unwrap_or_default()
    };
    for (item_idx, receipt_snapshot, platform) in targets {
        let receipt_id = receipt_snapshot.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let step_key = states::publish_step_key(task_id, &receipt_id);
        let account_id = receipt_snapshot.get("account_id").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let alias = receipt_snapshot.get("alias").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let task_snapshot = tasks_array(state, "publish_tasks")[idx].clone();
        let schedule = task_snapshot.get("schedule").map(|v| py_text(Some(v))).unwrap_or_default();
        let stored_decision = task_snapshot
            .get("rate_limit_decision")
            .and_then(|v| v.as_str())
            .and_then(RateLimitDecision::parse)
            .unwrap_or(RateLimitDecision::Reject);
        let effective_decision = options.decision.unwrap_or(stored_decision);
        let decision_source = if options.decision.is_some() && !options.source.trim().is_empty() {
            options.source.trim().to_string()
        } else {
            task_snapshot
                .get("rate_limit_source")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string()
        };
        let decision_reason = if !options.reason.trim().is_empty() {
            options.reason.trim().to_string()
        } else {
            task_snapshot
                .get("rate_limit_override")
                .and_then(|v| v.get("user_reason"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string()
        };
        let task_tz = task_snapshot.get("tz_offset_minutes").and_then(|v| v.as_i64());
        let tz_offset = options
            .tz_offset_minutes
            .or(task_tz)
            .unwrap_or_else(|| resolve_tz_offset(None, &now_instant));
        if options.decision.is_some() {
            if let Some(obj) = tasks_array(state, "publish_tasks")[idx].as_object_mut() {
                obj.insert("rate_limit_decision".to_string(), json!(effective_decision.as_str()));
                if !decision_source.is_empty() {
                    obj.insert("rate_limit_source".to_string(), json!(decision_source));
                }
            }
        }

        // ---- Pre-submit rate-limit check (single source: `rate_limit_snapshot`) ----
        let mut override_audit: Option<Value> = None;
        if let Some(account) = find_account(state, &account_id).cloned() {
            let snapshot = rate_limit_snapshot(state, &account, &settings_value, &effective_now, Some(tz_offset))?;
            if snapshot.get("hit").and_then(|v| v.as_bool()).unwrap_or(false) {
                match effective_decision {
                    RateLimitDecision::Override => {
                        // Skip this interception and submit normally; the attempt counts
                        // toward the 24h cap and resets the cooldown.
                        override_audit = Some(snapshot);
                    }
                    RateLimitDecision::Reject if schedule.is_empty() => {
                        // Legacy default: immediate-publish submit hit → blocked, no port call.
                        {
                            let tasks = tasks_array(state, "publish_tasks");
                            let receipt = &mut tasks[idx]["items"][item_idx];
                            mark_receipt_blocked(receipt, &snapshot, &effective_now);
                        }
                        log.append(
                            task_id,
                            "publish",
                            "step.blocked",
                            Some(&step_key),
                            None,
                            Some(false),
                            Some(json!({
                                "platform": platform,
                                "receipt_id": receipt_id,
                                "reason": snapshot.get("reason").cloned().unwrap_or(Value::Null),
                                "remaining_minutes": snapshot.get("remaining_minutes").cloned().unwrap_or(Value::Null),
                                "earliest_at": snapshot.get("earliest_at").cloned().unwrap_or(Value::Null),
                            })),
                        )?;
                        persist(state)?;
                        continue;
                    }
                    RateLimitDecision::Reject => {
                        // Scheduled task hitting the limit at submit time: never block
                        // silently — mark it as needing an explicit user decision.
                        {
                            let tasks = tasks_array(state, "publish_tasks");
                            let receipt = &mut tasks[idx]["items"][item_idx];
                            mark_receipt_needs_decision(receipt, &snapshot);
                        }
                        log.append(
                            task_id,
                            "publish",
                            "rate_limit.needs_decision",
                            Some(&step_key),
                            None,
                            Some(false),
                            Some(json!({
                                "platform": platform,
                                "receipt_id": receipt_id,
                                "reason": snapshot.get("reason").cloned().unwrap_or(Value::Null),
                                "remaining_minutes": snapshot.get("remaining_minutes").cloned().unwrap_or(Value::Null),
                                "earliest_at": snapshot.get("earliest_at").cloned().unwrap_or(Value::Null),
                            })),
                        )?;
                        persist(state)?;
                        continue;
                    }
                    RateLimitDecision::Wait => {
                        let wait_epoch = task_snapshot
                            .get("wait_until_epoch_seconds")
                            .and_then(|v| v.as_i64())
                            .or_else(|| receipt_snapshot.get("wait_until_epoch_seconds").and_then(|v| v.as_i64()))
                            .or_else(|| snapshot.get("earliest_epoch_seconds").and_then(|v| v.as_i64()))
                            .unwrap_or(0);
                        let wait_until_local = task_snapshot
                            .get("wait_until")
                            .and_then(|v| v.as_str())
                            .filter(|s| !s.is_empty())
                            .or_else(|| receipt_snapshot.get("wait_until").and_then(|v| v.as_str()).filter(|s| !s.is_empty()))
                            .map(|s| s.to_string())
                            .unwrap_or_else(|| {
                                snapshot.get("earliest_at").and_then(|v| v.as_str()).unwrap_or("").to_string()
                            });
                        if now_sec < wait_epoch {
                            // Booking not due yet: stay queued/pending and do NOT call the port.
                            {
                                let tasks = tasks_array(state, "publish_tasks");
                                let receipt = &mut tasks[idx]["items"][item_idx];
                                mark_receipt_wait_booking(receipt, &wait_until_local, wait_epoch, &snapshot);
                            }
                            if let Some(obj) = tasks_array(state, "publish_tasks")[idx].as_object_mut() {
                                obj.insert("rate_limit_decision".to_string(), json!("wait"));
                                obj.insert("wait_until".to_string(), json!(wait_until_local));
                                obj.insert("wait_until_epoch_seconds".to_string(), json!(wait_epoch));
                                obj.insert("rate_limit".to_string(), snapshot.clone());
                            }
                            log.append(
                                task_id,
                                "publish",
                                "rate_limit.wait_registered",
                                Some(&step_key),
                                None,
                                Some(false),
                                Some(json!({
                                    "platform": platform,
                                    "receipt_id": receipt_id,
                                    "reason": snapshot.get("reason").cloned().unwrap_or(Value::Null),
                                    "remaining_minutes": snapshot.get("remaining_minutes").cloned().unwrap_or(Value::Null),
                                    "wait_until": wait_until_local,
                                    "at": effective_now,
                                })),
                            )?;
                            persist(state)?;
                            continue;
                        }
                        // Due time reached but still limited (e.g. another publish happened):
                        // re-prompt the user instead of silently postponing or blocking.
                        {
                            let tasks = tasks_array(state, "publish_tasks");
                            let receipt = &mut tasks[idx]["items"][item_idx];
                            mark_receipt_needs_decision(receipt, &snapshot);
                        }
                        log.append(
                            task_id,
                            "publish",
                            "rate_limit.needs_decision",
                            Some(&step_key),
                            None,
                            Some(false),
                            Some(json!({
                                "platform": platform,
                                "receipt_id": receipt_id,
                                "reason": snapshot.get("reason").cloned().unwrap_or(Value::Null),
                                "remaining_minutes": snapshot.get("remaining_minutes").cloned().unwrap_or(Value::Null),
                                "earliest_at": snapshot.get("earliest_at").cloned().unwrap_or(Value::Null),
                                "after_wait_until": task_snapshot.get("wait_until").cloned().unwrap_or(Value::Null),
                            })),
                        )?;
                        persist(state)?;
                        continue;
                    }
                }
            }
        }
        if effective_decision == RateLimitDecision::Override && override_audit.is_none() {
            // Override recorded at creation (or on the task) still leaves an audit event
            // when the cooldown expired before submission.
            override_audit = task_snapshot
                .get("rate_limit_override")
                .and_then(|v| v.get("snapshot"))
                .cloned()
                .or_else(|| task_snapshot.get("rate_limit").cloned());
        }

        let attempt_no = {
            let tasks = tasks_array(state, "publish_tasks");
            let receipt = &mut tasks[idx]["items"][item_idx];
            let attempts = receipt.get_mut("attempts").and_then(|v| v.as_array_mut()).expect("attempts");
            let attempt_no = attempts.len() as u64 + 1;
            attempts.push(json!({
                "started_at": effective_now,
                "finished_at": null,
                "status": "running",
                "returncode": null,
                "message": "正在提交到平台，请稍候……",
            }));
            if let Some(obj) = receipt.as_object_mut() {
                obj.insert("status".to_string(), json!("running"));
                obj.insert("message".to_string(), json!("正在提交到平台，请稍候……"));
                obj.insert("started_at".to_string(), json!(effective_now));
                obj.insert("wait_until".to_string(), Value::Null);
                obj.insert("wait_until_epoch_seconds".to_string(), Value::Null);
            }
            attempt_no
        };
        if let Some(audit) = &override_audit {
            log.append(
                task_id,
                "publish",
                "rate_limit.overridden",
                Some(&step_key),
                Some(attempt_no),
                None,
                Some(json!({
                    "action": "explicit_override",
                    "decision": "override",
                    "reason": "用户显式覆盖频率保护",
                    "message": "用户显式覆盖频率保护",
                    "platform": platform,
                    "account_id": account_id,
                    "alias": alias,
                    "receipt_id": receipt_id,
                    "rate_limit_reason": audit.get("reason").cloned().unwrap_or(Value::Null),
                    "remaining_minutes": audit.get("remaining_minutes").cloned().unwrap_or(Value::Null),
                    "earliest_at": audit.get("earliest_at").cloned().unwrap_or(Value::Null),
                    "source": decision_source,
                    "user_reason": decision_reason,
                    "at": effective_now,
                })),
            )?;
        }
        log.append(
            task_id,
            "publish",
            "step.started",
            Some(&step_key),
            Some(attempt_no),
            None,
            Some(json!({"platform": platform, "receipt_id": receipt_id})),
        )?;
        // Receipt is `running` on disk BEFORE the platform call: a force-stop
        // from here on recovers to outcome_unknown (no auto republish).
        persist(state)?;

        let account = receipt_snapshot.get("account_id").and_then(|v| v.as_str()).unwrap_or("");
        let alias = receipt_snapshot.get("alias").and_then(|v| v.as_str()).unwrap_or("");
        let task_snapshot = tasks_array(state, "publish_tasks")[idx].clone();
        let title = task_snapshot.get("title").map(|v| py_text(Some(v))).unwrap_or_default();
        let desc = task_snapshot.get("desc").map(|v| py_text(Some(v))).unwrap_or_default();
        let tags: Vec<String> = task_snapshot
            .get("tags")
            .and_then(|v| v.as_array())
            .map(|arr| arr.iter().map(|v| py_text(Some(v))).collect())
            .unwrap_or_default();
        let schedule = task_snapshot.get("schedule").map(|v| py_text(Some(v))).unwrap_or_default();
        let video_path = task_snapshot.get("video_path").map(|v| py_text(Some(v))).unwrap_or_default();

        if account.is_empty() || alias.is_empty() {
            return Err(CoreError::not_found("账号已被删除，无法发布。"));
        }
        let request = PublishRequest {
            platform: platform.clone(),
            account: alias.to_string(),
            video_path,
            title,
            desc,
            tags,
            schedule: schedule.clone(),
        };
        let outcome = engine.publish(&request);
        let succeeded = outcome.status == "success";
        let (message, hint) = if succeeded {
            let msg = if schedule.is_empty() {
                "发布成功，平台已受理。".to_string()
            } else {
                "平台已受理，已按定时时间提交。".to_string()
            };
            (msg, String::new())
        } else {
            let (msg, hint) = platforms::publish_failure_hint(&outcome.output, &schedule);
            let output_tail = outcome.output.trim();
            let message = if output_tail.is_empty() {
                msg
            } else {
                format!("{msg} {output_tail}")
            };
            (message, hint)
        };
        let outcome_unknown = states::receipt_outcome_unknown(if succeeded { "success" } else { "failed" }, &message, &hint);
        {
            let tasks = tasks_array(state, "publish_tasks");
            let receipt = &mut tasks[idx]["items"][item_idx];
            let attempts = receipt.get_mut("attempts").and_then(|v| v.as_array_mut()).expect("attempts");
            if let Some(last) = attempts.last_mut() {
                if let Some(obj) = last.as_object_mut() {
                    obj.insert("finished_at".to_string(), json!(effective_now));
                    obj.insert("status".to_string(), json!(if succeeded { "success" } else { "failed" }));
                    obj.insert("returncode".to_string(), json!(outcome.returncode));
                    obj.insert("message".to_string(), json!(outcome.output));
                }
            }
            if let Some(obj) = receipt.as_object_mut() {
                obj.insert("status".to_string(), json!(if succeeded { "success" } else { "failed" }));
                obj.insert("message".to_string(), json!(message));
                obj.insert("hint".to_string(), json!(hint));
                obj.insert("returncode".to_string(), json!(outcome.returncode));
                obj.insert("outcome_unknown".to_string(), json!(outcome_unknown));
                obj.insert("finished_at".to_string(), json!(effective_now));
            }
        }
        if !succeeded && looks_like_login_failure(&outcome.output) {
            // 发布失败且输出含登录类词：账号状态置为 expired（docs/contracts/publish-and-accounts.md §4.2）
            if let Some(accounts) = state.get_mut("accounts").and_then(|v| v.as_array_mut()) {
                for acct in accounts.iter_mut() {
                    if acct.get("id").and_then(|v| v.as_str()) == Some(account) {
                        if let Some(obj) = acct.as_object_mut() {
                            obj.insert("status".to_string(), json!("expired"));
                            obj.insert("status_message".to_string(), json!("登录状态无效或已过期，请重新扫码登录。"));
                        }
                        break;
                    }
                }
            }
        }
        if succeeded {
            log.append(
                task_id,
                "publish",
                "step.succeeded",
                Some(&step_key),
                Some(attempt_no),
                Some(false),
                Some(json!({"platform": platform, "receipt_id": receipt_id, "returncode": outcome.returncode})),
            )?;
        } else {
            log.append(
                task_id,
                "publish",
                "step.failed",
                Some(&step_key),
                Some(attempt_no),
                Some(outcome_unknown),
                Some(json!({"platform": platform, "receipt_id": receipt_id, "returncode": outcome.returncode, "message": outcome.output})),
            )?;
        }
        // Persist the settled receipt immediately so a crash right after the
        // platform call never loses a success.
        persist(state)?;
    }

    let final_status = {
        let tasks = tasks_array(state, "publish_tasks");
        let task = &mut tasks[idx];
        let receipts: Vec<Value> = task
            .get("items")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let statuses: Vec<String> = receipts
            .iter()
            .map(|rc| rc.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string())
            .collect();
        let success_count = statuses.iter().filter(|s| *s == "success").count();
        let all_success = !statuses.is_empty() && success_count == statuses.len();
        let final_status = if all_success {
            "completed"
        } else if statuses.iter().any(|s| s == "needs_decision") {
            "needs_decision"
        } else if statuses.iter().any(|s| s == "pending") {
            "queued"
        } else if success_count > 0 {
            "partial"
        } else {
            "failed"
        };
        set_task_status_at(task, final_status, &effective_now);
        if final_status == "needs_decision" {
            let decision_snapshot = receipts
                .iter()
                .find(|rc| rc.get("status").and_then(|v| v.as_str()) == Some("needs_decision"))
                .and_then(|rc| rc.get("rate_limit"))
                .cloned();
            if let Some(obj) = task.as_object_mut() {
                obj.insert("error".to_string(), json!("需要用户决策：发布频率保护命中。"));
                if let Some(snapshot) = decision_snapshot {
                    obj.insert(
                        "hint".to_string(),
                        snapshot.get("decision_hint").cloned().unwrap_or(json!("")),
                    );
                    obj.insert("rate_limit".to_string(), snapshot);
                }
            }
        } else if final_status == "queued" {
            // Waiting for a rate-limit booking (`wait`): not finished yet.
            if let Some(obj) = task.as_object_mut() {
                obj.insert("started_at".to_string(), Value::Null);
                obj.insert("finished_at".to_string(), Value::Null);
                obj.insert("error".to_string(), json!(""));
                let booking_message = receipts
                    .iter()
                    .find(|rc| rc.get("status").and_then(|v| v.as_str()) == Some("pending"))
                    .and_then(|rc| rc.get("message"))
                    .cloned()
                    .unwrap_or(json!(""));
                obj.insert("hint".to_string(), booking_message);
            }
        } else if let Some(obj) = task.as_object_mut() {
            // Settled (or awaiting a new decision): the old booking time no longer applies.
            obj.insert("wait_until".to_string(), Value::Null);
            obj.insert("wait_until_epoch_seconds".to_string(), Value::Null);
        }
        final_status
    };
    let event = match final_status {
        "completed" => "task.completed",
        "partial" => "task.partial",
        "needs_decision" => "task.needs_decision",
        "queued" => "task.waiting",
        _ => "task.failed",
    };
    log.append(task_id, "publish", event, None, None, None, None)?;
    persist(state)?;
    Ok(tasks_array(state, "publish_tasks")[idx].clone())
}

/// Retry only failed / blocked / cancelled / needs_decision receipts of a publish task.
pub fn retry_publish_task(state: &mut Value, log: &mut TaskLogWriter, task_id: &str) -> CoreResult<Value> {
    let Some(idx) = task_index(state, task_id) else {
        return Err(CoreError::not_found("发布任务不存在。"));
    };
    {
        let tasks = tasks_array(state, "publish_tasks");
        let task = &mut tasks[idx];
        if let Some(items) = task.get_mut("items").and_then(|v| v.as_array_mut()) {
            for receipt in items.iter_mut() {
                let status = receipt.get("status").and_then(|v| v.as_str()).unwrap_or("");
                if ["failed", "blocked", "cancelled", "needs_decision"].contains(&status) {
                    if let Some(obj) = receipt.as_object_mut() {
                        obj.insert("status".to_string(), json!("pending"));
                        obj.insert("message".to_string(), json!("已重新排队等待重试。"));
                        obj.insert("finished_at".to_string(), Value::Null);
                        obj.insert("wait_until".to_string(), Value::Null);
                        obj.insert("wait_until_epoch_seconds".to_string(), Value::Null);
                    }
                }
            }
        }
        if let Some(obj) = task.as_object_mut() {
            obj.insert("wait_until".to_string(), Value::Null);
            obj.insert("wait_until_epoch_seconds".to_string(), Value::Null);
        }
        set_task_status(task, "queued");
    }
    log.append(task_id, "publish", "task.resumed", None, None, None, None)?;
    Ok(tasks_array(state, "publish_tasks")[idx].clone())
}

/// Cancel a queued scheduled publish task before it is submitted (issue #25).
///
/// Only a `queued` task whose receipts are still `pending` can be cancelled:
/// once a receipt started running the outcome must be settled instead (at-most-
/// once publish). Both task (`queued → cancelled`) and receipts
/// (`pending → cancelled`) follow the shared state machine; a `task.cancelled`
/// event records who cancelled which scheduled time.
pub fn cancel_publish_task(state: &mut Value, log: &mut TaskLogWriter, task_id: &str) -> CoreResult<Value> {
    let Some(idx) = task_index(state, task_id) else {
        return Err(CoreError::not_found("发布任务不存在。"));
    };
    let status = state
        .get("publish_tasks")
        .and_then(|v| v.get(idx))
        .and_then(|t| t.get("status"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    if status != "queued" {
        return Err(pv_error(
            "只有「待发布」的定时任务可以取消。",
            "任务已经开始或已结束，不能取消；如结果未知请先到平台后台确认。",
        ));
    }
    let stamp = iso_now();
    let schedule = state
        .get("publish_tasks")
        .and_then(|v| v.get(idx))
        .and_then(|t| t.get("schedule"))
        .map(|v| py_text(Some(v)))
        .unwrap_or_default();
    {
        let tasks = tasks_array(state, "publish_tasks");
        let task = &mut tasks[idx];
        if let Some(items) = task.get_mut("items").and_then(|v| v.as_array_mut()) {
            for receipt in items.iter_mut() {
                let receipt_status = receipt.get("status").and_then(|v| v.as_str()).unwrap_or("");
                if receipt_status == "pending" {
                    if let Some(obj) = receipt.as_object_mut() {
                        obj.insert("status".to_string(), json!("cancelled"));
                        obj.insert("message".to_string(), json!("用户已取消定时发布。"));
                        obj.insert("hint".to_string(), json!(""));
                        obj.insert("finished_at".to_string(), json!(stamp));
                    }
                }
            }
        }
        set_task_status_at(task, "cancelled", &stamp);
    }
    log.append(
        task_id,
        "publish",
        "task.cancelled",
        None,
        None,
        None,
        Some(json!({"reason": "用户取消定时发布", "schedule": schedule, "at": stamp})),
    )?;
    Ok(tasks_array(state, "publish_tasks")[idx].clone())
}

/// Invoice-style summary of task statuses/receipts (used by shells for display).
pub fn task_summary(task: &Value) -> Value {
    let items = task.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let mut counts: Map<String, Value> = Map::new();
    for status in ["pending", "running", "success", "failed", "blocked", "cancelled", "needs_decision"] {
        let n = items.iter().filter(|rc| rc.get("status").and_then(|v| v.as_str()) == Some(status)).count();
        counts.insert(status.to_string(), json!(n));
    }
    json!({"id": task.get("id").cloned().unwrap_or(Value::Null), "status": task.get("status").cloned().unwrap_or(Value::Null), "counts": counts})
}
