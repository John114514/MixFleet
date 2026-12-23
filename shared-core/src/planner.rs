//! Deterministic material pairing and option validation for the mix pipeline.
//! Ported 1:1 from `mixfleet/pipeline/planner.py` + `mixfleet/seams/mix.py`
//! (`contract_plan`). Planning is pure apart from listing folders.

use crate::error::{CoreError, CoreResult};
use crate::platforms::py_text;
use serde_json::{json, Map, Value};
use std::cmp::Ordering;
use std::fs;
use std::path::{Component, Path, PathBuf};

pub const VIDEO_EXTS: &[&str] = &[".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".ts", ".wmv", ".mpg", ".mpeg"];
pub const AUDIO_EXTS: &[&str] = &[".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".wma", ".opus"];
pub const ASPECT_CHOICES: &[&str] = &["9:16", "16:9", "1:1", "source"];
pub const TRANSITIONS: &[&str] = &["none", "fade", "dissolve", "fadeblack", "wipeleft", "slideleft", "circleopen"];
pub const TITLE_MODES: &[&str] = &["none", "burn", "subtitle"];
pub const VARIANTS: &[&str] = &["mirror", "color", "speed"];
pub const MAX_COUNT: i64 = 200;
/// Explicit manifest (issue #24): at most 3 videos (hook / body / ending).
pub const MATERIAL_ROLES: &[&str] = &["hook", "body", "ending"];
pub const MAX_EXPLICIT_VIDEOS: usize = 3;

fn validation(message: impl Into<String>, hint: impl Into<String>) -> CoreError {
    CoreError::validation_hint(message, hint)
}

// ---------------------------------------------------------------- natural sort

#[derive(Debug, Clone, PartialEq, Eq)]
enum NaturalPart {
    Num(u64),
    Str(String),
}

impl Ord for NaturalPart {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (NaturalPart::Num(a), NaturalPart::Num(b)) => a.cmp(b),
            (NaturalPart::Str(a), NaturalPart::Str(b)) => a.cmp(b),
            (NaturalPart::Num(a), NaturalPart::Str(b)) => a.to_string().cmp(b),
            (NaturalPart::Str(a), NaturalPart::Num(b)) => a.cmp(&b.to_string()),
        }
    }
}

impl PartialOrd for NaturalPart {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

fn natural_key(text: &str) -> Vec<NaturalPart> {
    let lowered = text.to_lowercase();
    let mut parts = Vec::new();
    let mut current = String::new();
    let mut current_is_digits = false;
    let flush = |parts: &mut Vec<NaturalPart>, current: &mut String, is_digits: bool| {
        if current.is_empty() {
            return;
        }
        if is_digits {
            parts.push(NaturalPart::Num(current.parse::<u64>().unwrap_or(u64::MAX)));
        } else {
            parts.push(NaturalPart::Str(std::mem::take(current)));
        }
        current.clear();
    };
    for ch in lowered.chars() {
        let is_digit = ch.is_ascii_digit();
        if !current.is_empty() && is_digit != current_is_digits {
            flush(&mut parts, &mut current, current_is_digits);
        }
        current.push(ch);
        current_is_digits = is_digit;
    }
    flush(&mut parts, &mut current, current_is_digits);
    parts
}

// ---------------------------------------------------------------- path helpers

/// Lexical absolute path resolution similar to `Path(p).expanduser().resolve()`
/// (without following symlinks). Returns the string form used by adapters.
pub fn resolve_path(raw: &str) -> String {
    let trimmed = raw.trim().trim_matches('"').trim();
    let expanded = if let Some(rest) = trimmed.strip_prefix('~') {
        let home = std::env::var("USERPROFILE")
            .or_else(|_| std::env::var("HOME"))
            .unwrap_or_default();
        format!("{home}{rest}")
    } else {
        trimmed.to_string()
    };
    let path = Path::new(&expanded);
    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")).join(path)
    };
    let mut normalized = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                if !normalized.pop() {
                    normalized.push("..");
                }
            }
            other => normalized.push(other.as_os_str()),
        }
    }
    normalized.to_string_lossy().to_string()
}

fn extension_lower(path: &Path) -> String {
    match path.extension() {
        Some(ext) => format!(".{}", ext.to_string_lossy().to_lowercase()),
        None => String::new(),
    }
}

