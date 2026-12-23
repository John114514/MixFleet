//! Cross-device migration package export / import (issue #13).
//!
//! A package is a zip archive:
//!
//! ```text
//! manifest.json                 mixfleet.migration-manifest v1 (never listed in entries)
//! data/state.json               export-projected state (no login map / cookies / log tails)
//! data/settings.json            SettingsV1 — exactly the 6 shared keys
//! data/task-log.v1.jsonl        append-only task log, credential keys stripped (optional)
//! output/<task_id>/<filename>   rendered videos (STORED, verbatim bytes)
//! ```
//!
//! Export never emits cookies, login state, browser profiles, QR codes or
//! credentials: state/settings/log go through `migration::sanitize_*`, output
//! paths inside the exported state are rebased to device-neutral `output/...`
//! paths, and `migration::build_manifest` refuses any forbidden entry path.
//!
//! Import validates in a fixed order (zip structure → manifest → version gate →
//! forbidden paths → strict manifest → zip/manifest membership → per-entry
//! size+CRC-32+sha256 → content scan for smuggled login material) and only
//! then merges deterministically:
//!
//! * Records (mix tasks, publish tasks, accounts, templates, previews) are
//!   matched by `id`. Identical copies are no-ops. When both sides differ the
//!   newer one wins by `(latest timestamp, status rank)`; if that still ties the
//!   local copy is kept. Nothing is ever dropped silently: every non-identical
//!   decision becomes a conflict entry and the discarded side is archived under
//!   `data_dir/migration-conflicts/<package_id>.json` (+ discarded media files).
//! * Publish tasks additionally merge receipts per receipt id (later
//!   `finished_at`/`started_at`, then more attempts, then higher receipt status
//!   rank) so a successful receipt is never regressed by an older pending copy.
//! * Settings merge key by key: a package value fills a local key only when the
//!   local value is still the default; a non-default local value is never
//!   overwritten and is reported as a conflict.
//! * Media is written to `output_dir`; local files are only overwritten when
//!   the owning task was adopted from the package (remote copy was newer).
//! * Task logs are append-only: remote events not already present (compared
//!   without `seq`) are appended and `seq` is renumbered contiguously.

use crate::error::{CoreError, CoreResult};
use crate::migration;
use crate::settings;
use crate::storage;
use crate::zip::{self, ZipArchive, ZipBody, ZipError};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};

pub const CONFLICT_CONTRACT: &str = "mixfleet.migration-conflict-report";
pub const CONFLICT_VERSION: i64 = 1;
pub const CONFLICT_DIR: &str = "migration-conflicts";
pub const MANIFEST_FILE: &str = "manifest.json";

// ------------------------------------------------------------------ errors

fn err(code: &str, message: impl Into<String>, hint: impl Into<String>) -> CoreError {
    CoreError::new(code, message, hint)
}

fn zip_error(error: ZipError, context: &str) -> CoreError {
    match error {
        ZipError::NotZip(m) => err(
            "package_invalid_zip",
            format!("{context}：{m}"),
            "请确认选择的是 MixFleet 导出的迁移包（.zip）且文件完整。",
        ),
        ZipError::Unsupported(m) => err(
            "package_invalid_zip",
            format!("{context}：{m}"),
            "请使用 MixFleet 导出的标准迁移包（不支持 ZIP64 / 加密 / 分卷归档）。",
        ),
        ZipError::Corrupted(m) => err(
            "package_corrupted",
            format!("{context}：{m}"),
            "迁移包内容已损坏或被篡改，请重新从来源设备导出。",
        ),
        ZipError::Io(m) => CoreError::internal(format!("{context}：{m}")),
    }
}

// ------------------------------------------------------------------ helpers

fn required_str<'a>(payload: &'a Value, key: &str) -> CoreResult<&'a str> {
    payload
        .get(key)
        .and_then(|v| v.as_str())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| CoreError::validation_hint(format!("缺少参数：{key}"), ""))
}

fn sha256_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    let mut out = String::with_capacity(64);
    for byte in digest.iter() {
        out.push_str(&format!("{:02x}", byte));
    }
    out
}

/// Stream a file through SHA-256 + CRC-32 without loading it into memory.
fn hash_file(path: &Path) -> CoreResult<(String, u64, u32)> {
    use std::io::Read;
    let mut file = fs::File::open(path).map_err(|e| {
        CoreError::internal(format!("无法读取文件 {}：{e}", path.display()))
    })?;
    let mut hasher = Sha256::new();
    let mut crc = crc32fast::Hasher::new();
    let mut buf = vec![0u8; 64 * 1024];
    let mut size: u64 = 0;
    loop {
        let n = file
            .read(&mut buf)
            .map_err(|e| CoreError::internal(format!("读取文件失败 {}：{e}", path.display())))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
        crc.update(&buf[..n]);
        size += n as u64;
    }
    let mut hex = String::with_capacity(64);
    for byte in hasher.finalize().iter() {
        hex.push_str(&format!("{:02x}", byte));
    }
    Ok((hex, size, crc.finalize()))
}

fn sha256_file(path: &Path) -> CoreResult<String> {
    hash_file(path).map(|(sha, _, _)| sha)
}

/// Deterministic JSON serialization (object keys sorted recursively) used for
/// equality / conflict comparisons so key order never fakes a difference.
fn canonical_json(value: &Value) -> String {
    let mut out = String::new();
    write_canonical(value, &mut out);
    out
}

fn canonical_without_key(value: &Value, drop_key: &str) -> String {
    let mut clone = value.clone();
    if let Some(obj) = clone.as_object_mut() {
        obj.remove(drop_key);
    }
    canonical_json(&clone)
}

fn write_canonical(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(s) => out.push_str(&Value::String(s.clone()).to_string()),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_canonical(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            out.push('{');
            for (i, key) in keys.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(&Value::String((*key).clone()).to_string());
                out.push(':');
                write_canonical(&map[*key], out);
            }
            out.push('}');
        }
    }
}

fn norm_slashes(text: &str) -> String {
    text.replace('\\', "/")
}

fn norm_root(path: &Path) -> String {
    norm_slashes(&path.to_string_lossy()).trim_end_matches('/').to_string()
}

/// If `path` lives inside `root` (device output dir), return the relative part
/// (forward slashes, no leading slash). Windows drive letters compare
/// case-insensitively; other prefixes keep their case because the caller's
/// root string is produced by the same host.
fn strip_root_prefix(path: &str, root: &str) -> Option<String> {
    if root.is_empty() {
        return None;
    }
    let p = norm_slashes(path);
    let r = norm_slashes(root).trim_end_matches('/').to_string();
    if p.len() < r.len() || !p.is_char_boundary(r.len()) {
        return None;
    }
    // Compare raw bytes so a byte length that lands inside a multi-byte character
    // (e.g. "…/成片/…" vs a shorter root) can never panic on slicing.
    if !p.as_bytes()[..r.len()].eq_ignore_ascii_case(r.as_bytes()) {
        return None;
    }
    let rest = &p[r.len()..];
    if rest.is_empty() {
        return Some(String::new());
    }
    if let Some(stripped) = rest.strip_prefix('/') {
        return Some(stripped.to_string());
    }
    None
}

/// Rebase every string inside the exported state that points into the source
/// device's output dir onto the device-neutral `output/<rel>` form.
fn rebase_value_export(value: &mut Value, output_root: &str) {
    match value {
        Value::String(text) => {
            if let Some(rel) = strip_root_prefix(text, output_root) {
                *text = if rel.is_empty() { "output".to_string() } else { format!("output/{rel}") };
            }
        }
        Value::Array(items) => {
            for item in items.iter_mut() {
                rebase_value_export(item, output_root);
            }
        }
        Value::Object(map) => {
            for child in map.values_mut() {
                rebase_value_export(child, output_root);
            }
        }
        _ => {}
    }
}

