//! Issue #13 acceptance tests: cross-device migration package export/import.
//!
//! Covers: export projection & exclusion, desktop → android → desktop
//! round-trip, idempotent re-import, deterministic conflict handling (never
//! silently overwriting newer local tasks), and rejection of tampered,
//! corrupted or cookie-smuggling packages.
#![recursion_limit = "512"]

use mixfleet_core::zip::ZipWriter;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn temp_root(name: &str) -> PathBuf {
    let n = COUNTER.fetch_add(1, Ordering::SeqCst);
    let dir = std::env::temp_dir().join(format!(
        "mixfleet-mig-{}-{}-{}",
        std::process::id(),
        name,
        n
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).expect("create temp root");
    dir
}

fn sha_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    digest.iter().map(|b| format!("{:02x}", b)).collect()
}

fn write_json(path: &Path, value: &Value) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, format!("{}\n", serde_json::to_string_pretty(value).unwrap())).unwrap();
}

fn read_json(path: &Path) -> Value {
    serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap()
}

fn call_ok(op: &str, payload: &Value) -> Value {
    let result = mixfleet_core::call(op, payload).unwrap_or_else(|e| panic!("{op} failed: {}", e.message));
    result
}

fn call_err(op: &str, payload: &Value) -> mixfleet_core::error::CoreError {
    match mixfleet_core::call(op, payload) {
        Ok(value) => panic!("{op} unexpectedly succeeded: {value}"),
        Err(err) => err,
    }
}

/// A desktop data dir with every kind of sensitive material a legacy install
/// might hold (login map, cookies, cookie_present, sau_account, log tails,
/// legacy settings keys) plus one finished mix task / publish task / account /
/// template / preview / task log / film.
fn seed_desktop(root: &Path) -> (PathBuf, PathBuf) {
    let data_dir = root.join("desktop-data");
    let out_dir = root.join("desktop-out");
    fs::create_dir_all(data_dir.join("library")).unwrap();
    fs::create_dir_all(out_dir.join("mix_0001")).unwrap();
    let film = b"\x00\x00\x00\x18ftypmp42-fake-desktop-film-payload".to_vec();
    fs::write(out_dir.join("mix_0001").join("slice_001.mp4"), &film).unwrap();

    let out_dir_text = out_dir.to_string_lossy().to_string();
    let state = json!({
        "schema_version": 1,
        "saved_at": "2026-12-23T01:00:00Z",
        "login": {
            "acc_0001": {"status": "valid", "qr_path": "C:/data/qrcodes/acc_0001_login_qr.png", "log_tail": ["cookie=abc"]}
        },
        "mix_tasks": [{
            "id": "mix_0001",
            "name": "桌面任务",
            "created_at": "2026-12-23T00:30:00Z",
            "started_at": "2026-12-23T00:30:00Z",
            "finished_at": "2026-12-23T00:30:10Z",
            "status": "completed",
            "progress": 1.0,
            "config": {"bodies_dir": data_dir.join("library").to_string_lossy(), "count": 1},
            "summary": {"count": 1},
            "output_dir": format!("{out_dir_text}{sep}mix_0001", sep = std::path::MAIN_SEPARATOR),
            "cookie_present": true,
            "items": [{
                "index": 1,
                "filename": "slice_001.mp4",
                "title": "",
                "segments": [{"role": "body", "file": data_dir.join("library").join("imported_001.mp4").to_string_lossy()}],
                "variant": {"mirror": false, "color": false, "speed": 1.0},
                "bgm": null,
                "combo_index": 0,
                "cycle": 0,
                "status": "success",
                "progress": 1.0,
                "error": "",
                "hint": "",
                "output_path": out_dir.join("mix_0001").join("slice_001.mp4").to_string_lossy(),
                "duration": 2.0,
                "width": 480,
                "height": 854,
                "has_audio": true,
                "size": film.len(),
                "started_at": "2026-12-23T00:30:00Z",
                "finished_at": "2026-12-23T00:30:10Z",
                "attempts": 1
            }]
        }],
        "publish_tasks": [{
            "id": "pub_0001",
            "kind": "publish",
            "created_at": "2026-12-23T00:31:00Z",
            "started_at": "2026-12-23T00:31:00Z",
            "finished_at": "2026-12-23T00:31:05Z",
            "status": "completed",
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": out_dir.join("mix_0001").join("slice_001.mp4").to_string_lossy(),
            "title": "桌面标题",
            "desc": "",
            "tags": ["测试"],
            "schedule": "",
            "token": "secret-token-should-vanish",
            "items": [{
                "id": "rcpt_001",
                "platform": "douyin",
                "platform_name": "抖音",
                "account_id": "acc_0001",
                "alias": "主号",
                "status": "success",
                "message": "发布成功，平台已受理。",
                "hint": "",
                "schedule": "",
                "returncode": 0,
                "outcome_unknown": false,
                "attempts": [{"started_at": "2026-12-23T00:31:00Z", "finished_at": "2026-12-23T00:31:05Z", "status": "success", "returncode": 0, "message": "upload submitted"}],
                "started_at": "2026-12-23T00:31:00Z",
                "finished_at": "2026-12-23T00:31:05Z"
            }]
        }],
        "accounts": [{
            "id": "acc_0001",
            "platform": "douyin",
            "alias": "主号",
            "status": "valid",
            "status_message": "登录成功",
            "last_checked": "2026-12-23T00:32:00Z",
            "created_at": "2026-12-23T00:00:00Z",
            "cookie_present": true,
            "cookie_file": "C:/data/sau_cookies/主号-ab12.json",
            "sau_account": "主号-ab12",
            "checking": false
        }],
        "templates": [{
            "id": "tpl_0001",
            "name": "模板A",
            "created_at": "2026-12-23T00:10:00Z",
            "log_tail": ["cookie: xyz"]
        }],
        "previews": []
    });
    write_json(&data_dir.join("state.json"), &state);
    fs::write(
        data_dir.join("task-log.v1.jsonl"),
        concat!(
            "{\"contract\":\"mixfleet.task-log-event\",\"version\":1,\"seq\":1,\"at\":\"2026-12-23T00:30:00Z\",\"task_id\":\"mix_0001\",\"task_kind\":\"mix\",\"event\":\"task.started\"}\n",
            "{\"contract\":\"mixfleet.task-log-event\",\"version\":1,\"seq\":2,\"at\":\"2026-12-23T00:30:10Z\",\"task_id\":\"mix_0001\",\"task_kind\":\"mix\",\"event\":\"task.completed\"}\n"
        ),
    )
    .unwrap();
    let settings = json!({
        "ffmpeg_path": "C:/tools/ffmpeg.exe",
        "ffprobe_path": "C:/tools/ffprobe.exe",
        "font_path": "",
        "sau_command": ["sau.exe"],
        "sau_dir": "C:/tools/sau",
        "sau_cookies_dir": "C:/data/sau_cookies",
        "login_timeout_seconds": 240,
        "min_interval_minutes": 7,
        "max_per_account_per_day": 9
    });
    write_json(&data_dir.join("settings.json"), &settings);
    // Cookie stores that live in the data dir but must never be exported.
    fs::create_dir_all(data_dir.join("sau_cookies")).unwrap();
    fs::write(data_dir.join("sau_cookies").join("主号-ab12.json"), "sessionid=super-secret").unwrap();
    fs::write(data_dir.join("library").join("imported_001.mp4"), b"material-bytes").unwrap();
    (data_dir, out_dir)
}