/// List media files of a folder (non-recursive, dotfiles skipped, natural sort).
pub fn list_media_files(directory: &str, exts: &[&str]) -> CoreResult<Vec<PathBuf>> {
    let path = PathBuf::from(directory);
    if !path.exists() {
        return Err(validation(
            format!("文件夹不存在：{}", path.display()),
            "请检查路径是否填写正确，或重新选择文件夹。",
        ));
    }
    if !path.is_dir() {
        return Err(validation(
            format!("不是文件夹：{}", path.display()),
            "请选择存放素材的文件夹，而不是单个文件。",
        ));
    }
    let entries = fs::read_dir(&path).map_err(|err| {
        validation(
            format!("无法读取文件夹：{}（{err}）", path.display()),
            "请检查文件夹权限后重试。",
        )
    })?;
    let mut files: Vec<PathBuf> = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('.') {
            continue;
        }
        let entry_path = entry.path();
        let is_file = fs::metadata(&entry_path).map(|m| m.is_file()).unwrap_or(false);
        if !is_file {
            continue;
        }
        if exts.contains(&extension_lower(&entry_path).as_str()) {
            files.push(entry_path);
        }
    }
    files.sort_by(|a, b| {
        let an = a.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        let bn = b.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        natural_key(&an).cmp(&natural_key(&bn))
    });
    Ok(files)
}

// ---------------------------------------------------------------- config

fn folder(raw: &Map<String, Value>, key: &str) -> String {
    match raw.get(key) {
        None | Some(Value::Null) => String::new(),
        Some(value) => py_text(Some(value)).trim().trim_matches('"').to_string(),
    }
}

fn role_label(role: &str) -> &'static str {
    match role {
        "hook" => "钩子",
        "body" => "正文",
        "ending" => "结尾",
        "bgm" => "配乐",
        _ => "素材",
    }
}

fn supported_list(exts: &[&str]) -> String {
    let mut sorted: Vec<&str> = exts.to_vec();
    sorted.sort();
    sorted.join(", ")
}

/// Validate an explicit ordered material manifest (issue #24):
/// `materials` = [{role: hook|body|ending, file: path}] with body required,
/// at most 3 videos in total and each role at most once, plus an optional
/// `bgm` audio file. Returns the normalized materials in canonical order
/// (hook → body → ending) and the optional bgm path.
pub fn normalize_materials(raw: &Value) -> CoreResult<(Vec<Value>, Option<String>)> {
    let Some(obj) = raw.as_object() else {
        return Err(CoreError::validation("混剪参数格式不正确。"));
    };
    let Some(items) = obj.get("materials").and_then(|v| v.as_array()) else {
        return Err(validation("素材清单格式不正确。", "素材清单需要是带角色和文件路径的列表。"));
    };
    let mut roles_seen: Vec<String> = Vec::new();
    let mut picked: Vec<(String, String)> = Vec::new();
    let mut video_count: usize = 0;
    for (idx, item) in items.iter().enumerate() {
        let Some(entry) = item.as_object() else {
            return Err(validation(
                format!("第 {} 个素材格式不正确。", idx + 1),
                "每个素材需要包含角色（role）和文件路径（file）。",
            ));
        };
        let role_raw = entry.get("role").map(|v| py_text(Some(v))).unwrap_or_default();
        let role = role_raw.trim().to_lowercase();
        if !MATERIAL_ROLES.contains(&role.as_str()) {
            let shown = if role_raw.trim().is_empty() { "（空）".to_string() } else { role_raw.trim().to_string() };
            return Err(validation(
                format!("素材角色无效：{shown}。"),
                "角色只能是：钩子（hook）/ 正文（body）/ 结尾（ending）。",
            ));
        }
        let file_raw = entry.get("file").map(|v| py_text(Some(v))).unwrap_or_default();
        let file_trimmed = file_raw.trim();
        if file_trimmed.is_empty() {
            return Err(validation(
                format!("「{}」还没有选择文件。", role_label(&role)),
                "请先为这个位置选择素材。",
            ));
        }
        let resolved = resolve_path(file_trimmed);
        let path = Path::new(&resolved);
        if !path.is_file() {
            return Err(validation(
                format!("找不到{}文件：{}", role_label(&role), resolved),
                "文件可能已被移动或删除，请重新选择。",
            ));
        }
        let ext = extension_lower(path);
        if !VIDEO_EXTS.contains(&ext.as_str()) {
            return Err(validation(
                format!("「{}」不是支持的视频格式：{}", role_label(&role), basename(path)),
                format!("支持的视频格式：{}", supported_list(VIDEO_EXTS)),
            ));
        }
        video_count += 1;
        if video_count > MAX_EXPLICIT_VIDEOS {
            return Err(validation(
                format!("视频最多选 {MAX_EXPLICIT_VIDEOS} 个（钩子、正文、结尾各 1 个）。"),
                "请先移除多余的视频再开始混剪。",
            ));
        }
        if roles_seen.iter().any(|r| r == &role) {
            return Err(validation(
                format!("「{}」只能选 1 个视频。", role_label(&role)),
                "同一个位置不能重复放入多个素材，请移除多余的视频。",
            ));
        }
        roles_seen.push(role.clone());
        picked.push((role, resolved));
    }
    if !roles_seen.iter().any(|r| r == "body") {
        return Err(validation(
            "缺少正文视频：请至少选择 1 个正文视频。",
            "正文是成片的主体，必须选择。",
        ));
    }
    let mut materials: Vec<Value> = Vec::new();
    for role in MATERIAL_ROLES {
        if let Some((_, file)) = picked.iter().find(|(r, _)| r == role) {
            materials.push(json!({"role": role, "file": file}));
        }
    }
    let bgm_raw = folder(obj, "bgm");
    let bgm = if bgm_raw.is_empty() {
        None
    } else {
        let resolved = resolve_path(&bgm_raw);
        let path = Path::new(&resolved);
        if !path.is_file() {
            return Err(validation(
                format!("找不到配乐文件：{resolved}"),
                "文件可能已被移动或删除，请重新选择。",
            ));
        }
        let ext = extension_lower(path);
        if !AUDIO_EXTS.contains(&ext.as_str()) {
            return Err(validation(
                format!("配乐不是支持的音频格式：{}", basename(path)),
                format!("支持的音频格式：{}", supported_list(AUDIO_EXTS)),
            ));
        }
        Some(resolved)
    };
    Ok((materials, bgm))
}

