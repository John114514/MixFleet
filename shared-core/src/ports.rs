//! Ports shared-core needs from its host (composition root).
//!
//! The core is platform-neutral: it never spawns processes, never touches
//! platform APIs, and only talks to the host through these traits. The desktop
//! cdylib and the Android JNI shell wire the FFmpeg CLI implementation from
//! `cli_tools` (feature `cli-tools`); deterministic tests inject fakes.

use crate::error::CoreResult;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};

/// Progress of the currently running render, in basis points (0..=10000).
/// Written by the media adapter while the render runs, polled by hosts (JNI/FFI shells).
pub static RENDER_PROGRESS_BPS: AtomicU32 = AtomicU32::new(0);

/// Cooperative cancellation flag for the current render. Hosts (e.g. a cancel
/// button over JNI) set it to `true`; the streaming media adapter observes it,
/// terminates the render process and returns a structured outcome. The core
/// resets it before each render.
pub static RENDER_CANCEL: AtomicBool = AtomicBool::new(false);

#[derive(Debug, Clone)]
pub struct ProbeInfo {
    pub duration: f64,
    pub width: i64,
    pub height: i64,
    pub has_audio: bool,
    pub has_video: bool,
    pub fps: f64,
}

impl ProbeInfo {
    pub fn to_json(&self) -> Value {
        json!({
            "duration": self.duration,
            "width": self.width,
            "height": self.height,
            "has_audio": self.has_audio,
            "has_video": self.has_video,
            "fps": self.fps,
        })
    }
}

#[derive(Debug, Clone)]
pub struct RenderOutcome {
    pub millis: u128,
    pub returncode: i32,
    pub stdout_tail: String,
    pub stderr_tail: String,
}

/// Media tooling port: probe a media file and execute a render spec.
/// `args[0]` is always the program path chosen by the host adapter.
pub trait MediaTools {
    fn probe_media(&self, ffprobe_path: &str, file_path: &str) -> CoreResult<ProbeInfo>;
    /// Probe an audio-only file (e.g. a BGM picked in the Android manifest UI,
    /// issue #24): must not require a video stream. Defaults to `probe_media`
    /// so simple fakes only need to register a probe entry.
    fn probe_audio(&self, ffprobe_path: &str, file_path: &str) -> CoreResult<ProbeInfo> {
        self.probe_media(ffprobe_path, file_path)
    }
    fn run_ffmpeg(&self, args: &[String]) -> CoreResult<RenderOutcome>;

    /// Streaming render with progress/cancel support. `expected_duration` is
    /// the render spec's target duration in seconds, used to derive progress
    /// basis points. The adapter must observe `cancel` cooperatively: when it
    /// flips to `true`, terminate the render and return promptly (the core
    /// checks the flag afterwards and emits a structured `render_cancelled`
    /// error). Default implementation delegates to `run_ffmpeg` so simple
    /// adapters and fakes only need the basic method.
    fn run_ffmpeg_controlled(
        &self,
        args: &[String],
        expected_duration: f64,
        progress: &AtomicU32,
        cancel: &AtomicBool,
    ) -> CoreResult<RenderOutcome> {
        let outcome = self.run_ffmpeg(args)?;
        if !cancel.load(Ordering::Acquire) {
            progress.store(10000, Ordering::Release);
        }
        Ok(outcome)
    }
}

/// Deterministic fake for tests: scripted probe results and render exits.
/// `fail_next` makes exactly one `run_ffmpeg` call fail with a kill-like error
/// (negative returncode, no output) to simulate a force-stop mid-render.
#[derive(Default)]
pub struct FakeMediaTools {
    pub probes: std::collections::HashMap<String, ProbeInfo>,
    pub fail_next: std::cell::Cell<bool>,
    pub render_calls: std::cell::RefCell<Vec<Vec<String>>>,
    pub probe_calls: std::cell::RefCell<Vec<String>>,
}

impl FakeMediaTools {
    pub fn with_probe(file: &str, duration: f64, width: i64, height: i64, has_audio: bool) -> Self {
        let mut probes = std::collections::HashMap::new();
        probes.insert(
            file.to_string(),
            ProbeInfo { duration, width, height, has_audio, has_video: true, fps: 25.0 },
        );
        Self {
            probes,
            fail_next: std::cell::Cell::new(false),
            render_calls: std::cell::RefCell::new(Vec::new()),
            probe_calls: std::cell::RefCell::new(Vec::new()),
        }
    }

    pub fn render_call_count(&self) -> usize {
        self.render_calls.borrow().len()
    }
}

impl MediaTools for FakeMediaTools {
    fn probe_media(&self, _ffprobe_path: &str, file_path: &str) -> CoreResult<ProbeInfo> {
        self.probe_calls.borrow_mut().push(file_path.to_string());
        self.probes.get(file_path).cloned().ok_or_else(|| {
            crate::error::CoreError::new("media_probe_error", format!("fake: 未登记的素材 {file_path}"), "")
        })
    }

    fn run_ffmpeg(&self, args: &[String]) -> CoreResult<RenderOutcome> {
        self.render_calls.borrow_mut().push(args.to_vec());
        if self.fail_next.replace(false) {
            // Simulate a force-stop: the process dies without a normal exit.
            return Ok(RenderOutcome {
                millis: 0,
                returncode: -9,
                stdout_tail: String::new(),
                stderr_tail: "killed".to_string(),
            });
        }
        // Emulate a real renderer: the output path is the last argument.
        if let Some(output) = args.last() {
            if let Some(parent) = std::path::Path::new(output).parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            let _ = std::fs::write(output, b"fake-render-output");
        }
        Ok(RenderOutcome {
            millis: 100,
            returncode: 0,
            stdout_tail: String::new(),
            stderr_tail: String::new(),
        })
    }
}
