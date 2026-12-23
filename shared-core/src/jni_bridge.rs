//! Android JNI bridge for `com.mixfleet.probe.CoreBridge`.
//!
//! The same symbols work on the desktop JVM (host `mixfleet_core.dll`) for
//! debugging: the Java class is identical to the one shipped in the APK.
//! Every native call returns a JSON string (UTF-8) using the shared envelope;
//! Java catches nothing native-side — Rust errors arrive as JSON, and Rust
//! panics are caught here and converted to `{"ok":false,"error":{"code":"panic"}}`.

use crate::envelope;
use crate::error::{CoreError, CoreResult};
use crate::planner;
use crate::platforms;
use crate::publish::{self, EngineOutcome, PublishEngine, PublishRequest};
use crate::settings;
use crate::slice;
use crate::storage::{self, TaskLogWriter};
use crate::tasks;
use crate::{call, VERSION};
use jni::objects::{GlobalRef, JClass, JObject, JString, JValue};
use jni::sys::{jboolean, jint, jstring};
use jni::JNIEnv;
use serde_json::{json, Value};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;
use std::time::Instant;

fn read_jstring(env: &mut JNIEnv, value: &JString) -> String {
    match env.get_string(value) {
        Ok(java_str) => java_str.into(),
        Err(_) => String::new(),
    }
}

fn new_jstring(env: &mut JNIEnv, text: &str) -> jstring {
    match env.new_string(text) {
        Ok(java_str) => java_str.into_raw(),
        Err(_) => std::ptr::null_mut(),
    }
}

fn panic_to_envelope(panic: Box<dyn std::any::Any + Send>) -> Value {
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
        "这是一次跨边界 panic，已转换为错误返回。",
    )))
}

#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_mixfleetVersion(mut env: JNIEnv, _class: JClass) -> jstring {
    let text = format!("mixfleet-core {VERSION} (jni)");
    new_jstring(&mut env, &text)
}

