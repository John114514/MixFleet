//! Executes the SAME platform-neutral contract cases that drive the Python
//! desktop legacy seam (`tests/test_contract_cases.py`) against the Rust core.
//! This is the core evidence that candidate C can host the shared contracts.

use mixfleet_core::{
    migration, planner, platforms, publish, render, settings, states, storage,
};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static COUNTER: AtomicU64 = AtomicU64::new(0);

fn contracts_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../contracts")
}

fn load_cases(name: &str) -> Value {
    let path = contracts_dir().join("cases").join(name);
    let text = fs::read_to_string(&path).unwrap_or_else(|err| panic!("read {}: {err}", path.display()));
    serde_json::from_str(&text).unwrap_or_else(|err| panic!("parse {}: {err}", path.display()))
}

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(tag: &str) -> Self {
        let n = COUNTER.fetch_add(1, Ordering::SeqCst);
        let path = std::env::temp_dir().join(format!("mixfleet_rs_{tag}_{}_{}", std::process::id(), n));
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

fn assert_json_eq(actual: &Value, expected: &Value, context: &str) {
    assert_eq!(
        actual,
        expected,
        "{context}\n actual: {}\nexpected: {}",
        serde_json::to_string(actual).unwrap_or_default(),
        serde_json::to_string(expected).unwrap_or_default()
    );
}

fn error_matches(err: &mixfleet_core::error::CoreError, spec: &Value) -> bool {
    let needle = spec.get("message_contains").and_then(|v| v.as_str()).unwrap_or("");
    if !err.message.contains(needle) {
        return false;
    }
    if spec.get("hint_required").and_then(|v| v.as_bool()).unwrap_or(false) && err.hint.is_empty() {
        return false;
    }
    true
}

#[test]
fn plan_contract_cases() {
    let data = load_cases("plan.cases.json");
    let cases = data["cases"].as_array().expect("cases");
    for case in cases {
        let id = case["id"].as_str().unwrap_or("?");
        let tmp = TempDir::new("plan");
        let mut raw: serde_json::Map<String, Value> = case["options"].as_object().cloned().unwrap_or_default();
        let materials = case["materials"].as_object().cloned().unwrap_or_default();
        let empty_dirs: Vec<String> = case
            .get("empty_dirs")
            .and_then(|v| v.as_array())
            .map(|a| a.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect())
            .unwrap_or_default();
        for group in ["hooks", "bodies", "endings", "bgm"] {
            let target = tmp.path().join(group);
            if let Some(names) = materials.get(group).and_then(|v| v.as_array()) {
                fs::create_dir_all(&target).unwrap();
                for name in names {
                    fs::write(target.join(name.as_str().unwrap_or("x")), b"").unwrap();
                }
                raw.insert(format!("{group}_dir"), json!(target.to_string_lossy()));
            } else if empty_dirs.iter().any(|g| g == group) {
                fs::create_dir_all(&target).unwrap();
                raw.insert(format!("{group}_dir"), json!(target.to_string_lossy()));
            } else if group == "bodies" {
                raw.insert("bodies_dir".to_string(), json!(target.to_string_lossy()));
            } else {
                raw.insert(format!("{group}_dir"), json!(""));
            }
        }
        let raw_value = Value::Object(raw);
        if let Some(expected) = case.get("expect") {
            let actual = planner::contract_plan(&raw_value)
                .unwrap_or_else(|err| panic!("[{id}] unexpected error: {err:?}"));
            let subset = json!({
                "options": actual["options"],
                "items": actual["items"],
                "summary": actual["summary"],
            });
            assert_json_eq(&subset, expected, &format!("plan case {id}"));
            assert_eq!(actual["contract"], json!("mixfleet.mix-plan"));
            assert_eq!(actual["version"], json!(1));
        } else {
            let err = planner::contract_plan(&raw_value).expect_err(&format!("[{id}] should fail"));
            let spec = case.get("expect_error").or_else(|| case.get("error")).expect("error spec");
            assert!(error_matches(&err, spec), "[{id}] error mismatch: {err:?}");
        }
    }
}

#[test]
fn render_spec_contract_cases() {
    let data = load_cases("render_spec.cases.json");
    let cases = data["cases"].as_array().expect("cases");
    for case in cases {
        let id = case["id"].as_str().unwrap_or("?");
        let font = if case.get("font").is_some() {
            case["font"].clone()
        } else {
            json!("<FONT>")
        };
        let payload = json!({
            "config": case["config"],
            "item": case["item"],
            "probes": case["probes"],
            "font": font,
        });
        if let Some(expected) = case.get("expect") {
            let actual = render::render_spec_contract(&payload)
                .unwrap_or_else(|err| panic!("[{id}] unexpected error: {err:?}"));
            for field in ["width", "height", "expected_duration", "title_file", "title_text"] {
                assert_json_eq(&actual[field], &expected[field], &format!("[{id}] field {field}"));
            }
            let args = actual["args"].as_array().expect("args array");
            for token in expected["args_contains"].as_array().into_iter().flatten() {
                assert!(
                    args.iter().any(|a| a == token),
                    "[{id}] args missing token {token}: {}",
                    actual["args"]
                );
            }
            let filter = actual["filter_complex"].as_str().unwrap_or("");
            for fragment in expected["filter_contains"].as_array().into_iter().flatten() {
                let frag = fragment.as_str().unwrap_or("");
                assert!(filter.contains(frag), "[{id}] filter missing {frag:?} in {filter}");
            }
            for arg in args {
                let text = arg.as_str().unwrap_or("");
                if ["<ASSETS>", "<OUT>", "<FFMPEG>", "<FONT>"].iter().any(|t| text.contains(t)) {
                    assert!(!text.contains('\\'), "[{id}] token path must use '/': {text}");
                }
            }
        } else {
            let err = render::render_spec_contract(&payload).expect_err(&format!("[{id}] should fail"));
            assert!(
                error_matches(&err, &case["expect_error"]),
                "[{id}] error mismatch: {err:?}"
            );
        }
    }
}

#[test]
fn render_spec_golden_cases() {
    let path = contracts_dir().join("golden").join("render_spec.golden.json");
    let text = fs::read_to_string(&path).unwrap_or_else(|err| panic!("read {}: {err}", path.display()));
    let data: Value = serde_json::from_str(&text).expect("parse golden");
    for case in data["cases"].as_array().expect("cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let payload = json!({
            "config": case["config"],
            "item": case["item"],
            "probes": case["probes"],
            "font": "<FONT>",
        });
        let actual = render::render_spec_contract(&payload)
            .unwrap_or_else(|err| panic!("[{id}] unexpected error: {err:?}"));
        assert_json_eq(&actual, &case["expect"], &format!("golden render spec {id}"));
    }
}

