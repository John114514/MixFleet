//! Build the FFmpeg invocation for one output video from a planned item.
//! Ported 1:1 from `mixfleet/pipeline/builder.py` + `mixfleet/seams/mix.py`
//! (`render_spec` token view).

use crate::error::{CoreError, CoreResult};
use crate::platforms::py_text;
use crate::planner::target_size;
use serde_json::{json, Value};
use std::fs;
use std::path::Path;

pub const FPS: i64 = 30;

fn render_error(message: impl Into<String>, hint: impl Into<String>) -> CoreError {
    CoreError::render(message, hint)
}

fn escape_path_for_filter(path: &str) -> String {
    path.replace('\\', "/").replace(':', "\\:")
}

fn char_units(ch: char) -> f64 {
    if (ch as u32) > 0x2E7F { 1.0 } else { 0.56 }
}

/// Wrap title text into a few lines that fit the frame; long titles get an ellipsis.
pub fn wrap_title(text: &str, max_units: i64, max_lines: usize) -> String {
    let collapsed = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if collapsed.is_empty() {
        return String::new();
    }
    let max_units = max_units.max(4);
    let mut lines: Vec<String> = Vec::new();
    let mut current = String::new();
    let mut units = 0.0_f64;
    for ch in collapsed.chars() {
        let w = char_units(ch);
        let current_units: f64 = current.chars().map(char_units).sum();
        let _ = units;
        if !current.is_empty() && current_units + w > max_units as f64 {
            lines.push(current.trim_end().to_string());
            current = ch.to_string();
            units = w;
        } else {
            current.push(ch);
            units += w;
        }
    }
    if !current.trim().is_empty() {
        lines.push(current.trim_end().to_string());
    }
    if lines.len() > max_lines {
        lines.truncate(max_lines);
        let mut last = lines[max_lines - 1].clone();
        while !last.is_empty() {
            let total: f64 = last.chars().map(char_units).sum();
            if total + 1.0 > max_units as f64 {
                last.pop();
            } else {
                break;
            }
        }
        lines[max_lines - 1] = format!("{}…", last.trim_end());
    }
    lines.join("\n")
}

fn title_metrics(mode: &str, width: i64, height: i64) -> (i64, i64, usize) {
    let base = width.min(height);
    if mode == "burn" {
        let fontsize = ((base as f64 * 0.066).round_ties_even() as i64).max(26);
        let max_units = ((width as f64 * 0.86) / fontsize as f64) as i64;
        return (fontsize, max_units, 3);
    }
    let fontsize = ((base as f64 * 0.040).round_ties_even() as i64).max(18);
    let max_units = ((width as f64 * 0.90) / fontsize as f64) as i64;
    (fontsize, max_units, 2)
}

fn drawtext_filter(font_path: &str, textfile: &str, mode: &str, width: i64, height: i64) -> String {
    let (fontsize, _, _) = title_metrics(mode, width, height);
    let y_expr = if mode == "burn" { "h*0.10" } else { "h-text_h-h*0.10" };
    let border = (fontsize / 4).max(7);
    let line_spacing = (fontsize / 5).max(6);
    let font_escaped = escape_path_for_filter(font_path);
    format!(
        "drawtext=fontfile='{font_escaped}':textfile='{textfile}':expansion=none:fontsize={fontsize}:fontcolor=white:box=1:boxcolor=black@0.58:boxborderw={border}:x=(w-text_w)/2:y={y_expr}:line_spacing={line_spacing}:fix_bounds=1"
    )
}

fn json_f64(value: &Value, default: f64) -> f64 {
    match value {
        Value::Number(n) => n.as_f64().unwrap_or(default),
        Value::String(s) => s.trim().parse::<f64>().unwrap_or(default),
        Value::Bool(b) => {
            if *b {
                1.0
            } else {
                0.0
            }
        }
        _ => default,
    }
}

fn json_truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

#[derive(Debug, Clone)]
pub struct RenderSpec {
    pub args: Vec<String>,
    pub expected_duration: f64,
    pub filter_complex: String,
    pub width: i64,
    pub height: i64,
    pub title_text: Option<String>,
    pub title_file: Option<String>,
}

