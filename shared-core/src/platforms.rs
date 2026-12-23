//! Publish rules: platform capabilities, field / schedule / alias validation,
//! failure-hint classification and receipt views. Ported from
//! `mixfleet/publish/platforms.py` + `publishing.publish_failure_hint`.

use crate::error::CoreError;
use crate::states;
use serde_json::{json, Value};

#[derive(Debug, Clone, Copy)]
pub struct PlatformSpec {
    pub key: &'static str,
    pub name: &'static str,
    pub sau: &'static str,
    pub role: &'static str,
    pub supports_schedule: bool,
    pub title_max: Option<u32>,
    pub tags_max: Option<u32>,
    pub schedule_min_hours: f64,
    pub schedule_max_days: f64,
    pub description: &'static str,
}

pub const PLATFORM_LIST: &[PlatformSpec] = &[
    PlatformSpec {
        key: "douyin",
        name: "抖音",
        sau: "douyin",
        role: "primary",
        supports_schedule: true,
        title_max: None,
        tags_max: None,
        schedule_min_hours: 2.0,
        schedule_max_days: 14.0,
        description: "抖音创作者中心，支持视频定时发布。",
    },
    PlatformSpec {
        key: "xiaohongshu",
        name: "小红书",
        sau: "xiaohongshu",
        role: "primary",
        supports_schedule: true,
        title_max: Some(20),
        tags_max: Some(10),
        schedule_min_hours: 2.0,
        schedule_max_days: 14.0,
        description: "小红书创作服务平台，标题最多 20 字、话题最多 10 个。",
    },
    PlatformSpec {
        key: "tencent",
        name: "视频号",
        sau: "tencent",
        role: "primary",
        supports_schedule: true,
        title_max: None,
        tags_max: None,
        schedule_min_hours: 2.0,
        schedule_max_days: 14.0,
        description: "微信视频号，支持定时发布；若入口异常可改用快手 / 百家号。",
    },
    PlatformSpec {
        key: "kuaishou",
        name: "快手",
        sau: "kuaishou",
        role: "fallback",
        supports_schedule: true,
        title_max: None,
        tags_max: None,
        schedule_min_hours: 2.0,
        schedule_max_days: 14.0,
        description: "快手创作者平台（备用平台），支持定时发布。",
    },
    PlatformSpec {
        key: "baijiahao",
        name: "百家号",
        sau: "baijiahao",
        role: "fallback",
        supports_schedule: false,
        title_max: None,
        tags_max: None,
        schedule_min_hours: 2.0,
        schedule_max_days: 14.0,
        description: "百家号（备用平台），暂不支持定时发布。",
    },
];

pub fn get_platform(key: &str) -> Result<&'static PlatformSpec, CoreError> {
    PLATFORM_LIST
        .iter()
        .find(|spec| spec.key == key)
        .ok_or_else(|| {
            CoreError::new(
                "publish_validation_error",
                format!("不支持的平台：{key}"),
                "首版支持抖音、小红书、视频号，以及备用的快手、百家号。",
            )
        })
}

pub fn platform_json(spec: &PlatformSpec) -> Value {
    json!({
        "key": spec.key,
        "name": spec.name,
        "sau": spec.sau,
        "role": spec.role,
        "supports_schedule": spec.supports_schedule,
        "title_max": spec.title_max,
        "tags_max": spec.tags_max,
        "schedule_min_hours": spec.schedule_min_hours,
        "schedule_max_days": spec.schedule_max_days,
        "description": spec.description,
    })
}

pub fn platforms_public() -> Vec<Value> {
    PLATFORM_LIST.iter().map(platform_json).collect()
}

fn publish_error(message: impl Into<String>, hint: impl Into<String>) -> CoreError {
    CoreError::new("publish_validation_error", message, hint)
}

/// Python `str(value or "").strip()` for JSON scalars.
pub fn py_text(value: Option<&Value>) -> String {
    match value {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Bool(true)) => "True".to_string(),
        Some(Value::Bool(false)) => "False".to_string(),
        Some(other) => other.to_string(),
    }
}

