//! FFmpeg / FFprobe CLI adapter (feature `cli-tools`).
//!
//! This is the ONLY module allowed to spawn processes; it sits behind the
//! `MediaTools` port and is used by the desktop cdylib (bundled
//! `ffmpeg.exe`/`ffprobe.exe`) and the Android JNI shell (FFmpeg CLI packaged
//! under `nativeLibraryDir` as `libffmpeg_exec.so`). Tests and alternative
//! hosts inject their own `MediaTools` implementation instead.

use crate::error::{CoreError, CoreResult};
use crate::platforms::py_text;
use crate::ports::{MediaTools, ProbeInfo, RenderOutcome};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::Instant;

pub struct CliMediaTools;

fn hidden_command(program: &str) -> Command {
    let mut cmd = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

fn tail(text: &str, limit: usize) -> String {
    let trimmed = text.trim();
    if trimmed.chars().count() <= limit {
        trimmed.to_string()
    } else {
        let skip = trimmed.chars().count() - limit;
        trimmed.chars().skip(skip).collect()
    }
}

fn parse_f64(value: Option<&Value>) -> Option<f64> {
    match value {
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(s)) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

fn parse_rate(raw: &str) -> f64 {
    let mut parts = raw.split('/');
    let num = parts.next().and_then(|v| v.parse::<f64>().ok());
    let den = parts.next().and_then(|v| v.parse::<f64>().ok());
    match (num, den) {
        (Some(n), Some(d)) if d != 0.0 => n / d,
        _ => 0.0,
    }
}

impl CliMediaTools {
    /// Run FFprobe and parse duration / dimensions / audio presence.
    /// `require_video=true` keeps the original video-material behavior;
    /// `false` accepts audio-only files (BGM probing, issue #24).
    fn probe_impl(&self, ffprobe_path: &str, file_path: &str, require_video: bool) -> CoreResult<ProbeInfo> {
        let source = std::path::Path::new(file_path);
        if !source.is_file() {
            return Err(CoreError::new(
                "media_probe_error",
                format!("素材文件不存在：{}", source.display()),
                "请确认素材未被移动或删除。",
            ));
        }
        let output = hidden_command(ffprobe_path)
            .args(["-v", "error", "-print_format", "json", "-show_format", "-show_streams", file_path])
            .output()
            .map_err(|err| {
                CoreError::new(
                    "media_probe_error",
                    "未找到 FFprobe，无法读取素材信息。",
                    format!("请在「设置」里检查 FFprobe 路径，或使用绿色包。（{err}）"),
                )
            })?;
        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            return Err(CoreError::new(
                "media_probe_error",
                format!("无法读取素材（可能已损坏或不是视频）：{}", source.display()),
                tail(&stderr, 200),
            ));
        }
        let stdout = String::from_utf8_lossy(&output.stdout);
        let data: Value = serde_json::from_str(&stdout)
            .map_err(|_| CoreError::new("media_probe_error", "FFprobe 返回了无法解析的结果。", ""))?;
        let streams = data.get("streams").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let video = streams.iter().find(|s| s.get("codec_type").and_then(|v| v.as_str()) == Some("video"));
        let audio = streams.iter().find(|s| s.get("codec_type").and_then(|v| v.as_str()) == Some("audio"));
        if video.is_none() && (require_video || audio.is_none()) {
            let (message, hint) = if require_video {
                (
                    format!("素材里没有视频画面：{}", source.display()),
                    "请确认选择的是视频文件，而不是音频或图片。",
                )
            } else {
                (
                    format!("文件里没有可识别的音视频流：{}", source.display()),
                    "请确认选择的是音频或视频文件。",
                )
            };
            return Err(CoreError::new("media_probe_error", message, hint));
        }
        let fmt = data.get("format").cloned().unwrap_or_else(|| json!({}));
        let mut duration = 0.0_f64;
        for candidate in [
            video.and_then(|v| v.get("duration")).and_then(|v| parse_f64(Some(v))),
            audio.and_then(|v| v.get("duration")).and_then(|v| parse_f64(Some(v))),
            fmt.get("duration").and_then(|v| parse_f64(Some(v))),
        ] {
            if let Some(value) = candidate {
                if value > 0.0 {
                    duration = value;
                    break;
                }
            }
        }
        if duration <= 0.0 {
            return Err(CoreError::new(
                "media_probe_error",
                format!("无法确定素材时长：{}", source.display()),
                "素材可能损坏，请用播放器确认能否正常播放。",
            ));
        }
        let width = video.as_ref().and_then(|v| v.get("width")).and_then(|v| v.as_i64()).unwrap_or(0);
        let height = video.as_ref().and_then(|v| v.get("height")).and_then(|v| v.as_i64()).unwrap_or(0);
        if video.is_some() && (width <= 0 || height <= 0) {
            return Err(CoreError::new(
                "media_probe_error",
                format!("无法确定素材分辨率：{}", source.display()),
                "",
            ));
        }
        let rate = video
            .as_ref()
            .and_then(|v| {
                v.get("avg_frame_rate")
                    .or_else(|| v.get("r_frame_rate"))
                    .and_then(|r| r.as_str())
            })
            .map(parse_rate)
            .unwrap_or(0.0);
        Ok(ProbeInfo {
            duration,
            width,
            height,
            has_audio: audio.is_some(),
            has_video: video.is_some(),
            fps: rate,
        })
    }
}

impl MediaTools for CliMediaTools {
    fn probe_media(&self, ffprobe_path: &str, file_path: &str) -> CoreResult<ProbeInfo> {
        self.probe_impl(ffprobe_path, file_path, true)
    }

    fn probe_audio(&self, ffprobe_path: &str, file_path: &str) -> CoreResult<ProbeInfo> {
        self.probe_impl(ffprobe_path, file_path, false)
    }


    /// Execute an FFmpeg render spec (args[0] is the program path).
    fn run_ffmpeg(&self, args: &[String]) -> CoreResult<RenderOutcome> {
        if args.is_empty() {
            return Err(CoreError::render("渲染参数为空。", ""));
        }
        let started = Instant::now();
        let output = hidden_command(&args[0]).args(&args[1..]).output().map_err(|err| {
            CoreError::render(
                "无法启动 FFmpeg 子进程。",
                format!("请检查 FFmpeg 路径与执行权限：{err}"),
            )
        })?;
        let millis = started.elapsed().as_millis();
        let stdout = String::from_utf8_lossy(&output.stdout).to_string();
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        let returncode = output.status.code().unwrap_or(-1);
        Ok(RenderOutcome {
            millis,
            returncode,
            stdout_tail: tail(&stdout, 2000),
            stderr_tail: tail(&stderr, 2000),
        })
    }

    /// Streaming variant: parses `-progress pipe:1` output into progress basis
    /// points, observes the cancel flag cooperatively and kills the render
    /// process when cancelled. Never blocks on a full output buffer because
    /// stderr is drained on its own thread.
    fn run_ffmpeg_controlled(
        &self,
        args: &[String],
        expected_duration: f64,
        progress: &AtomicU32,
        cancel: &AtomicBool,
    ) -> CoreResult<RenderOutcome> {
        if args.is_empty() {
            return Err(CoreError::render("渲染参数为空。", ""));
        }
        let started = Instant::now();
        let mut child = hidden_command(&args[0])
            .args(&args[1..])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|err| {
                CoreError::render(
                    "无法启动 FFmpeg 子进程。",
                    format!("请检查 FFmpeg 路径与执行权限：{err}"),
                )
            })?;
        // Drain stderr on a separate thread so the child never deadlocks on a
        // full stderr pipe while we parse progress from stdout.
        let stderr_pipe = child.stderr.take();
        let stderr_handle = std::thread::spawn(move || {
            let mut bytes = Vec::new();
            if let Some(pipe) = stderr_pipe {
                let _ = BufReader::new(pipe).read_to_end(&mut bytes);
            }
            String::from_utf8_lossy(&bytes).into_owned()
        });

        let mut cancelled = false;
        let mut out_time_us: f64 = 0.0;
        if let Some(stdout_pipe) = child.stdout.take() {
            let reader = BufReader::new(stdout_pipe);
            for line in reader.lines().map_while(Result::ok) {
                if let Some(value) = line.strip_prefix("out_time_us=") {
                    if let Ok(v) = value.trim().parse::<f64>() {
                        out_time_us = v;
                    }
                } else if let Some(value) = line.strip_prefix("out_time_ms=") {
                    // Legacy ffmpeg (<4.4) reports microseconds in this key.
                    if out_time_us == 0.0 {
                        if let Ok(v) = value.trim().parse::<f64>() {
                            out_time_us = v;
                        }
                    }
                }
                if cancel.load(Ordering::Acquire) {
                    cancelled = true;
                    break;
                }
                if expected_duration > 0.0 {
                    let bps = ((out_time_us / 1_000_000.0) / expected_duration * 10000.0)
                        .clamp(0.0, 9999.0) as u32;
                    progress.store(bps, Ordering::Release);
                }
            }
        }
        if cancelled {
            let _ = child.kill();
            let _ = child.wait();
        }
        let millis = started.elapsed().as_millis();
        let status = child.wait();
        let stderr_text = stderr_handle.join().unwrap_or_default();
        let returncode = if cancelled {
            -1
        } else {
            status.map(|s| s.code().unwrap_or(-1)).unwrap_or(-1)
        };
        if cancelled {
            progress.store(0, Ordering::Release);
        }
        Ok(RenderOutcome {
            millis,
            returncode,
            stdout_tail: String::new(),
            stderr_tail: tail(&stderr_text, 2000),
        })
    }
}

/// Default global instance wired into the FFI/JNI dispatch table.
pub fn default_media_tools() -> &'static dyn MediaTools {
    &CliMediaTools
}

pub fn prompt_text(value: Option<&Value>) -> String {
    py_text(value)
}
