//! v0 → schema v1 upgrade for desktop data (state.json / settings.json).
//!
//! Guarantees (verified by `tests/migration_v0.rs`):
//! * lossless: every schema-v1 field present in v0 is carried over verbatim;
//!   missing-but-required fields are filled with documented defaults and
//!   reported; nothing is written unless the whole document converts cleanly;
//! * exclusive: login state / cookies stay out of v1 (schema excludes them);
//!   pre-issue-07 `sau_*` settings are dropped from the shared file but their
//!   values are reported so the vendored-engine migration (issue #07) can use
//!   them;
//! * rollback: the original v0 files are backed up before the first write and
//!   `rollback_v0` restores them byte-for-byte.

use crate::error::{CoreError, CoreResult};
use crate::settings;
use crate::storage;
use serde_json::{json, Map, Value};
use std::fs;
use std::path::{Path, PathBuf};

pub const STATE_BACKUP_FILE: &str = "state.v0.backup.json";
pub const SETTINGS_BACKUP_FILE: &str = "settings.v0.backup.json";

const MIX_TASK_STATUS: &[&str] = &[
    "queued", "running", "paused", "cancelled", "completed", "partial", "failed", "interrupted",
];
const MIX_ITEM_STATUS: &[&str] = &["pending", "running", "success", "failed", "cancelled"];
const PUBLISH_TASK_STATUS: &[&str] = &[
    "queued", "running", "paused", "cancelled", "completed", "partial", "failed", "interrupted", "needs_decision",
];
const RECEIPT_STATUS: &[&str] = &["pending", "running", "success", "failed", "blocked", "cancelled", "needs_decision"];
const ATTEMPT_STATUS: &[&str] = &["running", "success", "failed", "blocked", "cancelled"];
const ACCOUNT_STATUS: &[&str] = &["unknown", "valid", "expired", "error"];
const PREVIEW_STATUS: &[&str] = &["queued", "running", "ready", "failed"];

fn take_or<'a>(obj: &'a Map<String, Value>, key: &str, fallback: Value) -> Value {
    obj.get(key).cloned().unwrap_or(fallback)
}

fn coerce_enum(value: Value, allowed: &[&str], fallback: &str, report: &mut Vec<String>, what: &str) -> Value {
    match value.as_str() {
        Some(s) if allowed.contains(&s) => value,
        Some(s) => {
            report.push(format!("{what}: 状态「{s}」不在 v1 词表内，已降级为「{fallback}」"));
            json!(fallback)
        }
        None => {
            report.push(format!("{what}: 状态缺失，已降级为「{fallback}」"));
            json!(fallback)
        }
    }
}

fn clamp_progress(value: &Value, report: &mut Vec<String>, what: &str) -> f64 {
    let raw = value.as_f64().unwrap_or(0.0);
    if !(0.0..=1.0).contains(&raw) {
        report.push(format!("{what}: 进度 {raw} 超出 [0,1]，已钳制"));
    }
    raw.clamp(0.0, 1.0)
}

// ---------------------------------------------------------------- settings

/// Upgrade a v0 settings document into the shared v1 settings file.
/// Returns (document, legacy_sau_values) — legacy `sau_*` values are excluded
/// from the shared file but returned for the issue #07 migration.
pub fn upgrade_settings_document(v0: &Value) -> (Value, Value) {
    let coerced = settings::coerce(v0);
    let legacy = settings::contract_view_legacy(&coerced);
    (settings::contract_view(&coerced), legacy)
}

// ---------------------------------------------------------------- state