pub fn validate_alias(platform: &str, alias: &str) -> Result<String, CoreError> {
    let spec = get_platform(platform)?;
    let alias = alias.trim();
    if alias.is_empty() {
        return Err(publish_error(
            "请填写账号别名。",
            format!(
                "别名只保存在本机，用来区分{}不同账号，例如「主号」「小号 A」。",
                spec.name
            ),
        ));
    }
    if alias.chars().count() > 30 {
        return Err(publish_error("账号别名最多 30 个字符。", ""));
    }
    let bad = alias.chars().any(|ch| {
        matches!(ch, '\\' | '/' | ':' | '*' | '?' | '"' | '<' | '>' | '|') || (ch as u32) < 0x20
    });
    if bad || alias == "." || alias == ".." || alias.starts_with('.') {
        return Err(publish_error(
            "账号别名不能包含 \\ / : * ? \" < > | 等特殊字符，也不能以点开头。",
            "建议使用中文、字母、数字和短横线，例如「主号-穿搭」。",
        ));
    }
    Ok(alias.to_string())
}

pub fn parse_tags(raw: Option<&Value>) -> Vec<String> {
    let items: Vec<String> = match raw {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(arr)) => arr.iter().map(|v| py_text(Some(v))).collect(),
        Some(other) => py_text(Some(other))
            .split(|c: char| c == ',' || c == '，' || c.is_whitespace())
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .collect(),
    };
    let mut cleaned: Vec<String> = Vec::new();
    for item in items {
        let tag = item.trim().trim_start_matches('#').trim().to_string();
        if !tag.is_empty() && !cleaned.contains(&tag) {
            cleaned.push(tag);
        }
    }
    cleaned
}

pub fn validate_publish_fields(
    spec: &PlatformSpec,
    title: Option<&Value>,
    desc: Option<&Value>,
    tags: Option<&Value>,
) -> Result<(String, String, Vec<String>), CoreError> {
    let title_s = py_text(title).trim().to_string();
    let desc_s = py_text(desc).trim().to_string();
    let tag_list = parse_tags(tags);
    if title_s.is_empty() {
        return Err(publish_error(
            format!("请填写发布到「{}」的标题。", spec.name),
            "标题必填；可以先在混剪任务里配置标题表，成片会自动带上标题。",
        ));
    }
    if let Some(max) = spec.title_max {
        let len = title_s.chars().count() as u32;
        if len > max {
            return Err(publish_error(
                format!("「{}」标题最多 {max} 个字符，当前 {len} 个。", spec.name),
                "请精简标题后重试（平台会截断超长标题，这里直接拦截以免发布后不一致）。",
            ));
        }
    }
    if let Some(max) = spec.tags_max {
        if tag_list.len() as u32 > max {
            return Err(publish_error(
                format!("「{}」话题标签最多 {max} 个，当前 {} 个。", spec.name, tag_list.len()),
                "请删减部分话题标签后重试。",
            ));
        }
    }
    Ok((title_s, desc_s, tag_list))
}

fn is_ascii_digits(text: &str) -> bool {
    !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit())
}

/// Howard Hinnant's days_from_civil (days since 1970-01-01).
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// Inverse of days_from_civil: returns (year, month, day).
pub fn civil_from_days(z: i64) -> (i64, i64, i64) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (if m <= 2 { y + 1 } else { y }, m, d)
}

fn valid_ymd(y: i64, m: i64, d: i64) -> bool {
    if !(1..=12).contains(&m) || d < 1 {
        return false;
    }
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    let days = [31, if leap { 29 } else { 28 }, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][(m - 1) as usize];
    d <= days
}

/// Parse `YYYY-MM-DD HH:MM` into minutes since 1970-01-01 00:00.
pub fn parse_ymdhm(text: &str) -> Option<i64> {
    let bytes = text.as_bytes();
    if bytes.len() != 16 {
        return None;
    }
    if bytes[4] != b'-' || bytes[7] != b'-' || bytes[10] != b' ' || bytes[13] != b':' {
        return None;
    }
    let num = |range: std::ops::Range<usize>| -> Option<i64> {
        let slice = &text[range];
        if !is_ascii_digits(slice) {
            return None;
        }
        slice.parse::<i64>().ok()
    };
    let y = num(0..4)?;
    let m = num(5..7)?;
    let d = num(8..10)?;
    let hh = num(11..13)?;
    let mm = num(14..16)?;
    if !valid_ymd(y, m, d) || hh > 23 || mm > 59 {
        return None;
    }
    Some(days_from_civil(y, m, d) * 1440 + hh * 60 + mm)
}