fn has_explicit_materials(cfg: &Value) -> bool {
    cfg.get("materials").map(|v| v.is_array()).unwrap_or(false)
}

fn has_bgm(cfg: &Value) -> bool {
    !cfg_str(cfg, "bgm_dir").is_empty() || !cfg_str(cfg, "bgm").is_empty()
}

fn to_float(value: Option<&Value>, default: f64, name: &str) -> CoreResult<f64> {
    match value {
        None => Ok(default),
        Some(Value::Null) => Ok(default),
        Some(Value::String(s)) if s.is_empty() => Ok(default),
        Some(Value::Number(n)) => Ok(n.as_f64().unwrap_or(default)),
        Some(Value::String(s)) => s
            .trim()
            .parse::<f64>()
            .map_err(|_| CoreError::validation(format!("{name} 必须是数字。"))),
        Some(Value::Bool(b)) => Ok(if *b { 1.0 } else { 0.0 }),
        Some(_) => Err(CoreError::validation(format!("{name} 必须是数字。"))),
    }
}

fn to_bool(value: Option<&Value>) -> bool {
    match value {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Some(Value::String(s)) => {
            let lowered = s.trim().to_lowercase();
            matches!(lowered.as_str(), "1" | "true" | "yes" | "on")
        }
        _ => false,
    }
}

fn parse_titles(raw_titles: Option<&Value>, titles_text: Option<&Value>) -> Vec<String> {
    let mut lines: Vec<String> = Vec::new();
    match raw_titles {
        Some(Value::Array(items)) => {
            for item in items {
                lines.push(py_text(Some(item)));
            }
        }
        Some(Value::String(s)) if !s.trim().is_empty() => {
            lines.extend(s.split('\n').map(|l| l.trim_end_matches('\r').to_string()));
        }
        _ => {
            if let Some(Value::String(s)) = titles_text {
                if !s.trim().is_empty() {
                    lines.extend(s.split('\n').map(|l| l.trim_end_matches('\r').to_string()));
                }
            }
        }
    }
    lines
        .into_iter()
        .map(|line| line.trim().trim_start_matches('\u{feff}').trim().to_string())
        .filter(|line| !line.is_empty())
        .collect()
}

fn parse_count(value: Option<&Value>) -> CoreResult<i64> {
    match value {
        None => Ok(1),
        Some(Value::Number(n)) => n
            .as_i64()
            .or_else(|| n.as_f64().map(|f| f.trunc() as i64))
            .ok_or_else(|| CoreError::validation("生成条数必须是整数。")),
        Some(Value::String(s)) => s
            .trim()
            .parse::<i64>()
            .map_err(|_| CoreError::validation("生成条数必须是整数。")),
        Some(Value::Bool(b)) => Ok(if *b { 1 } else { 0 }),
        _ => Err(CoreError::validation("生成条数必须是整数。")),
    }
}