fn export_package(data_dir: &Path, out_dir: &Path, package_path: &Path, source: &str) -> Value {
    call_ok(
        "migration.export",
        &json!({
            "data_dir": data_dir.to_string_lossy(),
            "output_dir": out_dir.to_string_lossy(),
            "package_path": package_path.to_string_lossy(),
            "source": source,
            "created_at": "2026-12-23T02:00:00Z",
        }),
    )
}

fn import_package(package_path: &Path, data_dir: &Path, out_dir: &Path) -> Value {
    call_ok(
        "migration.import",
        &json!({
            "package_path": package_path.to_string_lossy(),
            "data_dir": data_dir.to_string_lossy(),
            "output_dir": out_dir.to_string_lossy(),
        }),
    )
}

fn walk_keys(value: &Value, forbidden: &[&str], hits: &mut Vec<String>, trail: &str) {
    match value {
        Value::Object(map) => {
            for (key, child) in map {
                let lower = key.to_lowercase();
                let here = if trail.is_empty() { key.clone() } else { format!("{trail}.{key}") };
                if forbidden.contains(&lower.as_str()) || lower.contains("cookie") {
                    hits.push(here.clone());
                }
                walk_keys(child, forbidden, hits, &here);
            }
        }
        Value::Array(items) => {
            for (i, child) in items.iter().enumerate() {
                walk_keys(child, forbidden, hits, &format!("{trail}[{i}]"));
            }
        }
        _ => {}
    }
}

fn build_zip(name: &str, files: &[(&str, Vec<u8>, bool)]) -> PathBuf {
    let dir = temp_root(name);
    let path = dir.join("custom.zip");
    {
        let file = fs::File::create(&path).unwrap();
        let mut writer = ZipWriter::new(std::io::BufWriter::new(file));
        for (entry, data, deflate) in files {
            writer.add_bytes(entry, data, *deflate).unwrap();
        }
        writer.finish().unwrap();
    }
    path
}

fn manifest_entry(path: &str, kind: &str, bytes: &[u8]) -> Value {
    json!({"path": path, "kind": kind, "size": bytes.len(), "sha256": sha_hex(bytes)})
}

fn manifest_for(entries: &[Value], schema_version: i64, source: &str) -> Value {
    let total: i64 = entries.iter().map(|e| e["size"].as_i64().unwrap()).sum();
    json!({
        "contract": "mixfleet.migration-manifest",
        "version": 1,
        "package_id": "mig-crafted-0001",
        "created_at": "2026-12-23T02:00:00Z",
        "source": source,
        "schema_version": schema_version,
        "excluded": ["cookies", "login_state", "browser_profiles", "qr_codes", "credentials"],
        "entries": entries,
        "totals": {"entries": entries.len(), "bytes": total}
    })
}

// --------------------------------------------------------------------- tests

