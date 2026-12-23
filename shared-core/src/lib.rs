//! MixFleet shared core v1 — Rust core + desktop C ABI + Android JNI.
//!
//! The same crate is compiled as:
//!   * `cdylib`  — `mixfleet_core.dll` (desktop FFI) / `libmixfleet_core.so` (Android JNI)
//!   * `staticlib` — static linking option for host apps
//!   * `rlib`    — Rust tests and the `mixfleet-cli` sidecar
//!
//! All platform-neutral contracts from `contracts/` live here as pure functions.
//! The core never spawns processes or touches platform APIs: hosts inject the
//! `ports::MediaTools` and `publish::PublishEngine` adapters (the `cli-tools`
//! feature bundles the FFmpeg CLI adapter for the first-party shells).
//! Boundary convention: JSON string in, JSON string out; errors are
//! `{"ok":false,"error":{"code","message","hint"}}`.

#[cfg(feature = "cli-tools")]
pub mod cli_tools;
pub mod error;
pub mod jni_bridge;
pub mod migration;
pub mod package;
pub mod platforms;
pub mod planner;
pub mod ports;
pub mod publish;
pub mod render;
pub mod settings;
pub mod slice;
pub mod states;
pub mod storage;
pub mod tasks;
pub mod upgrade;
pub mod zip;

use error::{CoreError, CoreResult};
use serde_json::{json, Value};
use std::ffi::{CStr, CString};
use std::os::raw::c_char;
use std::panic::{catch_unwind, AssertUnwindSafe};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const CONTRACT_VERSION: i64 = 1;

pub(crate) fn round3(value: f64) -> f64 {
    format!("{:.3}", value).parse::<f64>().unwrap_or(value)
}

/// Wrap a result into the boundary envelope used by FFI/JNI.
pub fn envelope(result: CoreResult<Value>) -> Value {
    match result {
        Ok(value) => json!({"ok": true, "result": value}),
        Err(err) => json!({"ok": false, "error": err}),
    }
}

fn required_str<'a>(payload: &'a Value, key: &str) -> CoreResult<&'a str> {
    payload
        .get(key)
        .and_then(|v| v.as_str())
        .ok_or_else(|| CoreError::validation_hint(format!("缺少参数：{key}"), ""))
}