fn safe_prefix(value: Option<&Value>) -> String {
    let raw = match value {
        None | Some(Value::Null) => "mix".to_string(),
        Some(v) => py_text(Some(v)),
    };
    let trimmed = raw.trim();
    let prefix: String = trimmed
        .chars()
        .filter(|ch| {
            !matches!(ch, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') && (*ch as u32) >= 32
        })
        .collect();
    let prefix = prefix.trim_matches(|ch| ch == ' ' || ch == '.').to_string();
    let cut: String = prefix.chars().take(30).collect();
    if cut.is_empty() {
        "mix".to_string()
    } else {
        cut
    }
}

fn py_round(value: f64, digits: usize) -> f64 {
    let text = format!("{:.*}", digits, value);
    text.parse::<f64>().unwrap_or(value)
}

pub fn resolutions() -> Vec<(&'static str, Vec<(&'static str, (i64, i64))>)> {
    vec![
        (
            "1080p",
            vec![("9:16", (1080, 1920)), ("16:9", (1920, 1080)), ("1:1", (1080, 1080))],
        ),
        (
            "720p",
            vec![("9:16", (720, 1280)), ("16:9", (1280, 720)), ("1:1", (720, 720))],
        ),
        (
            "480p",
            vec![("9:16", (480, 854)), ("16:9", (854, 480)), ("1:1", (480, 480))],
        ),
    ]
}

fn resolution_size(resolution: &str, aspect: &str) -> Option<(i64, i64)> {
    for (res, rows) in resolutions() {
        if res == resolution {
            for (asp, size) in rows {
                if asp == aspect {
                    return Some(size);
                }
            }
        }
    }
    None
}

fn resolution_exists(resolution: &str) -> bool {
    resolutions().iter().any(|(res, _)| *res == resolution)
}

/// Validate and fill defaults. Mirrors `planner.normalize_config`.
///
/// Two input shapes share the same option validation:
/// * folder scan (legacy desktop / compat): `hooks_dir` / `bodies_dir` /
///   `endings_dir` / `bgm_dir`;
/// * explicit manifest (issue #24): `materials` = ordered `[{role, file}]`
///   (hook → body → ending, body required) + optional `bgm` file. No folder
///   is scanned in this mode — only the listed files are used.
pub fn normalize_config(raw: &Value) -> CoreResult<Value> {
    let Some(raw_obj) = raw.as_object() else {
        return Err(CoreError::validation("混剪参数格式不正确。"));
    };
    if let Some(materials_value) = raw_obj.get("materials") {
        if !materials_value.is_null() {
            let (materials, bgm) = normalize_materials(raw)?;
            let mut cfg = normalize_common(raw_obj)?;
            if let Some(obj) = cfg.as_object_mut() {
                obj.insert("materials".to_string(), json!(materials));
                obj.insert("bgm".to_string(), json!(bgm));
            }
            return Ok(cfg);
        }
    }
    let bodies_raw = folder(raw_obj, "bodies_dir");
    if bodies_raw.is_empty() {
        return Err(validation(
            "请先选择「正文」素材文件夹。",
            "正文素材是每条成片的主体，必须至少包含一个视频文件。",
        ));
    }
    let cfg = normalize_common(raw_obj)?;
    let hooks_dir = cfg_str(&cfg, "hooks_dir").to_string();
    let bodies_dir = cfg_str(&cfg, "bodies_dir").to_string();
    let endings_dir = cfg_str(&cfg, "endings_dir").to_string();
    let bgm_dir = cfg_str(&cfg, "bgm_dir").to_string();
    if !hooks_dir.is_empty() {
        list_media_files(&hooks_dir, VIDEO_EXTS)?;
    }
    let bodies = list_media_files(&bodies_dir, VIDEO_EXTS)?;
    if bodies.is_empty() {
        return Err(validation(
            "「正文」文件夹里没有找到视频文件。",
            format!("支持的格式：{}", supported_list(VIDEO_EXTS)),
        ));
    }
    if !endings_dir.is_empty() {
        list_media_files(&endings_dir, VIDEO_EXTS)?;
    }
    if !bgm_dir.is_empty() {
        let bgms = list_media_files(&bgm_dir, AUDIO_EXTS)?;
        if bgms.is_empty() {
            return Err(validation(
                "BGM 文件夹里没有找到音频文件。",
                format!("支持的格式：{}", supported_list(AUDIO_EXTS)),
            ));
        }
    }
    Ok(cfg)
}

fn resolve_optional_dir(raw: &str) -> String {
    if raw.is_empty() {
        String::new()
    } else {
        resolve_path(raw)
    }
}