/// Build a render spec. Paths in `item.segments[].file`, `item.bgm`, `output_path`
/// and `font_path` are used verbatim (caller decides tokens vs real paths).
pub fn build_render_spec(
    ffmpeg_path: &str,
    output_path: &str,
    workdir: Option<&Path>,
    cfg: &Value,
    item: &Value,
    probes: &[Value],
    font_path: Option<&str>,
) -> CoreResult<RenderSpec> {
    let segments = item
        .get("segments")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let n = segments.len();
    if n == 0 {
        return Err(render_error("该成片没有可用的素材分段。", ""));
    }
    if probes.len() != n {
        return Err(render_error("素材探测结果与分段数量不一致，无法生成。", ""));
    }
    let aspect = cfg.get("aspect").and_then(|v| v.as_str()).unwrap_or("");
    let (width, height) = if aspect == "source" {
        let probe0 = probes[0].as_object().ok_or_else(|| render_error("素材探测结果无效。", ""))?;
        let w = probe0.get("width").and_then(|v| v.as_i64()).unwrap_or(1080);
        let h = probe0.get("height").and_then(|v| v.as_i64()).unwrap_or(1920);
        target_size(cfg, Some((w, h)))
    } else {
        target_size(cfg, None)
    };

    let transition = if n > 1 {
        cfg.get("transition").and_then(|v| v.as_str()).unwrap_or("none")
    } else {
        "none"
    };
    let d = if transition != "none" {
        json_f64(cfg.get("transition_duration").unwrap_or(&Value::Null), 0.0)
    } else {
        0.0
    };
    let durations: Vec<f64> = probes
        .iter()
        .map(|p| json_f64(p.get("duration").unwrap_or(&Value::Null), 0.0))
        .collect();
    if transition != "none" {
        let shortest = durations.iter().cloned().fold(f64::INFINITY, f64::min);
        if d >= shortest - 0.05 {
            return Err(render_error(
                format!("素材时长过短（{shortest:.2} 秒），放不下 {d:.2} 秒的转场。"),
                "请缩短转场时长，或换用更长的素材。",
            ));
        }
    }
    let variant = item.get("variant").cloned().unwrap_or_else(|| json!({}));
    let speed_raw = variant.get("speed").cloned().unwrap_or(json!(1.0));
    let mut speed = json_f64(&speed_raw, 1.0);
    if speed == 0.0 {
        speed = 1.0;
    }
    let base_duration: f64 = durations.iter().sum::<f64>() - (n as f64 - 1.0) * d;
    let total_duration = base_duration / speed;
    if total_duration <= 0.1 {
        return Err(render_error("成片时长过短，请检查素材时长与转场设置。", ""));
    }

    let mut inputs: Vec<String> = Vec::new();
    for seg in &segments {
        inputs.push("-i".to_string());
        inputs.push(seg.get("file").and_then(|v| v.as_str()).unwrap_or("").to_string());
    }
    let bgm = item.get("bgm").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let bgm_index: Option<usize> = if let Some(bgm_path) = bgm {
        let idx = n;
        inputs.push("-stream_loop".to_string());
        inputs.push("-1".to_string());
        inputs.push("-i".to_string());
        inputs.push(bgm_path.to_string());
        Some(idx)
    } else {
        None
    };

    let mut filters: Vec<String> = Vec::new();
    for (i, probe) in probes.iter().enumerate() {
        let dur = json_f64(probe.get("duration").unwrap_or(&Value::Null), 0.0);
        filters.push(format!(
            "[{i}:v:0]scale={width}:{height}:force_original_aspect_ratio=increase:flags=bicubic,crop={width}:{height},fps={FPS},setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{i}]"
        ));
        if json_truthy(probe.get("has_audio")) {
            filters.push(format!(
                "[{i}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS,apad,atrim=start=0:end={dur:.3}[a{i}]"
            ));
        } else {
            filters.push(format!(
                "anullsrc=r=48000:cl=stereo,atrim=start=0:end={dur:.3},asetpts=PTS-STARTPTS[a{i}]"
            ));
        }
    }

    let (video_label, audio_label) = if n == 1 {
        ("v0".to_string(), "a0".to_string())
    } else if transition == "none" {
        let v_in: String = (0..n).map(|i| format!("[v{i}]")).collect();
        let a_in: String = (0..n).map(|i| format!("[a{i}]")).collect();
        filters.push(format!("{v_in}concat=n={n}:v=1:a=0[vj]"));
        filters.push(format!("{a_in}concat=n={n}:v=0:a=1[aj]"));
        ("vj".to_string(), "aj".to_string())
    } else {
        let mut prev = "v0".to_string();
        let mut offset = 0.0_f64;
        for i in 1..n {
            offset += durations[i - 1] - d;
            let out = format!("vx{i}");
            filters.push(format!(
                "[{prev}][v{i}]xfade=transition={transition}:duration={d:.3}:offset={offset:.3}[{out}]"
            ));
            prev = out;
        }
        let video_label = prev;
        let mut prev = "a0".to_string();
        for i in 1..n {
            let out = format!("ax{i}");
            filters.push(format!("[{prev}][a{i}]acrossfade=d={d:.3}:c1=tri:c2=tri[{out}]"));
            prev = out;
        }
        (video_label, prev)
    };

    let mut vsteps: Vec<String> = Vec::new();
    if json_truthy(variant.get("mirror")) {
        vsteps.push("hflip".to_string());
    }
    if json_truthy(variant.get("color")) {
        vsteps.push("eq=contrast=1.06:saturation=1.16:brightness=0.015".to_string());
    }
    if (speed - 1.0).abs() > 1e-6 {
        vsteps.push(format!("setpts=PTS/{speed:.4}"));
    }
    let title_mode = cfg.get("title_mode").and_then(|v| v.as_str()).unwrap_or("none");
    let title_text = item
        .get("title")
        .map(|v| py_text(Some(v)))
        .unwrap_or_default()
        .trim()
        .to_string();
    let mut title_file: Option<String> = None;
    let mut wrapped_title: Option<String> = None;
    if title_mode != "none" && !title_text.is_empty() {
        let Some(font) = font_path.filter(|f| !f.is_empty()) else {
            return Err(render_error(
                "找不到可用的中文字体，无法把标题烧录进视频。",
                "请在「设置」里指定字体文件（ttf/ttc），或把标题呈现改为「不显示标题」。",
            ));
        };
        let (_fontsize, max_units, max_lines) = title_metrics(title_mode, width, height);
        let wrapped = wrap_title(&title_text, max_units, max_lines);
        if !wrapped.is_empty() {
            let index = item.get("index").and_then(|v| v.as_i64()).unwrap_or(0);
            let name = format!("title_{index:03}.txt");
            if let Some(dir) = workdir {
                fs::create_dir_all(dir)?;
                fs::write(dir.join(&name), wrapped.as_bytes())?;
            }
            title_file = Some(name.clone());
            wrapped_title = Some(wrapped);
            vsteps.push(drawtext_filter(font, &name, title_mode, width, height));
        }
    }
    if vsteps.is_empty() {
        vsteps.push("null".to_string());
    }
    filters.push(format!("[{video_label}]{}[vout]", vsteps.join(",")));

    let orig_vol = json_f64(cfg.get("original_volume").unwrap_or(&Value::Null), 1.0);
    let bgm_vol = json_f64(cfg.get("bgm_volume").unwrap_or(&Value::Null), 0.25);
    let mut asteps: Vec<String> = Vec::new();
    if (speed - 1.0).abs() > 1e-6 {
        asteps.push(format!("atempo={speed:.4}"));
    }
    asteps.push(format!("volume={orig_vol:.3}"));
    if let Some(idx) = bgm_index {
        filters.push(format!("[{audio_label}]{}[aorig]", asteps.join(",")));
        let fade_d = 1.0_f64.min(total_duration / 4.0);
        let fade_start = (total_duration - fade_d).max(0.0);
        filters.push(format!(
            "[{idx}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS,atrim=start=0:end={total_duration:.3},volume={bgm_vol:.3},afade=t=out:st={fade_start:.3}:d={fade_d:.3}[abgm]"
        ));
        filters.push(
            "[aorig][abgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.95:level=disabled[aout]".to_string(),
        );
    } else {
        filters.push(format!("[{audio_label}]{}[aout]", asteps.join(",")));
    }

    let filter_complex = filters.join(";");
    let mut args: Vec<String> = vec![
        ffmpeg_path.to_string(),
        "-y".to_string(),
        "-hide_banner".to_string(),
        "-loglevel".to_string(),
        "info".to_string(),
        "-nostats".to_string(),
        "-progress".to_string(),
        "pipe:1".to_string(),
    ];
    args.extend(inputs);
    args.push("-filter_complex".to_string());
    args.push(filter_complex.clone());
    for item_arg in [
        "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt",
        "yuv420p", "-r", "30", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-t",
    ] {
        args.push(item_arg.to_string());
    }
    args.push(format!("{total_duration:.3}"));
    args.push("-movflags".to_string());
    args.push("+faststart".to_string());
    if !title_text.is_empty() {
        args.push("-metadata".to_string());
        args.push(format!("title={title_text}"));
    }
    args.push("-f".to_string());
    args.push("mp4".to_string());
    args.push(output_path.to_string());

    Ok(RenderSpec {
        args,
        expected_duration: total_duration,
        filter_complex,
        width,
        height,
        title_text: wrapped_title,
        title_file,
    })
}