pub fn format_ymdhm(minutes: i64) -> String {
    let days = minutes.div_euclid(1440);
    let rem = minutes.rem_euclid(1440);
    let (y, m, d) = civil_from_days(days);
    format!("{:04}-{:02}-{:02} {:02}:{:02}", y, m, d, rem / 60, rem % 60)
}

/// Parse the wall-clock fields of an ISO-ish timestamp (`now` in contract cases).
pub fn parse_now_wall(now: &str) -> Result<i64, CoreError> {
    let text = now.trim().replace('T', " ");
    if text.len() < 16 {
        return Err(CoreError::internal(format!("invalid now value: {now}")));
    }
    parse_ymdhm(&text[..16]).ok_or_else(|| CoreError::internal(format!("invalid now value: {now}")))
}

pub fn normalize_schedule_text(value: Option<&Value>) -> String {
    let mut text = py_text(value).trim().to_string();
    if text.is_empty() {
        return text;
    }
    text = text.replace('T', " ");
    let text = text.trim().to_string();
    let bytes = text.as_bytes();
    let looks_date = bytes.len() >= 16
        && bytes[..4].iter().all(|b| b.is_ascii_digit())
        && bytes[4] == b'-'
        && bytes[5..7].iter().all(|b| b.is_ascii_digit())
        && bytes[7] == b'-'
        && bytes[8..10].iter().all(|b| b.is_ascii_digit())
        && bytes[10] == b' '
        && bytes[11..13].iter().all(|b| b.is_ascii_digit())
        && bytes[13] == b':'
        && bytes[14..16].iter().all(|b| b.is_ascii_digit());
    if looks_date {
        text[..16].to_string()
    } else {
        text
    }
}

pub fn validate_schedule(spec: &PlatformSpec, value: Option<&Value>, now: &str) -> Result<String, CoreError> {
    let text = normalize_schedule_text(value);
    if text.is_empty() {
        return Ok(String::new());
    }
    if !spec.supports_schedule {
        return Err(publish_error(
            format!("「{}」暂不支持定时发布。", spec.name),
            "请清空定时时间改为立即发布，或改选抖音 / 小红书 / 视频号 / 快手。",
        ));
    }
    let Some(when) = parse_ymdhm(&text) else {
        return Err(publish_error("定时时间格式不正确，应为 2026-12-22 21:30。", ""));
    };
    let now_min = parse_now_wall(now)?;
    let min_hours = spec.schedule_min_hours;
    // Both bounds are always rendered in local wall-clock time so the UI can
    // tell the user the earliest/latest settable time regardless of which side
    // the chosen value fell outside.
    let earliest = format_ymdhm(now_min + (min_hours * 60.0).round() as i64);
    let latest = format_ymdhm(now_min + (spec.schedule_max_days * 1440.0).round() as i64);
    if (when as f64) < now_min as f64 + min_hours * 60.0 {
        return Err(publish_error(
            format!(
                "「{}」定时时间太近，至少需晚于当前时间 {} 小时。",
                spec.name,
                trim_float(min_hours)
            ),
            format!("最早可设为 {earliest}（最晚可设为 {latest}）；也可以清空定时时间改为立即发布。"),
        ));
    }
    if (when as f64) > now_min as f64 + spec.schedule_max_days * 1440.0 {
        return Err(publish_error(
            format!(
                "「{}」定时时间太远，最多提前 {} 天。",
                spec.name,
                trim_float(spec.schedule_max_days)
            ),
            format!("最晚可设为 {latest}（最早可设为 {earliest}），请把时间调整到两周以内。"),
        ));
    }
    Ok(format_ymdhm(when))
}

fn trim_float(value: f64) -> String {
    if (value - value.round()).abs() < 1e-9 {
        format!("{}", value.round() as i64)
    } else {
        format!("{value}")
    }
}

