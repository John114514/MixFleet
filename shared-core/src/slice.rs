//! Contract vertical slice: import one local material → mix one output via the
//! FFmpeg adapter → publish through the port to a fake engine → receipt.
//! The same function serves the desktop FFI shell and the Android JNI shell.

use crate::error::{CoreError, CoreResult};
use crate::platforms::{self, py_text};
use crate::planner;
use crate::ports::{self, MediaTools};
use crate::publish::{self, FakePublishEngine};
use crate::render;
use crate::states;
use crate::storage::{self, TaskLogWriter};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;

fn text_param(payload: &Value, key: &str, default: &str) -> String {
    match payload.get(key) {
        None | Some(Value::Null) => default.to_string(),
        Some(v) => py_text(Some(v)),
    }
}

fn copy_import(source: &Path, library_dir: &Path) -> CoreResult<PathBuf> {
    fs::create_dir_all(library_dir)?;
    let ext = source
        .extension()
        .map(|e| format!(".{}", e.to_string_lossy()))
        .unwrap_or_else(|| ".mp4".to_string());
    let target = library_dir.join(format!("imported_001{ext}"));
    if source != target {
        fs::copy(source, &target)?;
    }
    Ok(target)
}

/// Find the first media file to import: either an explicit file or the first
/// video in a folder (natural sort, same rule as the planner).
fn resolve_source(assets_dir: &str, explicit_material: Option<&str>) -> CoreResult<PathBuf> {
    let path = Path::new(assets_dir);
    if path.is_file() {
        return Ok(path.to_path_buf());
    }
    if !path.is_dir() {
        return Err(CoreError::validation_hint(
            format!("素材路径不存在：{assets_dir}"),
            "请检查素材文件或文件夹是否填写正确。",
        ));
    }
    if let Some(name) = explicit_material.filter(|s| !s.is_empty()) {
        let candidate = path.join(name);
        if candidate.is_file() {
            return Ok(candidate);
        }
    }
    let files = planner::list_media_files(assets_dir, planner::VIDEO_EXTS)?;
    files.into_iter().next().ok_or_else(|| {
        CoreError::validation_hint(
            "素材文件夹里没有找到视频文件。",
            "请选择包含 mp4/mov 等视频文件的素材文件夹。",
        )
    })
}

/// Thin vertical slice with the host's FFmpeg CLI adapter (first-party shells).
#[cfg(feature = "cli-tools")]
pub fn run_vertical_slice(payload: &Value) -> CoreResult<Value> {
    run_vertical_slice_with(payload, crate::cli_tools::default_media_tools())
}

