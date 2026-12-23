//! Task-host semantics for issue #12:
//! * cooperative cancel inside the per-step mix task runner;
//! * `only_recovered` resume scope (in-flight tasks only, historical failures
//!   untouched);
//! * persisted `running` receipt BEFORE the platform call, so a force-stop in
//!   the submit window recovers to `outcome_unknown` and is never auto-republished;
//! * read-only workflow overview (resumable list + manual-confirm receipts).

use mixfleet_core::error::CoreResult;
use mixfleet_core::ports::{
    FakeMediaTools, MediaTools, ProbeInfo, RenderOutcome, RENDER_PROGRESS_BPS,
};
use mixfleet_core::publish::{self, EngineOutcome, PublishEngine, PublishRequest};
use mixfleet_core::storage::{self, TaskLogWriter};
use mixfleet_core::tasks;

use serde_json::{json, Value};
use std::cell::RefCell;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(tag: &str) -> Self {
        let n = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let path = std::env::temp_dir().join(format!("mixfleet_host_{tag}_{}_{}", std::process::id(), n));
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

struct CountingEngine {
    calls: Vec<PublishRequest>,
    on_call: Option<Box<dyn FnMut(&PublishRequest)>>,
}

impl Default for CountingEngine {
    fn default() -> Self {
        Self { calls: Vec::new(), on_call: None }
    }
}

impl PublishEngine for CountingEngine {
    fn login(&mut self, _platform: &str, _alias: &str) -> bool {
        true
    }
    fn publish(&mut self, request: &PublishRequest) -> EngineOutcome {
        self.calls.push(request.clone());
        if let Some(hook) = self.on_call.as_mut() {
            hook(request);
        }
        EngineOutcome {
            status: "success",
            returncode: 0,
            output: "upload submitted".to_string(),
            message: "upload submitted".to_string(),
        }
    }
}

fn config_for(bodies_dir: &str, count: usize) -> Value {
    json!({
        "hooks_dir": "",
        "bodies_dir": bodies_dir,
        "endings_dir": "",
        "count": count,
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
        "name_prefix": "slice",
    })
}

fn item(index: usize, status: &str, output_dir: &Path, material: &Path, make_output: bool) -> Value {
    let output = output_dir.join(format!("slice_{:03}.mp4", index)).to_string_lossy().to_string();
    if make_output {
        fs::write(&output, b"prev-output").unwrap();
    }
    json!({
        "index": index,
        "filename": format!("slice_{:03}.mp4", index),
        "title": "",
        "segments": [{"role": "body", "file": material.to_string_lossy()}],
        "variant": {"mirror": false, "color": false, "speed": 1.0},
        "bgm": Value::Null,
        "combo_index": 0,
        "cycle": 0,
        "status": status,
        "progress": if status == "success" { json!(1.0) } else { json!(0.0) },
        "error": "",
        "hint": "",
        "output_path": output,
        "duration": if status == "success" { json!(3.2) } else { Value::Null },
        "width": if status == "success" { json!(480) } else { Value::Null },
        "height": if status == "success" { json!(854) } else { Value::Null },
        "has_audio": if status == "success" { json!(true) } else { Value::Null },
        "size": Value::Null,
        "started_at": Value::Null,
        "finished_at": Value::Null,
        "attempts": 0,
    })
}

fn receipt(status: &str) -> Value {
    json!({
        "id": "rcpt_001",
        "platform": "douyin",
        "platform_name": "抖音",
        "account_id": "acc_0001",
        "alias": "测试号",
        "status": status,
        "message": "",
        "hint": "",
        "schedule": "",
        "returncode": Value::Null,
        "outcome_unknown": false,
        "attempts": [],
        "started_at": Value::Null,
        "finished_at": Value::Null,
    })
}

fn publish_task(id: &str, status: &str, receipt: Value, video: &Path) -> Value {
    json!({
        "id": id,
        "kind": "publish",
        "created_at": "2026-12-23T00:00:00Z",
        "started_at": Value::Null,
        "finished_at": Value::Null,
        "status": status,
        "video_task_id": "mix_0001",
        "video_index": 1,
        "video_path": video.to_string_lossy(),
        "title": "测试标题",
        "desc": "",
        "tags": ["#测试"],
        "schedule": "",
        "items": [receipt],
    })
}

fn account() -> Value {
    json!({
        "id": "acc_0001",
        "platform": "douyin",
        "alias": "测试号",
        "status": "valid",
        "status_message": "",
        "last_checked": Value::Null,
        "created_at": "2026-12-23T00:00:00Z",
    })
}

fn save(data_dir: &Path, mix_tasks: Vec<Value>, publish_tasks: Vec<Value>) {
    let state = json!({
        "schema_version": 1,
        "saved_at": "2026-12-23T00:00:00Z",
        "mix_tasks": mix_tasks,
        "publish_tasks": publish_tasks,
        "accounts": [account()],
        "templates": [],
        "previews": [],
    });
    storage::save_state(data_dir, &state).unwrap();
}

fn read_state(data_dir: &Path) -> Value {
    serde_json::from_str(&fs::read_to_string(data_dir.join(storage::STATE_FILE)).unwrap()).unwrap()
}

fn log_events(data_dir: &Path) -> Vec<Value> {
    fs::read_to_string(data_dir.join(storage::TASK_LOG_FILE))
        .unwrap_or_default()
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str::<Value>(l).unwrap())
        .collect()
}