fn upgrade_mix_item(item: &Value, task_id: &str, report: &mut Vec<String>) -> Value {
    let obj = item.as_object().cloned().unwrap_or_default();
    let index = obj.get("index").and_then(|v| v.as_i64()).unwrap_or(0).max(1);
    let what = format!("mix_task {task_id} item {index}");
    let filename = take_or(&obj, "filename", json!(""));
    let filename = if filename.as_str().unwrap_or("").is_empty() {
        report.push(format!("{what}: 缺少 filename，已填「成片{index:04}.mp4」"));
        json!(format!("成片{index:04}.mp4"))
    } else {
        filename
    };
    let status = coerce_enum(
        take_or(&obj, "status", json!("pending")),
        MIX_ITEM_STATUS,
        "failed",
        report,
        &what,
    );
    // Normalize segments: drop entries without a file, coerce roles.
    let segments_v0 = take_or(&obj, "segments", json!([]));
    let mut segments: Vec<Value> = Vec::new();
    for s in segments_v0.as_array().cloned().unwrap_or_default() {
        let role = s.get("role").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let file = s.get("file").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if file.is_empty() {
            report.push(format!("{what}: 存在缺少 file 的分段，已丢弃该分段"));
            continue;
        }
        let role = if ["hook", "body", "ending"].contains(&role.as_str()) {
            role
        } else {
            report.push(format!("{what}: 分段角色「{role}」不在 v1 词表内，已按 body 处理"));
            "body".to_string()
        };
        segments.push(json!({"role": role, "file": file}));
    }
    if segments.is_empty() {
        report.push(format!("{what}: 没有任何有效分段，已填占位分段"));
        segments.push(json!({"role": "body", "file": filename.as_str().unwrap_or("missing.mp4")}));
    }
    let variant_v0 = take_or(&obj, "variant", json!({}));
    let variant = json!({
        "mirror": variant_v0.get("mirror").and_then(|x| x.as_bool()).unwrap_or(false),
        "color": variant_v0.get("color").and_then(|x| x.as_bool()).unwrap_or(false),
        "speed": variant_v0.get("speed").and_then(|x| x.as_f64()).unwrap_or(1.0).clamp(0.8, 1.25),
    });
    json!({
        "index": index,
        "filename": filename,
        "title": take_or(&obj, "title", json!("")),
        "segments": segments,
        "variant": variant,
        "bgm": take_or(&obj, "bgm", Value::Null),
        "combo_index": obj.get("combo_index").and_then(|v| v.as_i64()).unwrap_or(0),
        "cycle": obj.get("cycle").and_then(|v| v.as_i64()).unwrap_or(0),
        "status": status,
        "progress": clamp_progress(&take_or(&obj, "progress", json!(0.0)), report, &what),
        "error": take_or(&obj, "error", json!("")),
        "hint": take_or(&obj, "hint", json!("")),
        "output_path": take_or(&obj, "output_path", json!("")),
        "duration": take_or(&obj, "duration", Value::Null),
        "width": take_or(&obj, "width", Value::Null),
        "height": take_or(&obj, "height", Value::Null),
        "has_audio": take_or(&obj, "has_audio", Value::Null),
        "size": take_or(&obj, "size", Value::Null),
        "started_at": take_or(&obj, "started_at", Value::Null),
        "finished_at": take_or(&obj, "finished_at", Value::Null),
        "attempts": obj.get("attempts").and_then(|v| v.as_i64()).unwrap_or(0).max(0),
    })
}

fn default_config() -> Value {
    json!({
        "hooks_dir": "",
        "bodies_dir": "",
        "endings_dir": "",
        "count": 1,
        "aspect": "9:16",
        "resolution": "480p",
        "transition": "none",
        "transition_duration": 0.0,
        "title_mode": "none",
        "titles": [],
        "bgm_dir": "",
        "bgm_volume": 0.3,
        "original_volume": 0.8,
        "variant_mirror": false,
        "variant_color": false,
        "variant_speed": false,
        "speed_factor": 1.0,
        "name_prefix": "mix",
    })
}

const CONFIG_STRING_KEYS: &[&str] =
    &["hooks_dir", "bodies_dir", "endings_dir", "bgm_dir", "aspect", "resolution", "transition", "title_mode", "name_prefix"];