/// Vertical slice over an injected `MediaTools` port (deterministic tests and
/// hosts with their own renderers).
pub fn run_vertical_slice_with(payload: &Value, media: &dyn MediaTools) -> CoreResult<Value> {
    let total_started = Instant::now();
    let assets_dir = text_param(payload, "assets_dir", "");
    if assets_dir.trim().is_empty() {
        return Err(CoreError::validation_hint("缺少 assets_dir 参数。", "请指定包含 1 段视频素材的文件夹。"));
    }
    let data_dir = PathBuf::from(text_param(payload, "data_dir", "slice-data"));
    let output_dir = PathBuf::from(text_param(payload, "output_dir", "slice-output"));
    let ffmpeg = text_param(payload, "ffmpeg", "ffmpeg");
    let ffprobe = text_param(payload, "ffprobe", "ffprobe");
    let font = match payload.get("font") {
        Some(Value::String(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    };
    let platform = text_param(payload, "platform", "douyin");
    let alias = text_param(payload, "alias", "主号");
    let title = text_param(payload, "title", "竖切标题");
    let desc = text_param(payload, "desc", "");
    let tags = payload.get("tags").cloned().unwrap_or_else(|| json!("#测试"));
    let aspect = text_param(payload, "aspect", "9:16");
    let resolution = text_param(payload, "resolution", "480p");
    let transition = text_param(payload, "transition", "none");
    let backend = text_param(payload, "backend", "desktop");
    let explicit_material = text_param(payload, "material", "");
    let explicit_material = if explicit_material.is_empty() { None } else { Some(explicit_material.as_str()) };
    fs::create_dir_all(&data_dir)?;
    fs::create_dir_all(&output_dir)?;

    // ---------------------------------------------------------------- 1. import
    let import_started = Instant::now();
    let source = resolve_source(&assets_dir, explicit_material)?;
    let library_dir = data_dir.join("library");
    let imported = copy_import(&source, &library_dir)?;
    let source_probe = media.probe_media(&ffprobe, &imported.to_string_lossy())?;
    let import_ms = import_started.elapsed().as_millis();

    // ------------------------------------------------------------------ 2. plan
    let plan_started = Instant::now();
    let raw_config = json!({
        "bodies_dir": library_dir.to_string_lossy(),
        "count": 1,
        "aspect": aspect,
        "resolution": resolution,
        "transition": transition,
        "transition_duration": if transition == "none" { 0.0 } else { 0.25 },
        "title_mode": "none",
        "name_prefix": "slice",
    });
    let contract_plan = planner::contract_plan(&raw_config)?;
    let cfg = planner::normalize_config(&raw_config)?;
    let plan = planner::build_plan(&cfg)?;
    let item = plan
        .get("items")
        .and_then(|v| v.as_array())
        .and_then(|arr| arr.first())
        .cloned()
        .ok_or_else(|| CoreError::internal("计划没有生成任何成片。"))?;
    let plan_ms = plan_started.elapsed().as_millis();

    // ------------------------------------------------------------------ 3. state + logs
    let mut state = storage::load_state(&data_dir);
    let mut recovery_events: Vec<Value> = Vec::new();
    storage::recover_state(&mut state, &mut recovery_events);
    let mut log = TaskLogWriter::open(&data_dir)?;
    let mut events: Vec<Value> = Vec::new();
    let mut push_event = |log: &mut TaskLogWriter,
                          events: &mut Vec<Value>,
                          task_id: &str,
                          kind: &str,
                          event: &str,
                          step_key: Option<&str>,
                          attempt: Option<u64>,
                          outcome_unknown: Option<bool>,
                          data: Option<Value>|
     -> CoreResult<()> {
        let value = log.append(task_id, kind, event, step_key, attempt, outcome_unknown, data)?;
        events.push(value);
        Ok(())
    };
    for ev in &recovery_events {
        events.push(ev.clone());
    }

    // --------------------------------------------------------- 4. mix task + render
    let mix_task_index = state
        .get("mix_tasks")
        .and_then(|v| v.as_array())
        .map(|a| a.len())
        .unwrap_or(0);
    let mix_task_id = format!("mix_{:04}", mix_task_index + 1);
    let mix_filename = item.get("filename").and_then(|v| v.as_str()).unwrap_or("slice_001.mp4").to_string();
    let mix_output_dir = output_dir.join(&mix_task_id);
    fs::create_dir_all(&mix_output_dir)?;
    let output_path = mix_output_dir.join(&mix_filename);

    push_event(&mut log, &mut events, &mix_task_id, "mix", "task.created", None, None, None, Some(json!({"config": contract_plan.get("options")})))?;
    push_event(&mut log, &mut events, &mix_task_id, "mix", "task.started", None, None, None, None)?;

    let render_step_key = states::render_step_key(&mix_task_id, 1);
    push_event(
        &mut log,
        &mut events,
        &mix_task_id,
        "mix",
        "step.started",
        Some(&render_step_key),
        Some(1),
        None,
        Some(json!({"step_type": "render", "filename": mix_filename})),
    )?;

    let render_started = Instant::now();
    // Reset cooperative progress/cancel state for this render.
    ports::RENDER_PROGRESS_BPS.store(0, std::sync::atomic::Ordering::Relaxed);
    ports::RENDER_CANCEL.store(false, std::sync::atomic::Ordering::Release);
    let probes_json = vec![json!({
        "duration": source_probe.duration,
        "width": source_probe.width,
        "height": source_probe.height,
        "has_audio": source_probe.has_audio,
    })];
    let rendered = render::build_render_spec(
        &ffmpeg,
        &output_path.to_string_lossy(),
        Some(mix_output_dir.as_path()),
        &cfg,
        &item,
        &probes_json,
        font.as_deref(),
    )?;
    let render_outcome = media.run_ffmpeg_controlled(
        &rendered.args,
        rendered.expected_duration,
        &ports::RENDER_PROGRESS_BPS,
        &ports::RENDER_CANCEL,
    )?;
    if ports::RENDER_CANCEL.load(std::sync::atomic::Ordering::Acquire) {
        // Host-visible progress resets after a cancelled render.
        ports::RENDER_PROGRESS_BPS.store(0, std::sync::atomic::Ordering::Relaxed);
        push_event(
            &mut log,
            &mut events,
            &mix_task_id,
            "mix",
            "step.cancelled",
            Some(&render_step_key),
            Some(1),
            Some(false),
            Some(json!({"step_type": "render", "cancelled": true, "filename": mix_filename})),
        )?;
        push_event(&mut log, &mut events, &mix_task_id, "mix", "task.cancelled", None, None, None, Some(json!({"filename": mix_filename})))?;
        storage::save_state(&data_dir, &state)?;
        return Err(CoreError::new(
            "render_cancelled",
            "渲染已被用户取消，未生成成片。",
            "任务日志已保留取消事件，可重新发起渲染。",
        ));
    }
    if render_outcome.returncode != 0 || !output_path.is_file() {
        let hint = if render_outcome.stderr_tail.is_empty() {
            "请检查 FFmpeg 路径与素材是否可读。".to_string()
        } else {
            format!("FFmpeg 输出：{}", render_outcome.stderr_tail)
        };
        push_event(
            &mut log,
            &mut events,
            &mix_task_id,
            "mix",
            "step.failed",
            Some(&render_step_key),
            Some(1),
            Some(false),
            Some(json!({"returncode": render_outcome.returncode})),
        )?;
        return Err(CoreError::render(
            format!("FFmpeg 渲染失败（退出码 {}）。", render_outcome.returncode),
            hint,
        ));
    }
    let output_probe = media.probe_media(&ffprobe, &output_path.to_string_lossy())?;
    let output_size = fs::metadata(&output_path).map(|m| m.len() as i64).unwrap_or(0);
    let render_ms = render_started.elapsed().as_millis();
    push_event(
        &mut log,
        &mut events,
        &mix_task_id,
        "mix",
        "step.succeeded",
        Some(&render_step_key),
        Some(1),
        Some(false),
        Some(json!({"filename": mix_filename, "render_ms": render_outcome.millis})),
    )?;
    push_event(&mut log, &mut events, &mix_task_id, "mix", "task.completed", None, None, None, None)?;

    // Materialize mix task in state.v1 shape.
    {
        let mix_item = json!({
            "index": 1,
            "filename": mix_filename,
            "title": item.get("title").cloned().unwrap_or(json!("")),
            "segments": [{"role": "body", "file": imported.to_string_lossy()}],
            "variant": {"mirror": false, "color": false, "speed": 1.0},
            "bgm": null,
            "combo_index": 0,
            "cycle": 0,
            "status": "success",
            "progress": 1.0,
            "error": "",
            "hint": "",
            "output_path": output_path.to_string_lossy(),
            "duration": output_probe.duration,
            "width": output_probe.width,
            "height": output_probe.height,
            "has_audio": output_probe.has_audio,
            "size": output_size,
            "started_at": storage::iso_now(),
            "finished_at": storage::iso_now(),
            "attempts": 1,
        });
        let mix_task = json!({
            "id": mix_task_id,
            "name": "竖切原型",
            "created_at": storage::iso_now(),
            "started_at": storage::iso_now(),
            "finished_at": storage::iso_now(),
            "status": "completed",
            "progress": 1.0,
            "config": cfg,
            "summary": plan.get("summary").cloned().unwrap_or_else(|| json!({})),
            "output_dir": mix_output_dir.to_string_lossy(),
            "items": [mix_item],
        });
        if let Some(tasks) = state.get_mut("mix_tasks").and_then(|v| v.as_array_mut()) {
            tasks.push(mix_task);
        }
    }

    // ---------------------------------------------------------------- 5. publish
    let publish_started = Instant::now();
    let settings = storage::load_state(&data_dir)
        .get("settings")
        .cloned()
        .unwrap_or_else(|| json!({}));
    let settings = crate::settings::load_from_text(Some(&settings.to_string()));
    let account = match publish::add_account(&mut state, &platform, &alias) {
        Ok(account) => account,
        Err(err) if err.message.contains("已存在别名") => state
            .get("accounts")
            .and_then(|v| v.as_array())
            .and_then(|arr| {
                arr.iter().find(|a| {
                    a.get("platform").and_then(|v| v.as_str()) == Some(platform.as_str())
                        && a.get("alias").and_then(|v| v.as_str()) == Some(alias.as_str())
                })
            })
            .cloned()
            .ok_or(err)?,
        Err(err) => return Err(err),
    };
    let account_id = account.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    publish::start_login(&mut state, &account_id)?;

    let publish_payload = json!({
        "video_task_id": mix_task_id,
        "video_index": 1,
        "video_path": output_path.to_string_lossy(),
        "targets": [{"platform": platform, "account_id": account_id}],
        "title": title,
        "desc": desc,
        "tags": tags,
        "schedule": "",
    });
    let publish_task = publish::create_publish_task(&mut state, &publish_payload, &settings, "")?;
    let publish_task_id = publish_task.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    push_event(
        &mut log,
        &mut events,
        &publish_task_id,
        "publish",
        "task.created",
        None,
        None,
        None,
        Some(json!({"video_task_id": mix_task_id, "platform": platform, "account_id": account_id})),
    )?;
    let mut engine = FakePublishEngine::default();
    let finished_task = publish::run_publish_task(&mut state, &mut log, &publish_task_id, &mut engine)?;
    let receipt_raw = finished_task
        .get("items")
        .and_then(|v| v.as_array())
        .and_then(|a| a.first())
        .cloned()
        .ok_or_else(|| CoreError::internal("发布任务没有生成回执。"))?;
    let receipt = platforms::receipt_view(&receipt_raw)?;
    let publish_ms = publish_started.elapsed().as_millis();
    // The log writer already emitted step/task events inside run_publish_task;
    // read the tail of the log file for the response so all events are visible.
    let task_log_text = fs::read_to_string(data_dir.join(storage::TASK_LOG_FILE)).unwrap_or_default();
    let task_log_events: Vec<Value> = task_log_text
        .lines()
        .filter(|line| !line.trim().is_empty())
        .filter_map(|line| serde_json::from_str::<Value>(line).ok())
        .collect();

    storage::save_state(&data_dir, &state)?;
    let total_ms = total_started.elapsed().as_millis();
    let contract_render = render::render_spec_contract(&json!({
        "config": cfg,
        "item": {
            "index": 1,
            "filename": mix_filename,
            "title": "",
            "segments": [{"role": "body", "material": "body.mp4"}],
            "variant": {"mirror": false, "color": false, "speed": 1.0},
            "bgm": null,
        },
        "probes": probes_json,
    }))?;

    Ok(json!({
        "slice": "import->mix-1->publish-receipt",
        "backend": backend,
        "contracts": {
            "plan": contract_plan,
            "render_spec": contract_render,
        },
        "import": {
            "source": source.to_string_lossy(),
            "imported": imported.to_string_lossy(),
            "probe": source_probe.to_json(),
        },
        "render": {
            "args_count": rendered.args.len(),
            "expected_duration": super::round3(rendered.expected_duration),
            "filter_complex_chars": rendered.filter_complex.len(),
            "ffmpeg_exit": render_outcome.returncode,
            "output": {
                "path": output_path.to_string_lossy(),
                "exists": output_path.is_file(),
                "size": output_size,
                "probe": output_probe.to_json(),
            },
        },
        "publish": {
            "publish_task_id": publish_task_id,
            "engine": "fake",
            "receipt": receipt,
        },
        "state": {
            "mix_task_id": mix_task_id,
            "publish_task_id": publish_task_id,
            "schema_version": 1,
            "state_path": data_dir.join(storage::STATE_FILE).to_string_lossy(),
            "task_log_path": data_dir.join(storage::TASK_LOG_FILE).to_string_lossy(),
            "task_log_events": task_log_events.len(),
        },
        "task_log": task_log_events,
        "timings": {
            "import_ms": import_ms,
            "plan_ms": plan_ms,
            "render_ms": render_ms,
            "ffmpeg_ms": render_outcome.millis,
            "publish_ms": publish_ms,
            "total_ms": total_ms,
            "material_seconds": source_probe.duration,
            "render_ms_per_minute_material": if source_probe.duration > 0.0 {
                json!((render_outcome.millis as f64) * 60.0 / source_probe.duration)
            } else {
                Value::Null
            },
        },
    }))
}