fn probe(duration: f64) -> ProbeInfo {
    ProbeInfo { duration, width: 320, height: 240, has_audio: true, has_video: true, fps: 25.0 }
}

/// Media adapter that flips the cancel flag mid-render (simulates the
/// foreground service's cancel action) and never produces an output file.
struct CancellingTools {
    calls: RefCell<usize>,
}

impl MediaTools for CancellingTools {
    fn probe_media(&self, _ffprobe_path: &str, _file_path: &str) -> CoreResult<ProbeInfo> {
        Ok(probe(3.2))
    }
    fn run_ffmpeg(&self, _args: &[String]) -> CoreResult<RenderOutcome> {
        *self.calls.borrow_mut() += 1;
        Ok(RenderOutcome { millis: 5, returncode: 0, stdout_tail: String::new(), stderr_tail: String::new() })
    }
    fn run_ffmpeg_controlled(
        &self,
        _args: &[String],
        _expected_duration: f64,
        progress: &AtomicU32,
        cancel: &AtomicBool,
    ) -> CoreResult<RenderOutcome> {
        *self.calls.borrow_mut() += 1;
        progress.store(1500, Ordering::Release);
        cancel.store(true, Ordering::Release); // host pressed cancel
        Ok(RenderOutcome { millis: 5, returncode: -1, stdout_tail: String::new(), stderr_tail: "killed".to_string() })
    }
}

#[test]
fn cancel_during_mix_task_marks_cancelled_and_stops() {
    let tmp = TempDir::new("cancel");
    let bodies = tmp.path().join("bodies");
    let out_dir = tmp.path().join("out").join("mix_0001");
    fs::create_dir_all(&bodies).unwrap();
    fs::create_dir_all(&out_dir).unwrap();
    let material = bodies.join("body_1.mp4");
    fs::write(&material, b"stub").unwrap();
    let mix_task = json!({
        "id": "mix_0001",
        "name": "取消测试",
        "created_at": "2026-12-23T00:00:00Z",
        "started_at": Value::Null,
        "finished_at": Value::Null,
        "status": "queued",
        "progress": 0.0,
        "config": config_for(&bodies.to_string_lossy(), 2),
        "summary": {"count": 2},
        "output_dir": out_dir.to_string_lossy(),
        "items": [
            item(1, "pending", &out_dir, &material, false),
            item(2, "pending", &out_dir, &material, false),
        ],
    });
    save(tmp.path(), vec![mix_task], vec![]);
    let tools = CancellingTools { calls: RefCell::new(0) };
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut state = read_state(tmp.path());
    let result = tasks::run_mix_task(tmp.path(), &mut state, &mut log, &tools, "mix_0001", "ffmpeg", "ffprobe", None).unwrap();
    assert_eq!(result["status"], "cancelled");
    assert_eq!(result["cancelled"], true);
    assert_eq!(*tools.calls.borrow(), 1, "cancel must stop the loop before item 2");
    drop(state);
    let disk = read_state(tmp.path());
    assert_eq!(disk["mix_tasks"][0]["status"], "cancelled");
    assert_eq!(disk["mix_tasks"][0]["items"][0]["status"], "cancelled");
    assert_eq!(disk["mix_tasks"][0]["items"][1]["status"], "pending", "remaining items stay pending");
    assert!(!out_dir.join("slice_001.mp4").exists(), "cancelled render must not leave an output");
    let events: Vec<String> = log_events(tmp.path()).iter().filter_map(|e| e["event"].as_str().map(|s| s.to_string())).collect();
    assert!(events.contains(&"step.cancelled".to_string()), "events: {events:?}");
    assert!(events.contains(&"task.cancelled".to_string()), "events: {events:?}");
    assert!(!events.contains(&"task.completed".to_string()), "events: {events:?}");
    // Progress reset after cancel is asserted in render_control.rs (single-test
    // binary) because RENDER_PROGRESS_BPS is a process-global shared by parallel tests.
    let _ = RENDER_PROGRESS_BPS.load(Ordering::Acquire);
}