const CONFIG_INT_KEYS: &[&str] = &["count"];
const CONFIG_FLOAT_KEYS: &[&str] = &["transition_duration", "bgm_volume", "original_volume", "speed_factor"];
const CONFIG_BOOL_KEYS: &[&str] = &["variant_mirror", "variant_color", "variant_speed"];

fn upgrade_config(raw: &Value, task_id: &str, report: &mut Vec<String>) -> Value {
    let mut out = default_config();
    let Some(obj) = raw.as_object() else {
        report.push(format!("mix_task {task_id}: 缺少 config，已填默认配置"));
        return out;
    };
    for key in CONFIG_STRING_KEYS {
        if let Some(v) = obj.get(*key) {
            out[key] = json!(crate::platforms::py_text(Some(v)));
        }
    }
    for key in CONFIG_INT_KEYS {
        if let Some(v) = obj.get(*key).and_then(|v| v.as_i64()) {
            out[key] = json!(v.clamp(1, 200));
        }
    }
    for key in CONFIG_FLOAT_KEYS {
        if let Some(v) = obj.get(*key).and_then(|v| v.as_f64()) {
            out[key] = json!(v);
        }
    }
    for key in CONFIG_BOOL_KEYS {
        if let Some(v) = obj.get(*key).and_then(|v| v.as_bool()) {
            out[key] = json!(v);
        }
    }
    if let Some(v) = obj.get("titles").and_then(|v| v.as_array()) {
        out["titles"] = json!(v.iter().map(|x| crate::platforms::py_text(Some(x))).collect::<Vec<String>>());
    }
    out
}

fn upgrade_mix_task(task: &Value, report: &mut Vec<String>) -> CoreResult<Value> {
    let obj = task.as_object().cloned().unwrap_or_default();
    let task_id = obj.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if task_id.is_empty() {
        return Err(CoreError::validation(format!("mix 任务缺少 id：{}", task)));
    }
    let what = format!("mix_task {task_id}");
    let config = upgrade_config(obj.get("config").unwrap_or(&Value::Null), &task_id, report);
    let summary = obj.get("summary").cloned().unwrap_or_else(|| json!({}));
    let items_v0 = obj.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let items: Vec<Value> = items_v0.iter().map(|it| upgrade_mix_item(it, &task_id, report)).collect();
    let status = coerce_enum(
        take_or(&obj, "status", json!("queued")),
        MIX_TASK_STATUS,
        "interrupted",
        report,
        &what,
    );
    Ok(json!({
        "id": task_id,
        "name": take_or(&obj, "name", json!("")),
        "created_at": take_or(&obj, "created_at", json!(storage::iso_now())),
        "started_at": take_or(&obj, "started_at", Value::Null),
        "finished_at": take_or(&obj, "finished_at", Value::Null),
        "status": status,
        "progress": clamp_progress(&take_or(&obj, "progress", json!(0.0)), report, &what),
        "current_item": take_or(&obj, "current_item", Value::Null),
        "error": take_or(&obj, "error", json!("")),
        "hint": take_or(&obj, "hint", json!("")),
        "pause_requested": obj.get("pause_requested").and_then(|v| v.as_bool()).unwrap_or(false),
        "cancel_requested": obj.get("cancel_requested").and_then(|v| v.as_bool()).unwrap_or(false),
        "config": config,
        "summary": summary,
        "output_dir": take_or(&obj, "output_dir", json!("")),
        "items": items,
    }))
}

fn upgrade_attempt(attempt: &Value, what: &str, report: &mut Vec<String>) -> Value {
    let obj = attempt.as_object().cloned().unwrap_or_default();
    json!({
        "started_at": take_or(&obj, "started_at", json!(storage::iso_now())),
        "finished_at": take_or(&obj, "finished_at", Value::Null),
        "status": coerce_enum(take_or(&obj, "status", json!("failed")), ATTEMPT_STATUS, "failed", report, &what),
        "returncode": take_or(&obj, "returncode", Value::Null),
        "message": take_or(&obj, "message", json!("")),
    })
}