#[test]
fn settings_contract_cases() {
    let data = load_cases("settings.cases.json");
    for case in data["cases"].as_array().expect("cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let mut current = match case.get("raw_text").and_then(|v| v.as_str()) {
            Some(text) => settings::load_from_text(Some(text)),
            None => settings::defaults(),
        };
        if let Some(initial) = case.get("initial") {
            current = settings::update(&current, initial);
        }
        if let Some(updates) = case.get("updates").and_then(|v| v.as_array()) {
            for patch in updates {
                current = settings::update(&current, patch);
            }
        }
        let contract = settings::contract_view(&current);
        assert_json_eq(&contract, &case["expect"], &format!("settings case {id}"));
        for key in case.get("forbidden_raw_keys").and_then(|v| v.as_array()).into_iter().flatten() {
            let key = key.as_str().unwrap_or("");
            assert!(current.get(key).is_none(), "[{id}] raw settings leaked key {key}");
        }
    }
    // defaults without existing file
    let defaults = settings::defaults();
    let expected = &load_cases("settings.cases.json")["cases"][0]["expect"];
    let mut subset = serde_json::Map::new();
    for key in expected.as_object().expect("expected object").keys() {
        subset.insert(key.clone(), defaults[key].clone());
    }
    assert_json_eq(&Value::Object(subset), expected, "settings defaults");
}

