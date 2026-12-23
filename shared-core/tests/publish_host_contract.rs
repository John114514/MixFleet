//! Host-adapter contract for the Android publish path (issue #11):
//! account status recording, receipt state machine with a host engine, and
//! login-failure classification marking the account expired.

use mixfleet_core::publish::{self, EngineOutcome, PublishEngine, PublishRequest};
use mixfleet_core::{platforms, settings, storage};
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
        let path = std::env::temp_dir().join(format!("mixfleet_host_{tag}_{}_{}", std::process::id(), n));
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

struct ScriptedEngine {
    outcome: EngineOutcome,
    calls: Vec<PublishRequest>,
}

impl PublishEngine for ScriptedEngine {
    fn login(&mut self, _platform: &str, _alias: &str) -> bool {
        true
    }
    fn publish(&mut self, request: &PublishRequest) -> EngineOutcome {
        self.calls.push(request.clone());
        self.outcome.clone()
    }
}

fn ok_outcome() -> EngineOutcome {
    EngineOutcome {
        status: "success",
        returncode: 0,
        output: "submitted".to_string(),
        message: "ok".to_string(),
    }
}

#[test]
fn host_account_status_roundtrip() {
    let mut state = storage::empty_state();
    // ensure_account creates an unknown account on first sight and is idempotent.
    let first = publish::ensure_account(&mut state, "douyin", "测试号").unwrap();
    assert_eq!(first["status"], json!("unknown"));
    let second = publish::ensure_account(&mut state, "douyin", "测试号").unwrap();
    assert_eq!(first["id"], second["id"]);
    assert_eq!(state["accounts"].as_array().unwrap().len(), 1);

    let valid = publish::record_account_status(&mut state, "douyin", "测试号", "valid", "扫码登录成功").unwrap();
    assert_eq!(valid["status"], json!("valid"));
    assert!(valid.get("last_checked").is_some());

    let expired = publish::record_account_status(&mut state, "douyin", "测试号", "expired", "登录已过期").unwrap();
    assert_eq!(expired["status"], json!("expired"));
    assert_eq!(expired["status_message"], json!("登录已过期"));

    let err = publish::record_account_status(&mut state, "douyin", "测试号", "bogus", "x").unwrap_err();
    assert_eq!(err.code, "publish_validation_error");
}

#[test]
fn host_engine_success_produces_contract_receipt_and_reuses_login() {
    let tmp = TempDir::new("ok");
    let mut state = storage::empty_state();
    let mut log = storage::TaskLogWriter::open(tmp.path()).unwrap();

    let account = publish::ensure_account(&mut state, "douyin", "测试号").unwrap();
    let account_id = account["id"].as_str().unwrap().to_string();
    publish::record_account_status(&mut state, "douyin", "测试号", "valid", "扫码登录成功").unwrap();

    let task = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": "/data/user/0/com.mixfleet.probe/files/out/mix_0001/slice_001.mp4",
            "targets": [{"platform": "douyin", "account_id": account_id}],
            "title": "Android 发布契约",
            "desc": "通过 WebView 适配器提交",
            "tags": ["安卓", "测试"]
        }),
        &settings::defaults(),
        "",
    )
    .unwrap();
    let task_id = task["id"].as_str().unwrap().to_string();

    let mut engine = ScriptedEngine {
        outcome: ok_outcome(),
        calls: Vec::new(),
    };
    let finished = publish::run_publish_task(&mut state, &mut log, &task_id, &mut engine).unwrap();
    assert_eq!(finished["status"], json!("completed"));
    let view = platforms::receipt_view(&finished["items"][0]).unwrap();
    assert_eq!(view["platform"], json!("douyin"));
    assert_eq!(view["status"], json!("success"));
    assert_eq!(view["outcome_unknown"], json!(false));
    assert_eq!(view["attempts"][0]["status"], json!("success"));
    assert_eq!(view["attempts"][0]["returncode"], json!(0));
    assert_eq!(engine.calls.len(), 1);
    assert_eq!(engine.calls[0].account, "测试号");
    assert_eq!(engine.calls[0].video_path, "/data/user/0/com.mixfleet.probe/files/out/mix_0001/slice_001.mp4");

    // account stays valid after a normal failure that is not login-related.
    let mut state2 = storage::empty_state();
    let account2 = publish::ensure_account(&mut state2, "douyin", "测试号").unwrap();
    let account2_id = account2["id"].as_str().unwrap().to_string();
    publish::record_account_status(&mut state2, "douyin", "测试号", "valid", "扫码登录成功").unwrap();
    let fail_task = publish::create_publish_task(
        &mut state2,
        &json!({
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": "/x.mp4",
            "targets": [{"platform": "douyin", "account_id": account2_id}],
            "title": "失败路径"
        }),
        &settings::defaults(),
        "",
    )
    .unwrap();
    let mut log2 = storage::TaskLogWriter::open(tmp.path()).unwrap();
    let mut timeout_engine = ScriptedEngine {
        outcome: EngineOutcome {
            status: "failed",
            returncode: -1,
            output: "submit_timeout: 点击发布后 60s 未确认结果（timeout）".to_string(),
            message: String::new(),
        },
        calls: Vec::new(),
    };
    let failed = publish::run_publish_task(&mut state2, &mut log2, fail_task["id"].as_str().unwrap(), &mut timeout_engine).unwrap();
    let view = platforms::receipt_view(&failed["items"][0]).unwrap();
    assert_eq!(view["status"], json!("failed"));
    assert_eq!(view["outcome_unknown"], json!(true));
    assert_eq!(state2["accounts"][0]["status"], json!("valid"));
}