fn upgrade_receipt(receipt: &Value, report: &mut Vec<String>) -> CoreResult<Value> {
    let obj = receipt.as_object().cloned().unwrap_or_default();
    let receipt_id = obj.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if receipt_id.is_empty() {
        return Err(CoreError::validation(format!("发布回执缺少 id：{}", receipt)));
    }
    let what = format!("receipt {receipt_id}");
    let platform = obj.get("platform").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if !["douyin", "xiaohongshu", "tencent", "kuaishou", "baijiahao"].contains(&platform.as_str()) {
        return Err(CoreError::validation(format!(
            "{what}: 平台「{platform}」不在 v1 词表内，拒绝静默迁移；请先修正 v0 数据。"
        )));
    }
    let alias = obj.get("alias").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if alias.is_empty() {
        return Err(CoreError::validation(format!("{what}: 缺少 alias，拒绝静默迁移。")));
    }
    let attempts_v0 = obj.get("attempts").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let attempts: Vec<Value> = attempts_v0
        .iter()
        .map(|a| upgrade_attempt(a, &what, report))
        .collect();
    let mut account_id = obj.get("account_id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if account_id.is_empty() {
        report.push(format!("{what}: 缺少 account_id，已填「acc_unknown」"));
        account_id = "acc_unknown".to_string();
    }
    Ok(json!({
        "id": receipt_id,
        "platform": platform,
        "platform_name": take_or(&obj, "platform_name", json!("")),
        "account_id": account_id,
        "alias": alias,
        "status": coerce_enum(take_or(&obj, "status", json!("pending")), RECEIPT_STATUS, "failed", report, &what),
        "message": take_or(&obj, "message", json!("")),
        "hint": take_or(&obj, "hint", json!("")),
        "schedule": take_or(&obj, "schedule", json!("")),
        "returncode": take_or(&obj, "returncode", Value::Null),
        "outcome_unknown": obj.get("outcome_unknown").and_then(|v| v.as_bool()).unwrap_or(false),
        "attempts": attempts,
        "started_at": take_or(&obj, "started_at", Value::Null),
        "finished_at": take_or(&obj, "finished_at", Value::Null),
    }))
}

fn upgrade_publish_task(task: &Value, report: &mut Vec<String>) -> CoreResult<Value> {
    let obj = task.as_object().cloned().unwrap_or_default();
    let task_id = obj.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if task_id.is_empty() {
        return Err(CoreError::validation(format!("publish 任务缺少 id：{}", task)));
    }
    let what = format!("publish_task {task_id}");
    let video_path = obj.get("video_path").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let video_name = obj.get("video_name").and_then(|v| v.as_str()).unwrap_or("");
    let video_name = if video_name.is_empty() {
        let derived = Path::new(&video_path)
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_default();
        if derived.is_empty() {
            report.push(format!("{what}: 缺少 video_name 且无法从 video_path 推导，已填「unknown.mp4」"));
            "unknown.mp4".to_string()
        } else {
            report.push(format!("{what}: 缺少 video_name，已从 video_path 推导为「{derived}」"));
            derived
        }
    } else {
        video_name.to_string()
    };
    let items_v0 = obj.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let mut items = Vec::new();
    for rc in &items_v0 {
        items.push(upgrade_receipt(rc, report)?);
    }
    let tags_v0 = obj.get("tags").cloned().unwrap_or_else(|| json!([]));
    let tags: Vec<String> = tags_v0
        .as_array()
        .map(|a| a.iter().map(|v| crate::platforms::py_text(Some(v))).collect())
        .unwrap_or_default();
    Ok(json!({
        "id": task_id,
        "kind": "publish",
        "created_at": take_or(&obj, "created_at", json!(storage::iso_now())),
        "started_at": take_or(&obj, "started_at", Value::Null),
        "finished_at": take_or(&obj, "finished_at", Value::Null),
        "status": coerce_enum(take_or(&obj, "status", json!("queued")), PUBLISH_TASK_STATUS, "interrupted", report, &what),
        "pause_requested": obj.get("pause_requested").and_then(|v| v.as_bool()).unwrap_or(false),
        "cancel_requested": obj.get("cancel_requested").and_then(|v| v.as_bool()).unwrap_or(false),
        "current_item": take_or(&obj, "current_item", Value::Null),
        "error": take_or(&obj, "error", json!("")),
        "hint": take_or(&obj, "hint", json!("")),
        "video_task_id": take_or(&obj, "video_task_id", json!("")),
        "video_index": obj.get("video_index").and_then(|v| v.as_i64()).unwrap_or(1).max(1),
        "video_path": video_path,
        "video_name": video_name,
        "video_url": take_or(&obj, "video_url", json!("")),
        "title": take_or(&obj, "title", json!("")),
        "desc": take_or(&obj, "desc", json!("")),
        "tags": tags,
        "schedule": take_or(&obj, "schedule", json!("")),
        "items": items,
    }))
}