/// Host-side render spec for actual execution (`render.build`): real paths, the
/// title text file is written into `workdir` (like the legacy desktop builder).
/// Payload: `{ffmpeg, output, workdir, config, item, probes, font}`.
pub fn render_build_value(payload: &Value) -> CoreResult<Value> {
    let ffmpeg = payload
        .get("ffmpeg")
        .map(|v| py_text(Some(v)))
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "ffmpeg".to_string());
    let output = payload.get("output").map(|v| py_text(Some(v))).unwrap_or_default();
    let workdir = payload
        .get("workdir")
        .map(|v| py_text(Some(v)))
        .filter(|s| !s.is_empty());
    let config = payload.get("config").cloned().unwrap_or_else(|| json!({}));
    let item = payload.get("item").cloned().unwrap_or_else(|| json!({}));
    let probes = payload
        .get("probes")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let font: Option<String> = payload
        .get("font")
        .map(|v| py_text(Some(v)))
        .filter(|s| !s.is_empty());
    let spec = build_render_spec(
        &ffmpeg,
        &output,
        workdir.as_deref().map(Path::new),
        &config,
        &item,
        &probes,
        font.as_deref(),
    )?;
    Ok(json!({
        "args": spec.args,
        "expected_duration": spec.expected_duration,
        "filter_complex": spec.filter_complex,
        "width": spec.width,
        "height": spec.height,
        "title_text": spec.title_text,
        "title_file": spec.title_file,
    }))
}