pub fn publish_failure_hint(output: &str, _schedule: &str) -> (String, String) {
    let lowered = output.to_lowercase();
    let login_words = ["cookie", "login", "expired", "invalid", "扫码", "登录"];
    if login_words.iter().any(|w| lowered.contains(w)) {
        return (
            "登录状态无效或已过期，发布被平台拒绝。".to_string(),
            "请到「账号」页重新扫码登录（或先点「检测」确认状态），再回来点击「重试失败」。".to_string(),
        );
    }
    let timeout_words = ["timeout", "timed out", "net::err", "connection", "proxy"];
    if timeout_words.iter().any(|w| lowered.contains(w)) {
        return (
            "提交超时或网络异常，结果未知。".to_string(),
            "请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」，避免重复发布。".to_string(),
        );
    }
    if lowered.contains("schedule") || lowered.contains("定时") {
        return (
            "平台的定时设置未通过。".to_string(),
            "请调整定时时间（一般需晚于当前时间数小时、且不超过两周）后重试，或清空定时改为立即发布。".to_string(),
        );
    }
    let video_words = ["video", "format", "duration", "resolution", "视频"];
    if video_words.iter().any(|w| lowered.contains(w)) {
        return (
            "视频文件可能不符合平台要求，发布被拒绝。".to_string(),
            "请检查成片格式、时长与大小是否符合平台限制，必要时重新生成后再试。".to_string(),
        );
    }
    (
        "发布失败，平台未确认受理。".to_string(),
        "展开日志查看失败原因，修正后点击「重试失败」。".to_string(),
    )
}

/// Map a legacy receipt JSON object onto the `publish-receipt.v1` contract view.
pub fn receipt_view(receipt: &Value) -> Result<Value, CoreError> {
    let obj = receipt.as_object().ok_or_else(|| CoreError::internal("receipt must be an object"))?;
    let platform = obj.get("platform").and_then(|v| v.as_str()).unwrap_or("");
    let platform_name = match obj.get("platform_name").and_then(|v| v.as_str()) {
        Some(name) if !name.is_empty() => name.to_string(),
        _ => get_platform(platform)?.name.to_string(),
    };
    let status = obj.get("status").and_then(|v| v.as_str()).unwrap_or("pending").to_string();
    let message = obj.get("message").map(|v| py_text(Some(v))).unwrap_or_default();
    let hint = obj.get("hint").map(|v| py_text(Some(v))).unwrap_or_default();
    let attempts: Vec<Value> = obj
        .get("attempts")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(|raw| {
                    let status = raw.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    let status = if ["running", "success", "failed", "blocked", "cancelled"].contains(&status) {
                        status
                    } else {
                        "failed"
                    };
                    json!({
                        "started_at": raw.get("started_at").map(|v| py_text(Some(v))).unwrap_or_default(),
                        "finished_at": raw.get("finished_at").cloned().unwrap_or(Value::Null),
                        "status": status,
                        "returncode": raw.get("returncode").cloned().unwrap_or(Value::Null),
                        "message": raw.get("message").map(|v| py_text(Some(v))).unwrap_or_default(),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    let outcome_unknown = if let Some(value) = obj.get("outcome_unknown") {
        match value {
            Value::Bool(b) => *b,
            Value::Null => false,
            Value::Number(n) => n.as_f64().unwrap_or(0.0) != 0.0,
            Value::String(s) => !s.is_empty(),
            _ => true,
        }
    } else {
        states::receipt_outcome_unknown(&status, &message, &hint)
    };
    Ok(json!({
        "id": obj.get("id").cloned().unwrap_or(Value::Null),
        "platform": platform,
        "platform_name": platform_name,
        "account_id": obj.get("account_id").cloned().unwrap_or(Value::Null),
        "alias": obj.get("alias").cloned().unwrap_or(Value::Null),
        "status": status,
        "message": message,
        "hint": hint,
        "schedule": obj.get("schedule").map(|v| py_text(Some(v))).unwrap_or_default(),
        "returncode": obj.get("returncode").cloned().unwrap_or(Value::Null),
        "outcome_unknown": outcome_unknown,
        "attempts": attempts,
        "started_at": obj.get("started_at").cloned().unwrap_or(Value::Null),
        "finished_at": obj.get("finished_at").cloned().unwrap_or(Value::Null),
    }))
}