#[test]
fn publish_rule_cases() {
    let data = load_cases("publish.cases.json");
    for platform in data["platforms"].as_array().expect("platforms") {
        let key = platform["key"].as_str().unwrap_or("");
        let info = platforms::platform_json(platforms::get_platform(key).unwrap());
        for field in ["key", "name", "role", "supports_schedule", "title_max", "tags_max"] {
            assert_json_eq(&info[field], &platform[field], &format!("platform {key} field {field}"));
        }
    }
    for case in data["field_cases"].as_array().expect("field_cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let platform_key = case["platform"].as_str().unwrap_or("");
        let spec = match platforms::get_platform(platform_key) {
            Ok(spec) => Some(spec),
            Err(err) => {
                let expect_error = case.get("expect_error").expect("unknown platform must expect error");
                assert!(error_matches(&err, expect_error), "[{id}] {err:?}");
                None
            }
        };
        let Some(spec) = spec else { continue };
        let title = case.get("title");
        let desc = case.get("desc");
        let tags = case.get("tags");
        if let Some(expected) = case.get("expect") {
            let (title, desc, tags) = platforms::validate_publish_fields(spec, title, desc, tags)
                .unwrap_or_else(|err| panic!("[{id}] unexpected error: {err:?}"));
            assert_json_eq(&json!({"title": title, "desc": desc, "tags": tags}), expected, id);
        } else {
            let err = platforms::validate_publish_fields(spec, title, desc, tags)
                .expect_err(&format!("[{id}] should fail"));
            assert!(error_matches(&err, &case["expect_error"]), "[{id}] {err:?}");
        }
    }
    for case in data["schedule_cases"].as_array().expect("schedule_cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let spec = platforms::get_platform(case["platform"].as_str().unwrap_or("")).unwrap();
        let now = case["now"].as_str().unwrap_or("");
        let value = case.get("value");
        if let Some(expected) = case.get("expect") {
            let actual = platforms::validate_schedule(spec, value, now)
                .unwrap_or_else(|err| panic!("[{id}] unexpected error: {err:?}"));
            assert_json_eq(&json!(actual), expected, id);
        } else {
            let err = platforms::validate_schedule(spec, value, now).expect_err(&format!("[{id}] should fail"));
            assert!(error_matches(&err, &case["expect_error"]), "[{id}] {err:?}");
        }
    }
    for case in data["alias_cases"].as_array().expect("alias_cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let platform = case["platform"].as_str().unwrap_or("");
        let alias = case["alias"].as_str().unwrap_or("");
        if let Some(expected) = case.get("expect") {
            let actual = platforms::validate_alias(platform, alias)
                .unwrap_or_else(|err| panic!("[{id}] unexpected error: {err:?}"));
            assert_json_eq(&json!(actual), expected, id);
        } else {
            let err = platforms::validate_alias(platform, alias).expect_err(&format!("[{id}] should fail"));
            assert!(error_matches(&err, &case["expect_error"]), "[{id}] {err:?}");
        }
    }
    for case in data["hint_cases"].as_array().expect("hint_cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let output = case["output"].as_str().unwrap_or("");
        let schedule = case.get("schedule").and_then(|v| v.as_str()).unwrap_or("");
        let (message, hint) = platforms::publish_failure_hint(output, schedule);
        assert!(!message.is_empty() && !hint.is_empty(), "[{id}] hint empty");
        for needle in case["expect_contains"].as_array().into_iter().flatten() {
            let needle = needle.as_str().unwrap_or("");
            assert!(
                message.contains(needle) || hint.contains(needle),
                "[{id}] {needle:?} not in message={message:?} / hint={hint:?}"
            );
        }
    }
}