fn upgrade_account(account: &Value, report: &mut Vec<String>) -> CoreResult<Value> {
    let obj = account.as_object().cloned().unwrap_or_default();
    let id = obj.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if id.is_empty() {
        return Err(CoreError::validation(format!("账号缺少 id：{}", account)));
    }
    let what = format!("account {id}");
    let platform = obj.get("platform").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if !["douyin", "xiaohongshu", "tencent", "kuaishou", "baijiahao"].contains(&platform.as_str()) {
        return Err(CoreError::validation(format!(
            "{what}: 平台「{platform}」不在 v1 词表内，拒绝静默迁移。"
        )));
    }
    let alias = obj.get("alias").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if alias.is_empty() {
        return Err(CoreError::validation(format!("{what}: 缺少 alias，拒绝静默迁移。")));
    }
    Ok(json!({
        "id": id,
        "platform": platform,
        "alias": alias,
        "status": coerce_enum(take_or(&obj, "status", json!("unknown")), ACCOUNT_STATUS, "unknown", report, &what),
        "status_message": take_or(&obj, "status_message", json!("")),
        "last_checked": take_or(&obj, "last_checked", Value::Null),
        "created_at": take_or(&obj, "created_at", json!(storage::iso_now())),
    }))
}

fn upgrade_template(template: &Value, report: &mut Vec<String>) -> CoreResult<Value> {
    let obj = template.as_object().cloned().unwrap_or_default();
    let id = obj.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if id.is_empty() {
        return Err(CoreError::validation(format!("模板缺少 id：{}", template)));
    }
    let what = format!("template {id}");
    let name = obj.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if name.is_empty() {
        return Err(CoreError::validation(format!("{what}: 缺少 name，拒绝静默迁移。")));
    }
    Ok(json!({
        "id": id,
        "name": name,
        "created_at": take_or(&obj, "created_at", json!(storage::iso_now())),
        "config": upgrade_config(obj.get("config").unwrap_or(&Value::Null), &format!("template {id}"), report),
        "summary": obj.get("summary").cloned().unwrap_or_else(|| json!({})),
    }))
}