/// Shared option parsing (count / aspect / resolution / transition / title /
/// volumes / variants / prefix + folder fields). Directory validation happens
/// in `normalize_config`; explicit manifests bypass folder scanning entirely.
fn normalize_common(raw_obj: &Map<String, Value>) -> CoreResult<Value> {
    let hooks_dir = resolve_optional_dir(&folder(raw_obj, "hooks_dir"));
    let bodies_dir = resolve_optional_dir(&folder(raw_obj, "bodies_dir"));
    let endings_dir = resolve_optional_dir(&folder(raw_obj, "endings_dir"));
    let bgm_dir = resolve_optional_dir(&folder(raw_obj, "bgm_dir"));

    let count = parse_count(raw_obj.get("count"))?;
    if !(1..=MAX_COUNT).contains(&count) {
        return Err(validation(
            format!("生成条数需在 1 到 {MAX_COUNT} 之间。"),
            "一次生成太多会占用大量磁盘和时间，建议分批。",
        ));
    }
    let aspect_raw = match raw_obj.get("aspect") {
        None => "9:16".to_string(),
        Some(v) => py_text(Some(v)),
    };
    if !ASPECT_CHOICES.contains(&aspect_raw.as_str()) {
        return Err(validation(
            "画幅选项无效。",
            format!("可选：{}", ASPECT_CHOICES.join(" / ")),
        ));
    }
    let resolution_raw = match raw_obj.get("resolution") {
        None => "1080p".to_string(),
        Some(v) => py_text(Some(v)),
    };
    if !resolution_exists(&resolution_raw) {
        return Err(validation(
            "清晰度选项无效。",
            "可选：1080p / 720p / 480p",
        ));
    }
    let transition_raw = match raw_obj.get("transition") {
        None => "fade".to_string(),
        Some(v) => {
            let text = py_text(Some(v));
            if text.is_empty() { "none".to_string() } else { text }
        }
    };
    if !TRANSITIONS.contains(&transition_raw.as_str()) {
        return Err(validation(
            "转场类型无效。",
            format!("可选：{}", TRANSITIONS.join(" / ")),
        ));
    }
    let mut td = to_float(raw_obj.get("transition_duration"), 0.5, "转场时长")?;
    if !(0.0..=2.0).contains(&td) {
        return Err(CoreError::validation("转场时长需在 0 到 2 秒之间。"));
    }
    if transition_raw == "none" {
        td = 0.0;
    } else if td <= 0.0 {
        return Err(validation(
            "已选择转场效果，转场时长必须大于 0 秒。",
            "不想使用转场时，请把转场类型改为「无」。",
        ));
    }
    let title_mode_raw = match raw_obj.get("title_mode") {
        None => "none".to_string(),
        Some(v) => {
            let text = py_text(Some(v));
            if text.is_empty() { "none".to_string() } else { text }
        }
    };
    if !TITLE_MODES.contains(&title_mode_raw.as_str()) {
        return Err(validation(
            "标题呈现方式无效。",
            format!("可选：{}", TITLE_MODES.join(" / ")),
        ));
    }
    let titles = parse_titles(raw_obj.get("titles"), raw_obj.get("titles_text"));
    if title_mode_raw != "none" && titles.is_empty() {
        return Err(validation(
            "已选择标题呈现方式，但标题表是空的。",
            "请粘贴至少一行标题，或导入 TXT 标题表；不需要标题时请选择「不显示标题」。",
        ));
    }
    let bgm_volume = to_float(raw_obj.get("bgm_volume"), 0.25, "配乐音量")?;
    let original_volume = to_float(raw_obj.get("original_volume"), 1.0, "原声音量")?;
    if !(0.0..=1.0).contains(&bgm_volume) || !(0.0..=1.0).contains(&original_volume) {
        return Err(CoreError::validation("音量需在 0% 到 100% 之间。"));
    }
    let speed_factor = to_float(raw_obj.get("speed_factor"), 1.08, "变速倍率")?;
    if !(0.8..=1.25).contains(&speed_factor) || (speed_factor - 1.0).abs() < 0.01 {
        return Err(validation(
            "变速倍率需在 0.8 到 1.25 之间，且不能等于 1.0。",
            "轻微变速即可，过大容易影响观感和音频音调。",
        ));
    }

    Ok(json!({
        "hooks_dir": hooks_dir,
        "bodies_dir": bodies_dir,
        "endings_dir": endings_dir,
        "count": count,
        "aspect": aspect_raw,
        "resolution": resolution_raw,
        "transition": transition_raw,
        "transition_duration": py_round(td, 2),
        "title_mode": title_mode_raw,
        "titles": titles,
        "bgm_dir": bgm_dir,
        "bgm_volume": py_round(bgm_volume, 3),
        "original_volume": py_round(original_volume, 3),
        "variant_mirror": to_bool(raw_obj.get("variant_mirror")),
        "variant_color": to_bool(raw_obj.get("variant_color")),
        "variant_speed": to_bool(raw_obj.get("variant_speed")),
        "speed_factor": py_round(speed_factor, 3),
        "name_prefix": safe_prefix(raw_obj.get("name_prefix")),
    }))
}