/// Platform-neutral `mixfleet.render-spec` contract view (token paths).
pub fn render_spec_contract(payload: &Value) -> CoreResult<Value> {
    let config = payload.get("config").cloned().unwrap_or_else(|| json!({}));
    let item = payload.get("item").cloned().unwrap_or_else(|| json!({}));
    let probes = payload
        .get("probes")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let font: Option<String> = match payload.get("font") {
        None => Some("<FONT>".to_string()),
        Some(Value::Null) => None,
        Some(v) => Some(py_text(Some(v))),
    };
    let ffmpeg = payload.get("ffmpeg").map(|v| py_text(Some(v))).unwrap_or_else(|| "<FFMPEG>".to_string());

    let mut legacy_item = item.clone();
    if let Some(segments) = legacy_item.get_mut("segments").and_then(|v| v.as_array_mut()) {
        for seg in segments.iter_mut() {
            if let Some(obj) = seg.as_object_mut() {
                let material = obj.get("material").cloned().unwrap_or(Value::Null);
                obj.remove("material");
                obj.insert("file".to_string(), json!(format!("<ASSETS>/{}", py_text(Some(&material)))));
            }
        }
    }
    if let Some(obj) = legacy_item.as_object_mut() {
        let bgm = obj.get("bgm").cloned().unwrap_or(Value::Null);
        match bgm {
            Value::String(s) if !s.is_empty() => {
                obj.insert("bgm".to_string(), json!(format!("<ASSETS>/{s}")));
            }
            _ => {
                obj.insert("bgm".to_string(), Value::Null);
            }
        }
    }
    let output = match payload.get("output") {
        Some(Value::String(s)) if !s.is_empty() => s.clone(),
        _ => {
            let filename = item
                .get("filename")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .unwrap_or_else(|| {
                    let index = item.get("index").and_then(|v| v.as_i64()).unwrap_or(1);
                    format!("mix_{index:03}.mp4")
                });
            format!("<OUT>/{filename}")
        }
    };
    let spec = build_render_spec(&ffmpeg, &output, None, &config, &legacy_item, &probes, font.as_deref())?;
    Ok(json!({
        "contract": "mixfleet.render-spec",
        "version": 1,
        "width": spec.width,
        "height": spec.height,
        "fps": FPS,
        "expected_duration": super::round3(spec.expected_duration),
        "video": {"codec": "libx264", "preset": "veryfast", "crf": 21, "pix_fmt": "yuv420p"},
        "audio": {"codec": "aac", "bitrate": "160k", "sample_rate": 48000, "channels": 2},
        "filter_complex": spec.filter_complex,
        "args": spec.args,
        "title_text": spec.title_text,
        "title_file": spec.title_file,
    }))
}