#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_call(
    mut env: JNIEnv,
    _class: JClass,
    op: JString,
    payload: JString,
) -> jstring {
    let op_text = read_jstring(&mut env, &op);
    let payload_text = read_jstring(&mut env, &payload);
    let result = catch_unwind(AssertUnwindSafe(|| {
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
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Poll the current render progress (basis points 0..=10000). Java polls this
/// from a UI timer while `runSlice` executes on a worker thread.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_renderProgress(
    _env: JNIEnv,
    _class: JClass,
) -> jint {
    crate::ports::RENDER_PROGRESS_BPS.load(std::sync::atomic::Ordering::Acquire) as jint
}

/// Cooperatively cancel the running render: the streaming FFmpeg adapter
/// observes this flag, terminates the process and returns a structured
/// `render_cancelled` envelope. Reset by the core before each render.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_cancelRender(
    _env: JNIEnv,
    _class: JClass,
    cancel: jboolean,
) {
    crate::ports::RENDER_CANCEL.store(cancel != 0, std::sync::atomic::Ordering::Release);
}

#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_runSlice(
    mut env: JNIEnv,
    _class: JClass,
    assets_dir: JString,
    data_dir: JString,
    output_dir: JString,
    ffmpeg: JString,
    ffprobe: JString,
    font: JString,
    platform: JString,
    alias: JString,
    title: JString,
    material: JString,
) -> jstring {
    let assets = read_jstring(&mut env, &assets_dir);
    let data = read_jstring(&mut env, &data_dir);
    let output = read_jstring(&mut env, &output_dir);
    let ffmpeg_path = read_jstring(&mut env, &ffmpeg);
    let ffprobe_path = read_jstring(&mut env, &ffprobe);
    let font_path = read_jstring(&mut env, &font);
    let platform_text = read_jstring(&mut env, &platform);
    let alias_text = read_jstring(&mut env, &alias);
    let title_text = read_jstring(&mut env, &title);
    let material_text = read_jstring(&mut env, &material);
    let result = catch_unwind(AssertUnwindSafe(|| {
        let payload = json!({
            "backend": "android",
            "assets_dir": assets,
            "data_dir": data,
            "output_dir": output,
            "ffmpeg": ffmpeg_path,
            "ffprobe": ffprobe_path,
            "font": if font_path.is_empty() { Value::Null } else { json!(font_path) },
            "platform": if platform_text.is_empty() { "douyin" } else { platform_text.as_str() },
            "alias": if alias_text.is_empty() { "主号" } else { alias_text.as_str() },
            "title": if title_text.is_empty() { "Android 竖切标题" } else { title_text.as_str() },
            "material": if material_text.is_empty() { Value::Null } else { json!(material_text) },
        });
        envelope(slice::run_vertical_slice(&payload))
    }));
    let value = match result {
        Ok(value) => value,
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

// ---------------------------------------------------------------- host publish engine (issue #11)
//
// The Android adapter lives outside the core (WebView / OpenAPI / ...). The
// core keeps ownership of the publish receipt state machine, rate limits,
// idempotency and task log; it reaches the host adapter only through the
// `PublishEngine` port implemented below as a JNI callback into
// `CoreBridge.PublishEngineBridge.publish(String) -> String`.

struct JavaPublishEngine<'a, 'b> {
    env: &'a mut JNIEnv<'b>,
    bridge: GlobalRef,
}

impl<'a, 'b> JavaPublishEngine<'a, 'b> {
    fn call_bridge(&mut self, request: &PublishRequest) -> Result<Value, String> {
        let payload = json!({
            "platform": request.platform,
            "account": request.account,
            "video_path": request.video_path,
            "title": request.title,
            "desc": request.desc,
            "tags": request.tags,
            "schedule": request.schedule,
        })
        .to_string();
        let jpayload = self
            .env
            .new_string(&payload)
            .map_err(|e| format!("adapter_callback_error: new_string {e}"))?;
        let arg = JObject::from(jpayload);
        let result = self
            .env
            .call_method(
                &self.bridge,
                "publish",
                "(Ljava/lang/String;)Ljava/lang/String;",
                &[JValue::Object(&arg)],
            )
            .map_err(|e| format!("adapter_callback_error: {e}"))?;
        let obj = result
            .l()
            .map_err(|e| format!("adapter_callback_error: {e}"))?;
        if obj.is_null() {
            return Err("adapter_callback_error: bridge returned null".to_string());
        }
        let jstr: JString = JString::from(obj);
        let text: String = self
            .env
            .get_string(&jstr)
            .map(|s| s.into())
            .unwrap_or_default();
        serde_json::from_str::<Value>(&text)
            .map_err(|e| format!("adapter_callback_bad_json: {e}; raw={text}"))
    }
}

impl PublishEngine for JavaPublishEngine<'_, '_> {
    fn login(&mut self, _platform: &str, _alias: &str) -> bool {
        true
    }

    fn publish(&mut self, request: &PublishRequest) -> EngineOutcome {
        match self.call_bridge(request) {
            Ok(value) => {
                let success = value.get("status").and_then(|v| v.as_str()) == Some("success");
                let returncode = value
                    .get("returncode")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(if success { 0 } else { 1 }) as i32;
                let output = value.get("output").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let message = value.get("message").and_then(|v| v.as_str()).unwrap_or("").to_string();
                EngineOutcome {
                    status: if success { "success" } else { "failed" },
                    returncode,
                    output,
                    message,
                }
            }
            Err(err) => EngineOutcome {
                status: "failed",
                returncode: -1,
                output: err,
                message: String::new(),
            },
        }
    }
}

fn append_recovery_events(log: &mut TaskLogWriter, events: &[Value]) -> CoreResult<()> {
    for ev in events {
        let task_id = ev.get("task_id").and_then(|v| v.as_str()).unwrap_or("");
        let kind = ev.get("task_kind").and_then(|v| v.as_str()).unwrap_or("publish");
        let event = ev.get("event").and_then(|v| v.as_str()).unwrap_or("recovery.applied");
        let step_key = ev.get("step_key").and_then(|v| v.as_str());
        let outcome_unknown = ev.get("outcome_unknown").and_then(|v| v.as_bool());
        let data = ev.get("data").cloned();
        log.append(task_id, kind, event, step_key, None, outcome_unknown, data)?;
    }
    Ok(())
}

fn bad_json_error(text: &str, err: &serde_json::Error) -> CoreError {
    CoreError::new(
        "bad_json",
        format!("请求 JSON 解析失败：{err}"),
        if text.is_empty() { "" } else { "请检查请求载荷。" },
    )
}

fn run_host_publish(
    env: &mut JNIEnv,
    data_dir: &Path,
    payload: &Value,
    bridge_obj: &JObject,
    retry_task_id: Option<&str>,
) -> CoreResult<Value> {
    if bridge_obj.is_null() {
        return Err(CoreError::new(
            "publish_bridge_missing",
            "未提供发布适配器回调。",
            "请在组合根中注册 PublishEngineBridge 后再调用。",
        ));
    }
    let bridge = env
        .new_global_ref(bridge_obj)
        .map_err(|e| CoreError::internal(format!("bridge ref failed: {e}")))?;
    let mut state = storage::load_state(data_dir);
    let mut recovery_events: Vec<Value> = Vec::new();
    storage::recover_state(&mut state, &mut recovery_events);
    let mut log = TaskLogWriter::open(data_dir)?;
    append_recovery_events(&mut log, &recovery_events)?;

    let retrying = retry_task_id.is_some();
    let now_text = payload.get("now").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let now_arg = if now_text.is_empty() { String::new() } else { now_text.clone() };
    let tz_opt = payload.get("tz_offset_minutes").and_then(|v| v.as_i64());
    let decision_opt = payload
        .get("rate_limit_decision")
        .and_then(|v| v.as_str())
        .filter(|s| !s.trim().is_empty())
        .map(|text| {
            publish::RateLimitDecision::parse(text).ok_or_else(|| {
                CoreError::validation_hint(format!("未知的频率保护决策：{text}"), "决策只能是 reject / override / wait。")
            })
        })
        .transpose()?;
    let decision_source = payload.get("rate_limit_source").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let decision_reason = payload.get("rate_limit_reason").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    // Issue #25: a payload carrying `task_id` runs an already-created task
    // (e.g. a scheduled publish due now) instead of creating a new one.
    let existing_task = payload
        .get("task_id")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let task_id = if let Some(existing) = existing_task {
        existing
    } else if let Some(existing) = retry_task_id {
        existing.to_string()
    } else {
        let platform = payload.get("platform").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let alias = payload.get("alias").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if platform.is_empty() || alias.is_empty() {
            return Err(CoreError::validation_hint("缺少参数：platform / alias", "请指定平台与账号别名。"));
        }
        let account = state
            .get("accounts")
            .and_then(|v| v.as_array())
            .and_then(|arr| {
                arr.iter().find(|a| {
                    a.get("platform").and_then(|v| v.as_str()) == Some(platform.as_str())
                        && a.get("alias").and_then(|v| v.as_str()) == Some(alias.as_str())
                })
            })
            .cloned()
            .ok_or_else(|| {
                CoreError::new(
                    "publish_account_missing",
                    "还没有可用的发布账号。",
                    "请先完成抖音扫码登录，再发起发布。",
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
        let task = publish::create_publish_task(&mut state, &task_payload, &settings_value, &now_arg)?;
        let task_id = task.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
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
                "host": "android-jni",
                "schedule": task.get("schedule").cloned().unwrap_or(Value::Null),
            })),
        )?;
        task_id
    };

    if retrying {
        publish::retry_publish_task(&mut state, &mut log, &task_id)?;
    }
    let mut engine = JavaPublishEngine { env, bridge };
    let started = Instant::now();
    let options = publish::PublishRunOptions {
        now: now_text.clone(),
        tz_offset_minutes: tz_opt,
        decision: decision_opt,
        source: decision_source.clone(),
        reason: decision_reason.clone(),
        settings: None,
    };
    // Persist state before the platform call (and after it settles): a
    // force-stop while publishing recovers to outcome_unknown instead of
    // looking like a never-started `pending` receipt.
    let mut persist = |value: &Value| storage::save_state(data_dir, value);
    let finished = publish::run_publish_task_with_persist_and_options(
        &mut state,
        &mut log,
        &task_id,
        &mut engine,
        &mut persist,
        &options,
    )?;
    let publish_ms = started.elapsed().as_millis() as i64;
    storage::save_state(data_dir, &state)?;

    let receipt_raw = finished
        .get("items")
        .and_then(|v| v.as_array())
        .and_then(|a| a.first())
        .cloned()
        .unwrap_or(Value::Null);
    let receipt = if receipt_raw.is_null() { Value::Null } else { platforms::receipt_view(&receipt_raw)? };
    let account_id = receipt_raw.get("account_id").and_then(|v| v.as_str()).unwrap_or("");
    let account = state
        .get("accounts")
        .and_then(|v| v.as_array())
        .and_then(|arr| {
            arr.iter()
                .find(|a| a.get("id").and_then(|v| v.as_str()) == Some(account_id))
                .cloned()
        })
        .unwrap_or(Value::Null);
    Ok(json!({
        "task_id": task_id,
        "task": finished,
        "receipt": receipt,
        "account": account,
        "timings": {"publish_ms": publish_ms},
    }))
}

/// Record a host adapter's login / session check verdict on the account and
/// persist `state.json` (status ∈ valid / expired / error / unknown).
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_publishRecordAccount(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    platform: JString,
    alias: JString,
    status: JString,
    message: JString,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let platform_text = read_jstring(&mut env, &platform);
    let alias_text = read_jstring(&mut env, &alias);
    let status_text = read_jstring(&mut env, &status);
    let message_text = read_jstring(&mut env, &message);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let dir = Path::new(&data);
        let mut state = storage::load_state(dir);
        let account = publish::record_account_status(
            &mut state,
            &platform_text,
            &alias_text,
            &status_text,
            &message_text,
        )?;
        std::fs::create_dir_all(dir)?;
        storage::save_state(dir, &state)?;
        Ok(json!({"account": account}))
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Merge a settings patch into the persisted state settings (e.g. adjust
/// `min_interval_minutes` / `max_per_account_per_day`).
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_publishUpdateSettings(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    patch: JString,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let patch_text = read_jstring(&mut env, &patch);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let dir = Path::new(&data);
        let mut state = storage::load_state(dir);
        let current_raw = state.get("settings").cloned().unwrap_or_else(|| json!({}));
        let has_settings = current_raw.as_object().map(|o| !o.is_empty()).unwrap_or(false);
        let current = if has_settings {
            settings::load_from_text(Some(&current_raw.to_string()))
        } else {
            settings::defaults()
        };
        let patch_value: Value = serde_json::from_str(&patch_text)
            .map_err(|e| bad_json_error(&patch_text, &e))?;
        let updated = settings::update(&current, &patch_value);
        if let Some(obj) = state.as_object_mut() {
            obj.insert("settings".to_string(), updated.clone());
        }
        std::fs::create_dir_all(dir)?;
        storage::save_state(dir, &state)?;
        Ok(json!({"settings": updated}))
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Create a publish task, run it through the shared receipt state machine and
/// the host adapter (via `bridge.publish(requestJson)`), persist state + log.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_publishRunTask(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    payload: JString,
    bridge: JObject,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let payload_text = read_jstring(&mut env, &payload);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let payload_value: Value = serde_json::from_str(&payload_text)
            .map_err(|e| bad_json_error(&payload_text, &e))?;
        run_host_publish(&mut env, Path::new(&data), &payload_value, &bridge, None)
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Retry failed/blocked/cancelled receipts of a publish task through the host adapter.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_publishRetryTask(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    task_id: JString,
    bridge: JObject,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let task_id_text = read_jstring(&mut env, &task_id);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        run_host_publish(&mut env, Path::new(&data), &json!({}), &bridge, Some(&task_id_text))
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

// ---------------------------------------------------------------- task host (issue #12)
//
// Foreground-service hosting for long-running render/publish tasks:
//   * mixCreateTask  — create a schema-v1 mix task from a folder of materials
//   * mixRunTask     — run/re-run one mix task (per-step log, progress, cancel)
//   * tasksResume    — recover + resume in-flight tasks from the shared task log
//   * tasksStatus    — read-only overview (resumable list, manual-confirm receipts)

const MIX_FILENAME_DEFAULT: &str = "slice_001.mp4";

/// Create a mix task from `assets_dir` (all videos in it, natural order) in
/// the persisted state + task log. Returns the created task (`status=queued`).
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_mixCreateTask(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    payload: JString,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let payload_text = read_jstring(&mut env, &payload);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let payload_value: Value = serde_json::from_str(&payload_text).map_err(|e| bad_json_error(&payload_text, &e))?;
        let dir = Path::new(&data);
        let output_root = payload_value
            .get("output_root")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .unwrap_or_else(|| dir.join("output").to_string_lossy().to_string());
        let count = payload_value.get("count").and_then(|v| v.as_i64()).unwrap_or(1);
        let aspect = payload_value.get("aspect").and_then(|v| v.as_str()).unwrap_or("9:16").to_string();
        let resolution = payload_value.get("resolution").and_then(|v| v.as_str()).unwrap_or("480p").to_string();
        let transition = payload_value.get("transition").and_then(|v| v.as_str()).unwrap_or("none").to_string();
        let name_prefix = payload_value.get("name_prefix").and_then(|v| v.as_str()).unwrap_or("slice").to_string();
        // Two input shapes (issue #24): an explicit ordered manifest
        // (`materials` = [{role, file}] + optional `bgm`) goes through the same
        // shared-core normalize/plan path as the legacy `assets_dir` folder
        // scan, which stays as the compatibility channel.
        let explicit_manifest = payload_value.get("materials").map(|v| v.is_array()).unwrap_or(false);
        let raw_config = if explicit_manifest {
            let mut cfg = json!({
                "materials": payload_value.get("materials").cloned().unwrap_or_else(|| json!([])),
                "count": count,
                "aspect": aspect,
                "resolution": resolution,
                "transition": transition,
                "transition_duration": if transition == "none" { 0.0 } else { 0.25 },
                "title_mode": "none",
                "name_prefix": name_prefix,
            });
            if let Some(bgm) = payload_value.get("bgm").and_then(|v| v.as_str()) {
                if !bgm.trim().is_empty() {
                    cfg["bgm"] = json!(bgm.trim());
                }
            }
            if let Some(v) = payload_value.get("bgm_volume") {
                cfg["bgm_volume"] = v.clone();
            }
            if let Some(v) = payload_value.get("original_volume") {
                cfg["original_volume"] = v.clone();
            }
            cfg
        } else {
            let assets_dir = payload_value.get("assets_dir").and_then(|v| v.as_str()).unwrap_or("").to_string();
            if assets_dir.trim().is_empty() {
                return Err(CoreError::validation_hint(
                    "缺少 assets_dir 或 materials 参数。",
                    "请提供素材清单（materials）或包含素材视频的文件夹。",
                ));
            }
            json!({
                "bodies_dir": assets_dir,
                "count": count,
                "aspect": aspect,
                "resolution": resolution,
                "transition": transition,
                "transition_duration": if transition == "none" { 0.0 } else { 0.25 },
                "title_mode": "none",
                "name_prefix": name_prefix,
            })
        };
        let contract_plan = planner::contract_plan(&raw_config)?;
        let cfg = planner::normalize_config(&raw_config)?;
        let plan = planner::build_plan(&cfg)?;
        let items_len = plan.get("items").and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0);
        if items_len == 0 {
            return Err(CoreError::internal("计划没有生成任何成片。"));
        }
        let mut state = storage::load_state(dir);
        let mut recovery_events: Vec<Value> = Vec::new();
        storage::recover_state(&mut state, &mut recovery_events);
        let mut log = TaskLogWriter::open(dir)?;
        append_recovery_events(&mut log, &recovery_events)?;
        let mut task_payload = payload_value.clone();
        if let Some(obj) = task_payload.as_object_mut() {
            obj.entry("output_root".to_string()).or_insert_with(|| json!(output_root));
            obj.entry("name".to_string()).or_insert_with(|| json!("Android 前台渲染任务"));
        }
        let task = tasks::create_mix_task_from_plan(&mut state, &task_payload, &plan, &cfg)?;
        let task_id = task.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
        // Record the concrete segment order in the task log so cross-platform
        // checks can compare it against the desktop plan (issue #24).
        let first_item = plan.get("items").and_then(|v| v.as_array()).and_then(|a| a.first()).cloned().unwrap_or(Value::Null);
        let logged_segments: Vec<Value> = first_item
            .get("segments")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .map(|seg| {
                        let file = seg.get("file").and_then(|v| v.as_str()).unwrap_or("");
                        let name = Path::new(file)
                            .file_name()
                            .map(|n| n.to_string_lossy().to_string())
                            .unwrap_or_default();
                        json!({"role": seg.get("role").cloned().unwrap_or(Value::Null), "material": name})
                    })
                    .collect()
            })
            .unwrap_or_default();
        let logged_bgm = first_item
            .get("bgm")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(|p| json!(Path::new(p).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default()))
            .unwrap_or(Value::Null);
        log.append(
            &task_id,
            "mix",
            "task.created",
            None,
            None,
            None,
            Some(json!({
                "config": contract_plan.get("options"),
                "host": "android-jni",
                "source": if explicit_manifest { "manifest" } else { "assets_dir" },
                "count": count,
                "filename": plan.get("items").and_then(|v| v.as_array()).and_then(|a| a.first()).and_then(|i| i.get("filename")).cloned().unwrap_or(json!(MIX_FILENAME_DEFAULT)),
                "segments": logged_segments,
                "bgm": logged_bgm,
            })),
        )?;
        storage::save_state(dir, &state)?;
        Ok(json!({
            "task_id": task_id,
            "task": task,
            "plan": {"items": items_len, "summary": plan.get("summary").cloned().unwrap_or_else(|| json!({}))},
        }))
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Probe one picked media file for the manifest checklist (issue #24):
/// returns `{duration, width, height, has_audio, has_video, fps}`. Video roles
/// use `probe_media` (must contain a video stream); `role == "bgm"` uses
/// `probe_audio` so audio-only files are accepted.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_mediaProbe(
    mut env: JNIEnv,
    _class: JClass,
    ffprobe: JString,
    file_path: JString,
    role: JString,
) -> jstring {
    let ffprobe_text = read_jstring(&mut env, &ffprobe);
    let path_text = read_jstring(&mut env, &file_path);
    let role_text = read_jstring(&mut env, &role);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let media = crate::cli_tools::default_media_tools();
        let info = if role_text == "bgm" {
            media.probe_audio(&ffprobe_text, &path_text)?
        } else {
            media.probe_media(&ffprobe_text, &path_text)?
        };
        Ok(info.to_json())
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Run (or re-run) one mix task through `tasks::run_mix_task`: per-step log,
/// idempotent skip of already-successful items, progress + cooperative cancel.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_mixRunTask(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    task_id: JString,
    ffmpeg: JString,
    ffprobe: JString,
    font: JString,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let task_id_text = read_jstring(&mut env, &task_id);
    let ffmpeg_text = read_jstring(&mut env, &ffmpeg);
    let ffprobe_text = read_jstring(&mut env, &ffprobe);
    let font_text = read_jstring(&mut env, &font);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let dir = Path::new(&data);
        let mut state = storage::load_state(dir);
        let mut log = TaskLogWriter::open(dir)?;
        let media = crate::cli_tools::default_media_tools();
        let font_opt = if font_text.is_empty() { None } else { Some(font_text.as_str()) };
        let started = Instant::now();
        let run = tasks::run_mix_task(dir, &mut state, &mut log, media, &task_id_text, &ffmpeg_text, &ffprobe_text, font_opt)?;
        storage::save_state(dir, &state)?;
        let task = state
            .get("mix_tasks")
            .and_then(|v| v.as_array())
            .and_then(|arr| {
                arr.iter()
                    .find(|t| t.get("id").and_then(|v| v.as_str()) == Some(task_id_text.as_str()))
                    .cloned()
            })
            .unwrap_or(Value::Null);
        Ok(json!({
            "task_id": task_id_text,
            "run": run,
            "task": task,
            "timings": {"mix_ms": started.elapsed().as_millis() as i64},
        }))
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Engine used when a host resumes tasks without an adapter bridge: publish
/// submissions fail with a known error (never marked outcome_unknown).
struct NullPublishEngine;

impl PublishEngine for NullPublishEngine {
    fn login(&mut self, _platform: &str, _alias: &str) -> bool {
        false
    }
    fn publish(&mut self, _request: &PublishRequest) -> EngineOutcome {
        EngineOutcome {
            status: "failed",
            returncode: -1,
            output: "publish_bridge_missing: 未提供发布适配器，无法自动续跑发布任务。".to_string(),
            message: String::new(),
        }
    }
}

fn run_host_resume(env: &mut JNIEnv, data_dir: &Path, payload: &Value, bridge: &JObject) -> CoreResult<Value> {
    let media = crate::cli_tools::default_media_tools();
    let started = Instant::now();
    let mut report = if bridge.is_null() {
        let mut engine = NullPublishEngine;
        tasks::resume_all(data_dir, media, &mut engine, payload)?
    } else {
        let bridge_ref = env
            .new_global_ref(bridge)
            .map_err(|e| CoreError::internal(format!("bridge ref failed: {e}")))?;
        let mut engine = JavaPublishEngine { env, bridge: bridge_ref };
        tasks::resume_all(data_dir, media, &mut engine, payload)?
    };
    if let Some(obj) = report.as_object_mut() {
        obj.insert("timings".to_string(), json!({"resume_ms": started.elapsed().as_millis() as i64}));
    }
    Ok(report)
}

/// Recover persisted tasks after a crash/force-stop and resume them.
/// Payload: `{ffmpeg, ffprobe, font?, only_recovered?}` (defaults to
/// only_recovered=true: only tasks that were in flight are resumed, historical
/// failed tasks are left alone). `bridge` may be null when no publish adapter
/// is available. Returns the `tasks::resume_all` report.
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_tasksResume(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
    payload: JString,
    bridge: JObject,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let payload_text = read_jstring(&mut env, &payload);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let mut payload_value: Value = serde_json::from_str(&payload_text).map_err(|e| bad_json_error(&payload_text, &e))?;
        if let Some(obj) = payload_value.as_object_mut() {
            obj.entry("only_recovered".to_string()).or_insert_with(|| json!(true));
        }
        run_host_resume(&mut env, Path::new(&data), &payload_value, &bridge)
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}

/// Read-only overview of the persisted tasks: statuses, resumable in-flight
/// tasks and receipts awaiting manual confirmation (outcome_unknown).
#[no_mangle]
pub extern "system" fn Java_com_mixfleet_probe_CoreBridge_tasksStatus(
    mut env: JNIEnv,
    _class: JClass,
    data_dir: JString,
) -> jstring {
    let data = read_jstring(&mut env, &data_dir);
    let result = catch_unwind(AssertUnwindSafe(|| -> CoreResult<Value> {
        let dir = Path::new(&data);
        let state = storage::load_state(dir);
        let mut overview = tasks::workflow_overview(&state);
        if let Some(obj) = overview.as_object_mut() {
            obj.insert("state_path".to_string(), json!(dir.join(storage::STATE_FILE).to_string_lossy()));
            obj.insert("task_log_path".to_string(), json!(dir.join(storage::TASK_LOG_FILE).to_string_lossy()));
        }
        Ok(overview)
    }));
    let value = match result {
        Ok(Ok(value)) => envelope(Ok(value)),
        Ok(Err(err)) => envelope(Err(err)),
        Err(panic) => panic_to_envelope(panic),
    };
    new_jstring(&mut env, &value.to_string())
}