fn cfg_str<'a>(cfg: &'a Value, key: &str) -> &'a str {
    cfg.get(key).and_then(|v| v.as_str()).unwrap_or("")
}

fn cfg_bool(cfg: &Value, key: &str) -> bool {
    cfg.get(key).and_then(|v| v.as_bool()).unwrap_or(false)
}

fn cfg_i64(cfg: &Value, key: &str) -> i64 {
    cfg.get(key).and_then(|v| v.as_i64()).unwrap_or(0)
}

fn cfg_f64(cfg: &Value, key: &str) -> f64 {
    cfg.get(key).and_then(|v| v.as_f64()).unwrap_or(0.0)
}

fn basename(path: &Path) -> String {
    path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default()
}

/// Expand a normalized config into concrete per-output items (internal paths).
pub fn build_plan(cfg: &Value) -> CoreResult<Value> {
    let hooks_dir = cfg_str(cfg, "hooks_dir");
    let bodies_dir = cfg_str(cfg, "bodies_dir");
    let endings_dir = cfg_str(cfg, "endings_dir");
    let bgm_dir = cfg_str(cfg, "bgm_dir");
    // Explicit manifest mode (issue #24): only the listed files are used, in
    // canonical order hook → body → ending; no folder is scanned.
    let (hooks, bodies, endings, bgms) = if has_explicit_materials(cfg) {
        let mut hooks: Vec<PathBuf> = Vec::new();
        let mut bodies: Vec<PathBuf> = Vec::new();
        let mut endings: Vec<PathBuf> = Vec::new();
        if let Some(materials) = cfg.get("materials").and_then(|v| v.as_array()) {
            for m in materials {
                let role = m.get("role").and_then(|v| v.as_str()).unwrap_or("");
                let file = m.get("file").and_then(|v| v.as_str()).unwrap_or("");
                if file.is_empty() {
                    continue;
                }
                match role {
                    "hook" => hooks.push(PathBuf::from(file)),
                    "body" => bodies.push(PathBuf::from(file)),
                    "ending" => endings.push(PathBuf::from(file)),
                    _ => {}
                }
            }
        }
        if bodies.is_empty() {
            return Err(validation(
                "缺少正文视频：请至少选择 1 个正文视频。",
                "正文是成片的主体，必须选择。",
            ));
        }
        let bgm_path = cfg_str(cfg, "bgm");
        let bgms = if bgm_path.is_empty() { Vec::new() } else { vec![PathBuf::from(bgm_path)] };
        (hooks, bodies, endings, bgms)
    } else {
        let hooks = if hooks_dir.is_empty() { Vec::new() } else { list_media_files(hooks_dir, VIDEO_EXTS)? };
        let bodies = list_media_files(bodies_dir, VIDEO_EXTS)?;
        let endings = if endings_dir.is_empty() { Vec::new() } else { list_media_files(endings_dir, VIDEO_EXTS)? };
        let bgms = if bgm_dir.is_empty() { Vec::new() } else { list_media_files(bgm_dir, AUDIO_EXTS)? };
        (hooks, bodies, endings, bgms)
    };

    let hook_choices: Vec<Option<PathBuf>> = if hooks.is_empty() {
        vec![None]
    } else {
        hooks.iter().cloned().map(Some).collect()
    };
    let ending_choices: Vec<Option<PathBuf>> = if endings.is_empty() {
        vec![None]
    } else {
        endings.iter().cloned().map(Some).collect()
    };
    let mut combos: Vec<(Option<PathBuf>, PathBuf, Option<PathBuf>)> = Vec::new();
    for h in &hook_choices {
        for b in &bodies {
            for e in &ending_choices {
                combos.push((h.clone(), b.clone(), e.clone()));
            }
        }
    }

    let options: Vec<&str> = VARIANTS
        .iter()
        .copied()
        .filter(|name| cfg_bool(cfg, &format!("variant_{name}")))
        .collect();
    let k = options.len();
    let pattern_count: i64 = if k == 0 { 1 } else { 1 << k };
    let total_combos = combos.len() as i64;
    let distinct_total = total_combos * pattern_count;
    let count = cfg_i64(cfg, "count");
    let titles: Vec<String> = cfg
        .get("titles")
        .and_then(|v| v.as_array())
        .map(|arr| arr.iter().map(|v| py_text(Some(v))).collect())
        .unwrap_or_default();
    let transition = cfg_str(cfg, "transition");
    let transition_duration = cfg_f64(cfg, "transition_duration");
    let original_volume = cfg_f64(cfg, "original_volume");
    let speed_factor = cfg_f64(cfg, "speed_factor");
    let name_prefix = cfg_str(cfg, "name_prefix");

    let mut warnings: Vec<String> = Vec::new();
    if !hooks_dir.is_empty() && hooks.is_empty() {
        warnings.push("「钩子」文件夹里没有视频文件，已忽略该文件夹。".to_string());
    }
    if !endings_dir.is_empty() && endings.is_empty() {
        warnings.push("「结尾」文件夹里没有视频文件，已忽略该文件夹。".to_string());
    }
    if count > distinct_total {
        warnings.push(format!(
            "素材组合与变体合计只能产生 {distinct_total} 条不同成片，当前 {count} 条中会有重复。建议增加素材，或开启更多变体开关。"
        ));
    }
    if !titles.is_empty() && count > titles.len() as i64 {
        warnings.push(format!(
            "标题表只有 {} 条，超出的成片会循环使用前面的标题。",
            titles.len()
        ));
    }
    if transition != "none" && transition_duration > 1.5 {
        warnings.push("转场时长较长，单条成片节奏会明显变慢。".to_string());
    }
    if !bgms.is_empty() && original_volume <= 0.0 {
        warnings.push("原声音量为 0，成片只保留配乐。".to_string());
    }

    let mut items: Vec<Value> = Vec::new();
    for i in 0..count {
        let combo_index = i % total_combos;
        let cycle = i / total_combos;
        let (h, b, e) = &combos[combo_index as usize];
        let mask: i64 = if k == 0 || cycle == 0 {
            0
        } else {
            ((cycle - 1) % (pattern_count - 1)) + 1
        };
        let mut mirror = false;
        let mut color = false;
        let mut speed = 1.0_f64;
        for (bit, name) in options.iter().enumerate() {
            let on = (mask & (1 << bit)) != 0;
            match *name {
                "speed" => speed = if on { speed_factor } else { 1.0 },
                "mirror" => mirror = on,
                "color" => color = on,
                _ => {}
            }
        }
        let mut segments: Vec<Value> = Vec::new();
        if let Some(hook) = h {
            segments.push(json!({"role": "hook", "file": hook.to_string_lossy()}));
        }
        segments.push(json!({"role": "body", "file": b.to_string_lossy()}));
        if let Some(ending) = e {
            segments.push(json!({"role": "ending", "file": ending.to_string_lossy()}));
        }
        let title = if titles.is_empty() { String::new() } else { titles[(i as usize) % titles.len()].clone() };
        let bgm_value = if bgms.is_empty() {
            Value::Null
        } else {
            Value::String(bgms[(i as usize) % bgms.len()].to_string_lossy().to_string())
        };
        items.push(json!({
            "index": i + 1,
            "filename": format!("{name_prefix}_{:03}.mp4", i + 1),
            "title": title,
            "segments": segments,
            "variant": {"mirror": mirror, "color": color, "speed": speed},
            "bgm": bgm_value,
            "combo_index": combo_index,
            "cycle": cycle,
        }));
    }
    let summary = json!({
        "count": items.len(),
        "distinct_max": distinct_total,
        "combinations_total": total_combos,
        "variant_patterns": pattern_count,
        "variants_enabled": options,
        "hook_count": hooks.len(),
        "body_count": bodies.len(),
        "ending_count": endings.len(),
        "bgm_count": bgms.len(),
        "title_count": titles.len(),
        "aspect": cfg_str(cfg, "aspect"),
        "resolution": cfg_str(cfg, "resolution"),
        "transition": transition,
        "transition_duration": transition_duration,
        "title_mode": cfg_str(cfg, "title_mode"),
        "warnings": warnings,
    });
    Ok(json!({"items": items, "summary": summary}))
}