#[test]
fn export_projects_state_settings_log_and_media_without_login_material() {
    let root = temp_root("export");
    let (data_dir, out_dir) = seed_desktop(&root);
    let package_path = root.join("desktop-export.zip");
    let result = export_package(&data_dir, &out_dir, &package_path, "desktop");

    assert_eq!(result["source"], "desktop");
    assert_eq!(result["media_included"], 1);
    let paths: Vec<&str> = result["entries"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| e["path"].as_str().unwrap())
        .collect();
    assert_eq!(
        paths,
        vec![
            "data/state.json",
            "data/settings.json",
            "data/task-log.v1.jsonl",
            "output/mix_0001/slice_001.mp4"
        ]
    );
    assert!(package_path.is_file());

    // The archive is a valid zip whose bytes never contain cookie / credential material.
    let raw = fs::read(&package_path).unwrap();
    let text = String::from_utf8_lossy(&raw);
    for needle in ["super-secret", "sau_cookies", "cookie_present", "secret-token", "sau_command", "login_qr"] {
        assert!(!text.contains(needle), "package leaked {needle}");
    }

    // Inspect (validate only) returns the manifest summary.
    let inspected = call_ok("migration.inspect", &json!({"package_path": package_path.to_string_lossy()}));
    assert_eq!(inspected["valid"], true);
    assert_eq!(inspected["package_id"], result["package_id"]);
    assert_eq!(inspected["totals"]["entries"], 4);

    // Import into an empty "other device" and verify the projected content.
    let other_data = root.join("other-data");
    let other_out = root.join("other-out");
    let imported = import_package(&package_path, &other_data, &other_out);
    assert_eq!(imported["conflict_count"], 0);
    let state = read_json(&other_data.join("state.json"));
    let state_text = state.to_string().to_lowercase();
    for needle in ["login", "cookie", "sau_account", "log_tail", "secret-token"] {
        assert!(!state_text.contains(needle), "imported state leaked {needle}: {state_text}");
    }
    let mut hits = Vec::new();
    walk_keys(
        &state,
        &["login", "cookies", "cookie", "cookie_file", "cookie_present", "qr_path", "qr_found", "sau_account", "sau_cookies_dir", "storage_state", "log_tail", "password", "token", "tokens", "access_token", "refresh_token"],
        &mut hits,
        "",
    );
    assert!(hits.is_empty(), "forbidden keys in imported state: {hits:?}");

    // Output paths are rebased onto the importing device's output dir.
    let task = &state["mix_tasks"][0];
    let expected_film = other_out.join("mix_0001").join("slice_001.mp4");
    assert_eq!(task["items"][0]["output_path"], json!(expected_film.to_string_lossy()));
    assert_eq!(task["output_dir"], json!(other_out.join("mix_0001").to_string_lossy()));
    assert_eq!(state["publish_tasks"][0]["video_path"], json!(expected_film.to_string_lossy()));
    assert!(expected_film.is_file());
    assert_eq!(fs::read(&expected_film).unwrap(), b"\x00\x00\x00\x18ftypmp42-fake-desktop-film-payload");

    // Account keeps only whitelisted fields.
    let account = state["accounts"][0].as_object().unwrap();
    let mut keys: Vec<&str> = account.keys().map(|k| k.as_str()).collect();
    keys.sort();
    assert_eq!(keys, vec!["alias", "created_at", "id", "last_checked", "platform", "status", "status_message"]);

    // Settings: only the 6 shared keys, legacy sau_* dropped.
    let settings = read_json(&other_data.join("settings.json"));
    let mut setting_keys: Vec<&str> = settings.as_object().unwrap().keys().map(|k| k.as_str()).collect();
    setting_keys.sort();
    assert_eq!(
        setting_keys,
        vec!["ffmpeg_path", "ffprobe_path", "font_path", "login_timeout_seconds", "max_per_account_per_day", "min_interval_minutes"]
    );
    assert_eq!(settings["login_timeout_seconds"], 240);
    assert_eq!(settings["min_interval_minutes"], 7);
    assert_eq!(settings["max_per_account_per_day"], 9);

    // Task log carried over without cookie material.
    let log_text = fs::read_to_string(other_data.join("task-log.v1.jsonl")).unwrap();
    assert_eq!(log_text.lines().count(), 2);
    assert!(!log_text.to_lowercase().contains("cookie"));
}