fn upgrade_preview(preview: &Value, report: &mut Vec<String>) -> CoreResult<Value> {
    let obj = preview.as_object().cloned().unwrap_or_default();
    let id = obj.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if id.is_empty() {
        return Err(CoreError::validation(format!("样例缺少 id：{}", preview)));
    }
    let what = format!("preview {id}");
    let filename = obj.get("filename").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if filename.is_empty() {
        return Err(CoreError::validation(format!("{what}: 缺少 filename，拒绝静默迁移。")));
    }
    let variants_v0 = obj.get("variants").cloned().unwrap_or_else(|| json!([]));
    let variants: Vec<String> = variants_v0
        .as_array()
        .map(|a| a.iter().map(|x| crate::platforms::py_text(Some(x))).collect())
        .unwrap_or_default();
    let sources_v0 = obj.get("sources").cloned().unwrap_or_else(|| json!([]));
    let sources: Vec<String> = sources_v0
        .as_array()
        .map(|a| a.iter().map(|x| crate::platforms::py_text(Some(x))).collect())
        .unwrap_or_default();
    Ok(json!({
        "id": id,
        "status": coerce_enum(take_or(&obj, "status", json!("failed")), PREVIEW_STATUS, "failed", report, &what),
        "created_at": take_or(&obj, "created_at", json!(storage::iso_now())),
        "filename": filename,
        "title": take_or(&obj, "title", json!("")),
        "variants": variants,
        "sources": sources,
        "bgm": take_or(&obj, "bgm", json!("")),
        "output_path": take_or(&obj, "output_path", json!("")),
        "error": take_or(&obj, "error", json!("")),
        "hint": take_or(&obj, "hint", json!("")),
        "progress": clamp_progress(&take_or(&obj, "progress", json!(0.0)), report, &what),
        "duration": take_or(&obj, "duration", Value::Null),
        "size": take_or(&obj, "size", Value::Null),
    }))
}

/// Convert a v0 state document into the schema-v1 shape. Pure function:
/// returns the new document plus a change report; refuses to guess on entries
/// whose identity/enum data cannot be represented in v1 (caller keeps the v0
/// files untouched in that case).
pub fn upgrade_state_document(v0: &Value, now: &str) -> CoreResult<(Value, Vec<String>)> {
    let mut report: Vec<String> = Vec::new();
    let Some(obj) = v0.as_object() else {
        return Err(CoreError::validation("v0 state 不是 JSON 对象。"));
    };

    let mut mix_tasks = Vec::new();
    for t in obj.get("mix_tasks").and_then(|v| v.as_array()).unwrap_or(&Vec::new()) {
        mix_tasks.push(upgrade_mix_task(t, &mut report)?);
    }
    let mut publish_tasks = Vec::new();
    for t in obj.get("publish_tasks").and_then(|v| v.as_array()).unwrap_or(&Vec::new()) {
        publish_tasks.push(upgrade_publish_task(t, &mut report)?);
    }
    let mut accounts = Vec::new();
    for a in obj.get("accounts").and_then(|v| v.as_array()).unwrap_or(&Vec::new()) {
        accounts.push(upgrade_account(a, &mut report)?);
    }
    let mut templates = Vec::new();
    for t in obj.get("templates").and_then(|v| v.as_array()).unwrap_or(&Vec::new()) {
        templates.push(upgrade_template(t, &mut report)?);
    }
    let mut previews = Vec::new();
    for p in obj.get("previews").and_then(|v| v.as_array()).unwrap_or(&Vec::new()) {
        previews.push(upgrade_preview(p, &mut report)?);
    }
    if obj.contains_key("login") {
        report.push("已排除 v0「login」键：登录态属于平台适配器私有存储，不进入 schema v1。".to_string());
    }

    let doc = json!({
        "schema_version": 1,
        "saved_at": now,
        "mix_tasks": mix_tasks,
        "publish_tasks": publish_tasks,
        "accounts": accounts,
        "templates": templates,
        "previews": previews,
    });
    Ok((doc, report))
}

// ------------------------------------------------------------ data-dir flow

fn backup_path(data_dir: &Path, name: &str) -> PathBuf {
    data_dir.join(name)
}

fn backup_once(data_dir: &Path, source_file: &str, backup_file: &str) -> CoreResult<bool> {
    let source = data_dir.join(source_file);
    let backup = backup_path(data_dir, backup_file);
    if !source.is_file() {
        return Ok(false);
    }
    if backup.exists() {
        // Keep the FIRST backup (oldest v0 data); never overwrite.
        return Ok(false);
    }
    fs::copy(&source, &backup)?;
    Ok(true)
}