#[test]
fn only_recovered_resume_skips_historical_failed_tasks() {
    let tmp = TempDir::new("scope");
    let bodies = tmp.path().join("bodies");
    let out_dir = tmp.path().join("out").join("mix_0001");
    fs::create_dir_all(&bodies).unwrap();
    fs::create_dir_all(&out_dir).unwrap();
    let material = bodies.join("body_1.mp4");
    fs::write(&material, b"stub").unwrap();
    let existing_output = out_dir.join("slice_001.mp4");
    fs::write(&existing_output, b"done-output").unwrap();

    // Mix task crashed mid-render: item 1 success (output exists), item 2 running.
    let mix_task = json!({
        "id": "mix_0001",
        "name": "崩溃的混剪",
        "created_at": "2026-12-23T00:00:00Z",
        "started_at": "2026-12-23T00:00:00Z",
        "finished_at": Value::Null,
        "status": "running",
        "progress": 0.0,
        "config": config_for(&bodies.to_string_lossy(), 2),
        "summary": {"count": 2},
        "output_dir": out_dir.to_string_lossy(),
        "items": [
            item(1, "success", &out_dir, &material, true),
            item(2, "running", &out_dir, &material, false),
        ],
    });
    let video = out_dir.join("slice_001.mp4");

    // Historical failed publish task (known failure, from an earlier day).
    let mut hist_receipt = receipt("failed");
    hist_receipt["message"] = json!("页面改版，未找到上传入口");
    let mut hist_receipt2 = receipt("failed");
    hist_receipt2["message"] = json!("页面改版，未找到上传入口");

    // Publish task crashed while receipt was running: recovery must mark unknown.
    let mut running_receipt = receipt("running");
    running_receipt["attempts"] = json!([
        {"started_at": "2026-12-23T00:00:05Z", "finished_at": Value::Null, "status": "running", "returncode": Value::Null, "message": "正在提交到平台，请稍候……"}
    ]);
    let mut hist_pub = publish_task("pub_0001", "failed", hist_receipt, &video);
    hist_pub["items"] = json!([hist_receipt2]);
    let running_pub = publish_task("pub_0002", "running", running_receipt, &video);

    save(tmp.path(), vec![mix_task], vec![hist_pub, running_pub]);

    // Overview before recovery: both in-flight tasks are resumable.
    let overview = tasks::workflow_overview(&read_state(tmp.path()));
    let resumable = overview["resumable"].as_array().unwrap();
    assert!(resumable.contains(&json!({"kind": "mix", "id": "mix_0001"})), "overview: {overview}");
    assert!(resumable.contains(&json!({"kind": "publish", "id": "pub_0002"})), "overview: {overview}");
    assert!(!resumable.contains(&json!({"kind": "publish", "id": "pub_0001"})), "historical failed task is not resumable");

    let mut media = FakeMediaTools::with_probe(&material.to_string_lossy(), 3.2, 320, 240, true);
    media.probes.insert(
        out_dir.join("slice_002.mp4").to_string_lossy().to_string(),
        probe(3.2),
    );
    let mut engine = CountingEngine::default();
    let payload = json!({"ffmpeg": "ffmpeg", "ffprobe": "ffprobe", "only_recovered": true});
    let report = tasks::resume_all(tmp.path(), &media, &mut engine, &payload).unwrap();
    assert_eq!(report["scope"], "recovered");
    assert_eq!(engine.calls.len(), 0, "historical failed task must NOT be retried; unknown receipt must NOT be republished");

    let disk = read_state(tmp.path());
    assert_eq!(disk["mix_tasks"][0]["status"], "completed");
    assert_eq!(disk["mix_tasks"][0]["items"][0]["attempts"], 0, "success item skipped (untouched)");
    assert_eq!(disk["mix_tasks"][0]["items"][1]["status"], "success");
    assert_eq!(media.render_call_count(), 1, "only the interrupted item re-rendered");
    assert_eq!(disk["publish_tasks"][0]["status"], "failed", "historical failure untouched");
    assert_eq!(disk["publish_tasks"][0]["items"][0]["status"], "failed");
    assert_eq!(disk["publish_tasks"][1]["items"][0]["status"], "failed");
    assert_eq!(disk["publish_tasks"][1]["items"][0]["outcome_unknown"], true);
    let manual = report["manual_confirm"].as_array().unwrap();
    assert!(manual.contains(&json!("pub_0002:rcpt_001")), "manual confirm: {manual:?}");

    // A second recovered-scope resume is a no-op (nothing in flight anymore).
    let mut media2 = FakeMediaTools::default();
    media2.probes = media.probes.clone();
    let mut engine2 = CountingEngine::default();
    let report2 = tasks::resume_all(tmp.path(), &media2, &mut engine2, &payload).unwrap();
    assert_eq!(engine2.calls.len(), 0);
    assert_eq!(media2.render_call_count(), 0);
    assert!(report2["resumed"]["mix_tasks"].as_array().unwrap().is_empty());
    assert!(report2["resumed"]["publish_tasks"].as_array().unwrap().is_empty());

    // Overview after resume: no resumable tasks, manual_confirm lists the unknown receipt.
    let overview2 = tasks::workflow_overview(&read_state(tmp.path()));
    assert!(overview2["resumable"].as_array().unwrap().is_empty(), "overview: {overview2}");
    let mc = overview2["manual_confirm"].as_array().unwrap();
    assert_eq!(mc.len(), 1);
    assert_eq!(mc[0]["task_id"], "pub_0002");
    assert_eq!(mc[0]["receipt_id"], "rcpt_001");
}

