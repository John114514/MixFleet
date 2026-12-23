//! v0 → schema v1 upgrade tests: losslessness, exclusions, backups and
//! rollback, plus refusal on data that cannot be represented in v1.

use mixfleet_core::storage;
use mixfleet_core::upgrade;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static COUNTER: AtomicU64 = AtomicU64::new(0);

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(tag: &str) -> Self {
        let n = COUNTER.fetch_add(1, Ordering::SeqCst);
        let path = std::env::temp_dir().join(format!("mixfleet_mig_{tag}_{}_{}", std::process::id(), n));
        fs::create_dir_all(&path).expect("create temp dir");
        Self { path }
    }
    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

fn v0_state() -> Value {
    json!({
        "version": 1,
        "mix_tasks": [{
            "id": "mix_0001",
            "name": "旧任务",
            "created_at": "2026-12-01T09:00:00",
            "status": "completed",
            "progress": 1.0,
            "output_dir": "C:/MixFleet/data/output/mix_0001",
            "config": {
                "hooks_dir": "C:/素材/hook",
                "bodies_dir": "C:/素材/body",
                "endings_dir": "",
                "count": 3,
                "aspect": "9:16",
                "resolution": "1080p",
                "transition": "fade",
                "transition_duration": 0.25,
                "title_mode": "subtitle",
                "titles": ["标题一", "标题二"],
                "bgm_dir": "C:/素材/bgm",
                "bgm_volume": 0.3,
                "original_volume": 0.8,
                "variant_mirror": true,
                "variant_color": false,
                "variant_speed": true,
                "speed_factor": 1.1,
                "name_prefix": "旧前缀",
            },
            "summary": {"count": 3},
            "items": [{
                "index": 1,
                "filename": "旧前缀_001.mp4",
                "title": "标题一",
                "segments": [{"role": "body", "file": "C:/素材/body/b1.mp4"}],
                "variant": {"mirror": true, "color": false, "speed": 1.1},
                "bgm": Value::Null,
                "combo_index": 2,
                "cycle": 1,
                "status": "success",
                "progress": 1.0,
                "error": "",
                "hint": "",
                "output_path": "C:/MixFleet/data/output/mix_0001/旧前缀_001.mp4",
                "duration": 12.5,
                "width": 1080,
                "height": 1920,
                "has_audio": true,
                "size": 9_876_543,
                "started_at": "2026-12-01T09:01:00",
                "finished_at": "2026-12-01T09:03:00",
                "attempts": 1,
            }],
        }],
        "publish_tasks": [{
            "id": "pub_0001",
            "created_at": "2026-12-01T10:00:00",
            "status": "partial",
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": "C:/MixFleet/data/output/mix_0001/旧前缀_001.mp4",
            "title": "旧标题",
            "desc": "旧描述",
            "tags": ["#旧话题"],
            "schedule": "",
            "items": [{
                "id": "rcpt_001",
                "platform": "douyin",
                "platform_name": "抖音",
                "account_id": "acc_0001",
                "alias": "主号",
                "status": "success",
                "message": "发布成功",
                "hint": "",
                "schedule": "",
                "returncode": 0,
                "outcome_unknown": false,
                "attempts": [{"started_at": "2026-12-01T10:01:00", "finished_at": "2026-12-01T10:02:00", "status": "success", "returncode": 0, "message": "ok"}],
                "started_at": "2026-12-01T10:01:00",
                "finished_at": "2026-12-01T10:02:00",
            }],
        }],
        "accounts": [{
            "id": "acc_0001",
            "platform": "douyin",
            "alias": "主号",
            "status": "weird_status",
            "status_message": "上次检测成功",
            "last_checked": "2026-12-01T08:00:00",
            "created_at": "2026-11-30T08:00:00",
        }],
        "templates": [{
            "id": "tpl_0001",
            "name": "旧模板",
            "created_at": "2026-11-30T08:00:00",
            "config": {"count": 2},
            "summary": {"count": 2},
        }],
        "previews": [{
            "id": "prev_0001",
            "status": "ready",
            "created_at": "2026-12-01T07:00:00",
            "filename": "preview.mp4",
            "progress": 1.0,
        }],
        "login": {"douyin": {"cookies": "SENSITIVE"}},
    })
}

fn v0_settings() -> Value {
    json!({
        "ffmpeg_path": "C:/MixFleet/runtime/ffmpeg/bin/ffmpeg.exe",
        "ffprobe_path": "",
        "font_path": "C:/Windows/Fonts/msyh.ttc",
        "login_timeout_seconds": "600",
        "min_interval_minutes": 15,
        "max_per_account_per_day": 3,
        "sau_command": "python -m social_auto_upload",
        "sau_dir": "C:/MixFleet/third_party/social-auto-upload",
        "sau_cookies_dir": "C:/MixFleet/data/cookies",
    })
}

// ---------------------------------------------------------------------------

