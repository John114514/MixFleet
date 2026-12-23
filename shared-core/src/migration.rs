//! Migration package manifest + login-state / cookie exclusion policy (contract v1).
//! Ported from `mixfleet/contracts/migration.py`.

use serde_json::{json, Map, Value};

pub const CONTRACT: &str = "mixfleet.migration-manifest";
pub const VERSION: i64 = 1;
pub const SCHEMA_VERSION: i64 = 1;

pub const REQUIRED_EXCLUDED: &[&str] = &["cookies", "login_state", "browser_profiles", "qr_codes", "credentials"];
pub const SETTINGS_V1_KEYS: &[&str] = &[
    "ffmpeg_path",
    "ffprobe_path",
    "font_path",
    "login_timeout_seconds",
    "min_interval_minutes",
    "max_per_account_per_day",
];
pub const ACCOUNT_EXPORT_FIELDS: &[&str] = &[
    "id",
    "platform",
    "alias",
    "status",
    "status_message",
    "last_checked",
    "created_at",
];
pub const ENTRY_KINDS: &[&str] = &["state", "settings", "task_log", "media", "other"];

const FORBIDDEN_SEGMENTS: &[&str] = &["cookies", "cookie", "sau_cookies", "login_state", "secrets", "credentials"];
const FORBIDDEN_FILENAMES: &[&str] = &["credentials.json", "auth.json", "token.json", "tokens.json"];
const EXCLUDED_STATE_KEYS: &[&str] = &[
    "login",
    "cookie",
    "cookies",
    "cookie_file",
    "cookie_present",
    "qr_path",
    "qr_found",
    "sau_account",
    "sau_cookies_dir",
    "storage_state",
    "log_tail",
    "password",
    "token",
    "tokens",
    "access_token",
    "refresh_token",
];

fn is_drive_prefixed(path: &str) -> bool {
    let bytes = path.as_bytes();
    bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':'
}

pub fn forbidden_path_reason(path: &str) -> Option<&'static str> {
    if path.trim().is_empty() {
        return Some("empty_path");
    }
    let normalized = path.replace('\\', "/");
    if normalized.starts_with('/') || is_drive_prefixed(&normalized) {
        return Some("absolute_path");
    }
    let segments: Vec<&str> = normalized.split('/').filter(|seg| !seg.is_empty() && *seg != ".").collect();
    if segments.is_empty() || segments.iter().any(|seg| *seg == "..") {
        return Some("unsafe_path");
    }
    let lowered: Vec<String> = segments.iter().map(|seg| seg.to_lowercase()).collect();
    for seg in &lowered[..lowered.len() - 1] {
        if seg.contains("cookie") {
            return Some("cookie_store");
        }
        if seg.contains("login_state") || seg.contains("login-state") {
            return Some("login_state");
        }
        if seg.contains("login_qr") || seg.contains("login-qr") {
            return Some("login_qr");
        }
        if FORBIDDEN_SEGMENTS.contains(&seg.as_str()) || seg.contains("credential") || seg == "secrets" {
            return Some("credential_store");
        }
        if seg == "profile" || seg.ends_with("-profile") || seg.ends_with("_profile") {
            return Some("browser_profile");
        }
        if seg.contains("profile")
            && ["chromium", "chrome", "edge", "webview", "browser"].iter().any(|tag| seg.contains(tag))
        {
            return Some("browser_profile");
        }
    }
    let filename = lowered[lowered.len() - 1].as_str();
    if filename.contains("cookie") {
        return Some("cookie_store");
    }
    if filename.contains("qrcode") || filename.contains("login_qr") || filename.contains("login-qr") {
        return Some("login_qr");
    }
    if filename.contains("storage_state")
        || filename.contains("storagestate")
        || filename.starts_with("session.")
        || filename.starts_with("session_")
    {
        return Some("login_state");
    }
    if FORBIDDEN_FILENAMES.contains(&filename) || filename.contains("credential") || filename.starts_with("token") {
        return Some("credential_file");
    }
    None
}

pub fn find_forbidden_entries(paths: &[String]) -> Vec<Value> {
    paths
        .iter()
        .filter_map(|path| {
            forbidden_path_reason(path).map(|reason| json!({"path": path, "reason": reason}))
        })
        .collect()
}

/// Keys that are never allowed to leave a device: login/session state, cookie
/// stores, QR login artifacts and account credentials. Shared by the export
/// projection (`strip_excluded`) and the import content scan (issue #13) so a
/// package that smuggles any of these into its content is rejected.
pub fn excluded_key_reason(key: &str) -> Option<&'static str> {
    let lower = key.to_lowercase();
    if EXCLUDED_STATE_KEYS.contains(&lower.as_str()) {
        return Some("excluded_state_key");
    }
    if lower.contains("cookie") {
        return Some("cookie_field");
    }
    if lower.starts_with("login_") && lower != "login_timeout_seconds" {
        return Some("login_state_field");
    }
    // Platform cookie names: a JSON object keyed by these is a cookie dump.
    if COOKIE_KEY_NAMES.contains(&lower.as_str()) {
        return Some("cookie_field");
    }
    None
}