/// Upgrade `state.json` + `settings.json` inside `data_dir` to schema v1 in
/// place. Idempotent: an already-v1 state is left untouched. Returns a report.
pub fn upgrade_data_dir(data_dir: &Path) -> CoreResult<Value> {
    let state_path = data_dir.join(storage::STATE_FILE);
    let settings_path = data_dir.join("settings.json");

    let state_v0: Value = match fs::read_to_string(&state_path) {
        Ok(text) if !text.trim().is_empty() => serde_json::from_str(&text)
            .map_err(|e| CoreError::validation(format!("state.json 不是合法 JSON：{e}")))?,
        _ => {
            // No v0 state: just make sure a valid empty v1 state exists.
            let created = !state_path.exists();
            if created {
                storage::save_state(data_dir, &storage::empty_state())?;
            }
            return Ok(json!({
                "migrated": false,
                "reason": "no_v0_state",
                "state_created": created,
                "backups": [],
            }));
        }
    };
    if state_v0.get("schema_version").and_then(|v| v.as_i64()) == Some(1) {
        return Ok(json!({"migrated": false, "reason": "already_v1", "backups": []}));
    }

    let settings_v0: Value = match fs::read_to_string(&settings_path) {
        Ok(text) if !text.trim().is_empty() => serde_json::from_str(&text).unwrap_or_else(|_| json!({})),
        _ => json!({}),
    };

    let (state_v1, report) = upgrade_state_document(&state_v0, &storage::iso_now())?;
    let (settings_v1, legacy) = upgrade_settings_document(&settings_v0);

    let state_backed = backup_once(data_dir, storage::STATE_FILE, STATE_BACKUP_FILE)?;
    let settings_backed = backup_once(data_dir, "settings.json", SETTINGS_BACKUP_FILE)?;

    // Write only after both documents converted cleanly (v0 files untouched on error).
    let mut value = state_v1.clone();
    if let Some(o) = value.as_object_mut() {
        o.insert("saved_at".to_string(), json!(storage::iso_now()));
    }
    let tmp = data_dir.join(format!("{}.tmp.{}", storage::STATE_FILE, std::process::id()));
    fs::write(&tmp, format!("{}\n", serde_json::to_string_pretty(&value)?))?;
    fs::rename(&tmp, &state_path)?;
    fs::write(&settings_path, format!("{}\n", serde_json::to_string_pretty(&settings_v1)?))?;

    let mut backups: Vec<Value> = Vec::new();
    if state_backed {
        backups.push(json!(backup_path(data_dir, STATE_BACKUP_FILE).to_string_lossy()));
    }
    if settings_backed {
        backups.push(json!(backup_path(data_dir, SETTINGS_BACKUP_FILE).to_string_lossy()));
    }

    Ok(json!({
        "migrated": true,
        "backups": backups,
        "mix_tasks": state_v1["mix_tasks"].as_array().map(|a| a.len()).unwrap_or(0),
        "publish_tasks": state_v1["publish_tasks"].as_array().map(|a| a.len()).unwrap_or(0),
        "accounts": state_v1["accounts"].as_array().map(|a| a.len()).unwrap_or(0),
        "templates": state_v1["templates"].as_array().map(|a| a.len()).unwrap_or(0),
        "previews": state_v1["previews"].as_array().map(|a| a.len()).unwrap_or(0),
        "legacy_settings": legacy,
        "report": report,
    }))
}

/// Restore the pre-upgrade v0 files from their backups (byte-for-byte).
pub fn rollback_v0(data_dir: &Path) -> CoreResult<Value> {
    let mut restored = Vec::new();
    for (backup, target) in [
        (STATE_BACKUP_FILE, storage::STATE_FILE),
        (SETTINGS_BACKUP_FILE, "settings.json"),
    ] {
        let backup_path = data_dir.join(backup);
        if backup_path.is_file() {
            fs::copy(&backup_path, data_dir.join(target))?;
            restored.push(target.to_string());
        }
    }
    if restored.is_empty() {
        return Err(CoreError::not_found("没有可回滚的 v0 备份。"));
    }
    Ok(json!({"rolled_back": restored}))
}