#[test]
fn host_engine_login_failure_marks_account_expired_with_actionable_hint() {
    let tmp = TempDir::new("login_expired");
    let mut state = storage::empty_state();
    let mut log = storage::TaskLogWriter::open(tmp.path()).unwrap();
    let account = publish::ensure_account(&mut state, "douyin", "测试号").unwrap();
    let account_id = account["id"].as_str().unwrap().to_string();
    publish::record_account_status(&mut state, "douyin", "测试号", "valid", "扫码登录成功").unwrap();

    let task = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_0001",
            "video_index": 1,
            "video_path": "/x.mp4",
            "targets": [{"platform": "douyin", "account_id": account_id}],
            "title": "登录失效路径"
        }),
        &settings::defaults(),
        "",
    )
    .unwrap();
    let task_id = task["id"].as_str().unwrap().to_string();
    let mut engine = ScriptedEngine {
        outcome: EngineOutcome {
            status: "failed",
            returncode: 2,
            output: "login_expired: 登录已失效，请重新扫码".to_string(),
            message: String::new(),
        },
        calls: Vec::new(),
    };
    let finished = publish::run_publish_task(&mut state, &mut log, &task_id, &mut engine).unwrap();
    let receipt = &finished["items"][0];
    let view = platforms::receipt_view(receipt).unwrap();
    assert_eq!(view["status"], json!("failed"));
    assert!(view["hint"].as_str().unwrap().contains("登录"), "hint={}", view["hint"]);
    assert_eq!(view["outcome_unknown"], json!(false));
    // §4.2: login-like failure flips the account to expired so the next attempt fails fast.
    assert_eq!(state["accounts"][0]["status"], json!("expired"));
    assert!(state["accounts"][0]["status_message"].as_str().unwrap().contains("登录"));
    let events = fs::read_to_string(tmp.path().join(storage::TASK_LOG_FILE)).unwrap();
    assert!(events.contains("\"event\":\"step.failed\""));
    assert!(events.contains("\"event\":\"task.failed\""));
}

/// Mirrors of `DouyinWebAcl.OUT_*` texts: each must classify into the intended hint and
/// outcome_unknown flag (guards wording collisions, e.g. a pre-submit deadline text
/// containing "定时" was once misread as a schedule failure).
#[test]
fn acl_failure_outputs_classify_into_actionable_hints() {
    let cases: [(&str, &str, &str, bool); 6] = [
        // (output, message needle, hint needle, outcome_unknown)
        // OUT_SUBMIT_TIMEOUT: post-submit confirmation timeout -> outcome unknown
        ("submit_timeout: 点击发布后 60s 未确认结果（timeout），请先到平台后台确认。", "结果未知", "平台后台确认", true),
        // OUT_LOGIN_EXPIRED -> login hint
        ("login_expired: 登录已失效或未登录，请重新扫码登录。", "登录", "扫码登录", false),
        // OUT_UPLOAD_REJECTED / OUT_VIDEO_MISSING -> video hint
        ("upload_rejected: 选择成片后页面回到上传页，平台未受理该视频（格式/大小不符或上传失败），请检查成片后重试。", "视频", "成片格式", false),
        ("video_missing: 找不到成片文件，无法上传。", "视频", "成片格式", false),
        // OUT_UNFINISHED: pre-submit hard deadline -> generic hint, NOT schedule / NOT unknown
        ("publish_unfinished: 发布流程在截止前未完成（尚未提交发布），请重试。", "未确认受理", "展开日志", false),
        // OUT_NO_UPLOAD_ENTRY / page changed -> generic hint
        ("page_changed: 未找到上传入口（页面可能已改版）。", "未确认受理", "展开日志", false),
    ];
    for (output, msg_needle, hint_needle, unknown) in cases {
        let (message, hint) = platforms::publish_failure_hint(output, "");
        assert!(message.contains(msg_needle), "output={output} message={message}");
        assert!(hint.contains(hint_needle), "output={output} hint={hint}");
        assert!(!hint.contains("定时"), "output={output} must not be read as a schedule failure: {hint}");
        let flag = mixfleet_core::states::receipt_outcome_unknown("failed", &message, &hint);
        assert_eq!(flag, unknown, "output={output} message={message} hint={hint}");
    }
}

#[test]
fn receipt_view_fields_are_stable_for_android_parser() {
    // The Android side parses these exact keys from publish.receipt_view; guard them here.
    let raw: Value = json!({
        "id": "prc_1",
        "platform": "douyin",
        "account_id": "acc_1",
        "alias": "测试号",
        "status": "success",
        "message": "发布成功，平台已受理。",
        "hint": "",
        "schedule": "",
        "returncode": 0,
        "outcome_unknown": false,
        "attempts": [{"started_at": "t0", "finished_at": "t1", "status": "success", "returncode": 0, "message": "ok"}],
        "started_at": "t0",
        "finished_at": "t1"
    });
    let view = platforms::receipt_view(&raw).unwrap();
    let expected = [
        "id", "platform", "platform_name", "account_id", "alias", "status", "message", "hint", "schedule",
        "returncode", "outcome_unknown", "attempts", "started_at", "finished_at",
    ];
    let keys: Vec<&str> = view.as_object().unwrap().keys().map(|k| k.as_str()).collect();
    assert_eq!(keys.len(), expected.len());
    for field in expected {
        assert!(view.get(field).is_some(), "missing {field}");
    }
}