#[test]
fn upgrade_state_document_is_lossless_and_excludes_login() {
    let (doc, report) = upgrade::upgrade_state_document(&v0_state(), "2026-12-23T00:00:00Z").unwrap();
    assert_eq!(doc["schema_version"], 1);
    assert!(doc.get("login").is_none(), "login state must stay out of v1");
    assert!(report.iter().any(|r| r.contains("login")));

    // Every meaningful v0 value survives verbatim.
    let item = &doc["mix_tasks"][0]["items"][0];
    assert_eq!(item["filename"], "旧前缀_001.mp4");
    assert_eq!(item["duration"], 12.5);
    assert_eq!(item["size"], 9_876_543);
    assert_eq!(item["segments"][0]["file"], "C:/素材/body/b1.mp4");
    assert_eq!(item["variant"]["mirror"], true);
    assert_eq!(item["variant"]["speed"], 1.1);
    assert_eq!(doc["mix_tasks"][0]["config"]["name_prefix"], "旧前缀");
    assert_eq!(doc["mix_tasks"][0]["config"]["titles"][1], "标题二");
    assert_eq!(doc["publish_tasks"][0]["items"][0]["status"], "success");
    assert_eq!(doc["publish_tasks"][0]["items"][0]["attempts"][0]["returncode"], 0);

    // Coercions applied + reported.
    assert_eq!(doc["accounts"][0]["status"], "unknown", "non-v1 account status degrades to unknown");
    assert!(report.iter().any(|r| r.contains("weird_status")));
    // publish task gained the required video_name (derived from video_path).
    assert_eq!(doc["publish_tasks"][0]["video_name"], "旧前缀_001.mp4");
    assert!(report.iter().any(|r| r.contains("video_name")));
}

#[test]
fn upgrade_settings_document_projects_v1_and_keeps_legacy_values() {
    let (doc, legacy) = upgrade::upgrade_settings_document(&v0_settings());
    for key in ["ffmpeg_path", "ffprobe_path", "font_path", "login_timeout_seconds", "min_interval_minutes", "max_per_account_per_day"] {
        assert!(doc.get(key).is_some(), "missing v1 key {key}");
    }
    assert!(doc.get("sau_command").is_none(), "legacy sau keys stay out of shared settings v1");
    // Coercion: string "600" → int 600 within limits.
    assert_eq!(doc["login_timeout_seconds"], 600);
    // Legacy values preserved for the issue #07 migration.
    assert_eq!(legacy["sau_command"], "python -m social_auto_upload");
    assert_eq!(legacy["sau_dir"], "C:/MixFleet/third_party/social-auto-upload");
    assert_eq!(legacy["sau_cookies_dir"], "C:/MixFleet/data/cookies");
}

#[test]
fn upgrade_data_dir_backs_up_writes_and_rolls_back() {
    let tmp = TempDir::new("flow");
    let dir = tmp.path();
    let state_text = serde_json::to_string_pretty(&v0_state()).unwrap();
    let settings_text = serde_json::to_string_pretty(&v0_settings()).unwrap();
    fs::write(dir.join(storage::STATE_FILE), &state_text).unwrap();
    fs::write(dir.join("settings.json"), &settings_text).unwrap();

    let report = upgrade::upgrade_data_dir(dir).unwrap();
    assert_eq!(report["migrated"], true);
    assert_eq!(report["mix_tasks"], 1);
    assert_eq!(report["publish_tasks"], 1);

    // v1 files on disk, backups byte-identical to the originals.
    let new_state: Value = serde_json::from_str(&fs::read_to_string(dir.join(storage::STATE_FILE)).unwrap()).unwrap();
    assert_eq!(new_state["schema_version"], 1);
    assert!(new_state.get("login").is_none());
    let new_settings: Value = serde_json::from_str(&fs::read_to_string(dir.join("settings.json")).unwrap()).unwrap();
    assert_eq!(new_settings["max_per_account_per_day"], 3);
    assert_eq!(fs::read(dir.join(upgrade::STATE_BACKUP_FILE)).unwrap(), state_text.as_bytes());
    assert_eq!(fs::read(dir.join(upgrade::SETTINGS_BACKUP_FILE)).unwrap(), settings_text.as_bytes());

    // Idempotent: a second run is a no-op and does not touch the backups.
    let again = upgrade::upgrade_data_dir(dir).unwrap();
    assert_eq!(again["migrated"], false);
    assert_eq!(again["reason"], "already_v1");

    // Rollback restores the original v0 bytes.
    upgrade::rollback_v0(dir).unwrap();
    assert_eq!(fs::read(dir.join(storage::STATE_FILE)).unwrap(), state_text.as_bytes());
    assert_eq!(fs::read(dir.join("settings.json")).unwrap(), settings_text.as_bytes());

    // And the upgrade can be replayed cleanly after rollback.
    let replay = upgrade::upgrade_data_dir(dir).unwrap();
    assert_eq!(replay["migrated"], true, "backups are kept (first backup wins)");
}

#[test]
fn upgrade_refuses_undescriptible_data_and_touches_nothing() {
    let tmp = TempDir::new("refuse");
    let dir = tmp.path();
    let mut state = v0_state();
    // A receipt on a platform v1 does not know: migration must refuse, not guess.
    state["publish_tasks"][0]["items"][0]["platform"] = json!("weibo");
    let state_text = serde_json::to_string_pretty(&state).unwrap();
    fs::write(dir.join(storage::STATE_FILE), &state_text).unwrap();

    let err = upgrade::upgrade_data_dir(dir).unwrap_err();
    assert!(err.message.contains("weibo"), "refusal names the offending entry: {}", err.message);
    // Nothing was written or backed up.
    assert!(!dir.join(upgrade::STATE_BACKUP_FILE).exists());
    assert_eq!(fs::read(dir.join(storage::STATE_FILE)).unwrap(), state_text.as_bytes());
}

#[test]
fn upgrade_creates_empty_v1_state_when_no_v0_exists() {
    let tmp = TempDir::new("empty");
    let report = upgrade::upgrade_data_dir(tmp.path()).unwrap();
    assert_eq!(report["migrated"], false);
    assert_eq!(report["reason"], "no_v0_state");
    assert_eq!(report["state_created"], true);
    let state: Value = serde_json::from_str(&fs::read_to_string(tmp.path().join(storage::STATE_FILE)).unwrap()).unwrap();
    assert_eq!(state["schema_version"], 1);
    assert_eq!(state["mix_tasks"].as_array().unwrap().len(), 0);
}