#[test]
fn desktop_to_android_to_desktop_roundtrip_is_consistent_and_idempotent() {
    let root = temp_root("roundtrip");
    let (desktop_data, desktop_out) = seed_desktop(&root);
    let p1 = root.join("desktop-to-android.zip");
    export_package(&desktop_data, &desktop_out, &p1, "desktop");

    // Android device: separate data/output dirs (like files/data + files/out).
    let android_data = root.join("android-data");
    let android_out = root.join("android-out");
    let android_import = import_package(&p1, &android_data, &android_out);
    assert_eq!(android_import["summary"]["mix_tasks"]["added"], json!(["mix_0001"]));
    assert_eq!(android_import["summary"]["publish_tasks"]["added"], json!(["pub_0001"]));
    assert_eq!(android_import["summary"]["accounts"]["added"], json!(["acc_0001"]));
    assert_eq!(android_import["summary"]["settings"]["applied"], json!(["ffmpeg_path", "ffprobe_path", "login_timeout_seconds", "min_interval_minutes", "max_per_account_per_day"]));
    assert_eq!(android_import["summary"]["media"]["imported"], json!(["output/mix_0001/slice_001.mp4"]));
    assert_eq!(android_import["conflict_count"], 0);

    // Re-export from Android (settings live in state.json on Android in this setup,
    // so mirror what Android's hosts do: embed the merged settings back into state).
    let mut android_state = read_json(&android_data.join("state.json"));
    android_state["settings"] = read_json(&android_data.join("settings.json"));
    write_json(&android_data.join("state.json"), &android_state);
    let _ = fs::remove_file(android_data.join("settings.json"));
    let p2 = root.join("android-to-desktop.zip");
    let android_export = export_package(&android_data, &android_out, &p2, "android");
    assert_eq!(android_export["source"], "android");
    assert_eq!(android_export["media_included"], 1);

    // Back to a (fresh) desktop.
    let desktop2_data = root.join("desktop2-data");
    let desktop2_out = root.join("desktop2-out");
    let back = import_package(&p2, &desktop2_data, &desktop2_out);
    assert_eq!(back["conflict_count"], 0);
    assert_eq!(back["summary"]["mix_tasks"]["added"], json!(["mix_0001"]));
    assert_eq!(back["summary"]["publish_tasks"]["added"], json!(["pub_0001"]));
    assert_eq!(back["summary"]["task_log"]["appended"], 2);

    // Semantic consistency: tasks / receipts / accounts / templates equal the
    // desktop projection, with output paths rebased back onto the desktop dir.
    let original = mixfleet_core::migration::sanitize_state_for_export(&read_json(&desktop_data.join("state.json"))).unwrap();
    let mut original_rebased = original.clone();
    let original_out_root = desktop_out.to_string_lossy().to_string();
    fn rebase(v: &mut Value, root: &str) {
        match v {
            Value::String(s) => {
                let norm = s.replace('\\', "/");
                let norm_root = root.replace('\\', "/");
                if let Some(rest) = norm.strip_prefix(&norm_root) {
                    let rest = rest.trim_start_matches('/');
                    *s = if rest.is_empty() { "output".to_string() } else { format!("output/{rest}") };
                }
            }
            Value::Array(a) => a.iter_mut().for_each(|x| rebase(x, root)),
            Value::Object(m) => m.values_mut().for_each(|x| rebase(x, root)),
            _ => {}
        }
    }
    rebase(&mut original_rebased, &original_out_root);

    let final_state = read_json(&desktop2_data.join("state.json"));
    // Rebase the final desktop state back to package-relative `output/...` so it
    // can be compared with the source desktop's projection.
    let mut final_rebased = final_state.clone();
    rebase(&mut final_rebased, &desktop2_out.to_string_lossy());
    for key in ["mix_tasks", "publish_tasks", "accounts", "templates", "previews"] {
        assert_eq!(final_rebased[key], original_rebased[key], "{key} diverged after round-trip");
    }
    // Before rebasing, the desktop paths point at the desktop2 output dir.
    let final_film = desktop2_out.join("mix_0001").join("slice_001.mp4");
    assert_eq!(final_state["mix_tasks"][0]["output_dir"], json!(desktop2_out.join("mix_0001").to_string_lossy()));
    assert_eq!(final_state["mix_tasks"][0]["items"][0]["output_path"], json!(final_film.to_string_lossy()));
    assert_eq!(final_state["publish_tasks"][0]["video_path"], json!(final_film.to_string_lossy()));
    let final_film = desktop2_out.join("mix_0001").join("slice_001.mp4");
    assert_eq!(fs::read(&final_film).unwrap(), fs::read(desktop_out.join("mix_0001").join("slice_001.mp4")).unwrap());

    // The 6 shared settings keys come back identical; legacy sau_* keys stay behind.
    let desktop2_settings = read_json(&desktop2_data.join("settings.json"));
    let desktop_settings = read_json(&desktop_data.join("settings.json"));
    for key in ["ffmpeg_path", "ffprobe_path", "font_path", "login_timeout_seconds", "min_interval_minutes", "max_per_account_per_day"] {
        assert_eq!(desktop2_settings[key], desktop_settings[key], "settings.{key} diverged after round-trip");
    }
    assert!(desktop2_settings.get("sau_cookies_dir").is_none(), "legacy cookie settings must not travel in a package");
    // Receipt keeps its success verdict.
    let receipt = &final_state["publish_tasks"][0]["items"][0];
    assert_eq!(receipt["status"], "success");
    assert_eq!(receipt["platform"], "douyin");
    assert_eq!(receipt["account_id"], "acc_0001");

    // Idempotent: importing the same Android package into the same desktop again
    // changes nothing and produces no conflicts.
    let again = import_package(&p2, &desktop2_data, &desktop2_out);
    assert_eq!(again["conflict_count"], 0);
    assert_eq!(again["state_changed"], false);
    assert_eq!(again["summary"]["mix_tasks"]["identical"], json!(["mix_0001"]));
    assert_eq!(again["summary"]["publish_tasks"]["identical"], json!(["pub_0001"]));
    assert_eq!(again["summary"]["task_log"]["appended"], 0);
    assert_eq!(again["summary"]["task_log"]["duplicates_skipped"], 2);
    assert_eq!(fs::read(&final_film).unwrap(), fs::read(desktop_out.join("mix_0001").join("slice_001.mp4")).unwrap());
}