#[test]
fn publish_persists_running_receipt_before_engine_call_and_recovers_unknown() {
    let tmp = TempDir::new("persist");
    let video = tmp.path().join("slice_001.mp4");
    fs::write(&video, b"video").unwrap();
    save(tmp.path(), vec![], vec![publish_task("pub_0001", "queued", receipt("pending"), &video)]);

    // Engine hook reads the on-disk state at the moment publish() is invoked:
    // the receipt must already be persisted as `running` with a running attempt.
    let data_dir = tmp.path().to_path_buf();
    let mut engine = CountingEngine::default();
    engine.on_call = Some(Box::new(move |_req| {
        let on_disk = read_state(&data_dir);
        let task = &on_disk["publish_tasks"][0];
        assert_eq!(task["status"], "running", "task persisted running before engine call");
        let rc = &task["items"][0];
        assert_eq!(rc["status"], "running", "receipt persisted running before engine call");
        assert_eq!(rc["attempts"][0]["status"], "running");
    }));

    let mut state = read_state(tmp.path());
    let mut log = TaskLogWriter::open(tmp.path()).unwrap();
    let mut persist = |value: &Value| storage::save_state(tmp.path(), value);
    let finished = publish::run_publish_task_with_persist(&mut state, &mut log, "pub_0001", &mut engine, &mut persist).unwrap();
    assert_eq!(finished["status"], "completed");
    assert_eq!(engine.calls.len(), 1);
    drop(log);

    // Now simulate a force-stop in the submit window: the on-disk state is the
    // one persisted right before the platform call (receipt running).
    let on_disk_running = json!({
        "schema_version": 1,
        "saved_at": "2026-12-23T00:00:00Z",
        "mix_tasks": [],
        "publish_tasks": [{
            "id": "pub_0001",
            "kind": "publish",
            "created_at": "2026-12-23T00:00:00Z",
            "started_at": "2026-12-23T00:00:00Z",
            "finished_at": Value::Null,
            "status": "running",
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": video.to_string_lossy(),
            "title": "测试标题",
            "desc": "",
            "tags": ["#测试"],
            "schedule": "",
            "items": [{
                "id": "rcpt_001",
                "platform": "douyin",
                "platform_name": "抖音",
                "account_id": "acc_0001",
                "alias": "测试号",
                "status": "running",
                "message": "正在提交到平台，请稍候……",
                "hint": "",
                "schedule": "",
                "returncode": Value::Null,
                "outcome_unknown": false,
                "attempts": [{"started_at": "2026-12-23T00:00:00Z", "finished_at": Value::Null, "status": "running", "returncode": Value::Null, "message": "正在提交到平台，请稍候……"}],
                "started_at": "2026-12-23T00:00:00Z",
                "finished_at": Value::Null
            }]
        }],
        "accounts": [account()],
        "templates": [],
        "previews": [],
    });
    storage::save_state(tmp.path(), &on_disk_running).unwrap();
    let mut media = FakeMediaTools::default();
    media.probes.insert(video.to_string_lossy().to_string(), probe(2.0));
    let mut engine2 = CountingEngine::default();
    let report = tasks::resume_all(tmp.path(), &media, &mut engine2, &json!({"only_recovered": true})).unwrap();
    assert_eq!(engine2.calls.len(), 0, "must NOT republish after a force-stop in the submit window");
    assert!(report["manual_confirm"].as_array().unwrap().contains(&json!("pub_0001:rcpt_001")));
    let recovered = read_state(tmp.path());
    assert_eq!(recovered["publish_tasks"][0]["status"], "failed", "single unknown receipt: terminal failed (terminal, not resumable)");
    assert_eq!(recovered["publish_tasks"][0]["items"][0]["outcome_unknown"], true);

    // Desktop dispatcher parity: tasks.overview reports the manual-confirm receipt.
    let overview = mixfleet_core::call("tasks.overview", &json!({"data_dir": tmp.path().to_string_lossy()})).unwrap();
    assert_eq!(overview["manual_confirm"][0]["task_id"], "pub_0001");
}