/// Cookie names seen in login dumps for the supported platforms (Douyin etc.).
pub const COOKIE_KEY_NAMES: &[&str] = &[
    "sessionid",
    "sessionid_ss",
    "ttwid",
    "passport_csrf_token",
    "passport_auth_status",
    "s_v_web_id",
    "safecenter",
    "odin_tt",
    "uid_tt",
    "sid_tt",
    "sid_guard",
];

/// Strong free-text signatures of cookie / session material inside non-JSON
/// payloads (e.g. a `notes.txt` or `cookies.txt` smuggled as `other`). Short
/// bare words are avoided because failure messages can legitimately mention
/// "Cookie" / "sessionid" in prose; only dump-shaped fragments are matched.
pub const COOKIE_CONTENT_SIGNATURES: &[&str] = &[
    "sessionid=",
    "sessionid_ss=",
    "\"sessionid\"",
    "sessionid\":",
    "ttwid=",
    "passport_csrf_token=",
    "s_v_web_id=",
    "sid_guard=",
    "Set-Cookie:",
    "set-cookie:",
    "Cookie:",
    "Netscape HTTP Cookie File",
    "mozilla_cookies",
    "sau_cookies",
    "storage_state",
    "cookie_file",
    "cookie_present",
    "\"cookies\"",
];

pub fn find_forbidden_text_signature(text: &str) -> Option<&'static str> {
    COOKIE_CONTENT_SIGNATURES.iter().copied().find(|sig| text.contains(sig))
}

pub fn sanitize_account(account: &Value) -> Value {
    match account.as_object() {
        None => json!({}),
        Some(obj) => {
            let mut out = Map::new();
            for key in ACCOUNT_EXPORT_FIELDS {
                if let Some(value) = obj.get(*key) {
                    out.insert((*key).to_string(), value.clone());
                }
            }
            Value::Object(out)
        }
    }
}

pub fn strip_excluded(value: &Value) -> Value {
    match value {
        Value::Object(obj) => {
            let mut out = Map::new();
            for (key, child) in obj {
                if excluded_key_reason(key).is_some() {
                    continue;
                }
                out.insert(key.clone(), strip_excluded(child));
            }
            Value::Object(out)
        }
        Value::Array(items) => Value::Array(items.iter().map(strip_excluded).collect()),
        other => other.clone(),
    }
}

pub fn sanitize_settings_for_export(settings: &Value) -> Value {
    match settings.as_object() {
        None => json!({}),
        Some(obj) => {
            let mut out = Map::new();
            for key in SETTINGS_V1_KEYS {
                if let Some(value) = obj.get(*key) {
                    out.insert((*key).to_string(), value.clone());
                }
            }
            Value::Object(out)
        }
    }
}

pub fn sanitize_state_for_export(state: &Value) -> Result<Value, String> {
    let obj = state.as_object().ok_or_else(|| "state must be an object".to_string())?;
    let get_or = |key: &str| obj.get(key).cloned().unwrap_or_else(|| json!([]));
    let accounts = obj
        .get("accounts")
        .and_then(|v| v.as_array())
        .map(|arr| arr.iter().filter(|a| a.is_object()).map(sanitize_account).collect::<Vec<_>>())
        .unwrap_or_default();
    let mut publish_tasks = strip_excluded(&get_or("publish_tasks"));
    if let Some(tasks) = publish_tasks.as_array_mut() {
        for task in tasks.iter_mut() {
            if let Some(items) = task.get_mut("items").and_then(|v| v.as_array_mut()) {
                for receipt in items.iter_mut() {
                    if let Some(obj) = receipt.as_object_mut() {
                        if !obj.contains_key("outcome_unknown") {
                            let status = obj.get("status").and_then(|v| v.as_str()).unwrap_or("");
                            let message = obj.get("message").and_then(|v| v.as_str()).unwrap_or("");
                            let hint = obj.get("hint").and_then(|v| v.as_str()).unwrap_or("");
                            let unknown = crate::states::receipt_outcome_unknown(status, message, hint);
                            obj.insert("outcome_unknown".to_string(), Value::Bool(unknown));
                        }
                    }
                }
            }
        }
    }
    Ok(json!({
        "schema_version": SCHEMA_VERSION,
        "mix_tasks": strip_excluded(&get_or("mix_tasks")),
        "publish_tasks": publish_tasks,
        "accounts": accounts,
        "templates": strip_excluded(&get_or("templates")),
        "previews": strip_excluded(&get_or("previews")),
    }))
}

pub fn make_entry(path: &str, kind: &str, size: i64, sha256: &str) -> Value {
    json!({"path": path, "kind": kind, "size": size, "sha256": sha256})
}

