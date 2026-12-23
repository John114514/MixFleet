//! Production task runner for schema-v1 tasks: per-step persistent task log,
//! resume-after-crash (force-stop) semantics and publish idempotency.
//!
//! Guarantees (verified by `tests/fault_injection.rs`):
//! * every step transition is appended to `task-log.v1.jsonl` and flushed
//!   BEFORE the next step starts, and state.json is saved after each step;
//! * a mix item interrupted mid-render is marked retryable and re-rendered on
//!   resume (rendering the same output is deterministic and idempotent);
//!   items already `success` with an existing output file are never re-rendered;
//! * a publish attempt interrupted before a receipt returns is marked
//!   `outcome_unknown=true` and is NEVER auto-retried — resume reports it for
//!   manual confirmation, so the engine is invoked at most once per receipt;
//!   receipts already `success` are skipped on every resume.

use crate::error::{CoreError, CoreResult};
use crate::ports::{self, MediaTools, RenderOutcome};
use crate::publish::{self, PublishEngine};
use crate::render;
use crate::states;
use crate::storage::{self, TaskLogWriter};
use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::sync::atomic::Ordering;

/// Host-provided adapters for one run.
pub struct HostPorts<'a> {
    pub media: &'a dyn MediaTools,
    pub engine: &'a mut dyn PublishEngine,
}

/// Task statuses resume_all will re-enter: interrupted/queued/paused after a
/// crash, plus failed/partial tasks that still have retryable items.
const RESUMABLE_MIX: [&str; 5] = ["interrupted", "queued", "paused", "failed", "partial"];
const RESUMABLE_PUBLISH: [&str; 5] = ["interrupted", "queued", "paused", "failed", "partial"];

fn mix_item_output_exists(item: &Value) -> bool {
    let path = item.get("output_path").and_then(|v| v.as_str()).unwrap_or("");
    !path.is_empty() && Path::new(path).is_file()
}