/// Extract the package-relative output path from a state string. Accepts the
/// package form (`output/<task>/<file>`), absolute paths from other hosts that
/// contain `/output/`, and the Android convention (`.../out/<task>/<file>`).
fn relative_output_path(text: &str) -> Option<String> {
    let norm = norm_slashes(text);
    if let Some(rest) = norm.strip_prefix("output/") {
        return Some(rest.to_string());
    }
    if norm == "output" {
        return Some(String::new());
    }
    if let Some(idx) = norm.rfind("/output/") {
        return Some(norm[idx + "/output/".len()..].to_string());
    }
    if let Some(idx) = norm.rfind("/out/") {
        return Some(norm[idx + "/out/".len()..].to_string());
    }
    None
}

fn join_local_output(output_root: &str, rel: &str, windows_sep: bool) -> String {
    if rel.is_empty() {
        return output_root.to_string();
    }
    let sep = if windows_sep { '\\' } else { '/' };
    let rel_native = if windows_sep { rel.replace('/', "\\") } else { rel.to_string() };
    format!("{}{}{}", output_root.trim_end_matches(['/', '\\']), sep, rel_native)
}

/// Rebase `output/...` references from a package onto the importing device's
/// output dir so tasks keep pointing at their playable videos locally.
fn rebase_value_import(value: &mut Value, output_root: &str, windows_sep: bool) {
    match value {
        Value::String(text) => {
            if let Some(rel) = relative_output_path(text) {
                *text = join_local_output(output_root, &rel, windows_sep);
            }
        }
        Value::Array(items) => {
            for item in items.iter_mut() {
                rebase_value_import(item, output_root, windows_sep);
            }
        }
        Value::Object(map) => {
            for child in map.values_mut() {
                rebase_value_import(child, output_root, windows_sep);
            }
        }
        _ => {}
    }
}

/// First forbidden key (login/cookie/credential) found anywhere in a JSON tree.
fn find_forbidden_key(value: &Value, trail: &str) -> Option<(String, String)> {
    match value {
        Value::Object(map) => {
            for (key, child) in map {
                let here = if trail.is_empty() { key.clone() } else { format!("{trail}.{key}") };
                if let Some(reason) = migration::excluded_key_reason(key) {
                    return Some((here, reason.to_string()));
                }
                if let Some(hit) = find_forbidden_key(child, &here) {
                    return Some(hit);
                }
            }
            None
        }
        Value::Array(items) => {
            for (i, child) in items.iter().enumerate() {
                let here = format!("{trail}[{i}]");
                if let Some(hit) = find_forbidden_key(child, &here) {
                    return Some(hit);
                }
            }
            None
        }
        _ => None,
    }
}

fn compact_timestamp(created_at: &str) -> String {
    created_at.chars().filter(|c| c.is_ascii_alphanumeric()).collect()
}

fn safe_path_component(text: &str) -> String {
    let cleaned: String = text
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '-' || c == '_' || c == '.' { c } else { '_' })
        .collect();
    let trimmed = cleaned.trim_matches('.').to_string();
    if trimmed.is_empty() {
        "package".to_string()
    } else {
        trimmed
    }
}

// ------------------------------------------------------------------ export

struct ExportMedia {
    entry_path: String,
    local_path: PathBuf,
    size: u64,
    sha256: String,
    crc32: u32,
}

fn export_task_log(data_dir: &Path) -> Option<Vec<u8>> {
    let path = data_dir.join(storage::TASK_LOG_FILE);
    let text = fs::read_to_string(path).ok()?;
    let mut lines: Vec<String> = Vec::new();
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(value) = serde_json::from_str::<Value>(trimmed) {
            if value.is_object() {
                let cleaned = migration::strip_excluded(&value);
                lines.push(serde_json::to_string(&cleaned).unwrap_or_default());
            }
        }
    }
    if lines.is_empty() {
        None
    } else {
        let mut bytes = lines.join("\n").into_bytes();
        bytes.push(b'\n');
        Some(bytes)
    }
}

fn collect_media(state: &Value, output_dir: &Path, warnings: &mut Vec<String>) -> Vec<ExportMedia> {
    let mut out = Vec::new();
    let mut seen: BTreeSet<String> = BTreeSet::new();
    let Some(tasks) = state.get("mix_tasks").and_then(|v| v.as_array()) else {
        return out;
    };
    for task in tasks {
        let Some(task_id) = task.get("id").and_then(|v| v.as_str()) else {
            continue;
        };
        let Some(items) = task.get("items").and_then(|v| v.as_array()) else {
            continue;
        };
        for item in items {
            let Some(filename) = item.get("filename").and_then(|v| v.as_str()) else {
                continue;
            };
            if filename.is_empty() {
                continue;
            }
            let entry_path = format!("output/{task_id}/{filename}");
            if !seen.insert(entry_path.clone()) {
                continue;
            }
            if let Some(reason) = migration::forbidden_path_reason(&entry_path) {
                warnings.push(format!("跳过禁止路径的成片 {entry_path}（{reason}）"));
                continue;
            }
            let local_path = output_dir.join(task_id).join(filename);
            if !local_path.is_file() {
                warnings.push(format!("成片文件不存在，未打包：{entry_path}"));
                continue;
            }
            match hash_file(&local_path) {
                Ok((sha, size, crc)) => out.push(ExportMedia {
                    entry_path,
                    local_path,
                    size,
                    sha256: sha,
                    crc32: crc,
                }),
                Err(e) => warnings.push(format!("无法读取成片 {entry_path}：{}", e.message)),
            }
        }
    }
    out.sort_by(|a, b| a.entry_path.cmp(&b.entry_path));
    out
}

