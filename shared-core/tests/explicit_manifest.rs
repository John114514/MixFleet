//! Issue #24 — explicit ordered material manifest (hook / body / ending +
//! optional bgm) in the shared core. The same planner path backs the Android
//! JNI mixCreateTask entry; folder scanning stays untouched as the compat path.

use mixfleet_core::planner;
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
        let path = std::env::temp_dir().join(format!("mixfleet_manifest_{tag}_{}_{}", std::process::id(), n));
        fs::create_dir_all(&path).expect("create temp dir");
        Self { path }
    }

    fn path(&self) -> &Path {
        &self.path
    }

    fn file(&self, name: &str) -> String {
        let path = self.path.join(name);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(&path, b"stub").unwrap();
        path.to_string_lossy().to_string()
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

fn options() -> Value {
    json!({
        "count": 1,
        "aspect": "9:16",
        "resolution": "480p",
        "transition": "none",
        "title_mode": "none",
        "name_prefix": "slice",
    })
}

fn manifest_payload(_tmp: &TempDir, materials: Value, bgm: Value) -> Value {
    let mut raw = options();
    raw["materials"] = materials;
    if !bgm.is_null() {
        raw["bgm"] = bgm;
    }
    raw
}

fn roles_of(item: &Value) -> Vec<String> {
    item["segments"]
        .as_array()
        .unwrap()
        .iter()
        .map(|s| s["role"].as_str().unwrap_or("").to_string())
        .collect()
}

#[test]
fn explicit_manifest_plans_in_canonical_role_order_with_bgm() {
    let tmp = TempDir::new("order");
    let hook = tmp.file("hook.mp4");
    let body = tmp.file("body.mp4");
    let ending = tmp.file("ending.mp4");
    let bgm = tmp.file("bgm.mp3");

    // Deliberately pass the list out of order: the core orders hook → body → ending.
    let raw = manifest_payload(
        &tmp,
        json!([
            {"role": "ending", "file": ending},
            {"role": "body", "file": body},
            {"role": "hook", "file": hook},
        ]),
        json!(bgm),
    );

    let contract = planner::contract_plan(&raw).expect("contract plan");
    assert_eq!(contract["contract"], json!("mixfleet.mix-plan"));
    assert_eq!(contract["options"]["bgm"], json!(true));
    assert_eq!(contract["options"]["aspect"], json!("9:16"));
    assert_eq!(contract["options"]["resolution"], json!("480p"));
    assert_eq!(contract["options"]["transition"], json!("none"));
    let items = contract["items"].as_array().unwrap();
    assert_eq!(items.len(), 1);
    assert_eq!(
        items[0]["segments"],
        json!([
            {"role": "hook", "material": "hook.mp4"},
            {"role": "body", "material": "body.mp4"},
            {"role": "ending", "material": "ending.mp4"},
        ])
    );
    assert_eq!(items[0]["bgm"], json!("bgm.mp3"));
    assert_eq!(items[0]["filename"], json!("slice_001.mp4"));
    assert_eq!(contract["summary"]["hook_count"], json!(1));
    assert_eq!(contract["summary"]["body_count"], json!(1));
    assert_eq!(contract["summary"]["ending_count"], json!(1));
    assert_eq!(contract["summary"]["bgm_count"], json!(1));

    // Internal build_plan carries the same order + absolute paths + bgm.
    let cfg = planner::normalize_config(&raw).expect("normalize");
    let plan = planner::build_plan(&cfg).expect("build plan");
    assert_eq!(roles_of(&plan["items"][0]), vec!["hook", "body", "ending"]);
    assert_eq!(plan["items"][0]["segments"][0]["file"], json!(hook));
    assert_eq!(plan["items"][0]["segments"][1]["file"], json!(body));
    assert_eq!(plan["items"][0]["segments"][2]["file"], json!(ending));
    assert_eq!(plan["items"][0]["bgm"], json!(bgm));
}

#[test]
fn explicit_manifest_accepts_optional_hook_ending_and_bgm() {
    let tmp = TempDir::new("optional");
    let body = tmp.file("body.mp4");
    let hook = tmp.file("hook.mp4");
    let ending = tmp.file("ending.mp4");

    // body only, no bgm
    let raw = manifest_payload(&tmp, json!([{"role": "body", "file": body}]), Value::Null);
    let contract = planner::contract_plan(&raw).expect("body only");
    assert_eq!(contract["items"][0]["segments"], json!([{"role": "body", "material": "body.mp4"}]));
    assert_eq!(contract["items"][0]["bgm"], Value::Null);
    assert_eq!(contract["options"]["bgm"], json!(false));

    // hook + body (2 videos, no ending)
    let raw = manifest_payload(
        &tmp,
        json!([{"role": "hook", "file": hook}, {"role": "body", "file": body}]),
        Value::Null,
    );
    let contract = planner::contract_plan(&raw).expect("hook+body");
    assert_eq!(contract["items"][0]["segments"], json!([
        {"role": "hook", "material": "hook.mp4"},
        {"role": "body", "material": "body.mp4"},
    ]));

    // body + ending (2 videos, no hook)
    let raw = manifest_payload(
        &tmp,
        json!([{"role": "body", "file": body}, {"role": "ending", "file": ending}]),
        Value::Null,
    );
    let contract = planner::contract_plan(&raw).expect("body+ending");
    assert_eq!(contract["items"][0]["segments"], json!([
        {"role": "body", "material": "body.mp4"},
        {"role": "ending", "material": "ending.mp4"},
    ]));
}

#[test]
fn explicit_manifest_rejects_missing_body_over_quota_and_bad_inputs() {
    let tmp = TempDir::new("errors");
    let hook = tmp.file("hook.mp4");
    let body = tmp.file("body.mp4");
    let ending = tmp.file("ending.mp4");
    let audio = tmp.file("song.mp3");
    let text = tmp.file("notes.txt");

    let expect_err = |raw: Value, needle: &str| {
        let err = planner::normalize_config(&raw).expect_err(needle);
        assert!(
            err.message.contains(needle),
            "expected message containing {needle:?}, got {:?}",
            err.message
        );
        assert!(!err.hint.is_empty(), "validation errors must carry a readable hint: {err:?}");
    };

    // empty / no videos at all
    expect_err(manifest_payload(&tmp, json!([]), Value::Null), "缺少正文视频");
    // hook + ending without body
    expect_err(
        manifest_payload(&tmp, json!([{"role": "hook", "file": hook}, {"role": "ending", "file": ending}]), Value::Null),
        "缺少正文视频",
    );
    // over quota: more than 3 videos
    expect_err(
        manifest_payload(
            &tmp,
            json!([
                {"role": "hook", "file": hook},
                {"role": "body", "file": body},
                {"role": "ending", "file": ending},
                {"role": "hook", "file": hook},
            ]),
            Value::Null,
        ),
        "视频最多选 3 个",
    );
    // duplicate body
    expect_err(
        manifest_payload(&tmp, json!([{"role": "body", "file": body}, {"role": "body", "file": body}]), Value::Null),
        "只能选 1 个视频",
    );
    // same role twice beats nothing: hook duplicated
    expect_err(
        manifest_payload(
            &tmp,
            json!([{"role": "hook", "file": hook}, {"role": "hook", "file": hook}, {"role": "body", "file": body}]),
            Value::Null,
        ),
        "只能选 1 个视频",
    );
    // missing video file
    expect_err(
        manifest_payload(&tmp, json!([{"role": "body", "file": tmp.path().join("ghost.mp4").to_string_lossy()}]), Value::Null),
        "找不到正文文件",
    );
    // unsupported video extension
    expect_err(manifest_payload(&tmp, json!([{"role": "body", "file": text}]), Value::Null), "不是支持的视频格式");
    // unknown role
    expect_err(manifest_payload(&tmp, json!([{"role": "intro", "file": body}]), Value::Null), "素材角色无效");
    // bgm with a video extension is not audio
    expect_err(manifest_payload(&tmp, json!([{"role": "body", "file": body}]), json!(body)), "配乐不是支持的音频格式");
    // missing bgm file
    expect_err(
        manifest_payload(
            &tmp,
            json!([{"role": "body", "file": body}]),
            json!(tmp.path().join("ghost.mp3").to_string_lossy()),
        ),
        "找不到配乐文件",
    );
    // valid bgm passes
    let ok = manifest_payload(&tmp, json!([{"role": "body", "file": body}]), json!(audio));
    planner::normalize_config(&ok).expect("valid audio bgm");
}

#[test]
fn explicit_manifest_never_scans_the_assets_folder() {
    let tmp = TempDir::new("nofolder");
    let picked = tmp.file("picked/body_picked.mp4");
    let hook_picked = tmp.file("picked/hook_picked.mp4");
    let _extra_body = tmp.file("assets/body_other.mp4");
    let _extra_hook = tmp.file("assets/hook_other.mp4");
    let assets_dir = tmp.path.join("assets").to_string_lossy().to_string();

    let mut raw = manifest_payload(
        &tmp,
        json!([{"role": "hook", "file": hook_picked}, {"role": "body", "file": picked}]),
        Value::Null,
    );
    // A stray bodies_dir must be ignored when materials are present.
    raw["bodies_dir"] = json!(assets_dir);
    let contract = planner::contract_plan(&raw).expect("explicit only");
    assert_eq!(contract["summary"]["combinations_total"], json!(1));
    assert_eq!(contract["items"][0]["segments"], json!([
        {"role": "hook", "material": "hook_picked.mp4"},
        {"role": "body", "material": "body_picked.mp4"},
    ]));
}

#[test]
fn folder_scan_compat_path_still_works() {
    let tmp = TempDir::new("compat");
    let _hook = tmp.file("hooks/h1.mp4");
    let _body = tmp.file("bodies/b1.mp4");
    let _ending = tmp.file("endings/e1.mp4");
    let _bgm = tmp.file("bgm/a1.mp3");
    let raw = json!({
        "hooks_dir": tmp.path.join("hooks").to_string_lossy(),
        "bodies_dir": tmp.path.join("bodies").to_string_lossy(),
        "endings_dir": tmp.path.join("endings").to_string_lossy(),
        "bgm_dir": tmp.path.join("bgm").to_string_lossy(),
        "count": 1,
        "aspect": "9:16",
        "resolution": "480p",
        "transition": "none",
        "name_prefix": "slice",
    });
    let contract = planner::contract_plan(&raw).expect("folder scan");
    assert_eq!(contract["items"][0]["segments"], json!([
        {"role": "hook", "material": "h1.mp4"},
        {"role": "body", "material": "b1.mp4"},
        {"role": "ending", "material": "e1.mp4"},
    ]));
    assert_eq!(contract["items"][0]["bgm"], json!("a1.mp3"));
    assert_eq!(contract["options"]["bgm"], json!(true));
    // equivalent plan shape to the explicit manifest of the same 3+1 files
    let _ = Path::new("unused");
}