#[test]
fn receipt_view_maps_legacy_receipt_to_contract() {
    let data = load_cases("migration_exclusion.cases.json");
    let legacy = &data["projection"]["legacy_state_sample"]["publish_tasks"][0]["items"][0];
    let view = platforms::receipt_view(legacy).expect("receipt view");
    assert_eq!(view["outcome_unknown"], json!(true));
    assert!(view.get("sau_account").is_none());
    assert!(view.get("cookie_file").is_none());
    let attempt_statuses: Vec<&str> = view["attempts"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a["status"].as_str().unwrap_or(""))
        .collect();
    assert_eq!(attempt_statuses, vec!["failed"]);

    let ok = platforms::receipt_view(&json!({
        "id": "r2",
        "platform": "xiaohongshu",
        "account_id": "a2",
        "alias": "小号",
        "status": "success",
        "message": "已提交",
        "hint": "",
        "schedule": "2026-12-23 09:30",
        "returncode": 0,
        "started_at": "2026-01-01T10:00:00+08:00",
        "finished_at": "2026-01-01T10:00:05+08:00",
        "attempts": []
    }))
    .unwrap();
    assert_eq!(ok["platform_name"], json!("小红书"));
    assert_eq!(ok["outcome_unknown"], json!(false));
}

#[test]
fn task_state_contract_cases() {
    let data = load_cases("task_state.cases.json");
    for (kind, vocab) in data["vocabularies"].as_object().expect("vocabularies") {
        let actual: Vec<String> = states::states_for_kind(kind)
            .unwrap_or_else(|| panic!("unknown kind {kind}"))
            .iter()
            .map(|s| s.to_string())
            .collect();
        assert_json_eq(&json!(actual), vocab, &format!("vocabulary {kind}"));
    }
    for case in data["transition_cases"].as_array().expect("transitions") {
        let actual = states::can_transition(
            case["kind"].as_str().unwrap_or(""),
            case["from"].as_str().unwrap_or(""),
            case["to"].as_str().unwrap_or(""),
        );
        assert_eq!(actual, case["allowed"].as_bool().unwrap(), "transition case {case}");
    }
    for case in data["terminal_cases"].as_array().expect("terminal") {
        let actual = states::is_terminal(case["kind"].as_str().unwrap_or(""), case["status"].as_str().unwrap_or(""));
        assert_eq!(actual, case["terminal"].as_bool().unwrap(), "terminal case {case}");
    }
    for case in data["recovery_cases"].as_array().expect("recovery") {
        let actual = states::recovery_rule(case["kind"].as_str().unwrap_or(""), case["status"].as_str().unwrap_or(""))
            .expect("recovery rule");
        assert_json_eq(&actual, &case["expect"], &format!("recovery case {case}"));
    }
    for case in data["outcome_unknown_cases"].as_array().expect("outcome") {
        let actual = states::receipt_outcome_unknown(
            case["status"].as_str().unwrap_or(""),
            case["message"].as_str().unwrap_or(""),
            case["hint"].as_str().unwrap_or(""),
        );
        assert_eq!(actual, case["expect"].as_bool().unwrap(), "outcome case {case}");
    }
    for case in data["step_policy_cases"].as_array().expect("step_policy") {
        let step_type = case["step_type"].as_str().unwrap_or("");
        let args = case["args"].as_array().expect("args");
        let key = if step_type == "render" {
            states::render_step_key(args[0].as_str().unwrap_or(""), args[1].as_i64().unwrap_or(0))
        } else {
            states::publish_step_key(args[0].as_str().unwrap_or(""), args[1].as_str().unwrap_or(""))
        };
        assert_eq!(key, case["expect_key"].as_str().unwrap_or(""));
        assert_eq!(states::step_execution(step_type), case["expect_execution"].as_str());
        let policy = states::step_policy(step_type).expect("policy");
        let crash = case
            .get("expect_crash_output")
            .or_else(|| case.get("expect_crash_outcome"))
            .and_then(|v| v.as_str());
        assert_eq!(policy["on_crash_while_running"].as_str(), crash);
        assert_eq!(states::crash_step_outcome(step_type), case["expect_crash_outcome"].as_str());
    }
}