/// Export a migration package. Payload:
/// `{data_dir, package_path, source, output_dir?, created_at?, package_id?, include_media?}`.
pub fn export(payload: &Value) -> CoreResult<Value> {
    let data_dir = PathBuf::from(required_str(payload, "data_dir")?);
    let package_path = PathBuf::from(required_str(payload, "package_path")?);
    let source = required_str(payload, "source")?;
    if source != "desktop" && source != "android" {
        return Err(CoreError::validation("source 必须是 desktop 或 android"));
    }
    let output_dir = payload
        .get("output_dir")
        .and_then(|v| v.as_str())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir.join("output"));
    let created_at = payload
        .get("created_at")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(storage::iso_now);
    let include_media = payload.get("include_media").and_then(|v| v.as_bool()).unwrap_or(true);
    let mut warnings: Vec<String> = Vec::new();

    let state_path = data_dir.join(storage::STATE_FILE);
    if !state_path.is_file() {
        return Err(err(
            "state_missing",
            format!("数据目录中没有 {}，无法导出迁移包。", storage::STATE_FILE),
            "请确认 data_dir 指向包含任务状态的数据目录。",
        ));
    }
    let state = storage::load_state(&data_dir);
    let mut state_export = migration::sanitize_state_for_export(&state).map_err(CoreError::validation)?;
    let output_root = norm_root(&output_dir);
    rebase_value_export(&mut state_export, &output_root);

    // Settings: desktop keeps `settings.json`, Android keeps `state.settings`.
    let settings_file = data_dir.join("settings.json");
    let raw_settings = if settings_file.is_file() {
        fs::read_to_string(&settings_file)
            .ok()
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
            .unwrap_or_else(|| json!({}))
    } else if let Some(embedded) = state.get("settings") {
        embedded.clone()
    } else {
        json!({})
    };
    let settings_export = migration::sanitize_settings_for_export(&settings::coerce(&raw_settings));

    let state_bytes = format!("{}\n", serde_json::to_string_pretty(&state_export)?).into_bytes();
    let settings_bytes = format!("{}\n", serde_json::to_string_pretty(&settings_export)?).into_bytes();
    let log_bytes = export_task_log(&data_dir);
    let media = if include_media {
        collect_media(&state, &output_dir, &mut warnings)
    } else {
        Vec::new()
    };

    let mut entries: Vec<Value> = Vec::new();
    entries.push(migration::make_entry(
        "data/state.json",
        "state",
        state_bytes.len() as i64,
        &sha256_hex(&state_bytes),
    ));
    entries.push(migration::make_entry(
        "data/settings.json",
        "settings",
        settings_bytes.len() as i64,
        &sha256_hex(&settings_bytes),
    ));
    if let Some(bytes) = &log_bytes {
        entries.push(migration::make_entry(
            "data/task-log.v1.jsonl",
            "task_log",
            bytes.len() as i64,
            &sha256_hex(bytes),
        ));
    }
    for item in &media {
        entries.push(migration::make_entry(
            &item.entry_path,
            "media",
            item.size as i64,
            &item.sha256,
        ));
    }

    let package_id = payload
        .get("package_id")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            let seed = format!(
                "{created_at}|{source}|{}",
                entries
                    .iter()
                    .map(|e| e.to_string())
                    .collect::<Vec<_>>()
                    .join(";")
            );
            let digest = sha256_hex(seed.as_bytes());
            format!("mig-{}-{}-{}", compact_timestamp(&created_at), source, &digest[..8])
        });
    let manifest = migration::build_manifest(
        &package_id,
        &created_at,
        source,
        &entries,
        migration::SCHEMA_VERSION,
    )
    .map_err(|message| {
        err(
            "package_export_forbidden",
            format!("无法生成迁移包清单：{message}"),
            "导出内容命中了 cookies / login_state / credentials 等禁止路径；请检查任务或成片文件名。",
        )
    })?;
    let manifest_errors = migration::validate_manifest(&manifest);
    if !manifest_errors.is_empty() {
        return Err(CoreError::internal(format!(
            "导出的迁移包清单未通过自检：{}",
            manifest_errors.join("; ")
        )));
    }
    let manifest_bytes = format!("{}\n", serde_json::to_string_pretty(&manifest)?).into_bytes();

    let mut zip_entries: Vec<(String, ZipBody)> = Vec::new();
    zip_entries.push((
        MANIFEST_FILE.to_string(),
        ZipBody::Bytes { data: &manifest_bytes, deflate: true },
    ));
    zip_entries.push((
        "data/state.json".to_string(),
        ZipBody::Bytes { data: &state_bytes, deflate: true },
    ));
    zip_entries.push((
        "data/settings.json".to_string(),
        ZipBody::Bytes { data: &settings_bytes, deflate: true },
    ));
    if let Some(bytes) = &log_bytes {
        zip_entries.push((
            "data/task-log.v1.jsonl".to_string(),
            ZipBody::Bytes { data: bytes, deflate: true },
        ));
    }
    for item in &media {
        zip_entries.push((
            item.entry_path.clone(),
            ZipBody::File {
                path: &item.local_path,
                size: item.size,
                crc32: item.crc32,
            },
        ));
    }

    let parent = package_path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));
    fs::create_dir_all(&parent)?;
    let file_name = package_path
        .file_name()
        .ok_or_else(|| CoreError::validation("package_path 必须是文件路径"))?
        .to_string_lossy()
        .to_string();
    let tmp_path = parent.join(format!(".{file_name}.tmp-{}", std::process::id()));
    zip::write_zip_file(&zip_entries, &tmp_path).map_err(|e| zip_error(e, "写入迁移包失败"))?;
    if package_path.exists() {
        let _ = fs::remove_file(&package_path);
    }
    fs::rename(&tmp_path, &package_path).map_err(|e| {
        let _ = fs::remove_file(&tmp_path);
        CoreError::internal(format!("无法落盘迁移包 {}：{e}", package_path.display()))
    })?;
    let package_size = fs::metadata(&package_path).map(|m| m.len()).unwrap_or(0);

    Ok(json!({
        "package_path": package_path.to_string_lossy(),
        "package_id": package_id,
        "source": source,
        "created_at": created_at,
        "schema_version": migration::SCHEMA_VERSION,
        "manifest_version": migration::VERSION,
        "excluded": migration::REQUIRED_EXCLUDED,
        "include_media": include_media,
        "media_included": media.len(),
        "entries": entries,
        "totals": manifest.get("totals").cloned().unwrap_or(Value::Null),
        "package_size": package_size,
        "warnings": warnings,
    }))
}

// ------------------------------------------------------------------ validation

struct ValidatedEntry {
    path: String,
    kind: String,
    sha256: String,
    bytes: Vec<u8>,
}

struct ValidatedPackage {
    package_id: String,
    source: String,
    created_at: String,
    manifest: Value,
    entries: Vec<ValidatedEntry>,
}

/// Strict manifest checks on top of `migration::validate_manifest`: the v1
/// schema forbids additional properties, so undeclared fields are rejected.
fn validate_manifest_strict(manifest: &Value) -> Vec<String> {
    let mut errors = migration::validate_manifest(manifest);
    let Some(obj) = manifest.as_object() else {
        return errors;
    };
    for key in obj.keys() {
        if ![
            "contract",
            "version",
            "package_id",
            "created_at",
            "source",
            "schema_version",
            "excluded",
            "entries",
            "totals",
        ]
        .contains(&key.as_str())
        {
            errors.push(format!("manifest 含未声明字段 {key:?}"));
        }
    }
    if obj
        .get("package_id")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().is_empty())
        .unwrap_or(true)
    {
        errors.push("package_id must be a non-empty string".to_string());
    }
    if obj
        .get("created_at")
        .and_then(|v| v.as_str())
        .map(|s| s.len() < 10)
        .unwrap_or(true)
    {
        errors.push("created_at must be an ISO-8601 string".to_string());
    }
    if let Some(entries) = obj.get("entries").and_then(|v| v.as_array()) {
        for (i, entry) in entries.iter().enumerate() {
            if let Some(eobj) = entry.as_object() {
                for key in eobj.keys() {
                    if !["path", "kind", "size", "sha256"].contains(&key.as_str()) {
                        errors.push(format!("entries[{i}] 含未声明字段 {key:?}"));
                    }
                }
            }
        }
    }
    match obj.get("totals").and_then(|v| v.as_object()) {
        Some(totals) => {
            for key in totals.keys() {
                if key != "entries" && key != "bytes" {
                    errors.push(format!("totals 含未声明字段 {key:?}"));
                }
            }
        }
        None => errors.push("totals must be an object".to_string()),
    }
    errors
}

fn scan_entry_content(path: &str, kind: &str, bytes: &[u8]) -> CoreResult<()> {
    let forbidden_content = |detail: String| {
        err(
            "package_forbidden_content",
            format!("迁移包条目 {path} 夹带了被禁止的登录态 / Cookie / 凭据内容：{detail}"),
            "迁移包不允许携带 cookies、登录态、浏览器配置、二维码或账号凭据；已拒绝整个迁移包。",
        )
    };
    match kind {
        "state" => {
            let value: Value = serde_json::from_slice(bytes).map_err(|e| {
                err(
                    "package_invalid_content",
                    format!("条目 {path} 不是合法 JSON：{e}"),
                    "迁移包内容格式错误，可能已损坏。",
                )
            })?;
            if let Some((key_path, reason)) = find_forbidden_key(&value, "") {
                return Err(forbidden_content(format!("发现字段 {key_path}（{reason}）")));
            }
        }
        "settings" => {
            let value: Value = serde_json::from_slice(bytes).map_err(|e| {
                err(
                    "package_invalid_content",
                    format!("条目 {path} 不是合法 JSON：{e}"),
                    "迁移包内容格式错误，可能已损坏。",
                )
            })?;
            let Some(obj) = value.as_object() else {
                return Err(err(
                    "package_invalid_content",
                    format!("条目 {path} 必须是 JSON 对象"),
                    "迁移包内容格式错误。",
                ));
            };
            for key in obj.keys() {
                if !migration::SETTINGS_V1_KEYS.contains(&key.as_str()) {
                    if let Some(reason) = migration::excluded_key_reason(key) {
                        return Err(forbidden_content(format!("settings 含字段 {key:?}（{reason}）")));
                    }
                    return Err(err(
                        "package_invalid_content",
                        format!("条目 {path} 含 SettingsV1 之外的键 {key:?}"),
                        "设置只允许 6 个共享键；清单可能来自不兼容版本。",
                    ));
                }
            }
        }
        "task_log" => {
            let text = match std::str::from_utf8(bytes) {
                Ok(text) => text,
                Err(_) => {
                    return Err(err(
                        "package_invalid_content",
                        format!("条目 {path} 不是 UTF-8 文本"),
                        "任务日志必须是 JSONL 文本。",
                    ))
                }
            };
            for (line_no, line) in text.lines().enumerate() {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                let value: Value = serde_json::from_str(trimmed).map_err(|e| {
                    err(
                        "package_invalid_content",
                        format!("条目 {path} 第 {} 行不是合法 JSON：{e}", line_no + 1),
                        "任务日志必须是 JSONL 文本。",
                    )
                })?;
                if let Some((key_path, reason)) = find_forbidden_key(&value, "") {
                    return Err(forbidden_content(format!(
                        "任务日志第 {} 行含字段 {key_path}（{reason}）",
                        line_no + 1
                    )));
                }
            }
        }
        "media" => {
            if !path.starts_with("output/") {
                return Err(err(
                    "package_invalid_content",
                    format!("媒体条目 {path} 必须位于 output/ 目录下"),
                    "迁移包布局不符合约定。",
                ));
            }
        }
        _ => {
            if path.ends_with(".json") {
                if let Ok(value) = serde_json::from_slice::<Value>(bytes) {
                    if let Some((key_path, reason)) = find_forbidden_key(&value, "") {
                        return Err(forbidden_content(format!("发现字段 {key_path}（{reason}）")));
                    }
                }
            }
        }
    }
    // Free-text signature sweep over any UTF-8 payload (JSON strings, notes, logs).
    if let Ok(text) = std::str::from_utf8(bytes) {
        if let Some(sig) = migration::find_forbidden_text_signature(text) {
            return Err(forbidden_content(format!("文本中发现 Cookie/会话片段 {sig:?}")));
        }
    }
    Ok(())
}