/// Run/re-run a mix task. Only `pending`/`failed` items are executed; items
/// already `success` (with output present) are skipped — this is what makes
/// resume idempotent. State is persisted after every item step.
pub fn run_mix_task(
    data_dir: &Path,
    state: &mut Value,
    log: &mut TaskLogWriter,
    media: &dyn MediaTools,
    task_id: &str,
    ffmpeg: &str,
    ffprobe: &str,
    font: Option<&str>,
) -> CoreResult<Value> {
    let Some(task_idx) = state
        .get("mix_tasks")
        .and_then(|v| v.as_array())
        .and_then(|arr| arr.iter().position(|t| t.get("id").and_then(|v| v.as_str()) == Some(task_id)))
        .map(|i| i as usize)
    else {
        return Err(CoreError::not_found("混剪任务不存在。"));
    };
    let task_kind_id = task_id.to_string();
    log.append(&task_kind_id, "mix", "task.started", None, None, None, None)?;
    if let Some(obj) = state.get_mut("mix_tasks").and_then(|v| v.as_array_mut()).and_then(|a| a.get_mut(task_idx)) {
        if let Some(o) = obj.as_object_mut() {
            o.insert("status".to_string(), json!("running"));
        }
    }
    storage::save_state(data_dir, state)?;

    let mut results: Vec<String> = Vec::new();
    let item_indices: Vec<usize> = {
        let task = &state["mix_tasks"][task_idx];
        task.get("items")
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .enumerate()
                    .filter(|(_, it)| {
                        matches!(
                            it.get("status").and_then(|v| v.as_str()).unwrap_or(""),
                            "pending" | "failed"
                        )
                    })
                    .map(|(i, _)| i)
                    .collect()
            })
            .unwrap_or_default()
    };

    let mut cancelled = false;
    for item_idx in item_indices {
        // Take a consistent snapshot of the item + config for rendering.
        let (item_snapshot, cfg_snapshot) = {
            let task = &state["mix_tasks"][task_idx];
            (
                task["items"][item_idx].clone(),
                task.get("config").cloned().unwrap_or_else(|| json!({})),
            )
        };
        let item_index = item_snapshot.get("index").and_then(|v| v.as_i64()).unwrap_or(1);
        let filename = item_snapshot.get("filename").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if filename.is_empty() {
            return Err(CoreError::internal("混剪条目缺少文件名。"));
        }
        let step_key = states::render_step_key(task_id, item_index);
        let attempt_no = item_snapshot.get("attempts").and_then(|v| v.as_i64()).unwrap_or(0) as u64 + 1;
        let output_path = item_snapshot.get("output_path").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let output_dir = Path::new(&output_path).parent().map(|p| p.to_path_buf());
        if let Some(parent) = output_dir.as_deref() {
            // Recreate the task folder if it was removed between runs (resume safety).
            fs::create_dir_all(parent)?;
        }

        log.append(
            task_id,
            "mix",
            "step.started",
            Some(&step_key),
            Some(attempt_no),
            None,
            Some(json!({"step_type": "render", "filename": filename, "item_index": item_index})),
        )?;
        {
            let item = &mut state["mix_tasks"][task_idx]["items"][item_idx];
            if let Some(o) = item.as_object_mut() {
                o.insert("status".to_string(), json!("running"));
                o.insert("attempts".to_string(), json!(attempt_no));
                o.insert("error".to_string(), json!(""));
                o.insert("hint".to_string(), json!(""));
            }
        }
        storage::save_state(data_dir, state)?;

        // Probe every segment (cache by path so shared segments are probed once).
        let mut probe_cache: std::collections::HashMap<String, Value> = std::collections::HashMap::new();
        let mut probes_json: Vec<Value> = Vec::new();
        let segments = item_snapshot.get("segments").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let mut probe_failed: Option<CoreError> = None;
        for seg in &segments {
            let file = seg.get("file").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let entry = if let Some(hit) = probe_cache.get(&file) {
                hit.clone()
            } else {
                match media.probe_media(ffprobe, &file) {
                    Ok(info) => {
                        let value = info.to_json();
                        probe_cache.insert(file.clone(), value.clone());
                        value
                    }
                    Err(err) => {
                        probe_failed = Some(err);
                        break;
                    }
                }
            };
            probes_json.push(entry);
        }

        let render_result: CoreResult<render::RenderSpec> = match probe_failed {
            Some(err) => Err(err),
            None => {
                if output_dir.is_none() {
                    Err(CoreError::internal("混剪条目缺少输出目录。"))
                } else {
                    render::build_render_spec(
                        ffmpeg,
                        &output_path,
                        output_dir.as_deref(),
                        &cfg_snapshot,
                        &item_snapshot,
                        &probes_json,
                        font,
                    )
                }
            }
        };

        let outcome: Result<RenderOutcome, (Option<RenderOutcome>, CoreError)> = match render_result {
            Ok(spec) => {
                // Fresh progress/cancel state for every render attempt: the host
                // (foreground service / UI) polls progress and may request cancel.
                ports::RENDER_PROGRESS_BPS.store(0, Ordering::Relaxed);
                ports::RENDER_CANCEL.store(false, Ordering::Release);
                match media.run_ffmpeg_controlled(&spec.args, spec.expected_duration, &ports::RENDER_PROGRESS_BPS, &ports::RENDER_CANCEL) {
                    Ok(run) if run.returncode == 0 && Path::new(&output_path).is_file() => Ok(run),
                    Ok(run) => {
                        let hint = if run.stderr_tail.is_empty() {
                            "请检查 FFmpeg 路径与素材是否可读。".to_string()
                        } else {
                            format!("FFmpeg 输出：{}", run.stderr_tail)
                        };
                        let message = format!("FFmpeg 渲染失败（退出码 {}）。", run.returncode);
                        Err((Some(run), CoreError::render(message, hint)))
                    }
                    Err(err) => Err((None, err)),
                }
            }
            Err(err) => Err((None, err)),
        };

        // Cooperative cancel: the host asked to stop this render. The item is
        // recorded as cancelled (retryable by a later explicit run), the loop
        // stops and the task rolls up to `cancelled`.
        if ports::RENDER_CANCEL.load(Ordering::Acquire) {
            ports::RENDER_PROGRESS_BPS.store(0, Ordering::Relaxed);
            {
                let item = &mut state["mix_tasks"][task_idx]["items"][item_idx];
                if let Some(o) = item.as_object_mut() {
                    o.insert("status".to_string(), json!("cancelled"));
                    o.insert("progress".to_string(), json!(0.0));
                    o.insert("error".to_string(), json!("渲染已被用户取消。"));
                    o.insert("hint".to_string(), json!("任务日志已保留取消事件，可重新发起渲染。"));
                    o.insert("finished_at".to_string(), json!(storage::iso_now()));
                }
            }
            log.append(
                task_id,
                "mix",
                "step.cancelled",
                Some(&step_key),
                Some(attempt_no),
                Some(false),
                Some(json!({"step_type": "render", "filename": filename, "cancelled": true})),
            )?;
            results.push(format!("item {item_index}: cancelled"));
            cancelled = true;
            storage::save_state(data_dir, state)?;
            break;
        }

        match outcome {
            Ok(run) => {
                // Probe the finished output so state carries real media facts.
                let (duration, width, height, has_audio) = match media.probe_media(ffprobe, &output_path) {
                    Ok(info) => (json!(info.duration), json!(info.width), json!(info.height), json!(info.has_audio)),
                    Err(_) => (Value::Null, Value::Null, Value::Null, Value::Null),
                };
                let size = fs::metadata(&output_path).map(|m| m.len() as i64).unwrap_or(0);
                {
                    let item = &mut state["mix_tasks"][task_idx]["items"][item_idx];
                    if let Some(o) = item.as_object_mut() {
                        o.insert("status".to_string(), json!("success"));
                        o.insert("progress".to_string(), json!(1.0));
                        o.insert("error".to_string(), json!(""));
                        o.insert("hint".to_string(), json!(""));
                        o.insert("size".to_string(), json!(size));
                        o.insert("duration".to_string(), duration);
                        o.insert("width".to_string(), width);
                        o.insert("height".to_string(), height);
                        o.insert("has_audio".to_string(), has_audio);
                        o.insert("finished_at".to_string(), json!(storage::iso_now()));
                    }
                }
                log.append(
                    task_id,
                    "mix",
                    "step.succeeded",
                    Some(&step_key),
                    Some(attempt_no),
                    Some(false),
                    Some(json!({"filename": filename, "render_ms": run.millis, "attempt": attempt_no})),
                )?;
                results.push(format!("item {item_index}: success"));
            }
            Err((run, render_err)) => {
                {
                    let item = &mut state["mix_tasks"][task_idx]["items"][item_idx];
                    if let Some(o) = item.as_object_mut() {
                        o.insert("status".to_string(), json!("failed"));
                        o.insert("error".to_string(), json!(render_err.message));
                        o.insert("hint".to_string(), json!(render_err.hint));
                        o.insert("finished_at".to_string(), json!(storage::iso_now()));
                    }
                }
                log.append(
                    task_id,
                    "mix",
                    "step.failed",
                    Some(&step_key),
                    Some(attempt_no),
                    Some(false),
                    Some(json!({"filename": filename, "returncode": run.as_ref().map(|r| r.returncode), "message": render_err.message})),
                )?;
                results.push(format!("item {item_index}: failed ({})", render_err.message));
            }
        }
        storage::save_state(data_dir, state)?;
    }

    // Roll up the task status from item statuses.
    let final_status = if cancelled {
        let task = &mut state["mix_tasks"][task_idx];
        if let Some(o) = task.as_object_mut() {
            o.insert("status".to_string(), json!("cancelled"));
            o.insert("hint".to_string(), json!("任务已被用户取消，可在需要时重新发起渲染。"));
            o.insert("finished_at".to_string(), json!(storage::iso_now()));
        }
        "cancelled".to_string()
    } else {
        let task = &mut state["mix_tasks"][task_idx];
        let statuses: Vec<String> = task
            .get("items")
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .map(|it| it.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string())
                    .collect()
            })
            .unwrap_or_default();
        let done = statuses.iter().filter(|s| s.as_str() == "success").count();
        let failed = statuses.iter().filter(|s| s.as_str() == "failed").count();
        let total = statuses.len();
        let status = if total > 0 && done == total {
            "completed"
        } else if done > 0 {
            "partial"
        } else if failed > 0 {
            "failed"
        } else {
            "completed"
        };
        let progress = if total > 0 { done as f64 / total as f64 } else { 0.0 };
        if let Some(o) = task.as_object_mut() {
            o.insert("status".to_string(), json!(status));
            o.insert("progress".to_string(), json!((progress * 1000.0).round() / 1000.0));
            o.insert("finished_at".to_string(), json!(storage::iso_now()));
        }
        status.to_string()
    };
    let event = match final_status.as_str() {
        "completed" => "task.completed",
        "partial" => "task.partial",
        "cancelled" => "task.cancelled",
        _ => "task.failed",
    };
    log.append(task_id, "mix", event, None, None, None, None)?;
    storage::save_state(data_dir, state)?;
    Ok(json!({"task_id": task_id, "status": final_status, "steps": results, "cancelled": cancelled}))
}