fn check_forbidden_keys(value: &Value, allowed_login_key: &str, forbidden_keys: &[String], forbidden_substrings: &[String], path: &str) {
    match value {
        Value::Object(map) => {
            for (key, child) in map {
                assert!(!forbidden_keys.contains(key), "{path}.{key} is forbidden");
                let lower = key.to_lowercase();
                if lower != allowed_login_key {
                    for sub in forbidden_substrings {
                        assert!(!lower.contains(sub), "{path}.{key} contains forbidden substring {sub}");
                    }
                }
                check_forbidden_keys(child, allowed_login_key, forbidden_keys, forbidden_substrings, &format!("{path}.{key}"));
            }
        }
        Value::Array(items) => {
            for (i, child) in items.iter().enumerate() {
                check_forbidden_keys(child, allowed_login_key, forbidden_keys, forbidden_substrings, &format!("{path}[{i}]"));
            }
        }
        _ => {}
    }
}

#[test]
fn migration_exclusion_contract_cases() {
    let data = load_cases("migration_exclusion.cases.json");
    for case in data["path_cases"].as_array().expect("path_cases") {
        let path = case["path"].as_str().unwrap_or("");
        let reason = migration::forbidden_path_reason(path);
        assert_json_eq(&json!(reason), &case["reason"], &format!("path case {path}"));
        let hits = migration::find_forbidden_entries(&[path.to_string()]);
        if case["reason"].is_null() {
            assert!(hits.is_empty());
        } else {
            assert_json_eq(
                &Value::Array(hits),
                &json!([{"path": path, "reason": case["reason"]}]),
                &format!("hits {path}"),
            );
        }
    }
    for case in data["manifest_cases"].as_array().expect("manifest_cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let errors = migration::validate_manifest(&case["manifest"]);
        if case["expect_valid"].as_bool().unwrap_or(false) {
            assert!(errors.is_empty(), "[{id}] should be valid: {errors:?}");
        } else {
            assert!(!errors.is_empty(), "[{id}] should be rejected");
            let joined = errors.join("\n");
            for needle in case["expect_error_contains"].as_array().into_iter().flatten() {
                let needle = needle.as_str().unwrap_or("");
                assert!(joined.contains(needle), "[{id}] missing {needle:?} in {joined:?}");
            }
        }
    }
    for case in data["build_cases"].as_array().expect("build_cases") {
        let id = case["id"].as_str().unwrap_or("?");
        let entries = case["entries"].as_array().cloned().unwrap_or_default();
        let result = migration::build_manifest(
            case["package_id"].as_str().unwrap_or(""),
            case["created_at"].as_str().unwrap_or(""),
            case["source"].as_str().unwrap_or(""),
            &entries,
            1,
        );
        match result {
            Err(message) => {
                let needle = case.get("expect_error_contains").and_then(|v| v.as_str()).unwrap_or("");
                assert!(message.contains(needle), "[{id}] {message:?}");
            }
            Ok(manifest) => {
                assert!(case.get("expect_error_contains").is_none(), "[{id}] expected error");
                for (key, value) in case["expect"].as_object().expect("expect") {
                    assert_json_eq(&manifest[key], value, &format!("[{id}] field {key}"));
                }
                assert_json_eq(&manifest["entries"], &Value::Array(entries), &format!("[{id}] entries"));
            }
        }
    }
    let projection = &data["projection"];
    let sample = &projection["legacy_state_sample"];
    let projected = migration::sanitize_state_for_export(sample).expect("project");
    let mut keys: Vec<String> = projected.as_object().unwrap().keys().cloned().collect();
    keys.sort();
    assert_eq!(keys, vec!["accounts", "mix_tasks", "previews", "publish_tasks", "schema_version", "templates"]);
    assert_eq!(projected["schema_version"], json!(1));
    let allowed = projection["allowed_login_prefix_key"].as_str().unwrap_or("");
    let forbidden_keys: Vec<String> = projection["forbidden_state_keys"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap_or("").to_string())
        .collect();
    let forbidden_subs: Vec<String> = projection["forbidden_substrings_in_keys"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap_or("").to_string())
        .collect();
    check_forbidden_keys(&projected, allowed, &forbidden_keys, &forbidden_subs, "$");
    check_forbidden_keys(&migration::strip_excluded(sample), allowed, &forbidden_keys, &forbidden_subs, "$");
    let projected_text = serde_json::to_string(&projected).unwrap().replace("login_timeout_seconds", "");
    assert!(!projected_text.contains("login"));

    let account_keys: Vec<String> = projected["accounts"][0].as_object().unwrap().keys().cloned().collect();
    let expected_account_fields: Vec<String> = projection["expect_account_fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(account_keys, expected_account_fields);
    assert_eq!(projected["publish_tasks"][0]["items"][0]["outcome_unknown"], json!(true));
    assert!(projected["publish_tasks"][0]["items"][0].get("sau_account").is_none());
    assert!(projected["publish_tasks"][0]["items"][0].get("cookie_file").is_none());
    assert!(projected["mix_tasks"][0]["items"][0].get("log_tail").is_none());
    assert!(projected["templates"][0].get("cookie").is_none());
    assert!(projected["previews"][0].get("storage_state").is_none());
    assert!(projected["previews"][0].get("qr_path").is_none());

    let legacy_settings = &projection["legacy_settings_sample"];
    let settings_out = migration::sanitize_settings_for_export(legacy_settings);
    let settings_keys: Vec<String> = settings_out.as_object().unwrap().keys().cloned().collect();
    let expected_settings_keys: Vec<String> = projection["expect_settings_keys"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(settings_keys, expected_settings_keys);
    for key in &settings_keys {
        assert_json_eq(&settings_out[key], &legacy_settings[key], &format!("settings {key}"));
    }

    let cleaned = migration::strip_excluded(&json!({
        "login_timeout_seconds": 180,
        "login_status": "x",
        "login": {"qr_path": "a"},
        "nested": {"cookie_jar": "x", "safe": 1, "sau_account": "a"},
        "list": [{"access_token": "t", "keep": true}]
    }));
    assert_json_eq(
        &cleaned,
        &json!({"login_timeout_seconds": 180, "nested": {"safe": 1}, "list": [{"keep": true}]}),
        "strip_excluded",
    );
    assert_json_eq(
        &migration::sanitize_account(&json!({"id": "a", "platform": "douyin", "alias": "主号", "status": "valid", "sau_account": "x"})),
        &json!({"id": "a", "platform": "douyin", "alias": "主号", "status": "valid"}),
        "sanitize_account",
    );
    assert_json_eq(&migration::sanitize_account(&json!("not-a-dict")), &json!({}), "sanitize_account non-dict");
}

#[test]
fn publish_flow_and_recovery_semantics() {
    let tmp = TempDir::new("flow");
    let mut state = storage::empty_state();
    let mut log = storage::TaskLogWriter::open(tmp.path()).unwrap();

    // Success path: one account, one receipt.
    let account = publish::add_account(&mut state, "douyin", "主号").unwrap();
    let account_id = account["id"].as_str().unwrap().to_string();
    publish::start_login(&mut state, &account_id).unwrap();
    let settings = settings::defaults();
    let task = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_seed",
            "video_index": 1,
            "targets": [{"platform": "douyin", "account_id": account_id}],
            "title": "合约标题",
            "desc": "合约描述",
            "tags": "#测试, 生活"
        }),
        &settings,
        "",
    )
    .unwrap();
    let task_id = task["id"].as_str().unwrap().to_string();
    let mut engine = publish::FakePublishEngine::default();
    let finished = publish::run_publish_task(&mut state, &mut log, &task_id, &mut engine).unwrap();
    assert_eq!(finished["status"], json!("completed"));
    let view = platforms::receipt_view(&finished["items"][0]).unwrap();
    assert_eq!(view["platform_name"], json!("抖音"));
    assert_eq!(view["alias"], json!("主号"));
    assert_eq!(view["status"], json!("success"));
    assert_eq!(view["outcome_unknown"], json!(false));
    assert_eq!(view["attempts"][0]["status"], json!("success"));
    assert_eq!(view["attempts"][0]["returncode"], json!(0));
    for field in [
        "id", "platform", "platform_name", "account_id", "alias", "status", "message", "hint", "schedule",
        "returncode", "outcome_unknown", "attempts", "started_at", "finished_at",
    ] {
        assert!(view.get(field).is_some(), "receipt view missing {field}");
    }
    assert_eq!(engine.calls.len(), 1);
    assert_eq!(engine.calls[0].title, "合约标题");
    assert_eq!(engine.calls[0].tags, vec!["测试".to_string(), "生活".to_string()]);

    // Partial path: one success + one failure, retry runs only failed receipt.
    let dy = publish::add_account(&mut state, "douyin", "主号2").unwrap();
    let xhs = publish::add_account(&mut state, "xiaohongshu", "小号").unwrap();
    let dy_id = dy["id"].as_str().unwrap().to_string();
    let xhs_id = xhs["id"].as_str().unwrap().to_string();
    publish::start_login(&mut state, &dy_id).unwrap();
    publish::start_login(&mut state, &xhs_id).unwrap();
    let mut flow_settings = settings.clone();
    // The flow fixture exercises partial failure + immediate retry (same as the
    // desktop flow test, which raises both rate-limit knobs out of the way).
    flow_settings["min_interval_minutes"] = json!(0);
    flow_settings["max_per_account_per_day"] = json!(50);
    let flow_options = publish::PublishRunOptions {
        settings: Some(flow_settings.clone()),
        ..Default::default()
    };
    let partial_task = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_seed",
            "video_index": 1,
            "targets": [
                {"platform": "douyin", "account_id": dy_id},
                {"platform": "xiaohongshu", "account_id": xhs_id}
            ],
            "title": "部分成功"
        }),
        &flow_settings,
        "",
    )
    .unwrap();
    let partial_id = partial_task["id"].as_str().unwrap().to_string();
    let mut failing_engine = publish::FakePublishEngine::failing("xiaohongshu");
    let finished =
        publish::run_publish_task_with_options(&mut state, &mut log, &partial_id, &mut failing_engine, &flow_options).unwrap();
    assert_eq!(finished["status"], json!("partial"));
    let views: Vec<Value> = finished["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|rc| platforms::receipt_view(rc).unwrap())
        .collect();
    let xhs_view = views.iter().find(|v| v["platform"] == json!("xiaohongshu")).unwrap();
    assert_eq!(xhs_view["status"], json!("failed"));
    assert_eq!(xhs_view["outcome_unknown"], json!(false));
    assert!(xhs_view["message"].as_str().unwrap().contains("video format not accepted"));
    assert!(xhs_view["hint"].as_str().unwrap().contains("格式"));
    assert!(xhs_view["hint"].as_str().unwrap().contains("平台限制"));
    assert_eq!(xhs_view["attempts"][0]["status"], json!("failed"));
    let dy_uploads_before = failing_engine
        .calls
        .iter()
        .filter(|c| c.platform == "douyin" && c.title == "部分成功")
        .count();
    assert_eq!(dy_uploads_before, 1);

    publish::retry_publish_task(&mut state, &mut log, &partial_id).unwrap();
    let mut ok_engine = publish::FakePublishEngine::default();
    let finished =
        publish::run_publish_task_with_options(&mut state, &mut log, &partial_id, &mut ok_engine, &flow_options).unwrap();
    assert_eq!(finished["status"], json!("completed"));
    let xhs_after = finished["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|rc| platforms::receipt_view(rc).unwrap())
        .find(|v| v["platform"] == json!("xiaohongshu"))
        .unwrap();
    assert_eq!(xhs_after["status"], json!("success"));
    let attempt_statuses: Vec<&str> = xhs_after["attempts"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a["status"].as_str().unwrap())
        .collect();
    assert_eq!(attempt_statuses, vec!["failed", "success"]);
    assert_eq!(ok_engine.calls.len(), 1, "retry must not rerun the successful receipt");
    assert_eq!(ok_engine.calls[0].platform, "xiaohongshu");

    // Schedule rejected for platform without schedule support.
    let bjh = publish::add_account(&mut state, "baijiahao", "百家号").unwrap();
    let bjh_id = bjh["id"].as_str().unwrap().to_string();
    publish::start_login(&mut state, &bjh_id).unwrap();
    let err = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_seed",
            "video_index": 1,
            "targets": [{"platform": "baijiahao", "account_id": bjh_id}],
            "title": "定时",
            "schedule": "2026-12-23 09:30"
        }),
        &settings,
        "2026-12-22T20:00:00+08:00",
    )
    .expect_err("baijiahao schedule should be rejected");
    assert!(err.message.contains("不支持定时"), "{err:?}");

    // Rate limit: second publish within interval returns code rate_limited.
    let rate_account = publish::add_account(&mut state, "douyin", "限频号").unwrap();
    let rate_id = rate_account["id"].as_str().unwrap().to_string();
    publish::start_login(&mut state, &rate_id).unwrap();
    let mut rate_settings = settings::defaults();
    rate_settings["min_interval_minutes"] = json!(10);
    let now = storage::iso_now();
    let rate_task = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_seed",
            "video_index": 1,
            "targets": [{"platform": "douyin", "account_id": rate_id}],
            "title": "第一条"
        }),
        &rate_settings,
        &now,
    )
    .unwrap();
    let rate_task_id = rate_task["id"].as_str().unwrap().to_string();
    let mut e = publish::FakePublishEngine::default();
    publish::run_publish_task(&mut state, &mut log, &rate_task_id, &mut e).unwrap();
    let err = publish::create_publish_task(
        &mut state,
        &json!({
            "video_task_id": "mix_seed",
            "video_index": 1,
            "targets": [{"platform": "douyin", "account_id": rate_id}],
            "title": "第二条"
        }),
        &rate_settings,
        &now,
    )
    .expect_err("rate limit should trigger");
    assert_eq!(err.code, "rate_limited");

    // Crash recovery: running publish receipt becomes failed + outcome_unknown.
    let mut crashed = storage::empty_state();
    crashed["publish_tasks"] = json!([{
        "id": "pub_crash",
        "status": "running",
        "items": [{
            "id": "rcpt_001",
            "platform": "douyin",
            "platform_name": "抖音",
            "account_id": "acc_0001",
            "alias": "主号",
            "status": "running",
            "message": "",
            "hint": "",
            "schedule": "",
            "returncode": null,
            "outcome_unknown": false,
            "attempts": [],
            "started_at": null,
            "finished_at": null
        }]
    }]);
    let mut recovery_events = Vec::new();
    storage::recover_state(&mut crashed, &mut recovery_events);
    assert_eq!(crashed["publish_tasks"][0]["status"], json!("interrupted"));
    let rc = &crashed["publish_tasks"][0]["items"][0];
    assert_eq!(rc["status"], json!("failed"));
    assert_eq!(rc["outcome_unknown"], json!(true));
    assert!(rc["message"].as_str().unwrap().contains("结果未知"));
    assert_eq!(recovery_events.len(), 1);
    assert_eq!(recovery_events[0]["event"], json!("recovery.applied"));
    assert_eq!(recovery_events[0]["step_key"], json!("publish:pub_crash:receipt:rcpt_001"));
}