fn validate_package_bytes(data: Vec<u8>) -> CoreResult<ValidatedPackage> {
    let archive = ZipArchive::open(data).map_err(|e| zip_error(e, "迁移包不是有效的 zip 归档"))?;
    let zip_names: BTreeSet<String> = archive.members().iter().map(|m| m.name.clone()).collect();
    if !zip_names.contains(MANIFEST_FILE) {
        return Err(err(
            "package_manifest_missing",
            "迁移包缺少 manifest.json，无法校验。",
            "请使用 MixFleet 导出的完整迁移包。",
        ));
    }
    let manifest_bytes = archive
        .read(MANIFEST_FILE)
        .map_err(|e| zip_error(e, "读取 manifest.json 失败"))?;
    let manifest: Value = serde_json::from_slice(&manifest_bytes).map_err(|e| {
        err(
            "package_manifest_invalid",
            format!("manifest.json 不是合法 JSON：{e}"),
            "清单可能被篡改或损坏。",
        )
    })?;
    let Some(manifest_obj) = manifest.as_object() else {
        return Err(err(
            "package_manifest_invalid",
            "manifest.json 必须是 JSON 对象。",
            "清单可能被篡改或损坏。",
        ));
    };
    // Version gate first so newer packages get an actionable upgrade hint.
    if let Some(n) = manifest_obj.get("schema_version").and_then(|v| v.as_i64()) {
        if n > migration::SCHEMA_VERSION {
            return Err(err(
                "package_schema_too_new",
                format!(
                    "迁移包的 schema_version={n} 高于当前支持的 {}，无法导入。",
                    migration::SCHEMA_VERSION
                ),
                "请先升级 MixFleet 到较新版本后再导入该迁移包。",
            ));
        }
    }
    if let Some(n) = manifest_obj.get("version").and_then(|v| v.as_i64()) {
        if n > migration::VERSION {
            return Err(err(
                "package_version_too_new",
                format!("迁移包的清单版本 version={n} 高于当前支持的 {}。", migration::VERSION),
                "请先升级 MixFleet 到较新版本后再导入该迁移包。",
            ));
        }
    }
    let declared_paths: Vec<String> = manifest_obj
        .get("entries")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(|e| e.get("path").and_then(|p| p.as_str()).unwrap_or("").to_string())
                .collect()
        })
        .unwrap_or_default();
    let forbidden = migration::find_forbidden_entries(&declared_paths);
    if !forbidden.is_empty() {
        return Err(err(
            "package_forbidden_entry",
            format!(
                "迁移包清单声明的条目包含禁止导出的路径：{}",
                serde_json::to_string(&forbidden).unwrap_or_default()
            ),
            "迁移包不得包含 cookies、登录态、浏览器配置、二维码或凭据；已拒绝整个迁移包。",
        ));
    }
    let strict_errors = validate_manifest_strict(&manifest);
    if !strict_errors.is_empty() {
        return Err(err(
            "package_manifest_invalid",
            format!("迁移包清单校验失败：{}", strict_errors.join("; ")),
            "清单可能被篡改、损坏或由不兼容版本生成；已拒绝导入。",
        ));
    }
    let entries_meta = manifest_obj
        .get("entries")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let declared_set: BTreeSet<String> = declared_paths.iter().cloned().collect();
    // Zip members that the manifest does not declare: smuggling attempt or tamper.
    for name in &zip_names {
        if name == MANIFEST_FILE {
            continue;
        }
        if !declared_set.contains(name) {
            if let Some(reason) = migration::forbidden_path_reason(name) {
                return Err(err(
                    "package_forbidden_entry",
                    format!("迁移包 zip 夹带了禁止导出的条目 {name}（{reason}）"),
                    "迁移包不得包含 cookies、登录态、浏览器配置、二维码或凭据；已拒绝整个迁移包。",
                ));
            }
            return Err(err(
                "package_unexpected_entry",
                format!("迁移包 zip 含有清单未声明的条目：{name}"),
                "清单与包内容不一致，可能被篡改；已拒绝导入。",
            ));
        }
    }
    let mut entries: Vec<ValidatedEntry> = Vec::new();
    for meta in &entries_meta {
        let path = meta.get("path").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let kind = meta.get("kind").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let size = meta.get("size").and_then(|v| v.as_i64()).unwrap_or(-1);
        let sha = meta.get("sha256").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if !zip_names.contains(&path) {
            return Err(err(
                "package_corrupted",
                format!("迁移包缺少清单声明的条目：{path}"),
                "包内容不完整，可能被截断或篡改；请重新导出。",
            ));
        }
        let bytes = archive
            .read(&path)
            .map_err(|e| zip_error(e, &format!("读取条目 {path} 失败")))?;
        if bytes.len() as i64 != size || sha256_hex(&bytes) != sha {
            return Err(err(
                "package_corrupted",
                format!("条目 {path} 校验失败：大小或 sha256 与清单不一致（内容被篡改或损坏）"),
                "请重新从来源设备导出迁移包；不要手工修改包内文件。",
            ));
        }
        scan_entry_content(&path, &kind, &bytes)?;
        entries.push(ValidatedEntry { path, kind, sha256: sha, bytes });
    }
    let package_id = manifest_obj
        .get("package_id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let source = manifest_obj
        .get("source")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let created_at = manifest_obj
        .get("created_at")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    Ok(ValidatedPackage {
        package_id,
        source,
        created_at,
        manifest,
        entries,
    })
}

// ------------------------------------------------------------------ merge rules

#[derive(Default)]
struct VecMergeOutcome {
    added: Vec<String>,
    replaced: Vec<String>,
    kept_local: Vec<String>,
    identical: Vec<String>,
}

impl VecMergeOutcome {
    fn to_json(&self) -> Value {
        json!({
            "added": self.added,
            "replaced": self.replaced,
            "kept_local": self.kept_local,
            "identical": self.identical,
        })
    }
    fn is_empty(&self) -> bool {
        self.added.is_empty() && self.replaced.is_empty()
    }
}

#[derive(Default)]
struct Discarded {
    mix_tasks: Vec<Value>,
    publish_tasks: Vec<Value>,
    accounts: Vec<Value>,
    templates: Vec<Value>,
    previews: Vec<Value>,
}