/// Single JSON-in / JSON-out dispatcher shared by desktop FFI, sidecar and JNI.
pub fn call(op: &str, payload: &Value) -> CoreResult<Value> {
    match op {
        "version" => Ok(json!({
            "name": "mixfleet-core",
            "version": VERSION,
            "contract_version": CONTRACT_VERSION,
            "boundary": "json-over-ffi",
        })),
        "plan.contract" => planner::contract_plan(payload),
        "plan.normalize" => planner::normalize_config(payload),
        "plan.summary" => {
            let cfg = match payload.get("config") {
                Some(cfg) => cfg.clone(),
                None => payload.clone(),
            };
            Ok(planner::config_summary(&cfg))
        }
        "plan.build" => {
            let cfg = match payload.get("config") {
                Some(cfg) => cfg.clone(),
                None => planner::normalize_config(payload)?,
            };
            planner::build_plan(&cfg)
        }
        "render.spec" => render::render_spec_contract(payload),
        "render.build" => render::render_build_value(payload),
        "settings.defaults" => Ok(settings::defaults()),
        "settings.coerce" => Ok(settings::coerce(payload.get("raw").unwrap_or(payload))),
        "settings.update" => {
            let current = payload.get("current").cloned().unwrap_or_else(settings::defaults);
            let patch = payload.get("patch").cloned().unwrap_or_else(|| json!({}));
            Ok(settings::update(&current, &patch))
        }
        "settings.contract" => Ok(settings::contract_view(payload.get("settings").unwrap_or(payload))),
        "settings.load_text" => Ok(settings::load_from_text(payload.get("text").and_then(|v| v.as_str()))),
        "publish.platforms" => Ok(json!(platforms::platforms_public())),
        "publish.parse_tags" => {
            let raw = payload.get("raw").cloned().unwrap_or(Value::Null);
            Ok(json!(platforms::parse_tags(Some(&raw))))
        }
        "publish.platform" => {
            let key = required_str(payload, "platform")?;
            Ok(platforms::platform_json(platforms::get_platform(key)?))
        }
        "publish.validate_fields" => {
            let key = required_str(payload, "platform")?;
            let spec = platforms::get_platform(key)?;
            let (title, desc, tags) = platforms::validate_publish_fields(
                spec,
                payload.get("title"),
                payload.get("desc"),
                payload.get("tags"),
            )?;
            Ok(json!({"title": title, "desc": desc, "tags": tags}))
        }
        "publish.validate_schedule" => {
            let key = required_str(payload, "platform")?;
            let spec = platforms::get_platform(key)?;
            let now = required_str(payload, "now")?;
            let value = payload.get("value").cloned().unwrap_or(Value::Null);
            Ok(json!(platforms::validate_schedule(spec, Some(&value), now)?))
        }
        "publish.validate_alias" => {
            let key = required_str(payload, "platform")?;
            let alias = required_str(payload, "alias")?;
            Ok(json!(platforms::validate_alias(key, alias)?))
        }
        "publish.failure_hint" => {
            let output = payload.get("output").and_then(|v| v.as_str()).unwrap_or("");
            let schedule = payload.get("schedule").and_then(|v| v.as_str()).unwrap_or("");
            let (message, hint) = platforms::publish_failure_hint(output, schedule);
            Ok(json!({"message": message, "hint": hint}))
        }
        "publish.receipt_view" => {
            let receipt = payload.get("receipt").ok_or_else(|| CoreError::validation_hint("缺少参数：receipt", ""))?;
            platforms::receipt_view(receipt)
        }
        "publish.rate_limit_preflight" => {
            // Read-only publish rate-limit preflight (single source shared by desktop / Android).
            let state = payload.get("state").cloned().unwrap_or_else(storage::empty_state);
            let settings_value = payload
                .get("settings")
                .cloned()
                .or_else(|| state.get("settings").cloned())
                .unwrap_or_else(settings::defaults);
            let mut lookup = serde_json::Map::new();
            if let Some(account) = payload.get("account") {
                if let Some(id) = account.as_str() {
                    lookup.insert("account_id".to_string(), json!(id));
                } else if account.is_object() {
                    for key in ["account_id", "platform", "alias"] {
                        if let Some(value) = account.get(key) {
                            lookup.insert(key.to_string(), value.clone());
                        }
                    }
                }
            }
            for key in ["account_id", "platform", "alias"] {
                if let Some(value) = payload.get(key) {
                    lookup.insert(key.to_string(), value.clone());
                }
            }
            let now = payload
                .get("now")
                .or_else(|| payload.get("at"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let tz = payload
                .get("tz_offset_minutes")
                .and_then(|v| v.as_i64())
                .or_else(|| payload.get("utc_offset_minutes").and_then(|v| v.as_i64()))
                .or_else(|| {
                    payload
                        .get("rate_limit")
                        .and_then(|v| v.get("tz_offset_minutes"))
                        .and_then(|v| v.as_i64())
                });
            publish::rate_limit_preflight(&state, &settings_value, &Value::Object(lookup), now, tz)
        }
        // Issue #25: create a publish task WITHOUT submitting it (used for
        // scheduled publishes: the task waits in `state.publish_tasks` with
        // `schedule` until the host submits it at the due time). A schedule
        // skips the current cooldown check in the shared core.
        "publish.create_task" => {
            let data_dir = required_str(payload, "data_dir")?;
            let platform = required_str(payload, "platform")?;
            let alias = required_str(payload, "alias")?;
            let dir = std::path::Path::new(data_dir);
            let mut state = storage::load_state(dir);
            let account = state
                .get("accounts")
                .and_then(|v| v.as_array())
                .and_then(|arr| {
                    arr.iter().find(|a| {
                        a.get("platform").and_then(|v| v.as_str()) == Some(platform)
                            && a.get("alias").and_then(|v| v.as_str()) == Some(alias)
                    })
                })
                .cloned()
                .ok_or_else(|| {
                    CoreError::new(
                        "publish_account_missing",
                        "还没有可用的发布账号。",
                        "请先完成扫码登录，再发起发布。",
                    )
                })?;
            if account.get("status").and_then(|v| v.as_str()) == Some("expired") {
                return Err(CoreError::new(
                    "publish_login_expired",
                    "登录已过期，请重新扫码登录后再发布。",
                    "打开登录页重新扫码，登录成功后再点击发布。",
                ));
            }
            let account_id = account.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let settings_raw = state.get("settings").cloned().unwrap_or_else(|| json!({}));
            let settings_value = settings::load_from_text(Some(&settings_raw.to_string()));
            let mut task_payload = payload.clone();
            if let Some(obj) = task_payload.as_object_mut() {
                obj.entry("targets".to_string())
                    .or_insert_with(|| json!([{"platform": platform, "account_id": account_id}]));
                obj.entry("schedule".to_string()).or_insert_with(|| json!(""));
            }
            let now = payload.get("now").and_then(|v| v.as_str()).unwrap_or("");
            let task = publish::create_publish_task(&mut state, &task_payload, &settings_value, now)?;
            let task_id = task.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let mut log = storage::TaskLogWriter::open(dir)?;
            log.append(
                &task_id,
                "publish",
                "task.created",
                None,
                None,
                None,
                Some(json!({
                    "platform": platform,
                    "account_id": account_id,
                    "host": "core",
                    "schedule": task.get("schedule").cloned().unwrap_or(Value::Null),
                })),
            )?;
            storage::save_state(dir, &state)?;
            Ok(json!({"task_id": task_id, "task": task}))
        }
        // Issue #25: cancel a queued scheduled publish task (待发布 → 已取消).
        "publish.cancel_task" => {
            let data_dir = required_str(payload, "data_dir")?;
            let task_id = required_str(payload, "task_id")?;
            let dir = std::path::Path::new(data_dir);
            let mut state = storage::load_state(dir);
            let mut log = storage::TaskLogWriter::open(dir)?;
            let task = publish::cancel_publish_task(&mut state, &mut log, task_id)?;
            storage::save_state(dir, &state)?;
            Ok(json!({"task_id": task_id, "task": task}))
        }
        // Issue #25 follow-up: delete a device account record (account manager).
        "publish.remove_account" => {
            let data_dir = required_str(payload, "data_dir")?;
            let account_id = required_str(payload, "account_id")?;
            let dir = std::path::Path::new(data_dir);
            let mut state = storage::load_state(dir);
            let removed = publish::remove_account(&mut state, account_id)?;
            storage::save_state(dir, &state)?;
            Ok(json!({"account": removed}))
        }
        "states.vocabularies" => {
            let mut map = serde_json::Map::new();
            for (kind, vocab) in states::vocabularies() {
                map.insert(kind.to_string(), json!(vocab));
            }
            Ok(Value::Object(map))
        }
        "states.can_transition" => {
            let kind = required_str(payload, "kind")?;
            let from = required_str(payload, "from")?;
            let to = required_str(payload, "to")?;
            Ok(json!(states::can_transition(kind, from, to)))
        }
        "states.is_terminal" => {
            let kind = required_str(payload, "kind")?;
            let status = required_str(payload, "status")?;
            Ok(json!(states::is_terminal(kind, status)))
        }
        "states.recovery_rule" => {
            let kind = required_str(payload, "kind")?;
            let status = required_str(payload, "status")?;
            states::recovery_rule(kind, status).map(Value::from).map_err(CoreError::internal)
        }
        "states.outcome_unknown" => {
            let status = required_str(payload, "status")?;
            let message = payload.get("message").and_then(|v| v.as_str()).unwrap_or("");
            let hint = payload.get("hint").and_then(|v| v.as_str()).unwrap_or("");
            Ok(json!(states::receipt_outcome_unknown(status, message, hint)))
        }
        "states.step_policy" => {
            let step = required_str(payload, "step_type")?;
            states::step_policy(step).ok_or_else(|| CoreError::validation_hint(format!("未知步骤类型：{step}"), ""))
        }
        "tasks.overview" => {
            // Read-only overview used by hosts (foreground service / UI prompt):
            // resumable in-flight tasks + receipts awaiting manual confirmation.
            let data_dir = required_str(payload, "data_dir")?;
            let state = storage::load_state(std::path::Path::new(data_dir));
            Ok(tasks::workflow_overview(&state))
        }
        "migration.forbidden_path_reason" => {
            let path = required_str(payload, "path")?;
            Ok(json!(migration::forbidden_path_reason(path)))
        }
        "migration.find_forbidden_entries" => {
            let paths: Vec<String> = payload
                .get("paths")
                .and_then(|v| v.as_array())
                .map(|arr| arr.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect())
                .unwrap_or_default();
            Ok(Value::Array(migration::find_forbidden_entries(&paths)))
        }
        "migration.validate_manifest" => {
            let manifest = payload.get("manifest").unwrap_or(payload);
            Ok(json!({"errors": migration::validate_manifest(manifest)}))
        }
        "migration.build_manifest" => {
            let package_id = required_str(payload, "package_id")?;
            let created_at = required_str(payload, "created_at")?;
            let source = required_str(payload, "source")?;
            let entries = payload.get("entries").and_then(|v| v.as_array()).cloned().unwrap_or_default();
            let schema_version = payload.get("schema_version").and_then(|v| v.as_i64()).unwrap_or(migration::SCHEMA_VERSION);
            migration::build_manifest(package_id, created_at, source, &entries, schema_version)
                .map(Value::from)
                .map_err(CoreError::validation)
        }
        "migration.sanitize_state" => {
            let state = payload.get("state").unwrap_or(payload);
            migration::sanitize_state_for_export(state)
                .map(Value::from)
                .map_err(CoreError::validation)
        }
        "migration.sanitize_settings" => {
            let settings_value = payload.get("settings").unwrap_or(payload);
            Ok(migration::sanitize_settings_for_export(settings_value))
        }
        "migration.export" => package::export(payload),
        "migration.import" => package::import(payload),
        "migration.inspect" => package::inspect(payload),
        "migration.upgrade_v0" => {
            let data_dir = required_str(payload, "data_dir")?;
            upgrade::upgrade_data_dir(std::path::Path::new(data_dir)).map(Value::from)
        }
        "migration.rollback_v0" => {
            let data_dir = required_str(payload, "data_dir")?;
            upgrade::rollback_v0(std::path::Path::new(data_dir)).map(Value::from)
        }
        "migration.upgrade_state_document" => {
            let v0 = payload.get("state").ok_or_else(|| CoreError::validation_hint("缺少参数：state", ""))?;
            let now = payload.get("now").and_then(|v| v.as_str()).unwrap_or("");
            let now = if now.is_empty() { storage::iso_now() } else { now.to_string() };
            let (doc, report) = upgrade::upgrade_state_document(v0, &now)?;
            Ok(json!({"state": doc, "report": report}))
        }
        "migration.upgrade_settings_document" => {
            let v0 = payload.get("settings").ok_or_else(|| CoreError::validation_hint("缺少参数：settings", ""))?;
            let (doc, legacy) = upgrade::upgrade_settings_document(v0);
            Ok(json!({"settings": doc, "legacy": legacy}))
        }
        #[cfg(feature = "cli-tools")]
        "task.resume" => {
            let data_dir = required_str(payload, "data_dir")?;
            let media = cli_tools::default_media_tools();
            let mut engine = publish::FakePublishEngine::default();
            tasks::resume_all(std::path::Path::new(data_dir), media, &mut engine, payload).map(Value::from)
        }
        #[cfg(not(feature = "cli-tools"))]
        "task.resume" => Err(CoreError::new(
            "unsupported",
            "task.resume 需要 cli-tools 特性（宿主可改用 tasks::resume_all 注入自己的 MediaTools）。",
            "",
        )),
        #[cfg(feature = "cli-tools")]
        "slice.run" => slice::run_vertical_slice(payload),
        #[cfg(not(feature = "cli-tools"))]
        "slice.run" => Err(CoreError::new(
            "unsupported",
            "slice.run 需要 cli-tools 特性（宿主可改用 slice::run_vertical_slice_with 注入自己的 MediaTools）。",
            "",
        )),
        other => Err(CoreError::new(
            "unknown_op",
            format!("未知操作：{other}"),
            "可选操作见 core/src/lib.rs 的 call 分发表。",
        )),
    }
}

// ------------------------------------------------------------------ C ABI (desktop FFI)

/// Returns the core version as a heap string (caller frees with `mf_free_string`).
#[no_mangle]
pub extern "C" fn mf_version() -> *mut c_char {
    let text = format!("mixfleet-core {VERSION} (contract v{CONTRACT_VERSION})");
    CString::new(text).map(|c| c.into_raw()).unwrap_or(std::ptr::null_mut())
}

/// JSON-in / JSON-out entry point. Never unwinds across the FFI boundary:
/// panics are caught and converted into an `internal_error` envelope.
#[no_mangle]
pub extern "C" fn mf_call(op: *const c_char, payload: *const c_char) -> *mut c_char {
    let result = catch_unwind(AssertUnwindSafe(|| {
        if op.is_null() {
            return envelope(Err(CoreError::new("bad_request", "op 指针为空", "")));
        }
        let op_text = unsafe { CStr::from_ptr(op) }.to_string_lossy().to_string();
        let payload_text = if payload.is_null() {
            "{}".to_string()
        } else {
            unsafe { CStr::from_ptr(payload) }.to_string_lossy().to_string()
        };
        let payload_value: Value = if payload_text.trim().is_empty() {
            json!({})
        } else {
            match serde_json::from_str::<Value>(&payload_text) {
                Ok(value) => value,
                Err(err) => {
                    return envelope(Err(CoreError::new(
                        "bad_json",
                        format!("请求 JSON 解析失败：{err}"),
                        "",
                    )))
                }
            }
        };
        envelope(call(&op_text, &payload_value))
    }));
    let value = match result {
        Ok(value) => value,
        Err(panic) => {
            let detail = if let Some(text) = panic.downcast_ref::<&str>() {
                (*text).to_string()
            } else if let Some(text) = panic.downcast_ref::<String>() {
                text.clone()
            } else {
                "unknown panic".to_string()
            };
            envelope(Err(CoreError::new(
                "panic",
                format!("核心内部崩溃（已捕获）：{detail}"),
                "这是一次跨边界 panic，已转换为错误返回；生产实现应记录并上报。",
            )))
        }
    };
    CString::new(value.to_string()).map(|c| c.into_raw()).unwrap_or(std::ptr::null_mut())
}

/// Free a string allocated by this library (`mf_version` / `mf_call`).
#[no_mangle]
pub extern "C" fn mf_free_string(ptr: *mut c_char) {
    if ptr.is_null() {
        return;
    }
    unsafe {
        let _ = CString::from_raw(ptr);
    }
}
