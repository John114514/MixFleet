//! Fault-injection tests for the v1 task runner: force-stop mid-render and
//! mid-publish, restart, resume — with the guarantees that no task is lost,
//! completed steps are never repeated, and the publish engine is invoked at
//! most once per receipt.

use mixfleet_core::ports::{FakeMediaTools, MediaTools};
use mixfleet_core::publish::{self, EngineOutcome, PublishEngine, PublishRequest};
use mixfleet_core::storage::{self, TaskLogWriter};

use mixfleet_core::tasks;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static COUNTER: AtomicU64 = AtomicU64::new(0);

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(tag: &str) -> Self {
        let n = COUNTER.fetch_add(1, Ordering::SeqCst);
        let path = std::env::temp_dir().join(format!("mixfleet_fault_{tag}_{}_{}", std::process::id(), n));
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

/// Engine that records every publish call (never fails).
struct CountingEngine {
    calls: Vec<PublishRequest>,
}

impl Default for CountingEngine {
    fn default() -> Self {
        Self { calls: Vec::new() }
    }
}

impl PublishEngine for CountingEngine {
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

fn media_probe(path: &str, duration: f64) -> Value {
    json!({"path": path, "duration": duration, "width": 320, "height": 240, "has_audio": true})
}

/// Craft a v1 state with one queued mix task of `item_statuses` items and one
/// queued publish task with `receipt_statuses` receipts.
fn craft_state(
    data_dir: &Path,
    item_statuses: &[&str],
    receipt_statuses: &[&str],
) -> (Vec<String>, Vec<String>, Value) {
    let bodies_dir = data_dir.join("bodies");
    fs::create_dir_all(&bodies_dir).unwrap();
    let output_dir = data_dir.join("output").join("mix_0001");
    fs::create_dir_all(&output_dir).unwrap();

    let config = json!({
        "hooks_dir": "",
        "bodies_dir": bodies_dir.to_string_lossy(),
        "endings_dir": "",
        "count": item_statuses.len(),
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
    });

    let mut items = Vec::new();
    let mut segment_files = Vec::new();
    let mut output_files = Vec::new();
    for (i, status) in item_statuses.iter().enumerate() {
        let segment = bodies_dir.join(format!("body_{}.mp4", i + 1)).to_string_lossy().to_string();
        let output = output_dir.join(format!("mix_{:03}.mp4", i + 1)).to_string_lossy().to_string();
        segment_files.push(segment.clone());
        output_files.push(output.clone());
        let (finished, duration, size) = if *status == "success" {
            // Materialize a real output file so the idempotent skip applies.
            fs::write(&output, b"prev-output").unwrap();
            (
                json!("2026-12-22T10:00:00Z"),
                json!(3.2),
                json!(fs::metadata(&output).unwrap().len() as i64),
            )
        } else {
            (Value::Null, Value::Null, Value::Null)
        };
        items.push(json!({
            "index": i + 1,
            "filename": format!("mix_{:03}.mp4", i + 1),
            "title": "",
            "segments": [{"role": "body", "file": segment}],
            "variant": {"mirror": false, "color": false, "speed": 1.0},
            "bgm": Value::Null,
            "combo_index": 0,
            "cycle": 0,
            "status": status,
            "progress": if *status == "success" { json!(1.0) } else { json!(0.0) },
            "error": "",
            "hint": "",
            "output_path": output,
            "duration": duration,
            "width": if *status == "success" { json!(480) } else { Value::Null },
            "height": if *status == "success" { json!(854) } else { Value::Null },
            "has_audio": if *status == "success" { json!(true) } else { Value::Null },
            "size": size,
            "started_at": Value::Null,
            "finished_at": finished,
            "attempts": if *status == "success" { json!(1) } else { json!(0) },
        }));
    }

    let mix_task = json!({
        "id": "mix_0001",
        "name": "故障注入任务",
        "created_at": "2026-12-22T10:00:00Z",
        "started_at": Value::Null,
        "finished_at": Value::Null,
        "status": "queued",
        "progress": 0.0,
        "config": config,
        "summary": {"count": item_statuses.len()},
        "output_dir": output_dir.to_string_lossy(),
        "items": items,
    });

    let mut receipts = Vec::new();
    for (i, status) in receipt_statuses.iter().enumerate() {
        receipts.push(json!({
            "id": format!("rcpt_{:03}", i + 1),
            "platform": "douyin",
            "platform_name": "抖音",
            "account_id": "acc_0001",
            "alias": "主号",
            "status": status,
            "message": "",
            "hint": "",
            "schedule": "",
            "returncode": Value::Null,
            "outcome_unknown": false,
            "attempts": [],
            "started_at": Value::Null,
            "finished_at": Value::Null,
        }));
    }
    let publish_task = json!({
        "id": "pub_0001",
        "kind": "publish",
        "created_at": "2026-12-22T10:00:00Z",
        "started_at": Value::Null,
        "finished_at": Value::Null,
        "status": "queued",
        "video_task_id": "mix_0001",
        "video_index": 1,
        "video_path": output_files[0].clone(),
        "video_name": "mix_001.mp4",
        "title": "测试标题",
        "desc": "",
        "tags": ["#测试"],
        "schedule": "",
        "items": receipts,
    });
    let account = json!({
        "id": "acc_0001",
        "platform": "douyin",
        "alias": "主号",
        "status": "valid",
        "status_message": "",
        "last_checked": Value::Null,
        "created_at": "2026-12-22T10:00:00Z",
    });
    let publish_tasks = if receipts.is_empty() {
        json!([])
    } else {
        json!([publish_task])
    };
    let state = json!({
        "schema_version": 1,
        "saved_at": "2026-12-22T10:00:00Z",
        "mix_tasks": [mix_task],
        "publish_tasks": publish_tasks,
        "accounts": [account],
        "templates": [],
        "previews": [],
    });
    storage::save_state(data_dir, &state).unwrap();
    (segment_files, output_files, state)
}

fn fake_media(segment_files: &[String], output_files: &[String]) -> FakeMediaTools {
    let mut media = FakeMediaTools::default();
    for file in segment_files {
        let info = mixfleet_core::ports::ProbeInfo {
            duration: 3.2,
            width: 320,
            height: 240,
            has_audio: true,
            has_video: true,
            fps: 25.0,
        };
        media.probes.insert(file.clone(), info);
    }
    for file in output_files {
        let info = mixfleet_core::ports::ProbeInfo {
            duration: 3.2,
            width: 480,
            height: 854,
            has_audio: true,
            has_video: true,
            fps: 30.0,
        };
        media.probes.insert(file.clone(), info);
    }
    media
}

fn read_state(data_dir: &Path) -> Value {
    serde_json::from_str(&fs::read_to_string(data_dir.join(storage::STATE_FILE)).unwrap()).unwrap()
}

fn log_lines(data_dir: &Path) -> Vec<Value> {
    fs::read_to_string(data_dir.join(storage::TASK_LOG_FILE))
        .unwrap_or_default()
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str::<Value>(l).unwrap())
        .collect()
}

fn resume_payload() -> Value {
    json!({"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"})
}

// ---------------------------------------------------------------------------

/// Force-stop mid-render: item 1 dies (kill-like failure), item 2 was already
/// done, item 3 pending. After restart+resume the failed item is re-rendered
/// exactly once, the completed item is skipped, the pending item runs, and the
/// task reaches a terminal state with a persistent task log.
#[test]
fn force_stop_mid_render_resumes_without_repeating_done_items() {
    let tmp = TempDir::new("render");
    let (segments, outputs, _state) = craft_state(tmp.path(), &["pending", "success", "pending"], &[]);

    // First run: the very first render is killed (force-stop simulation).
    let media = fake_media(&segments, &outputs);
    media.fail_next.set(true);
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = read_state(tmp.path());
    let result = tasks::run_mix_task(tmp.path(), &mut state, &mut log, &media, "mix_0001", "ffmpeg", "ffprobe", None).unwrap();
    assert_eq!(result["status"], "partial", "1 done + 1 failed + 1 pending");
    assert_eq!(media.render_call_count(), 2, "item 1 was killed, then the runner continued with item 3");
    drop(log);
    drop(state);

    // Simulated restart: everything lives in state.json + task-log.v1.jsonl.
    let disk = read_state(tmp.path());
    assert_eq!(disk["mix_tasks"][0]["items"][0]["status"], "failed");
    assert_eq!(disk["mix_tasks"][0]["items"][0]["attempts"], 1);
    assert_eq!(disk["mix_tasks"][0]["items"][1]["status"], "success");
    assert_eq!(disk["mix_tasks"][0]["status"], "partial");

    // Resume with a healthy renderer.
    let media2 = fake_media(&segments, &outputs);
    let mut engine = CountingEngine::default();
    let report = tasks::resume_all(tmp.path(), &media2, &mut engine, &resume_payload()).unwrap();
    assert_eq!(engine.calls.len(), 0, "no publish task existed");

    let resumed = read_state(tmp.path());
    assert_eq!(resumed["mix_tasks"][0]["status"], "completed");
    assert_eq!(resumed["mix_tasks"][0]["items"][0]["status"], "success");
    assert_eq!(resumed["mix_tasks"][0]["items"][1]["status"], "success");
    assert_eq!(resumed["mix_tasks"][0]["items"][2]["status"], "success");
    // item1 re-rendered once (attempt 2), item2 skipped (still attempt 1), item3 rendered once.
    assert_eq!(resumed["mix_tasks"][0]["items"][0]["attempts"], 2);
    assert_eq!(resumed["mix_tasks"][0]["items"][1]["attempts"], 1);
    assert_eq!(resumed["mix_tasks"][0]["items"][2]["attempts"], 1);
    assert_eq!(media2.render_call_count(), 1, "only the failed item 1 re-renders; item 2 and item 3 must NOT repeat");
    let summary = &report["resumed"]["mix_tasks"][0];
    assert_eq!(summary["status"], "completed");

    // Task log shows the full history: failed attempt then two successes.
    let events = log_lines(tmp.path());
    let failed = events.iter().filter(|e| e["event"] == "step.failed").count();
    let succeeded = events.iter().filter(|e| e["event"] == "step.succeeded").count();
    assert_eq!(failed, 1);
    assert_eq!(succeeded, 2);
    assert!(events.iter().any(|e| e["event"] == "task.completed"));
}

/// Force-stop mid-publish: receipt 1 already succeeded, receipt 2 was killed
/// between step.started and the engine returning. On restart the unknown
/// outcome is NEVER auto-retried (engine must not be called again); it waits
/// for manual confirmation, and an explicit retry then publishes it exactly
/// once.
#[test]
fn force_stop_mid_publish_never_republishes_unknown_outcome() {
    let tmp = TempDir::new("publish");
    let (segments, outputs, _state) = craft_state(tmp.path(), &["success"], &["success", "pending"]);

    // Before the "crash": receipt 1 is success in persisted state.
    let mut state = read_state(tmp.path());
    state["publish_tasks"][0]["items"][0]["status"] = json!("success");
    state["publish_tasks"][0]["items"][0]["returncode"] = json!(0);
    // Receipt 2 was killed mid-flight: running receipt + running attempt on disk.
    state["publish_tasks"][0]["items"][1]["status"] = json!("running");
    state["publish_tasks"][0]["items"][1]["attempts"] = json!([
        {"started_at": "2026-12-22T10:00:05Z", "finished_at": Value::Null, "status": "running", "returncode": Value::Null, "message": "正在提交到平台，请稍候……"}
    ]);
    state["publish_tasks"][0]["status"] = json!("running");
    storage::save_state(tmp.path(), &state).unwrap();
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    log.append("pub_0001", "publish", "step.started", Some("pub_0001:rcpt_002"), Some(1), None, Some(json!({}))).unwrap();
    drop(log);
    drop(state);

    // Restart + resume with a fresh engine: the unknown receipt must NOT be republished.
    let media = fake_media(&segments, &outputs);
    let mut engine = CountingEngine::default();
    let report = tasks::resume_all(tmp.path(), &media, &mut engine, &resume_payload()).unwrap();
    assert_eq!(
        engine.calls.len(),
        0,
        "unknown-outcome receipt must never be auto-retried"
    );

    let resumed = read_state(tmp.path());
    let rcpt1 = &resumed["publish_tasks"][0]["items"][0];
    let rcpt2 = &resumed["publish_tasks"][0]["items"][1];
    assert_eq!(rcpt1["status"], "success", "already-success receipt untouched");
    assert_eq!(rcpt2["status"], "failed");
    assert_eq!(rcpt2["outcome_unknown"], true);
    assert_eq!(
        resumed["publish_tasks"][0]["status"],
        "partial",
        "task reaches a terminal state (partial) with a manually-confirmable receipt"
    );
    let manual = report["manual_confirm"].as_array().unwrap();
    assert!(manual.contains(&json!("pub_0001:rcpt_002")), "manual confirm list: {manual:?}");

    // Explicit user confirmation → retry → published exactly once.
    let mut log2 = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state2 = resumed.clone();
    publish::retry_publish_task(&mut state2, &mut log2, "pub_0001").unwrap();
    let finished = publish::run_publish_task(&mut state2, &mut log2, "pub_0001", &mut engine).unwrap();
    assert_eq!(engine.calls.len(), 1, "engine invoked exactly once for the confirmed receipt");
    assert_eq!(finished["items"][1]["status"], "success");
    assert_eq!(finished["status"], "completed");
    storage::save_state(tmp.path(), &state2).unwrap();
}

/// A crash while a mix task is `running` (state persisted before the kill)
/// recovers to `interrupted` and the resume re-runs only the non-success item.
#[test]
fn restart_with_running_mix_task_recovers_and_completes() {
    let tmp = TempDir::new("running");
    let (segments, outputs, _state) = craft_state(tmp.path(), &["success", "running"], &[]);

    // The crash happened mid-render of item 2: state on disk says the task and
    // the item are both still `running` (the last persisted step transition).
    let mut state = read_state(tmp.path());
    state["mix_tasks"][0]["status"] = json!("running");
    storage::save_state(tmp.path(), &state).unwrap();
    drop(state);

    let media = fake_media(&segments, &outputs);
    let mut engine = CountingEngine::default();
    tasks::resume_all(tmp.path(), &media, &mut engine, &resume_payload()).unwrap();

    let resumed = read_state(tmp.path());
    assert_eq!(resumed["mix_tasks"][0]["status"], "completed");
    assert_eq!(resumed["mix_tasks"][0]["items"][0]["attempts"], 1, "success item skipped");
    assert_eq!(resumed["mix_tasks"][0]["items"][1]["attempts"], 1, "running item recovered and completed");
    assert_eq!(media.render_call_count(), 1);
}

/// Resume is idempotent: running it again after everything reached terminal
/// states does nothing and does not call the engine.
#[test]
fn resume_is_idempotent_after_terminal_states() {
    let tmp = TempDir::new("idem");
    let (segments, outputs, _state) = craft_state(tmp.path(), &["pending"], &["pending"]);
    let media = fake_media(&segments, &outputs);
    let mut engine = CountingEngine::default();
    tasks::resume_all(tmp.path(), &media, &mut engine, &resume_payload()).unwrap();
    assert_eq!(engine.calls.len(), 1);

    let media2 = fake_media(&segments, &outputs);
    let mut engine2 = CountingEngine::default();
    let report = tasks::resume_all(tmp.path(), &media2, &mut engine2, &resume_payload()).unwrap();
    assert_eq!(engine2.calls.len(), 0, "completed publish must not repeat");
    assert_eq!(media2.render_call_count(), 0, "completed mix must not repeat");
    let mix = report["resumed"]["mix_tasks"].as_array().unwrap();
    let publish = report["resumed"]["publish_tasks"].as_array().unwrap();
    assert!(mix.is_empty() && publish.is_empty(), "nothing left to resume");
}
