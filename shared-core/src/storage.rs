//! Local storage schema v1 (`state.json`) + append-only task log (`task-log.v1.jsonl`).
//! Desktop writes to its data dir; Android passes its app-private files dir. The
//! core only needs a directory path — no platform-specific API is used here.

use crate::error::CoreResult;
use crate::platforms::civil_from_days;
use crate::states;
use serde_json::{json, Map, Value};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const STATE_FILE: &str = "state.json";
pub const TASK_LOG_FILE: &str = "task-log.v1.jsonl";

pub fn now_epoch_seconds() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

/// UTC ISO-8601 timestamp with seconds precision (e.g. 2026-12-23T00:11:43Z).
pub fn iso_now() -> String {
    let secs = now_epoch_seconds();
    let days = secs.div_euclid(86400);
    let rem = secs.rem_euclid(86400);
    let (y, m, d) = civil_from_days(days);
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z", y, m, d, rem / 3600, (rem % 3600) / 60, rem % 60)
}

/// Timestamp helper used when a deterministic clock is injected.
pub fn iso_from_unix(secs: i64) -> String {
    let days = secs.div_euclid(86400);
    let rem = secs.rem_euclid(86400);
    let (y, m, d) = civil_from_days(days);
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z", y, m, d, rem / 3600, (rem % 3600) / 60, rem % 60)
}

pub fn empty_state() -> Value {
    json!({
        "schema_version": 1,
        "saved_at": iso_now(),
        "mix_tasks": [],
        "publish_tasks": [],
        "accounts": [],
        "templates": [],
        "previews": [],
    })
}

pub fn load_state(data_dir: &Path) -> Value {
    let path = data_dir.join(STATE_FILE);
    match fs::read_to_string(&path) {
        Ok(text) => match serde_json::from_str::<Value>(&text) {
            Ok(value) if value.is_object() => value,
            _ => empty_state(),
        },
        Err(_) => empty_state(),
    }
}

pub fn save_state(data_dir: &Path, state: &Value) -> CoreResult<()> {
    fs::create_dir_all(data_dir)?;
    let mut value = state.clone();
    if let Some(obj) = value.as_object_mut() {
        obj.insert("saved_at".to_string(), json!(iso_now()));
    }
    let path = data_dir.join(STATE_FILE);
    let tmp = data_dir.join(format!("{STATE_FILE}.tmp.{}", std::process::id()));
    let text = serde_json::to_string_pretty(&value)?;
    fs::write(&tmp, format!("{text}\n"))?;
    if path.exists() {
        let _ = fs::remove_file(&path);
    }
    fs::rename(&tmp, &path)?;
    Ok(())
}

pub struct TaskLogWriter {
    path: PathBuf,
    seq: u64,
}

impl TaskLogWriter {
    pub fn open(data_dir: &Path) -> CoreResult<Self> {
        fs::create_dir_all(data_dir)?;
        let path = data_dir.join(TASK_LOG_FILE);
        let seq = count_lines(&path) as u64;
        Ok(Self { path, seq })
    }

    pub fn next_seq(&self) -> u64 {
        self.seq + 1
    }

    pub fn append(
        &mut self,
        task_id: &str,
        task_kind: &str,
        event: &str,
        step_key: Option<&str>,
        attempt: Option<u64>,
        outcome_unknown: Option<bool>,
        data: Option<Value>,
    ) -> CoreResult<Value> {
        self.seq += 1;
        let mut event_obj = Map::new();
        event_obj.insert("contract".to_string(), json!("mixfleet.task-log-event"));
        event_obj.insert("version".to_string(), json!(1));
        event_obj.insert("seq".to_string(), json!(self.seq));
        event_obj.insert("at".to_string(), json!(iso_now()));
        event_obj.insert("task_id".to_string(), json!(task_id));
        event_obj.insert("task_kind".to_string(), json!(task_kind));
        event_obj.insert("event".to_string(), json!(event));
        if let Some(key) = step_key {
            event_obj.insert("step_key".to_string(), json!(key));
        }
        if let Some(attempt) = attempt {
            event_obj.insert("attempt".to_string(), json!(attempt));
        }
        if let Some(unknown) = outcome_unknown {
            event_obj.insert("outcome_unknown".to_string(), json!(unknown));
        }
        if let Some(data) = data {
            event_obj.insert("data".to_string(), data);
        }
        let value = Value::Object(event_obj);
        let mut file = OpenOptions::new().create(true).append(true).open(&self.path)?;
        writeln!(file, "{}", serde_json::to_string(&value)?)?;
        file.sync_data()?;
        Ok(value)
    }
}

