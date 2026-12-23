//! Render progress & cooperative cancellation (issue 10): the streaming
//! adapter reports progress basis points, a host-set cancel flag terminates
//! the render and the slice returns a structured `render_cancelled` error
//! with `step.cancelled` / `task.cancelled` log events — no panic, no hang.

use mixfleet_core::error::CoreResult;
use mixfleet_core::ports::{FakeMediaTools, MediaTools, ProbeInfo, RenderOutcome, RENDER_CANCEL, RENDER_PROGRESS_BPS};
use mixfleet_core::slice::run_vertical_slice_with;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};

/// Adapter that simulates a host-driven cancel: the flag flips mid-render and
/// the render dies without a normal exit (kill-like outcome).
struct CancellingTools {
    probe: ProbeInfo,
}

impl MediaTools for CancellingTools {
    fn probe_media(&self, _ffprobe_path: &str, _file_path: &str) -> CoreResult<ProbeInfo> {
        Ok(self.probe.clone())
    }

    fn run_ffmpeg(&self, args: &[String]) -> CoreResult<RenderOutcome> {
        if let Some(output) = args.last() {
            let _ = fs::write(output, b"partial");
        }
        Ok(RenderOutcome { millis: 5, returncode: -1, stdout_tail: String::new(), stderr_tail: "killed".to_string() })
    }

    fn run_ffmpeg_controlled(
        &self,
        _args: &[String],
        _expected_duration: f64,
        progress: &AtomicU32,
        cancel: &AtomicBool,
    ) -> CoreResult<RenderOutcome> {
        progress.store(2500, Ordering::Release); // some progress was visible
        cancel.store(true, Ordering::Release); // host pressed "cancel"
        // Kill-like outcome: the process dies before the muxer finalizes, so
        // no output file is produced.
        Ok(RenderOutcome { millis: 5, returncode: -1, stdout_tail: String::new(), stderr_tail: "killed".to_string() })
    }
}

fn temp_dir(tag: &str) -> PathBuf {
    let path = std::env::temp_dir().join(format!("mixfleet_render_control_{}_{}", tag, std::process::id()));
    let _ = fs::remove_dir_all(&path);
    fs::create_dir_all(&path).unwrap();
    path
}

fn read_log_events(data_dir: &Path) -> Vec<Value> {
    let text = fs::read_to_string(data_dir.join("task-log.v1.jsonl")).unwrap_or_default();
    text.lines()
        .filter(|line| !line.trim().is_empty())
        .filter_map(|line| serde_json::from_str::<Value>(line).ok())
        .collect()
}

#[test]
fn default_controlled_run_reports_full_progress() {
    let tools = FakeMediaTools::default();
    let progress = AtomicU32::new(0);
    let cancel = AtomicBool::new(false);
    let args = vec!["<FFMPEG>".to_string(), "C:\\nonexistent-dir-x\\out.mp4".to_string()];
    let outcome = tools
        .run_ffmpeg_controlled(&args, 2.0, &progress, &cancel)
        .expect("fake render succeeds");
    assert_eq!(outcome.returncode, 0);
    assert_eq!(progress.load(Ordering::Acquire), 10000, "fake adapter must report 100%% at completion");
    assert!(!cancel.load(Ordering::Acquire));
}

#[test]
fn cancelled_render_returns_structured_error_and_logs_events() {
    let assets = temp_dir("assets");
    let data = temp_dir("data");
    let out = temp_dir("out");
    fs::write(assets.join("body.mp4"), b"stub-video-bytes").unwrap();

    let payload = json!({
        "backend": "test",
        "assets_dir": assets.to_string_lossy(),
        "data_dir": data.to_string_lossy(),
        "output_dir": out.to_string_lossy(),
        "ffmpeg": "<FFMPEG>",
        "ffprobe": "<FFPROBE>",
        "material": "body.mp4",
    });
    let tools = CancellingTools {
        probe: ProbeInfo { duration: 2.0, width: 320, height: 240, has_audio: true, has_video: true, fps: 25.0 },
    };
    let result = run_vertical_slice_with(&payload, &tools);
    let err = result.expect_err("cancelled render must be a structured error");
    assert_eq!(err.code, "render_cancelled", "structured cancel code, got {}", err.message);
    assert!(!err.message.is_empty() && !err.hint.is_empty());

    let events = read_log_events(&data);
    let kinds: Vec<&str> = events
        .iter()
        .filter_map(|e| e.get("event").and_then(|v| v.as_str()))
        .collect();
    assert!(kinds.contains(&"step.cancelled"), "log events: {kinds:?}");
    assert!(kinds.contains(&"task.cancelled"), "log events: {kinds:?}");
    assert!(!kinds.contains(&"task.completed"), "cancelled task must not complete: {kinds:?}");
    assert!(!out.join("mix_0001/slice_001.mp4").exists(), "cancelled render must not leave a finished output");

    // Host-visible progress is reset after a cancelled render.
    assert_eq!(RENDER_PROGRESS_BPS.load(Ordering::Acquire), 0);
    assert!(RENDER_CANCEL.load(Ordering::Acquire), "flag stays observable until the next render resets it");
}