#[test]
fn conflicts_never_silently_overwrite_newer_local_tasks() {
    let root = temp_root("conflicts");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");

    // Local device already has its own, NEWER version of mix_0001 (finished later)
    // and a newer publish receipt verdict.
    let local_state = json!({
        "schema_version": 1,
        "mix_tasks": [{
            "id": "mix_0001",
            "name": "本地较新版本",
            "created_at": "2026-12-23T00:30:00Z",
            "started_at": "2026-12-23T00:30:00Z",
            "finished_at": "2026-12-23T05:00:00Z",
            "status": "completed",
            "progress": 1.0,
            "config": {"count": 1},
            "summary": {"count": 1},
            "output_dir": out_dir.join("mix_0001").to_string_lossy(),
            "items": [{
                "index": 1, "filename": "slice_001.mp4", "title": "", "segments": [], "variant": {}, "bgm": null,
                "combo_index": 0, "cycle": 0, "status": "success", "progress": 1.0, "error": "", "hint": "",
                "output_path": out_dir.join("mix_0001").join("slice_001.mp4").to_string_lossy(),
                "duration": 2.0, "width": 480, "height": 854, "has_audio": true, "size": 1,
                "started_at": "2026-12-23T04:59:00Z", "finished_at": "2026-12-23T05:00:00Z", "attempts": 3
            }]
        }],
        "publish_tasks": [{
            "id": "pub_0001",
            "kind": "publish",
            "created_at": "2026-12-23T00:31:00Z",
            "started_at": "2026-12-23T00:31:00Z",
            "finished_at": "2026-12-23T06:00:00Z",
            "status": "completed",
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": out_dir.join("mix_0001").join("slice_001.mp4").to_string_lossy(),
            "title": "本地较新标题",
            "desc": "",
            "tags": ["测试"],
            "schedule": "",
            "items": [{
                "id": "rcpt_001", "platform": "douyin", "platform_name": "抖音", "account_id": "acc_0001", "alias": "主号",
                "status": "success", "message": "发布成功，平台已受理。", "hint": "", "schedule": "", "returncode": 0,
                "outcome_unknown": false, "attempts": [{"status": "success"}, {"status": "success"}],
                "started_at": "2026-12-23T05:59:00Z", "finished_at": "2026-12-23T06:00:00Z"
            }]
        }],
        "accounts": [],
        "templates": [],
        "previews": []
    });
    write_json(&data_dir.join("state.json"), &local_state);
    let local_film = b"local-newer-film-bytes".to_vec();
    fs::write(out_dir.join("mix_0001").join("slice_001.mp4"), &local_film).unwrap();

    let result = import_package(&pkg, &data_dir, &out_dir);
    assert_eq!(result["summary"]["mix_tasks"]["kept_local"], json!(["mix_0001"]));
    assert_eq!(result["summary"]["publish_tasks"]["kept_local"], json!(["pub_0001"]));
    assert_eq!(result["summary"]["publish_receipts"]["kept_local"], 1);
    assert_eq!(result["summary"]["media"]["kept_local"], json!(["output/mix_0001/slice_001.mp4"]));
    assert!(result["conflict_count"].as_u64().unwrap() >= 3);

    let state = read_json(&data_dir.join("state.json"));
    assert_eq!(state["mix_tasks"][0]["name"], "本地较新版本");
    assert_eq!(state["publish_tasks"][0]["title"], "本地较新标题");
    assert_eq!(fs::read(out_dir.join("mix_0001").join("slice_001.mp4")).unwrap(), local_film);
    // The package's (older) version is archived in the conflict report instead of being dropped.
    let report_path = PathBuf::from(result["conflict_report_path"].as_str().unwrap());
    assert!(report_path.is_file());
    let report = read_json(&report_path);
    assert_eq!(report["contract"], "mixfleet.migration-conflict-report");
    assert_eq!(report["discarded_from_package"]["mix_tasks"][0]["id"], "mix_0001");
    assert_eq!(report["discarded_from_package"]["mix_tasks"][0]["name"], "桌面任务");
    assert!(report["conflicts"].as_array().unwrap().iter().any(|c| c["kind"] == "mix_task" && c["decision"] == "kept_local" && c["reason"] == "local_newer"));
    // Remote media bytes kept as an archived copy too.
    let archived_media = data_dir.join("migration-conflicts").join(result["package_id"].as_str().unwrap()).join("discarded-media").join("output").join("mix_0001").join("slice_001.mp4");
    assert!(archived_media.is_file());
}

#[test]
fn newer_remote_task_replaces_older_local_and_archives_the_local_copy() {
    let root = temp_root("replace");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");

    // Local copy is OLDER than the package's mix_0001 (but has the same id).
    let mut local_state = read_json(&data_dir.join("state.json"));
    let older = &mut local_state["mix_tasks"][0];
    older["name"] = json!("本地较旧版本");
    older["finished_at"] = json!("2026-12-22T00:00:00Z");
    older["started_at"] = json!("2026-12-22T00:00:00Z");
    write_json(&data_dir.join("state.json"), &local_state);
    let local_film = b"local-older-film".to_vec();
    fs::write(out_dir.join("mix_0001").join("slice_001.mp4"), &local_film).unwrap();

    let result = import_package(&pkg, &data_dir, &out_dir);
    assert_eq!(result["summary"]["mix_tasks"]["replaced"], json!(["mix_0001"]));
    let state = read_json(&data_dir.join("state.json"));
    assert_eq!(state["mix_tasks"][0]["name"], "桌面任务");
    // The replaced local copy is archived, and its film is backed up before overwrite.
    let report = read_json(Path::new(result["conflict_report_path"].as_str().unwrap()));
    assert_eq!(report["discarded_local"]["mix_tasks"][0]["name"], "本地较旧版本");
    let backup = data_dir.join("migration-conflicts").join(result["package_id"].as_str().unwrap()).join("local-backup").join("output").join("mix_0001").join("slice_001.mp4");
    assert_eq!(fs::read(&backup).unwrap(), local_film);
    assert_eq!(fs::read(out_dir.join("mix_0001").join("slice_001.mp4")).unwrap(), fs::read(root.join("desktop-out").join("mix_0001").join("slice_001.mp4")).unwrap());
}