fn options_view(cfg: &Value) -> Value {
    json!({
        "count": cfg_i64(cfg, "count"),
        "aspect": cfg_str(cfg, "aspect"),
        "resolution": cfg_str(cfg, "resolution"),
        "transition": cfg_str(cfg, "transition"),
        "transition_duration": cfg_f64(cfg, "transition_duration"),
        "title_mode": cfg_str(cfg, "title_mode"),
        "titles": cfg.get("titles").cloned().unwrap_or_else(|| json!([])),
        "bgm": has_bgm(cfg),
        "bgm_volume": cfg_f64(cfg, "bgm_volume"),
        "original_volume": cfg_f64(cfg, "original_volume"),
        "variant_mirror": cfg_bool(cfg, "variant_mirror"),
        "variant_color": cfg_bool(cfg, "variant_color"),
        "variant_speed": cfg_bool(cfg, "variant_speed"),
        "speed_factor": cfg_f64(cfg, "speed_factor"),
        "name_prefix": cfg_str(cfg, "name_prefix"),
    })
}

/// Platform-neutral `mixfleet.mix-plan` contract view (materials by filename).
pub fn contract_plan(raw: &Value) -> CoreResult<Value> {
    let cfg = normalize_config(raw)?;
    let plan = build_plan(&cfg)?;
    let mut contract_items: Vec<Value> = Vec::new();
    if let Some(items) = plan.get("items").and_then(|v| v.as_array()) {
        for item in items {
            let segments: Vec<Value> = item
                .get("segments")
                .and_then(|v| v.as_array())
                .map(|arr| {
                    arr.iter()
                        .map(|seg| {
                            let file = seg.get("file").and_then(|v| v.as_str()).unwrap_or("");
                            json!({
                                "role": seg.get("role").cloned().unwrap_or(Value::Null),
                                "material": basename(Path::new(file)),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let bgm = match item.get("bgm") {
                Some(Value::String(s)) if !s.is_empty() => Value::String(basename(Path::new(s))),
                _ => Value::Null,
            };
            let variant = item.get("variant").cloned().unwrap_or_else(|| json!({}));
            contract_items.push(json!({
                "index": item.get("index").cloned().unwrap_or(Value::Null),
                "filename": item.get("filename").cloned().unwrap_or(Value::Null),
                "title": item.get("title").cloned().unwrap_or(Value::Null),
                "segments": segments,
                "variant": {
                    "mirror": variant.get("mirror").and_then(|v| v.as_bool()).unwrap_or(false),
                    "color": variant.get("color").and_then(|v| v.as_bool()).unwrap_or(false),
                    "speed": variant.get("speed").cloned().unwrap_or(json!(1.0)),
                },
                "bgm": bgm,
                "combo_index": item.get("combo_index").cloned().unwrap_or(Value::Null),
                "cycle": item.get("cycle").cloned().unwrap_or(Value::Null),
            }));
        }
    }
    Ok(json!({
        "contract": "mixfleet.mix-plan",
        "version": 1,
        "options": options_view(&cfg),
        "items": contract_items,
        "summary": plan.get("summary").cloned().unwrap_or_else(|| json!({})),
    }))
}

/// Target output size for a config and optional first segment size.
pub fn target_size(cfg: &Value, first_segment_size: Option<(i64, i64)>) -> (i64, i64) {
    if cfg_str(cfg, "aspect") == "source" {
        match first_segment_size {
            Some((w, h)) => {
                let even_w = if w - w % 2 < 2 { 2 } else { w - w % 2 };
                let even_h = if h - h % 2 < 2 { 2 } else { h - h % 2 };
                (even_w.max(2), even_h.max(2))
            }
            None => (1080, 1920),
        }
    } else {
        resolution_size(cfg_str(cfg, "resolution"), cfg_str(cfg, "aspect")).unwrap_or((1080, 1920))
    }
}

pub fn config_summary(cfg: &Value) -> Value {
    let variant_flags: Map<String, Value> = VARIANTS
        .iter()
        .filter(|name| cfg_bool(cfg, &format!("variant_{name}")))
        .map(|name| ((*name).to_string(), json!(true)))
        .collect();
    let variants: Vec<&str> = VARIANTS.iter().copied().filter(|name| variant_flags.contains_key(*name)).collect();
    json!({
        "count": cfg_i64(cfg, "count"),
        "aspect": cfg_str(cfg, "aspect"),
        "resolution": cfg_str(cfg, "resolution"),
        "transition": cfg_str(cfg, "transition"),
        "transition_duration": cfg_f64(cfg, "transition_duration"),
        "title_mode": cfg_str(cfg, "title_mode"),
        "titles": cfg.get("titles").and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0),
        "bgm": has_bgm(cfg),
        "variants": variants,
    })
}