fn count_lines(path: &Path) -> usize {
    match fs::read_to_string(path) {
        Ok(text) => text.lines().filter(|line| !line.trim().is_empty()).count(),
        Err(_) => 0,
    }
}

/// Apply crash-recovery semantics to a persisted state document (schema v1 subset).
/// Mirrors the contract rules in `states::recovery_rule` for the cases exercised
/// by the vertical slice and the legacy recovery seam.
pub fn recover_state(state: &mut Value, recovery_events: &mut Vec<Value>) {
    let Some(state_obj) = state.as_object_mut() else {
        return;
    };
    if let Some(tasks) = state_obj.get_mut("mix_tasks").and_then(|v| v.as_array_mut()) {
        for task in tasks.iter_mut() {
            let status = task.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string();
            if status != "running" {
                continue;
            }
            if let Some(obj) = task.as_object_mut() {
                obj.insert("status".to_string(), json!("interrupted"));
                obj.insert("hint".to_string(), json!("上次程序退出时任务被中断，可点击「重试失败」继续未完成项。"));
            }
            let task_id_owned = task.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let mut recovered_steps: Vec<Value> = Vec::new();
            if let Some(items) = task.get_mut("items").and_then(|v| v.as_array_mut()) {
                for item in items.iter_mut() {
                    if item.get("status").and_then(|v| v.as_str()) == Some("running") {
                        let index = item.get("index").and_then(|v| v.as_i64()).unwrap_or(0);
                        if let Some(item_obj) = item.as_object_mut() {
                            item_obj.insert("status".to_string(), json!("failed"));
                            item_obj.insert("error".to_string(), json!("程序上次退出导致渲染中断。"));
                            item_obj.insert("hint".to_string(), json!("点击「重试失败」会重新渲染该条。"));
                        }
                        recovered_steps.push(json!({
                            "task_id": task_id_owned,
                            "task_kind": "mix",
                            "event": "recovery.applied",
                            "step_key": states::render_step_key(&task_id_owned, index),
                            "data": {"action": "fail_retryable"},
                        }));
                    }
                }
            }
            recovery_events.extend(recovered_steps);
        }
    }
    if let Some(tasks) = state_obj.get_mut("publish_tasks").and_then(|v| v.as_array_mut()) {
        for task in tasks.iter_mut() {
            let status = task.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string();
            if status != "running" {
                continue;
            }
            if let Some(obj) = task.as_object_mut() {
                obj.insert("status".to_string(), json!("interrupted"));
            }
            let task_id_owned = task.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let mut recovered_steps: Vec<Value> = Vec::new();
            if let Some(items) = task.get_mut("items").and_then(|v| v.as_array_mut()) {
                for receipt in items.iter_mut() {
                    if receipt.get("status").and_then(|v| v.as_str()) == Some("running") {
                        let receipt_id = receipt.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
                        if let Some(rc) = receipt.as_object_mut() {
                            rc.insert("status".to_string(), json!("failed"));
                            rc.insert("message".to_string(), json!("程序上次退出导致发布中断，结果未知。"));
                            rc.insert(
                                "hint".to_string(),
                                json!("请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」。"),
                            );
                            rc.insert("outcome_unknown".to_string(), json!(true));
                        }
                        recovered_steps.push(json!({
                            "task_id": task_id_owned,
                            "task_kind": "publish",
                            "event": "recovery.applied",
                            "step_key": states::publish_step_key(&task_id_owned, &receipt_id),
                            "outcome_unknown": true,
                            "data": {"action": "fail_outcome_unknown"},
                        }));
                    }
                }
            }
            recovery_events.extend(recovered_steps);
        }
    }
}