#[test]
fn workflow_overview_counts_items_and_flags_in_flight() {
    let tmp = TempDir::new("overview");
    let bodies = tmp.path().join("bodies");
    let out_dir = tmp.path().join("out").join("mix_0001");
    fs::create_dir_all(&bodies).unwrap();
    fs::create_dir_all(&out_dir).unwrap();
    let material = bodies.join("body_1.mp4");
    fs::write(&material, b"stub").unwrap();
    let mix_task = json!({
        "id": "mix_0001",
        "name": "overview",
        "created_at": "2026-12-23T00:00:00Z",
        "status": "running",
        "progress": 0.0,
        "config": config_for(&bodies.to_string_lossy(), 3),
        "summary": {"count": 3},
        "output_dir": out_dir.to_string_lossy(),
        "items": [
            item(1, "success", &out_dir, &material, true),
            item(2, "running", &out_dir, &material, false),
            item(3, "pending", &out_dir, &material, false),
        ],
    });
    save(tmp.path(), vec![mix_task], vec![]);
    let overview = tasks::workflow_overview(&read_state(tmp.path()));
    let mt = &overview["mix_tasks"][0];
    assert_eq!(mt["status"], "running");
    assert_eq!(mt["items_total"], 3);
    assert_eq!(mt["items_success"], 1);
    assert_eq!(mt["items_running"], 1);
    assert_eq!(mt["items_pending"], 1);
    assert_eq!(mt["resumable"], true);
    assert_eq!(mt["items"][1]["status"], "running");
    assert_eq!(overview["resumable"].as_array().unwrap().len(), 1);
    assert!(overview["manual_confirm"].as_array().unwrap().is_empty());
}