impl Discarded {
    fn to_json(&self) -> Value {
        json!({
            "mix_tasks": self.mix_tasks,
            "publish_tasks": self.publish_tasks,
            "accounts": self.accounts,
            "templates": self.templates,
            "previews": self.previews,
        })
    }
    fn is_empty(&self) -> bool {
        self.mix_tasks.is_empty()
            && self.publish_tasks.is_empty()
            && self.accounts.is_empty()
            && self.templates.is_empty()
            && self.previews.is_empty()
    }
}

enum Recency {
    RemoteNewer,
    LocalNewer,
    Tie,
}

fn status_rank(status: &str) -> i32 {
    match status {
        "success" | "completed" => 5,
        "partial" => 4,
        "failed" | "cancelled" => 3,
        "interrupted" | "running" => 2,
        "paused" => 1,
        _ => 0, // queued / pending / unknown
    }
}

fn task_timestamp(task: &Value) -> String {
    for key in ["updated_at", "finished_at", "started_at", "created_at"] {
        if let Some(text) = task.get(key).and_then(|v| v.as_str()) {
            if !text.is_empty() {
                return text.to_string();
            }
        }
    }
    String::new()
}

fn task_rank(task: &Value) -> i32 {
    status_rank(task.get("status").and_then(|v| v.as_str()).unwrap_or(""))
}

fn account_timestamp(account: &Value) -> String {
    for key in ["last_checked", "created_at"] {
        if let Some(text) = account.get(key).and_then(|v| v.as_str()) {
            if !text.is_empty() {
                return text.to_string();
            }
        }
    }
    String::new()
}

fn dated_record_timestamp(record: &Value) -> String {
    for key in ["updated_at", "created_at", "finished_at"] {
        if let Some(text) = record.get(key).and_then(|v| v.as_str()) {
            if !text.is_empty() {
                return text.to_string();
            }
        }
    }
    String::new()
}

fn compare_recency(
    local: &Value,
    remote: &Value,
    timestamp_of: fn(&Value) -> String,
    rank_of: fn(&Value) -> i32,
) -> Recency {
    let local_ts = timestamp_of(local);
    let remote_ts = timestamp_of(remote);
    if remote_ts > local_ts {
        return Recency::RemoteNewer;
    }
    if remote_ts < local_ts {
        return Recency::LocalNewer;
    }
    let local_rank = rank_of(local);
    let remote_rank = rank_of(remote);
    if remote_rank > local_rank {
        Recency::RemoteNewer
    } else if remote_rank < local_rank {
        Recency::LocalNewer
    } else {
        Recency::Tie
    }
}

#[allow(clippy::too_many_arguments)]
fn merge_records(
    kind: &str,
    local: &mut Vec<Value>,
    remote: &[Value],
    timestamp_of: fn(&Value) -> String,
    rank_of: fn(&Value) -> i32,
    outcome: &mut VecMergeOutcome,
    conflicts: &mut Vec<Value>,
    discarded_remote: &mut Vec<Value>,
    discarded_local: &mut Vec<Value>,
    warnings: &mut Vec<String>,
) {
    for item in remote {
        let Some(id) = item.get("id").and_then(|v| v.as_str()) else {
            warnings.push(format!("跳过缺少 id 的 {kind} 记录"));
            continue;
        };
        let Some(pos) = local
            .iter()
            .position(|x| x.get("id").and_then(|v| v.as_str()) == Some(id))
        else {
            local.push(item.clone());
            outcome.added.push(id.to_string());
            continue;
        };
        if canonical_json(&local[pos]) == canonical_json(item) {
            outcome.identical.push(id.to_string());
            continue;
        }
        let local_ts = timestamp_of(&local[pos]);
        let remote_ts = timestamp_of(item);
        match compare_recency(&local[pos], item, timestamp_of, rank_of) {
            Recency::RemoteNewer => {
                let old = std::mem::replace(&mut local[pos], item.clone());
                discarded_local.push(old);
                outcome.replaced.push(id.to_string());
                conflicts.push(json!({
                    "kind": kind,
                    "id": id,
                    "decision": "replaced_local_with_remote",
                    "reason": "remote_newer",
                    "local_timestamp": local_ts,
                    "remote_timestamp": remote_ts,
                }));
            }
            Recency::LocalNewer => {
                discarded_remote.push(item.clone());
                outcome.kept_local.push(id.to_string());
                conflicts.push(json!({
                    "kind": kind,
                    "id": id,
                    "decision": "kept_local",
                    "reason": "local_newer",
                    "local_timestamp": local_ts,
                    "remote_timestamp": remote_ts,
                }));
            }
            Recency::Tie => {
                discarded_remote.push(item.clone());
                outcome.kept_local.push(id.to_string());
                conflicts.push(json!({
                    "kind": kind,
                    "id": id,
                    "decision": "kept_local",
                    "reason": "tie_ambiguous",
                    "local_timestamp": local_ts,
                    "remote_timestamp": remote_ts,
                }));
            }
        }
    }
}

fn receipt_timestamp(receipt: &Value) -> String {
    for key in ["finished_at", "started_at"] {
        if let Some(text) = receipt.get(key).and_then(|v| v.as_str()) {
            if !text.is_empty() {
                return text.to_string();
            }
        }
    }
    String::new()
}

fn receipt_attempts(receipt: &Value) -> usize {
    receipt
        .get("attempts")
        .and_then(|v| v.as_array())
        .map(|arr| arr.len())
        .unwrap_or(0)
}

fn receipt_rank(receipt: &Value) -> i32 {
    match receipt.get("status").and_then(|v| v.as_str()).unwrap_or("") {
        "success" => 4,
        "failed" => 3,
        "blocked" | "cancelled" | "needs_decision" => 2,
        "running" => 1,
        _ => 0,
    }
}

fn derive_publish_status(items: &[Value], current: &str) -> String {
    let statuses: Vec<&str> = items
        .iter()
        .map(|r| r.get("status").and_then(|v| v.as_str()).unwrap_or(""))
        .collect();
    if statuses.is_empty() {
        return current.to_string();
    }
    let success = statuses.iter().filter(|s| **s == "success").count();
    if success == statuses.len() {
        return "completed".to_string();
    }
    if statuses.iter().any(|s| *s == "needs_decision") {
        return "needs_decision".to_string();
    }
    if success > 0 {
        return "partial".to_string();
    }
    if statuses.iter().any(|s| *s == "running") {
        return "running".to_string();
    }
    if statuses.iter().any(|s| *s == "pending") {
        return "queued".to_string();
    }
    if statuses.iter().any(|s| ["failed", "blocked", "cancelled"].contains(s)) {
        return "failed".to_string();
    }
    current.to_string()
}

fn strip_items_and_status(task: &Value) -> Value {
    let mut clone = task.clone();
    if let Some(obj) = clone.as_object_mut() {
        obj.remove("items");
        obj.remove("status");
    }
    clone
}

#[derive(Default)]
struct ReceiptCounts {
    added: usize,
    replaced: usize,
    kept_local: usize,
    identical: usize,
}