#[test]
fn tie_with_differing_content_keeps_local_deterministically() {
    let root = temp_root("tie");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");

    let mut local_state = read_json(&data_dir.join("state.json"));
    // Same timestamps AND same status rank as the package copy, different name.
    local_state["mix_tasks"][0]["name"] = json!("同名时刻但内容不同");
    write_json(&data_dir.join("state.json"), &local_state);

    let result = import_package(&pkg, &data_dir, &out_dir);
    assert_eq!(result["summary"]["mix_tasks"]["kept_local"], json!(["mix_0001"]));
    assert!(result["conflicts"].as_array().unwrap().iter().any(|c| c["kind"] == "mix_task" && c["reason"] == "tie_ambiguous"));
    let state = read_json(&data_dir.join("state.json"));
    assert_eq!(state["mix_tasks"][0]["name"], "同名时刻但内容不同");
}

#[test]
fn settings_fill_defaults_but_never_overwrite_local_non_default_values() {
    let root = temp_root("settings");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");

    // Destination already customised one key; the rest are defaults.
    let dest_data = root.join("dest-data");
    let dest_out = root.join("dest-out");
    fs::create_dir_all(&dest_data).unwrap();
    write_json(&dest_data.join("settings.json"), &json!({"min_interval_minutes": 33, "sau_dir": "keep-me"}));

    let result = import_package(&pkg, &dest_data, &dest_out);
    assert_eq!(result["summary"]["settings"]["kept_local"], json!(["min_interval_minutes"]));
    assert!(result["summary"]["settings"]["applied"].as_array().unwrap().contains(&json!("login_timeout_seconds")));
    let settings = read_json(&dest_data.join("settings.json"));
    assert_eq!(settings["min_interval_minutes"], 33, "non-default local setting must not be overwritten");
    assert_eq!(settings["login_timeout_seconds"], 240);
    assert_eq!(settings["sau_dir"], "keep-me", "legacy local keys are preserved");
    assert!(result["conflicts"].as_array().unwrap().iter().any(|c| c["kind"] == "settings" && c["id"] == "min_interval_minutes"));
}

#[test]
fn publish_receipts_merge_without_regressing_a_success() {
    let root = temp_root("receipts");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");

    // Local copy: same pub_0001 but the receipt is the older, pending state.
    let mut local_state = read_json(&data_dir.join("state.json"));
    local_state["publish_tasks"][0]["status"] = json!("queued");
    local_state["publish_tasks"][0]["finished_at"] = json!("2026-12-23T00:31:00Z");
    local_state["publish_tasks"][0]["items"][0] = json!({
        "id": "rcpt_001", "platform": "douyin", "platform_name": "抖音", "account_id": "acc_0001", "alias": "主号",
        "status": "pending", "message": "", "hint": "", "schedule": "", "returncode": null,
        "outcome_unknown": false, "attempts": [], "started_at": null, "finished_at": null
    });
    write_json(&data_dir.join("state.json"), &local_state);

    let result = import_package(&pkg, &data_dir, &out_dir);
    assert_eq!(result["summary"]["publish_tasks"]["replaced"], json!(["pub_0001"]));
    assert_eq!(result["summary"]["publish_receipts"]["replaced"], 1);
    let state = read_json(&data_dir.join("state.json"));
    let task = &state["publish_tasks"][0];
    assert_eq!(task["items"][0]["status"], "success");
    assert_eq!(task["items"][0]["finished_at"], "2026-12-23T00:31:05Z");
    assert_eq!(task["status"], "completed");

    // And the reverse: local already success, package carries a stale pending copy
    // (simulated by importing the older local snapshot packaged again).
    let stale_state = local_state;
    let stale_data = root.join("stale-data");
    write_json(&stale_data.join("state.json"), &stale_state);
    let stale_pkg = root.join("stale.zip");
    export_package(&stale_data, &out_dir, &stale_pkg, "desktop");
    let result2 = import_package(&stale_pkg, &data_dir, &out_dir);
    assert_eq!(result2["summary"]["publish_receipts"]["kept_local"], 1);
    let state2 = read_json(&data_dir.join("state.json"));
    assert_eq!(state2["publish_tasks"][0]["items"][0]["status"], "success");
    assert_eq!(state2["publish_tasks"][0]["status"], "completed");
}

// ------------------------------------------------------------ rejection cases

#[test]
fn tampered_package_entry_is_rejected_as_corrupted() {
    let root = temp_root("tamper");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");

    // Flip one byte of the STORED film payload inside the zip.
    let mut bytes = fs::read(&pkg).unwrap();
    let needle = b"fake-desktop-film-payload";
    let pos = bytes.windows(needle.len()).position(|w| w == needle).expect("film payload in zip");
    bytes[pos] ^= 0xFF;
    let tampered = root.join("tampered.zip");
    fs::write(&tampered, &bytes).unwrap();

    let err = call_err("migration.import", &json!({"package_path": tampered.to_string_lossy(), "data_dir": root.join("t-data").to_string_lossy(), "output_dir": root.join("t-out").to_string_lossy()}));
    assert!(err.code == "package_corrupted" || err.code == "package_invalid_zip", "unexpected error: {err:?}");
    assert!(!root.join("t-data").join("state.json").exists(), "nothing may be written on a rejected package");
    assert!(!root.join("t-out").exists());
}