/// Ids of mix tasks that were in flight (running/queued/interrupted, or with a
/// running item) in the persisted state — the tasks a host should resume after
/// a force-stop. Historical failed/partial tasks are NOT included.
pub fn in_flight_mix_ids(state: &Value) -> Vec<String> {
    in_flight_ids(state, "mix_tasks")
}

/// Ids of publish tasks that were in flight in the persisted state.
pub fn in_flight_publish_ids(state: &Value) -> Vec<String> {
    in_flight_ids(state, "publish_tasks")
}

/// A scheduled publish task waiting for its due time (`status == queued` with a
/// non-empty `schedule`). It must NOT be treated as an interrupted in-flight
/// task: hosts resume in-flight work on app launch, while a 待发布 entry waits for
/// its alarm (or the user's tap on the due notification).
fn is_waiting_schedule(t: &Value) -> bool {
    let status = t.get("status").and_then(|v| v.as_str()).unwrap_or("");
    let schedule = t.get("schedule").and_then(|v| v.as_str()).unwrap_or("").trim();
    status == "queued" && !schedule.is_empty()
}

fn in_flight_ids(state: &Value, key: &str) -> Vec<String> {
    state
        .get(key)
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter(|t| !is_waiting_schedule(t))
                .filter(|t| {
                    let status = t.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    let has_running_item = t
                        .get("items")
                        .and_then(|v| v.as_array())
                        .map(|items| {
                            items
                                .iter()
                                .any(|it| it.get("status").and_then(|v| v.as_str()) == Some("running"))
                        })
                        .unwrap_or(false);
                    matches!(status, "running" | "queued" | "interrupted") || has_running_item
                })
                .filter_map(|t| t.get("id").and_then(|v| v.as_str()).map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default()
}

fn count_item_status(items: &[Value], status: &str) -> usize {
    items
        .iter()
        .filter(|it| it.get("status").and_then(|v| v.as_str()) == Some(status))
        .count()
}

/// Read-only overview of persisted tasks for hosts (foreground service UI,
/// recovery prompt, manual-confirmation list). Never mutates state.
pub fn workflow_overview(state: &Value) -> Value {
    let mix_in_flight = in_flight_mix_ids(state);
    let publish_in_flight = in_flight_publish_ids(state);

    let mix_tasks: Vec<Value> = state
        .get("mix_tasks")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(|t| {
                    let id = t.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
                    let items = t.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
                    json!({
                        "id": id,
                        "status": t.get("status").cloned().unwrap_or(Value::Null),
                        "name": t.get("name").cloned().unwrap_or(Value::Null),
                        "output_dir": t.get("output_dir").cloned().unwrap_or(Value::Null),
                        "items_total": items.len(),
                        "items_success": count_item_status(&items, "success"),
                        "items_running": count_item_status(&items, "running"),
                        "items_pending": count_item_status(&items, "pending"),
                        "items_failed": count_item_status(&items, "failed"),
                        "items_cancelled": count_item_status(&items, "cancelled"),
                        "resumable": mix_in_flight.contains(&id),
                        "items": items.iter().map(|it| json!({
                            "index": it.get("index").cloned().unwrap_or(Value::Null),
                            "filename": it.get("filename").cloned().unwrap_or(Value::Null),
                            "status": it.get("status").cloned().unwrap_or(Value::Null),
                            "attempts": it.get("attempts").cloned().unwrap_or(Value::Null),
                            "output_path": it.get("output_path").cloned().unwrap_or(Value::Null),
                            "error": it.get("error").cloned().unwrap_or(Value::Null),
                        })).collect::<Vec<_>>(),
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    let mut manual_confirm: Vec<Value> = Vec::new();
    let publish_tasks: Vec<Value> = state
        .get("publish_tasks")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(|t| {
                    let task_id = t.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
                    let items = t.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
                    let receipts: Vec<Value> = items
                        .iter()
                        .map(|rc| {
                            let receipt_id = rc.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
                            let outcome_unknown = rc.get("outcome_unknown").and_then(|v| v.as_bool()).unwrap_or(false);
                            let status = rc.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string();
                            if outcome_unknown && status == "failed" {
                                manual_confirm.push(json!({
                                    "task_id": task_id,
                                    "receipt_id": receipt_id,
                                    "platform": rc.get("platform").cloned().unwrap_or(Value::Null),
                                    "alias": rc.get("alias").cloned().unwrap_or(Value::Null),
                                    "message": rc.get("message").cloned().unwrap_or(Value::Null),
                                    "hint": rc.get("hint").cloned().unwrap_or(Value::Null),
                                }));
                            }
                            json!({
                                "id": receipt_id,
                                "platform": rc.get("platform").cloned().unwrap_or(Value::Null),
                                "alias": rc.get("alias").cloned().unwrap_or(Value::Null),
                                "status": status,
                                "outcome_unknown": outcome_unknown,
                                "attempts_count": rc.get("attempts").and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0),
                                "message": rc.get("message").cloned().unwrap_or(Value::Null),
                                "hint": rc.get("hint").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect();
                    json!({
                        "id": task_id,
                        "status": t.get("status").cloned().unwrap_or(Value::Null),
                        "video_task_id": t.get("video_task_id").cloned().unwrap_or(Value::Null),
                        "video_index": t.get("video_index").cloned().unwrap_or(Value::Null),
                        "video_path": t.get("video_path").cloned().unwrap_or(Value::Null),
                        "title": t.get("title").cloned().unwrap_or(Value::Null),
                        "schedule": t.get("schedule").cloned().unwrap_or(Value::Null),
                        "wait_until": t.get("wait_until").cloned().unwrap_or(Value::Null),
                        "wait_until_epoch_seconds": t.get("wait_until_epoch_seconds").cloned().unwrap_or(Value::Null),
                        "rate_limit_decision": t.get("rate_limit_decision").cloned().unwrap_or(Value::Null),
                        "created_at": t.get("created_at").cloned().unwrap_or(Value::Null),
                        "items_total": items.len(),
                        "items_success": count_item_status(&items, "success"),
                        "items_running": count_item_status(&items, "running"),
                        "items_pending": count_item_status(&items, "pending"),
                        "items_failed": count_item_status(&items, "failed"),
                        "resumable": publish_in_flight.contains(&task_id),
                        "receipts": receipts,
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    let mut resumable: Vec<Value> = Vec::new();
    for id in &mix_in_flight {
        resumable.push(json!({"kind": "mix", "id": id}));
    }
    for id in &publish_in_flight {
        resumable.push(json!({"kind": "publish", "id": id}));
    }
    // Accounts are part of the read-only overview so hosts (Android publish
    // card) can pick the device's real accounts without parsing state.json.
    let accounts: Vec<Value> = state
        .get("accounts")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(|a| {
                    json!({
                        "id": a.get("id").cloned().unwrap_or(Value::Null),
                        "platform": a.get("platform").cloned().unwrap_or(Value::Null),
                        "alias": a.get("alias").cloned().unwrap_or(Value::Null),
                        "status": a.get("status").cloned().unwrap_or(Value::Null),
                        "status_message": a.get("status_message").cloned().unwrap_or(Value::Null),
                        "last_checked": a.get("last_checked").cloned().unwrap_or(Value::Null),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    json!({
        "schema_version": state.get("schema_version").cloned().unwrap_or(json!(1)),
        "mix_tasks": mix_tasks,
        "publish_tasks": publish_tasks,
        "accounts": accounts,
        "resumable": resumable,
        "manual_confirm": manual_confirm,
    })
}

/// Resume everything resumable in `data_dir` after a restart (crash/force-stop).
///
/// Flow: load persisted state → apply recovery rules (running → interrupted /
/// failed, publish receipts get `outcome_unknown`) → save → re-run resumable
/// mix tasks → re-run resumable publish tasks (auto-retry only receipts whose
/// failure is KNOWN; unknown outcomes stay for manual confirmation).
pub fn resume_all(
    data_dir: &Path,
    media: &dyn MediaTools,
    engine: &mut dyn PublishEngine,
    payload: &Value,
) -> CoreResult<Value> {
    let ffmpeg = payload.get("ffmpeg").and_then(|v| v.as_str()).unwrap_or("ffmpeg").to_string();
    let ffprobe = payload.get("ffprobe").and_then(|v| v.as_str()).unwrap_or("ffprobe").to_string();
    let font = payload.get("font").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    // `only_recovered=true` restricts resume to tasks that were in flight when
    // the host died (running/queued/interrupted or holding a running item);
    // historical failed/partial tasks are left untouched. Default (false) keeps
    // the desktop behaviour of retrying every resumable task.
    let only_recovered = payload.get("only_recovered").and_then(|v| v.as_bool()).unwrap_or(false);

    let mut state = storage::load_state(data_dir);
    let recovered_mix = if only_recovered { in_flight_mix_ids(&state) } else { Vec::new() };
    let recovered_publish = if only_recovered { in_flight_publish_ids(&state) } else { Vec::new() };
    let mut log = TaskLogWriter::open(data_dir)?;
    let mut recovery_events: Vec<Value> = Vec::new();
    storage::recover_state(&mut state, &mut recovery_events);
    for ev in &recovery_events {
        log.append(
            ev.get("task_id").and_then(|v| v.as_str()).unwrap_or(""),
            ev.get("task_kind").and_then(|v| v.as_str()).unwrap_or(""),
            ev.get("event").and_then(|v| v.as_str()).unwrap_or("recovery.applied"),
            ev.get("step_key").and_then(|v| v.as_str()),
            None,
            ev.get("outcome_unknown").and_then(|v| v.as_bool()),
            Some(ev.get("data").cloned().unwrap_or_else(|| json!({}))),
        )?;
    }
    storage::save_state(data_dir, &state)?;

    let mix_ids: Vec<String> = state
        .get("mix_tasks")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter(|t| {
                    let status = t.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    RESUMABLE_MIX.contains(&status)
                        && (!only_recovered
                            || t.get("id")
                                .and_then(|v| v.as_str())
                                .map(|id| recovered_mix.iter().any(|r| r == id))
                                .unwrap_or(false))
                })
                .filter_map(|t| t.get("id").and_then(|v| v.as_str()).map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    let mut mix_results = Vec::new();
    for id in &mix_ids {
        mix_results.push(run_mix_task(data_dir, &mut state, &mut log, media, id, &ffmpeg, &ffprobe, font)?);
    }

    let publish_ids: Vec<String> = state
        .get("publish_tasks")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter(|t| {
                    let status = t.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    // 待发布 (queued + schedule) waits for its due time; it is not crash-resumed.
                    RESUMABLE_PUBLISH.contains(&status)
                        && !is_waiting_schedule(t)
                        && (!only_recovered
                            || t.get("id")
                                .and_then(|v| v.as_str())
                                .map(|id| recovered_publish.iter().any(|r| r == id))
                                .unwrap_or(false))
                })
                .filter_map(|t| t.get("id").and_then(|v| v.as_str()).map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    let mut publish_results = Vec::new();
    let mut manual_confirm: Vec<String> = Vec::new();
    for id in &publish_ids {
        // Auto-retry ONLY receipts whose failure is KNOWN (outcome_unknown=false).
        // Unknown outcomes stay failed for manual confirmation — the engine must
        // never be re-invoked for a possibly-already-published receipt.
        {
            let mut empty: Vec<Value> = Vec::new();
            let tasks = state
                .get_mut("publish_tasks")
                .and_then(|v| v.as_array_mut())
                .unwrap_or(&mut empty);
            if let Some(task) = tasks.iter_mut().find(|t| t.get("id").and_then(|v| v.as_str()) == Some(id.as_str())) {
                if let Some(items) = task.get_mut("items").and_then(|v| v.as_array_mut()) {
                    for receipt in items.iter_mut() {
                        let failed_known = receipt.get("status").and_then(|v| v.as_str()) == Some("failed")
                            && !receipt.get("outcome_unknown").and_then(|v| v.as_bool()).unwrap_or(false);
                        if failed_known {
                            if let Some(o) = receipt.as_object_mut() {
                                o.insert("status".to_string(), json!("pending"));
                                o.insert("message".to_string(), json!("失败原因已知，已自动重试。"));
                                o.insert("finished_at".to_string(), Value::Null);
                            }
                        }
                    }
                }
                if let Some(o) = task.as_object_mut() {
                    o.insert("status".to_string(), json!("queued"));
                }
            }
        }
        log.append(id, "publish", "task.resumed", None, None, None, None)?;
        let finished = publish::run_publish_task(&mut state, &mut log, id, engine)?;
        // Persist immediately: a crash right after publishing must not lose the receipt.
        storage::save_state(data_dir, &state)?;
        // Receipts left non-terminal with unknown outcome need manual confirm.
        if let Some(items) = finished.get("items").and_then(|v| v.as_array()) {
            for rc in items {
                if rc.get("outcome_unknown").and_then(|v| v.as_bool()).unwrap_or(false) {
                    manual_confirm.push(format!(
                        "{}:{}",
                        id,
                        rc.get("id").and_then(|v| v.as_str()).unwrap_or("?")
                    ));
                }
            }
        }
        publish_results.push(publish::task_summary(&finished));
    }

    let log_events = count_log_lines(data_dir);
    Ok(json!({
        "scope": if only_recovered { "recovered" } else { "all" },
        "resumed": {
            "mix_tasks": mix_results,
            "publish_tasks": publish_results,
        },
        "manual_confirm": manual_confirm,
        "recovery_events": recovery_events.len(),
        "task_log_events": log_events,
        "state_path": data_dir.join(storage::STATE_FILE).to_string_lossy(),
        "task_log_path": data_dir.join(storage::TASK_LOG_FILE).to_string_lossy(),
    }))
}

fn count_log_lines(data_dir: &Path) -> usize {
    fs::read_to_string(data_dir.join(storage::TASK_LOG_FILE))
        .map(|text| text.lines().filter(|l| !l.trim().is_empty()).count())
        .unwrap_or(0)
}

/// Create a mix task from a normalized config + plan (v1 flow used by hosts
/// that build tasks through the core instead of the thin vertical slice).
pub fn create_mix_task_from_plan(
    state: &mut Value,
    payload: &Value,
    plan: &Value,
    cfg: &Value,
) -> CoreResult<Value> {
    let name = payload.get("name").and_then(|v| v.as_str()).unwrap_or("混剪任务").to_string();
    let output_root = payload.get("output_root").and_then(|v| v.as_str()).unwrap_or("output").to_string();
    let items = plan.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    if items.is_empty() {
        return Err(CoreError::validation("计划没有生成任何成片。"));
    }
    let tasks = state
        .get_mut("mix_tasks")
        .and_then(|v| v.as_array_mut())
        .ok_or_else(|| CoreError::internal("state.mix_tasks 缺失。"))?;
    let task_id = format!("mix_{:04}", tasks.len() + 1);
    let output_dir = Path::new(&output_root).join(&task_id);
    // Hosts (foreground service / CLI) rely on the task's own output folder
    // existing before the first render, including after a restart.
    fs::create_dir_all(&output_dir)?;
    let mut v1_items = Vec::new();
    for (i, item) in items.iter().enumerate() {
        let filename = item.get("filename").and_then(|v| v.as_str()).unwrap_or("").to_string();
        v1_items.push(json!({
            "index": i + 1,
            "filename": filename,
            "title": item.get("title").cloned().unwrap_or(json!("")),
            "segments": item.get("segments").cloned().unwrap_or_else(|| json!([])),
            "variant": item.get("variant").cloned().unwrap_or_else(|| json!({"mirror": false, "color": false, "speed": 1.0})),
            "bgm": item.get("bgm").cloned().unwrap_or(Value::Null),
            "combo_index": item.get("combo_index").cloned().unwrap_or(json!(0)),
            "cycle": item.get("cycle").cloned().unwrap_or(json!(0)),
            "status": "pending",
            "progress": 0.0,
            "error": "",
            "hint": "",
            "output_path": output_dir.join(&filename).to_string_lossy(),
            "duration": Value::Null,
            "width": Value::Null,
            "height": Value::Null,
            "has_audio": Value::Null,
            "size": Value::Null,
            "started_at": Value::Null,
            "finished_at": Value::Null,
            "attempts": 0,
        }));
    }
    let task = json!({
        "id": task_id,
        "name": name,
        "created_at": storage::iso_now(),
        "started_at": Value::Null,
        "finished_at": Value::Null,
        "status": "queued",
        "progress": 0.0,
        "config": cfg,
        "summary": plan.get("summary").cloned().unwrap_or_else(|| json!({})),
        "output_dir": output_dir.to_string_lossy(),
        "items": v1_items,
    });
    tasks.push(task.clone());
    Ok(task)
}