fn merge_publish_tasks(
    local: &mut Vec<Value>,
    remote: &[Value],
    outcome: &mut VecMergeOutcome,
    conflicts: &mut Vec<Value>,
    discarded_remote: &mut Vec<Value>,
    discarded_local: &mut Vec<Value>,
    counts: &mut ReceiptCounts,
    warnings: &mut Vec<String>,
) {
    for task in remote {
        let Some(task_id) = task.get("id").and_then(|v| v.as_str()) else {
            warnings.push("跳过缺少 id 的 publish_task 记录".to_string());
            continue;
        };
        let Some(pos) = local
            .iter()
            .position(|t| t.get("id").and_then(|v| v.as_str()) == Some(task_id))
        else {
            local.push(task.clone());
            outcome.added.push(task_id.to_string());
            continue;
        };
        let original = local[pos].clone();
        let local_items = original.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let remote_items = task.get("items").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let mut merged_items = local_items.clone();
        let mut receipts_changed = false;
        for receipt in &remote_items {
            let Some(receipt_id) = receipt.get("id").and_then(|v| v.as_str()) else {
                let exists = merged_items.iter().any(|x| canonical_json(x) == canonical_json(receipt));
                if !exists {
                    merged_items.push(receipt.clone());
                    receipts_changed = true;
                    counts.added += 1;
                }
                continue;
            };
            let Some(rpos) = merged_items
                .iter()
                .position(|x| x.get("id").and_then(|v| v.as_str()) == Some(receipt_id))
            else {
                merged_items.push(receipt.clone());
                receipts_changed = true;
                counts.added += 1;
                continue;
            };
            if canonical_json(&merged_items[rpos]) == canonical_json(receipt) {
                counts.identical += 1;
                continue;
            }
            let local_ts = receipt_timestamp(&merged_items[rpos]);
            let remote_ts = receipt_timestamp(receipt);
            let local_attempts = receipt_attempts(&merged_items[rpos]);
            let remote_attempts = receipt_attempts(receipt);
            let local_rank = receipt_rank(&merged_items[rpos]);
            let remote_rank = receipt_rank(receipt);
            let decision = if remote_ts > local_ts
                || (remote_ts == local_ts
                    && (remote_attempts > local_attempts
                        || (remote_attempts == local_attempts && remote_rank > local_rank)))
            {
                Recency::RemoteNewer
            } else if remote_ts < local_ts
                || (remote_ts == local_ts
                    && (remote_attempts < local_attempts
                        || (remote_attempts == local_attempts && remote_rank < local_rank)))
            {
                Recency::LocalNewer
            } else {
                Recency::Tie
            };
            let local_status = merged_items[rpos]
                .get("status")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let remote_status = receipt
                .get("status")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            match decision {
                Recency::RemoteNewer => {
                    let old = std::mem::replace(&mut merged_items[rpos], receipt.clone());
                    discarded_local.push(json!({"task_id": task_id, "receipt": old}));
                    receipts_changed = true;
                    counts.replaced += 1;
                    conflicts.push(json!({
                        "kind": "publish_receipt",
                        "id": format!("{task_id}/{receipt_id}"),
                        "decision": "replaced_local_with_remote",
                        "reason": "remote_newer",
                        "local_timestamp": local_ts,
                        "remote_timestamp": remote_ts,
                        "local_status": local_status,
                        "remote_status": remote_status,
                    }));
                }
                Recency::LocalNewer => {
                    discarded_remote.push(json!({"task_id": task_id, "receipt": receipt.clone()}));
                    counts.kept_local += 1;
                    conflicts.push(json!({
                        "kind": "publish_receipt",
                        "id": format!("{task_id}/{receipt_id}"),
                        "decision": "kept_local",
                        "reason": "local_newer",
                        "local_timestamp": local_ts,
                        "remote_timestamp": remote_ts,
                        "local_status": local_status,
                        "remote_status": remote_status,
                    }));
                }
                Recency::Tie => {
                    discarded_remote.push(json!({"task_id": task_id, "receipt": receipt.clone()}));
                    counts.kept_local += 1;
                    conflicts.push(json!({
                        "kind": "publish_receipt",
                        "id": format!("{task_id}/{receipt_id}"),
                        "decision": "kept_local",
                        "reason": "tie_ambiguous",
                        "local_timestamp": local_ts,
                        "remote_timestamp": remote_ts,
                        "local_status": local_status,
                        "remote_status": remote_status,
                    }));
                }
            }
        }
        // Task-level metadata (everything except items / derived status).
        let local_meta = strip_items_and_status(&original);
        let remote_meta = strip_items_and_status(task);
        let meta_equal = canonical_json(&local_meta) == canonical_json(&remote_meta);
        let mut meta_base = original.clone();
        let mut meta_replaced = false;
        let mut meta_kept_local = false;
        if !meta_equal {
            match compare_recency(&original, task, task_timestamp, task_rank) {
                Recency::RemoteNewer => {
                    meta_base = task.clone();
                    meta_replaced = true;
                    discarded_local.push(json!({"task_id": task_id, "metadata": local_meta}));
                    conflicts.push(json!({
                        "kind": "publish_task_metadata",
                        "id": task_id,
                        "decision": "replaced_local_with_remote",
                        "reason": "remote_newer",
                        "local_timestamp": task_timestamp(&original),
                        "remote_timestamp": task_timestamp(task),
                    }));
                }
                Recency::LocalNewer | Recency::Tie => {
                    meta_kept_local = true;
                    discarded_remote.push(json!({"task_id": task_id, "metadata": remote_meta}));
                    let reason = if matches!(compare_recency(&original, task, task_timestamp, task_rank), Recency::Tie) {
                        "tie_ambiguous"
                    } else {
                        "local_newer"
                    };
                    let local_ts = task_timestamp(&original);
                    let remote_ts = task_timestamp(task);
                    if let (Some(lobj), Some(robj)) = (local_meta.as_object(), remote_meta.as_object()) {
                        for (key, rv) in robj {
                            let lv = lobj.get(key).cloned().unwrap_or(Value::Null);
                            if lv != *rv {
                                conflicts.push(json!({
                                    "kind": "publish_task_metadata",
                                    "id": format!("{task_id}.{key}"),
                                    "task_id": task_id,
                                    "decision": "kept_local",
                                    "reason": reason,
                                    "local_timestamp": local_ts,
                                    "remote_timestamp": remote_ts,
                                    "local": lv,
                                    "remote": rv,
                                }));
                            }
                        }
                    }
                }
            }
        }
        let changed = meta_replaced || receipts_changed;
        if !changed {
            if meta_kept_local {
                outcome.kept_local.push(task_id.to_string());
            } else {
                outcome.identical.push(task_id.to_string());
            }
            continue;
        }
        let old_status = meta_base.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let new_status = derive_publish_status(&merged_items, &old_status);
        let mut merged_task = meta_base;
        if let Some(obj) = merged_task.as_object_mut() {
            obj.insert("items".to_string(), Value::Array(merged_items));
            obj.insert("status".to_string(), json!(new_status));
        }
        local[pos] = merged_task.clone();
        if canonical_json(&merged_task) == canonical_json(&original) {
            outcome.identical.push(task_id.to_string());
        } else {
            outcome.replaced.push(task_id.to_string());
        }
    }
}

fn read_task_log_events(data_dir: &Path) -> Vec<Value> {
    let path = data_dir.join(storage::TASK_LOG_FILE);
    let Ok(text) = fs::read_to_string(path) else {
        return Vec::new();
    };
    text.lines()
        .filter_map(|line| serde_json::from_str::<Value>(line.trim()).ok())
        .filter(|v| v.is_object())
        .collect()
}

fn take_array(state: &mut Value, key: &str) -> Vec<Value> {
    match state.get_mut(key).and_then(|v| v.as_array_mut()) {
        Some(arr) => std::mem::take(arr),
        None => {
            if let Some(obj) = state.as_object_mut() {
                obj.insert(key.to_string(), json!([]));
            }
            Vec::new()
        }
    }
}

fn put_array(state: &mut Value, key: &str, items: Vec<Value>) {
    if let Some(obj) = state.as_object_mut() {
        obj.insert(key.to_string(), Value::Array(items));
    }
}

fn write_atomic(target: &Path, bytes: &[u8]) -> CoreResult<()> {
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)?;
    }
    let file_name = target
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| "file".to_string());
    let tmp = target.with_file_name(format!(".{file_name}.tmp-{}", std::process::id()));
    fs::write(&tmp, bytes)?;
    if target.exists() {
        let _ = fs::remove_file(target);
    }
    fs::rename(&tmp, target)?;
    Ok(())
}

fn write_pretty_json(path: &Path, value: &Value) -> CoreResult<()> {
    let text = format!("{}\n", serde_json::to_string_pretty(value)?);
    write_atomic(path, text.as_bytes())
}

// ------------------------------------------------------------------ import