/// Parse an ISO-ish timestamp into wall-clock minutes since 1970-01-01 00:00.
pub fn parse_iso_minutes(text: &str) -> Option<i64> {
    parse_instant(text).map(|instant| instant.wall_minutes)
}

/// Parsed instant of an ISO-8601-ish timestamp with an optional explicit UTC offset.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ParsedInstant {
    /// Absolute instant in seconds since 1970-01-01T00:00:00Z.
    pub epoch_seconds: i64,
    /// Literal local wall-clock minutes since 1970-01-01 00:00 (offset not applied).
    pub wall_minutes: i64,
    /// Explicit UTC offset (`Z` → 0, `+08:00` → 480); `None` when the text has none.
    pub offset_minutes: Option<i64>,
}

fn two_digits(bytes: &[u8]) -> Option<i64> {
    if bytes.len() != 2 || !bytes.iter().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let value = (bytes[0] - b'0') as i64 * 10 + (bytes[1] - b'0') as i64;
    Some(value)
}

/// Parse `YYYY-MM-DD[T ]HH:MM[:SS][.fff][Z|±HH:MM|±HHMM]` into an absolute instant.
/// Timestamps without an explicit offset are interpreted as UTC (the core writes UTC `Z`).
pub fn parse_instant(text: &str) -> Option<ParsedInstant> {
    let s = text.trim();
    let bytes = s.as_bytes();
    if bytes.len() < 16 || !bytes[..16].is_ascii() {
        return None;
    }
    let head = s[..16].replace('T', " ");
    let wall_minutes = crate::platforms::parse_ymdhm(&head)?;
    let mut idx = 16usize;
    let mut seconds = 0i64;
    if bytes.get(idx) == Some(&b':') {
        let sec_slice = s.get(idx + 1..idx + 3)?;
        seconds = two_digits(sec_slice.as_bytes())?;
        if seconds > 59 {
            return None;
        }
        idx += 3;
        if bytes.get(idx) == Some(&b'.') {
            idx += 1;
            while idx < bytes.len() && bytes[idx].is_ascii_digit() {
                idx += 1;
            }
        }
    }
    let tail = s.get(idx..)?.trim();
    let offset_minutes = if tail.is_empty() {
        None
    } else if tail.eq_ignore_ascii_case("z") {
        Some(0)
    } else if tail.starts_with('+') || tail.starts_with('-') {
        let sign = if tail.starts_with('-') { -1 } else { 1 };
        let body = &tail[1..];
        let body_bytes = body.as_bytes();
        let (hh, mm) = if body_bytes.len() == 5 && body_bytes[2] == b':' {
            (two_digits(&body_bytes[0..2])?, two_digits(&body_bytes[3..5])?)
        } else if body_bytes.len() == 4 {
            (two_digits(&body_bytes[0..2])?, two_digits(&body_bytes[2..4])?)
        } else {
            return None;
        };
        if hh > 14 || mm > 59 {
            return None;
        }
        Some(sign * (hh * 60 + mm))
    } else {
        return None;
    };
    let epoch_seconds = wall_minutes * 60 + seconds - offset_minutes.unwrap_or(0) * 60;
    Some(ParsedInstant { epoch_seconds, wall_minutes, offset_minutes })
}

/// Round an epoch-seconds instant up to the next whole minute (returns `secs` when already whole).
pub fn ceil_to_minute(secs: i64) -> i64 {
    let rem = secs.rem_euclid(60);
    if rem == 0 {
        secs
    } else {
        secs + (60 - rem)
    }
}