/// Build a manifest; returns Err(message) if any entry is forbidden or source invalid.
pub fn build_manifest(
    package_id: &str,
    created_at: &str,
    source: &str,
    entries: &[Value],
    schema_version: i64,
) -> Result<Value, String> {
    if source != "desktop" && source != "android" {
        return Err("source must be 'desktop' or 'android'".to_string());
    }
    let paths: Vec<String> = entries
        .iter()
        .map(|e| match e.get("path") {
            Some(Value::String(s)) => s.clone(),
            Some(Value::Null) | None => String::new(),
            Some(other) => other.to_string(),
        })
        .collect();
    let hits = find_forbidden_entries(&paths);
    if !hits.is_empty() {
        return Err(format!(
            "forbidden entries in migration package: {}",
            serde_json::to_string(&hits).unwrap_or_default()
        ));
    }
    let total_bytes: i64 = entries
        .iter()
        .map(|e| e.get("size").and_then(|s| s.as_i64()).unwrap_or(0))
        .sum();
    Ok(json!({
        "contract": CONTRACT,
        "version": VERSION,
        "package_id": package_id,
        "created_at": created_at,
        "source": source,
        "schema_version": schema_version,
        "excluded": REQUIRED_EXCLUDED,
        "entries": entries,
        "totals": {"entries": entries.len(), "bytes": total_bytes},
    }))
}

fn hex64_lowercase(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn validate_manifest(manifest: &Value) -> Vec<String> {
    let mut errors: Vec<String> = Vec::new();
    let Some(obj) = manifest.as_object() else {
        return vec!["manifest must be an object".to_string()];
    };
    if obj.get("contract").and_then(|v| v.as_str()) != Some(CONTRACT) {
        errors.push(format!("contract must be {CONTRACT:?}"));
    }
    if obj.get("version").and_then(|v| v.as_i64()) != Some(VERSION) {
        errors.push(format!("version must be {VERSION}"));
    }
    if obj.get("schema_version").and_then(|v| v.as_i64()) != Some(SCHEMA_VERSION) {
        errors.push(format!("schema_version must be {SCHEMA_VERSION}"));
    }
    let source = obj.get("source").and_then(|v| v.as_str()).unwrap_or("");
    if source != "desktop" && source != "android" {
        errors.push("source must be 'desktop' or 'android'".to_string());
    }
    let excluded_ok = match obj.get("excluded").and_then(|v| v.as_array()) {
        Some(arr) => {
            let mut items: Vec<String> = arr.iter().map(|v| v.as_str().unwrap_or("").to_string()).collect();
            items.sort();
            let mut expected: Vec<String> = REQUIRED_EXCLUDED.iter().map(|s| s.to_string()).collect();
            expected.sort();
            items == expected
        }
        None => false,
    };
    if !excluded_ok {
        errors.push(format!("excluded must declare exactly {REQUIRED_EXCLUDED:?}"));
    }
    let Some(entries) = obj.get("entries").and_then(|v| v.as_array()) else {
        errors.push("entries must be an array".to_string());
        return errors;
    };
    let mut seen: Vec<String> = Vec::new();
    let mut total_bytes: i64 = 0;
    for (i, entry) in entries.iter().enumerate() {
        let Some(entry_obj) = entry.as_object() else {
            errors.push(format!("entries[{i}] must be an object"));
            continue;
        };
        let path = entry_obj.get("path").and_then(|v| v.as_str()).unwrap_or("");
        if let Some(reason) = forbidden_path_reason(path) {
            errors.push(format!("entries[{i}].path {path:?} is forbidden ({reason})"));
            continue;
        }
        if seen.iter().any(|p| p == path) {
            errors.push(format!("entries[{i}].path {path:?} is duplicated"));
        }
        seen.push(path.to_string());
        let kind = entry_obj.get("kind").and_then(|v| v.as_str()).unwrap_or("");
        if !ENTRY_KINDS.contains(&kind) {
            errors.push(format!("entries[{i}].kind {kind:?} is not supported"));
        }
        match entry_obj.get("size") {
            Some(Value::Number(n)) if n.as_i64().is_some() && n.as_i64().unwrap() >= 0 => {
                total_bytes += n.as_i64().unwrap();
            }
            _ => errors.push(format!("entries[{i}].size must be a non-negative integer")),
        }
        let sha = entry_obj.get("sha256").and_then(|v| v.as_str()).unwrap_or("");
        if !hex64_lowercase(sha) {
            errors.push(format!("entries[{i}].sha256 must be 64 lowercase hex characters"));
        }
    }
    if let Some(totals) = obj.get("totals").and_then(|v| v.as_object()) {
        if totals.get("entries").and_then(|v| v.as_i64()) != Some(entries.len() as i64) {
            errors.push("totals.entries does not match entries length".to_string());
        }
        if totals.get("bytes").and_then(|v| v.as_i64()) != Some(total_bytes) {
            errors.push("totals.bytes does not match sum of entry sizes".to_string());
        }
    }
    errors
}