/// Import a migration package into `data_dir` / `output_dir`. Payload:
/// `{package_path, data_dir, output_dir?, dry_run?, now?}`.
pub fn import(payload: &Value) -> CoreResult<Value> {
    let package_path = PathBuf::from(required_str(payload, "package_path")?);
    let data_dir = PathBuf::from(required_str(payload, "data_dir")?);
    let dry_run = payload.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(false);
    let output_dir = payload
        .get("output_dir")
        .and_then(|v| v.as_str())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir.join("output"));
    let now = payload
        .get("now")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(storage::iso_now);

    let data = fs::read(&package_path).map_err(|e| {
        err(
            "package_not_found",
            format!("无法读取迁移包 {}：{e}", package_path.display()),
            "请确认文件存在且有读取权限（Android 需先通过 SAF 选择文件）。",
        )
    })?;
    let pkg = validate_package_bytes(data)?;
    // Keep the importing host's native separators (Windows state paths use `\`).
    let output_root = output_dir
        .to_string_lossy()
        .trim_end_matches(['/', '\\'])
        .to_string();
    let windows_sep = output_root.contains('\\');
    let safe_id = safe_path_component(&pkg.package_id);
    let conflict_dir = data_dir.join(CONFLICT_DIR);
    let archive_media_dir = conflict_dir.join(&safe_id);

    let mut local_state = storage::load_state(&data_dir);
    for key in ["mix_tasks", "publish_tasks", "accounts", "templates", "previews"] {
        if local_state.get(key).and_then(|v| v.as_array()).is_none() {
            if let Some(obj) = local_state.as_object_mut() {
                obj.insert(key.to_string(), json!([]));
            }
        }
    }
    let settings_in_state = local_state.get("settings").is_some();

    // ---- split the validated package into semantic parts (state paths rebased)
    let mut remote_states: Vec<Value> = Vec::new();
    let mut remote_settings: Option<Value> = None;
    let mut remote_log_events: Vec<Value> = Vec::new();
    let mut remote_media: Vec<(String, usize)> = Vec::new();
    for (idx, entry) in pkg.entries.iter().enumerate() {
        match entry.kind.as_str() {
            "state" => {
                let mut value: Value = serde_json::from_slice(&entry.bytes).map_err(|e| {
                    err(
                        "package_invalid_content",
                        format!("条目 {} 不是合法 JSON：{e}", entry.path),
                        "迁移包内容格式错误，可能已损坏。",
                    )
                })?;
                rebase_value_import(&mut value, &output_root, windows_sep);
                remote_states.push(value);
            }
            "settings" => {
                if remote_settings.is_none() {
                    let value: Value = serde_json::from_slice(&entry.bytes).map_err(|e| {
                        err(
                            "package_invalid_content",
                            format!("条目 {} 不是合法 JSON：{e}", entry.path),
                            "迁移包内容格式错误，可能已损坏。",
                        )
                    })?;
                    remote_settings = Some(value);
                }
            }
            "task_log" => {
                if let Ok(text) = std::str::from_utf8(&entry.bytes) {
                    for line in text.lines() {
                        if let Ok(value) = serde_json::from_str::<Value>(line.trim()) {
                            if value.is_object() {
                                remote_log_events.push(value);
                            }
                        }
                    }
                }
            }
            "media" => {
                if let Some(rel) = entry.path.strip_prefix("output/") {
                    remote_media.push((rel.to_string(), idx));
                }
            }
            _ => {}
        }
    }
    let mut warnings: Vec<String> = Vec::new();

    // ---- settings merge
    let settings_file = data_dir.join("settings.json");
    let settings_file_exists = settings_file.is_file();
    let local_raw_settings: Value = if settings_file_exists {
        fs::read_to_string(&settings_file)
            .ok()
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
            .unwrap_or_else(|| json!({}))
    } else if let Some(embedded) = local_state.get("settings") {
        embedded.clone()
    } else {
        json!({})
    };
    let local_settings = settings::coerce(&local_raw_settings);
    let defaults = settings::defaults();
    let mut merged_settings = local_settings.clone();
    let mut settings_applied: Vec<String> = Vec::new();
    let mut settings_unchanged: Vec<String> = Vec::new();
    let mut settings_kept_local: Vec<String> = Vec::new();
    let mut conflicts: Vec<Value> = Vec::new();
    if let Some(remote_value) = &remote_settings {
        let remote_coerced = settings::coerce(remote_value);
        for key in migration::SETTINGS_V1_KEYS {
            let local_val = local_settings.get(*key).cloned().unwrap_or(Value::Null);
            let remote_val = remote_coerced.get(*key).cloned().unwrap_or(Value::Null);
            let default_val = defaults.get(*key).cloned().unwrap_or(Value::Null);
            if local_val == remote_val {
                settings_unchanged.push((*key).to_string());
            } else if local_val == default_val {
                merged_settings[*key] = remote_val;
                settings_applied.push((*key).to_string());
            } else {
                settings_kept_local.push((*key).to_string());
                conflicts.push(json!({
                    "kind": "settings",
                    "id": key,
                    "decision": "kept_local",
                    "reason": "local_non_default",
                    "local": local_val,
                    "remote": remote_val,
                }));
            }
        }
    }

    // ---- record merges
    let mut mix_outcome = VecMergeOutcome::default();
    let mut pub_outcome = VecMergeOutcome::default();
    let mut acc_outcome = VecMergeOutcome::default();
    let mut tpl_outcome = VecMergeOutcome::default();
    let mut prev_outcome = VecMergeOutcome::default();
    let mut receipt_counts = ReceiptCounts::default();
    let mut discarded_from_package = Discarded::default();
    let mut discarded_local = Discarded::default();

    for remote_state in &remote_states {
        let remote_mix = remote_state.get("mix_tasks").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let remote_pub = remote_state.get("publish_tasks").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let remote_acc = remote_state.get("accounts").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let remote_tpl = remote_state.get("templates").and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let remote_prev = remote_state.get("previews").and_then(|v| v.as_array()).cloned().unwrap_or_default();

        let mut local_mix = take_array(&mut local_state, "mix_tasks");
        merge_records(
            "mix_task",
            &mut local_mix,
            &remote_mix,
            task_timestamp,
            task_rank,
            &mut mix_outcome,
            &mut conflicts,
            &mut discarded_from_package.mix_tasks,
            &mut discarded_local.mix_tasks,
            &mut warnings,
        );
        put_array(&mut local_state, "mix_tasks", local_mix);

        let mut local_pub = take_array(&mut local_state, "publish_tasks");
        merge_publish_tasks(
            &mut local_pub,
            &remote_pub,
            &mut pub_outcome,
            &mut conflicts,
            &mut discarded_from_package.publish_tasks,
            &mut discarded_local.publish_tasks,
            &mut receipt_counts,
            &mut warnings,
        );
        put_array(&mut local_state, "publish_tasks", local_pub);

        let mut local_acc = take_array(&mut local_state, "accounts");
        merge_records(
            "account",
            &mut local_acc,
            &remote_acc,
            account_timestamp,
            |_| 0,
            &mut acc_outcome,
            &mut conflicts,
            &mut discarded_from_package.accounts,
            &mut discarded_local.accounts,
            &mut warnings,
        );
        put_array(&mut local_state, "accounts", local_acc);

        let mut local_tpl = take_array(&mut local_state, "templates");
        merge_records(
            "template",
            &mut local_tpl,
            &remote_tpl,
            dated_record_timestamp,
            |_| 0,
            &mut tpl_outcome,
            &mut conflicts,
            &mut discarded_from_package.templates,
            &mut discarded_local.templates,
            &mut warnings,
        );
        put_array(&mut local_state, "templates", local_tpl);

        let mut local_prev = take_array(&mut local_state, "previews");
        merge_records(
            "preview",
            &mut local_prev,
            &remote_prev,
            dated_record_timestamp,
            |_| 0,
            &mut prev_outcome,
            &mut conflicts,
            &mut discarded_from_package.previews,
            &mut discarded_local.previews,
            &mut warnings,
        );
        put_array(&mut local_state, "previews", local_prev);
    }

    // ---- media
    let adopted_tasks: BTreeSet<String> = mix_outcome
        .added
        .iter()
        .chain(mix_outcome.replaced.iter())
        .cloned()
        .collect();
    let mut media_imported: Vec<String> = Vec::new();
    let mut media_replaced: Vec<String> = Vec::new();
    let mut media_unchanged: Vec<String> = Vec::new();
    let mut media_kept_local: Vec<String> = Vec::new();
    let mut discarded_remote_media: Vec<String> = Vec::new();
    let mut replaced_local_media: Vec<String> = Vec::new();
    for (rel, idx) in &remote_media {
        let entry = &pkg.entries[*idx];
        let Some(task_id) = rel.split('/').next().filter(|s| !s.is_empty()) else {
            warnings.push(format!("跳过不在 output/<task_id>/ 下的媒体条目 {}", entry.path));
            continue;
        };
        let target = output_dir.join(rel);
        let remote_wins = adopted_tasks.contains(task_id);
        if target.is_file() {
            let local_sha = sha256_file(&target)?;
            if local_sha == entry.sha256 {
                media_unchanged.push(entry.path.clone());
                continue;
            }
            if remote_wins {
                if !dry_run {
                    let backup = archive_media_dir.join("local-backup").join("output").join(rel);
                    let old_bytes = fs::read(&target)?;
                    write_atomic(&backup, &old_bytes)?;
                    write_atomic(&target, &entry.bytes)?;
                }
                media_replaced.push(entry.path.clone());
                replaced_local_media.push(entry.path.clone());
                conflicts.push(json!({
                    "kind": "media",
                    "id": entry.path,
                    "decision": "replaced_local_with_remote",
                    "reason": "owning_task_adopted_from_package",
                }));
            } else {
                if !dry_run {
                    let discarded = archive_media_dir.join("discarded-media").join("output").join(rel);
                    write_atomic(&discarded, &entry.bytes)?;
                }
                media_kept_local.push(entry.path.clone());
                discarded_remote_media.push(entry.path.clone());
                conflicts.push(json!({
                    "kind": "media",
                    "id": entry.path,
                    "decision": "kept_local",
                    "reason": "local_file_differs_task_not_replaced",
                }));
            }
        } else {
            if !dry_run {
                write_atomic(&target, &entry.bytes)?;
            }
            media_imported.push(entry.path.clone());
        }
    }

    // ---- task log (append-only, deduplicated without seq)
    let mut local_events = read_task_log_events(&data_dir);
    let mut seen: BTreeSet<String> = local_events
        .iter()
        .map(|e| canonical_without_key(e, "seq"))
        .collect();
    let mut log_appended = 0usize;
    let mut log_duplicates = 0usize;
    for event in &remote_log_events {
        let key = canonical_without_key(event, "seq");
        if seen.contains(&key) {
            log_duplicates += 1;
            continue;
        }
        seen.insert(key);
        local_events.push(event.clone());
        log_appended += 1;
    }
    let log_needs_write = log_appended > 0
        || (!local_events.is_empty() && !data_dir.join(storage::TASK_LOG_FILE).is_file());
    if log_needs_write {
        for (i, event) in local_events.iter_mut().enumerate() {
            if let Some(obj) = event.as_object_mut() {
                obj.insert("seq".to_string(), json!(i + 1));
            }
        }
    }

    // ---- persist
    let state_changed = !mix_outcome.is_empty()
        || !pub_outcome.is_empty()
        || !acc_outcome.is_empty()
        || !tpl_outcome.is_empty()
        || !prev_outcome.is_empty()
        || (settings_in_state && !settings_applied.is_empty());
    let settings_file_changed = !settings_in_state && (!settings_applied.is_empty() || settings_file_exists);
    let has_discarded = !discarded_from_package.is_empty()
        || !discarded_local.is_empty()
        || !discarded_remote_media.is_empty()
        || !replaced_local_media.is_empty();
    let mut conflict_report_path: Option<String> = None;
    if !dry_run {
        if has_discarded {
            if !discarded_remote_media.is_empty() || !replaced_local_media.is_empty() {
                fs::create_dir_all(&archive_media_dir)?;
            }
            let report = json!({
                "contract": CONFLICT_CONTRACT,
                "version": CONFLICT_VERSION,
                "package_id": pkg.package_id,
                "package_source": pkg.source,
                "imported_at": now,
                "conflicts": conflicts,
                "discarded_from_package": discarded_from_package.to_json(),
                "discarded_local": discarded_local.to_json(),
                "discarded_remote_media": discarded_remote_media,
                "replaced_local_media": replaced_local_media,
            });
            let report_path = conflict_dir.join(format!("{safe_id}.json"));
            write_pretty_json(&report_path, &report)?;
            conflict_report_path = Some(report_path.to_string_lossy().to_string());
        }
        if settings_in_state {
            if let Some(obj) = local_state.as_object_mut() {
                obj.insert("settings".to_string(), merged_settings.clone());
            }
        }
        if state_changed || (settings_in_state && !settings_applied.is_empty()) {
            storage::save_state(&data_dir, &local_state)?;
        }
        if settings_file_changed {
            let mut raw_obj = local_raw_settings.as_object().cloned().unwrap_or_default();
            for key in migration::SETTINGS_V1_KEYS {
                if let Some(value) = merged_settings.get(*key) {
                    raw_obj.insert((*key).to_string(), value.clone());
                }
            }
            write_pretty_json(&settings_file, &Value::Object(raw_obj))?;
        }
        if log_needs_write {
            let mut text = String::new();
            for event in &local_events {
                text.push_str(&serde_json::to_string(event)?);
                text.push('\n');
            }
            write_atomic(&data_dir.join(storage::TASK_LOG_FILE), text.as_bytes())?;
        }
    }

    Ok(json!({
        "package_id": pkg.package_id,
        "source": pkg.source,
        "created_at": pkg.created_at,
        "schema_version": pkg.manifest.get("schema_version").cloned().unwrap_or(Value::Null),
        "dry_run": dry_run,
        "summary": {
            "mix_tasks": mix_outcome.to_json(),
            "publish_tasks": pub_outcome.to_json(),
            "publish_receipts": {
                "added": receipt_counts.added,
                "replaced": receipt_counts.replaced,
                "kept_local": receipt_counts.kept_local,
                "identical": receipt_counts.identical,
            },
            "accounts": acc_outcome.to_json(),
            "templates": tpl_outcome.to_json(),
            "previews": prev_outcome.to_json(),
            "settings": {
                "applied": settings_applied,
                "kept_local": settings_kept_local,
                "unchanged": settings_unchanged,
            },
            "media": {
                "imported": media_imported,
                "replaced": media_replaced,
                "unchanged": media_unchanged,
                "kept_local": media_kept_local,
            },
            "task_log": {"appended": log_appended, "duplicates_skipped": log_duplicates},
        },
        "conflicts": conflicts,
        "conflict_count": conflicts.len(),
        "conflict_report_path": conflict_report_path,
        "state_changed": state_changed,
        "warnings": warnings,
    }))
}

