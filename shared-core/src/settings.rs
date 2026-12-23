//! Shared settings (SettingsV1 is the 6-key projection; raw store keeps legacy
//! desktop keys). Ported from `mixfleet/config.py::Settings`.

use crate::migration::SETTINGS_V1_KEYS;
use crate::platforms::py_text;
use serde_json::{json, Map, Value};

pub const SETTINGS_KEYS: &[&str] = &[
    "ffmpeg_path",
    "ffprobe_path",
    "font_path",
    "sau_command",
    "sau_dir",
    "sau_cookies_dir",
    "login_timeout_seconds",
    "min_interval_minutes",
    "max_per_account_per_day",
];

pub fn defaults() -> Value {
    json!({
        "ffmpeg_path": "",
        "ffprobe_path": "",
        "font_path": "",
        "sau_command": "",
        "sau_dir": "",
        "sau_cookies_dir": "",
        "login_timeout_seconds": 180,
        "min_interval_minutes": 10,
        "max_per_account_per_day": 5,
    })
}

fn limits(key: &str) -> (i64, i64) {
    match key {
        "login_timeout_seconds" => (30, 1800),
        "min_interval_minutes" => (0, 1440),
        "max_per_account_per_day" => (1, 100),
        _ => (-1_000_000_000, 1_000_000_000),
    }
}

fn int_coerce(value: &Value) -> Option<i64> {
    match value {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f.trunc() as i64)),
        Value::String(s) => {
            let trimmed = s.trim();
            trimmed.parse::<i64>().ok().or_else(|| {
                // Python int("15") accepts optional sign only; anything else fails.
                None
            })
        }
        Value::Bool(b) => Some(if *b { 1 } else { 0 }),
        _ => None,
    }
}

/// Coerce arbitrary JSON into the full raw settings shape.
pub fn coerce(raw: &Value) -> Value {
    let defaults_value = defaults();
    let default_obj = defaults_value.as_object().expect("defaults object");
    let raw_obj = raw.as_object();
    let mut out = Map::new();
    for key in SETTINGS_KEYS {
        let default = default_obj.get(*key).cloned().unwrap_or(Value::Null);
        let value = raw_obj
            .and_then(|obj| obj.get(*key))
            .cloned()
            .unwrap_or_else(|| default.clone());
        let coerced = if default.is_i64() || default.is_u64() {
            match int_coerce(&value) {
                Some(n) => {
                    let (lo, hi) = limits(key);
                    json!(n.clamp(lo, hi))
                }
                None => default.clone(),
            }
        } else if *key == "sau_command" {
            if let Some(arr) = value.as_array() {
                Value::Array(
                    arr.iter()
                        .map(|v| py_text(Some(v)).trim().to_string())
                        .filter(|s| !s.is_empty())
                        .map(Value::String)
                        .collect(),
                )
            } else if value.is_null() {
                json!("")
            } else {
                json!(py_text(Some(&value)).trim())
            }
        } else if value.is_null() {
            json!("")
        } else {
            json!(py_text(Some(&value)).trim())
        };
        out.insert((*key).to_string(), coerced);
    }
    Value::Object(out)
}

/// Load settings from raw JSON text; corrupt input falls back to defaults.
pub fn load_from_text(text: Option<&str>) -> Value {
    match text {
        Some(text) => match serde_json::from_str::<Value>(text) {
            Ok(value) if value.is_object() => coerce(&value),
            _ => defaults(),
        },
        None => defaults(),
    }
}

/// Merge a patch into current settings (only known keys survive; numeric clamp).
pub fn update(current: &Value, patch: &Value) -> Value {
    let mut merged = current.as_object().cloned().unwrap_or_default();
    if let Some(patch_obj) = patch.as_object() {
        for key in SETTINGS_KEYS {
            if let Some(value) = patch_obj.get(*key) {
                merged.insert((*key).to_string(), value.clone());
            }
        }
    }
    coerce(&Value::Object(merged))
}

/// SettingsV1 contract projection (6 shared keys).
pub fn contract_view(settings: &Value) -> Value {
    let mut out = Map::new();
    if let Some(obj) = settings.as_object() {
        for key in SETTINGS_V1_KEYS {
            if let Some(value) = obj.get(*key) {
                out.insert((*key).to_string(), value.clone());
            }
        }
    }
    Value::Object(out)
}

/// The pre-issue-07 desktop-only `sau_*` values found in the raw settings
/// store, projected for the vendored-engine migration (issue #07). Empty
/// values are omitted.
pub fn contract_view_legacy(settings: &Value) -> Value {
    let mut out = Map::new();
    if let Some(obj) = settings.as_object() {
        for key in ["sau_command", "sau_dir", "sau_cookies_dir"] {
            if let Some(value) = obj.get(key) {
                let empty = match value {
                    Value::String(s) => s.trim().is_empty(),
                    Value::Array(a) => a.is_empty(),
                    Value::Null => true,
                    _ => false,
                };
                if !empty {
                    out.insert(key.to_string(), value.clone());
                }
            }
        }
    }
    Value::Object(out)
}