#[test]
fn truncated_or_garbage_package_is_rejected() {
    let root = temp_root("garbage");
    let garbage = root.join("garbage.zip");
    fs::write(&garbage, b"this is not a zip archive at all").unwrap();
    let err = call_err("migration.inspect", &json!({"package_path": garbage.to_string_lossy()}));
    assert_eq!(err.code, "package_invalid_zip");
    assert!(!err.hint.is_empty());

    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("desktop.zip");
    export_package(&data_dir, &out_dir, &pkg, "desktop");
    let bytes = fs::read(&pkg).unwrap();
    let truncated = root.join("truncated.zip");
    fs::write(&truncated, &bytes[..bytes.len() / 2]).unwrap();
    let err = call_err("migration.inspect", &json!({"package_path": truncated.to_string_lossy()}));
    assert_eq!(err.code, "package_invalid_zip");

    let missing = call_err("migration.inspect", &json!({"package_path": root.join("nope.zip").to_string_lossy()}));
    assert_eq!(missing.code, "package_not_found");
}

#[test]
fn manifest_tampering_with_broken_totals_or_extra_entries_is_rejected() {
    let _root = temp_root("manifest");
    let state = json!({"schema_version": 1, "mix_tasks": [], "publish_tasks": [], "accounts": [], "templates": [], "previews": []});
    let state_bytes = serde_json::to_vec(&state).unwrap();

    // totals mismatch
    let mut manifest = manifest_for(&[manifest_entry("data/state.json", "state", &state_bytes)], 1, "desktop");
    manifest["totals"]["bytes"] = json!(state_bytes.len() as i64 + 5);
    let pkg = build_zip("totals", &[("manifest.json", serde_json::to_vec(&manifest).unwrap(), true), ("data/state.json", state_bytes.clone(), true)]);
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_manifest_invalid");

    // manifest declares a forbidden path
    let cookie_bytes = b"sessionid=abc".to_vec();
    let manifest = manifest_for(
        &[
            manifest_entry("data/state.json", "state", &state_bytes),
            manifest_entry("data/sau_cookies/main.json", "other", &cookie_bytes),
        ],
        1,
        "desktop",
    );
    let pkg = build_zip(
        "forbidden-entry",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", state_bytes.clone(), true),
            ("data/sau_cookies/main.json", cookie_bytes.clone(), true),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_forbidden_entry");
    assert!(err.message.contains("sau_cookies") || err.message.contains("cookie"), "message: {}", err.message);

    // zip carries an undeclared extra file
    let manifest = manifest_for(&[manifest_entry("data/state.json", "state", &state_bytes)], 1, "desktop");
    let pkg = build_zip(
        "extra-entry",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", state_bytes.clone(), true),
            ("data/notes.txt", b"hello".to_vec(), false),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_unexpected_entry");

    // zip carries an undeclared cookies file (smuggled, not in manifest)
    let pkg = build_zip(
        "smuggled-cookies-path",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", state_bytes.clone(), true),
            ("cookies/sau.json", b"sessionid=abc".to_vec(), false),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_forbidden_entry");
    assert!(err.message.contains("cookies/sau.json"));

    // manifest with undeclared extra field
    let mut extra = manifest_for(&[manifest_entry("data/state.json", "state", &state_bytes)], 1, "desktop");
    extra["signature"] = json!("deadbeef");
    let pkg = build_zip("extra-field", &[("manifest.json", serde_json::to_vec(&extra).unwrap(), true), ("data/state.json", state_bytes.clone(), true)]);
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_manifest_invalid");

    // newer schema version gets an upgrade hint
    let newer = manifest_for(&[manifest_entry("data/state.json", "state", &state_bytes)], 2, "desktop");
    let pkg = build_zip("newer-schema", &[("manifest.json", serde_json::to_vec(&newer).unwrap(), true), ("data/state.json", state_bytes.clone(), true)]);
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_schema_too_new");
    assert!(err.hint.contains("升级"));
}

#[test]
fn packages_smuggling_cookies_inside_content_are_rejected() {
    let root = temp_root("smuggle");

    // 1) cookies hidden inside data/state.json as a JSON field (consistent hashes)
    let smuggled_state = json!({
        "schema_version": 1,
        "mix_tasks": [],
        "publish_tasks": [],
        "accounts": [],
        "templates": [],
        "previews": [],
        "cookies": {"sessionid": "abc123"},
        "sau_account": "主号-ab12"
    });
    let state_bytes = serde_json::to_vec(&smuggled_state).unwrap();
    let manifest = manifest_for(&[manifest_entry("data/state.json", "state", &state_bytes)], 1, "android");
    let pkg = build_zip(
        "smuggle-state",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", state_bytes.clone(), true),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_forbidden_content");
    assert!(err.message.contains("cookies"), "message: {}", err.message);

    // 2) cookie dump hidden in a plain-text "other" entry
    let state = json!({"schema_version": 1, "mix_tasks": [], "publish_tasks": [], "accounts": [], "templates": [], "previews": []});
    let clean_state = serde_json::to_vec(&state).unwrap();
    let note = b"# Netscape HTTP Cookie File\n.douyin.com\tTRUE\t/\tTRUE\t0\tsessionid=deadbeef\n".to_vec();
    let manifest = manifest_for(
        &[
            manifest_entry("data/state.json", "state", &clean_state),
            manifest_entry("data/notes.txt", "other", &note),
        ],
        1,
        "android",
    );
    let pkg = build_zip(
        "smuggle-note",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", clean_state.clone(), true),
            ("data/notes.txt", note.clone(), false),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_forbidden_content");
    assert!(err.message.contains("data/notes.txt"));

    // 3) legacy sau_* cookie directory key smuggled into settings.json
    let bad_settings = serde_json::to_vec(&json!({"sau_cookies_dir": "C:/data/sau_cookies", "min_interval_minutes": 10})).unwrap();
    let manifest = manifest_for(
        &[
            manifest_entry("data/state.json", "state", &clean_state),
            manifest_entry("data/settings.json", "settings", &bad_settings),
        ],
        1,
        "desktop",
    );
    let pkg = build_zip(
        "smuggle-settings",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", clean_state.clone(), true),
            ("data/settings.json", bad_settings.clone(), true),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_forbidden_content");

    // 4) cookie field inside a task-log event
    let log_line = b"{\"contract\":\"mixfleet.task-log-event\",\"version\":1,\"seq\":1,\"event\":\"login.done\",\"data\":{\"cookie_file\":\"x.json\"}}\n".to_vec();
    let manifest = manifest_for(
        &[
            manifest_entry("data/state.json", "state", &clean_state),
            manifest_entry("data/task-log.v1.jsonl", "task_log", &log_line),
        ],
        1,
        "android",
    );
    let pkg = build_zip(
        "smuggle-log",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", clean_state.clone(), true),
            ("data/task-log.v1.jsonl", log_line.clone(), true),
        ],
    );
    let err = call_err("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(err.code, "package_forbidden_content");

    // A legit package still passes inspection after all those rejections.
    let manifest = manifest_for(&[manifest_entry("data/state.json", "state", &clean_state)], 1, "desktop");
    let pkg = build_zip(
        "legit",
        &[
            ("manifest.json", serde_json::to_vec(&manifest).unwrap(), true),
            ("data/state.json", clean_state.clone(), true),
        ],
    );
    let ok = call_ok("migration.inspect", &json!({"package_path": pkg.to_string_lossy()}));
    assert_eq!(ok["valid"], true);
    let _ = root;
}

#[test]
fn export_refuses_output_files_with_forbidden_names() {
    let root = temp_root("export-forbidden");
    let data_dir = root.join("data");
    let out_dir = root.join("out");
    fs::create_dir_all(&out_dir).unwrap();
    fs::write(out_dir.join("cookies_export.bin"), b"x").unwrap();
    let state = json!({
        "schema_version": 1,
        "mix_tasks": [{"id": "mix_0001", "status": "completed", "items": [{"index": 1, "filename": "cookies_export.bin"}]}],
        "publish_tasks": [], "accounts": [], "templates": [], "previews": []
    });
    write_json(&data_dir.join("state.json"), &state);
    let result = export_package(&data_dir, &out_dir, &root.join("pkg.zip"), "desktop");
    // Forbidden media paths are skipped (never packed) with a warning; the package stays clean.
    assert_eq!(result["media_included"], 0);
    assert!(result["warnings"].as_array().unwrap().iter().any(|w| w.as_str().unwrap_or("").contains("cookies_export.bin")));
    let inspected = call_ok("migration.inspect", &json!({"package_path": root.join("pkg.zip").to_string_lossy()}));
    assert_eq!(inspected["valid"], true);

    // Verify a hand-crafted zip with that entry would have been refused: drive the
    // manifest builder directly through the same logic the exporter uses.
    let err = mixfleet_core::migration::build_manifest(
        "mig-x",
        "2026-12-23T00:00:00Z",
        "desktop",
        &[json!({"path": "output/mix_0001/cookies_export.bin", "kind": "media", "size": 1, "sha256": "0".repeat(64)})],
        1,
    )
    .unwrap_err();
    assert!(err.contains("cookie_store"), "unexpected: {err}");
}

#[test]
fn export_without_media_flag_and_state_missing_errors() {
    let root = temp_root("nomedia");
    let (data_dir, out_dir) = seed_desktop(&root);
    let pkg = root.join("state-only.zip");
    let result = call_ok(
        "migration.export",
        &json!({
            "data_dir": data_dir.to_string_lossy(),
            "output_dir": out_dir.to_string_lossy(),
            "package_path": pkg.to_string_lossy(),
            "source": "desktop",
            "created_at": "2026-12-23T02:00:00Z",
            "include_media": false,
        }),
    );
    assert_eq!(result["media_included"], 0);
    assert!(result["entries"].as_array().unwrap().iter().all(|e| e["kind"] != "media"));

    let missing = call_err(
        "migration.export",
        &json!({
            "data_dir": root.join("no-such-data").to_string_lossy(),
            "package_path": root.join("x.zip").to_string_lossy(),
            "source": "desktop"
        }),
    );
    assert_eq!(missing.code, "state_missing");
}
#[test]
fn export_tolerates_multibyte_strings_that_share_an_ascii_prefix_with_output_root() {
    // Regression: strip_root_prefix sliced the candidate string at the output root's byte
    // length, panicking when that index fell inside a multi-byte character (e.g. a path
    // containing "成片" next to an ASCII output root).
    let root = temp_root("multibyte-prefix");
    let (data_dir, out_dir) = seed_desktop(&root);
    let out_text = out_dir.to_string_lossy().to_string();
    let mut state = read_json(&data_dir.join("state.json"));
    // Same leading bytes as the output root except the last ASCII byte, then a 3-byte char
    // straddling the root's byte length.
    let tricky = format!("{}成片/foo.mp4", &out_text[..out_text.len() - 1]);
    assert!(tricky.len() > out_text.len());
    state["mix_tasks"][0]["config"]["tricky_path"] = json!(tricky);
    state["mix_tasks"][0]["config"]["tricky_path_2"] = json!("C:/成片/成片.mp4");
    write_json(&data_dir.join("state.json"), &state);

    let package_path = root.join("multibyte.zip");
    let result = export_package(&data_dir, &out_dir, &package_path, "desktop");
    assert!(result.get("package_id").is_some(), "export should succeed: {result}");
    assert!(package_path.is_file());
}