/// Validate a package without touching any data directory. Payload:
/// `{package_path}`.
pub fn inspect(payload: &Value) -> CoreResult<Value> {
    let package_path = PathBuf::from(required_str(payload, "package_path")?);
    let data = fs::read(&package_path).map_err(|e| {
        err(
            "package_not_found",
            format!("无法读取迁移包 {}：{e}", package_path.display()),
            "请确认文件存在且有读取权限。",
        )
    })?;
    let pkg = validate_package_bytes(data)?;
    let entries: Vec<Value> = pkg
        .entries
        .iter()
        .map(|e| json!({"path": e.path, "kind": e.kind, "size": e.bytes.len(), "sha256": e.sha256}))
        .collect();
    Ok(json!({
        "valid": true,
        "package_path": package_path.to_string_lossy(),
        "package_id": pkg.package_id,
        "source": pkg.source,
        "created_at": pkg.created_at,
        "schema_version": pkg.manifest.get("schema_version").cloned().unwrap_or(Value::Null),
        "manifest_version": pkg.manifest.get("version").cloned().unwrap_or(Value::Null),
        "excluded": pkg.manifest.get("excluded").cloned().unwrap_or(Value::Null),
        "entries": entries,
        "totals": pkg.manifest.get("totals").cloned().unwrap_or(Value::Null),
    }))
}