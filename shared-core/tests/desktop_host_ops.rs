//! Desktop host ops added for issue #14 (desktop composition root on the shared
//! core): `render.build` (real-path render spec + title file written to workdir),
//! `publish.parse_tags` and `plan.summary`, plus the C ABI envelope.

use mixfleet_core::call;
use serde_json::json;
use std::fs;
use std::path::PathBuf;

fn temp_dir(tag: &str) -> PathBuf {
    let path = std::env::temp_dir().join(format!("mixfleet_desktop_host_{}_{}", tag, std::process::id()));
    let _ = fs::remove_dir_all(&path);
    fs::create_dir_all(&path).unwrap();
    path
}

#[test]
fn render_build_returns_real_args_and_writes_title_file() {
    let dir = temp_dir("render_build");
    let workdir = dir.join("work");
    let out = dir.join("out.mp4");
    let config = json!({
        "aspect": "9:16",
        "resolution": "1080p",
        "transition": "fade",
        "transition_duration": 0.5,
        "title_mode": "burn",
        "original_volume": 1.0,
        "bgm_volume": 0.25
    });
    let item = json!({
        "index": 2,
        "filename": "mix_002.mp4",
        "title": "测试标题",
        "segments": [
            {"role": "body", "file": "C:/assets/a.mp4"},
            {"role": "body", "file": "C:/assets/b.mp4"}
        ],
        "variant": {"mirror": true, "color": false, "speed": 1.0},
        "bgm": null
    });
    let probes = json!([
        {"duration": 2.0, "width": 1280, "height": 720, "has_audio": true},
        {"duration": 3.0, "width": 1280, "height": 720, "has_audio": false}
    ]);
    let result = call(
        "render.build",
        &json!({
            "ffmpeg": "C:/tools/ffmpeg.exe",
            "output": out.to_string_lossy(),
            "workdir": workdir.to_string_lossy(),
            "config": config,
            "item": item,
            "probes": probes,
            "font": "C:/Windows/Fonts/msyh.ttc"
        }),
    )
    .expect("render.build succeeds");

    let args: Vec<String> = result["args"]
        .as_array()
        .expect("args array")
        .iter()
        .map(|v| v.as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(args.first().map(String::as_str), Some("C:/tools/ffmpeg.exe"));
    assert_eq!(args.last().map(String::as_str), Some(out.to_string_lossy().as_ref()));

    let filters = result["filter_complex"].as_str().unwrap_or("");
    assert!(filters.contains("title_002.txt"), "drawtext uses the title file: {filters}");
    assert!(filters.contains("xfade=transition=fade:duration=0.500"), "filters: {filters}");
    assert!(filters.contains("hflip"), "variant filter applied: {filters}");

    assert_eq!(result["title_file"], json!("title_002.txt"));
    let title = fs::read_to_string(workdir.join("title_002.txt")).expect("title file written into workdir");
    assert_eq!(title.trim(), "测试标题");
    assert!((result["expected_duration"].as_f64().unwrap() - 4.5).abs() < 1e-6);
    assert_eq!(result["width"], json!(1080));
    assert_eq!(result["height"], json!(1920));
    let joined = args.join("\n");
    assert!(joined.contains("-metadata\ntitle=测试标题"), "raw title carried in metadata: {joined}");
}

#[test]
fn render_build_reports_render_error_for_title_without_font() {
    let dir = temp_dir("render_build_nofont");
    let err = call(
        "render.build",
        &json!({
            "ffmpeg": "ffmpeg",
            "output": dir.join("out.mp4").to_string_lossy(),
            "workdir": dir.to_string_lossy(),
            "config": {"aspect": "9:16", "resolution": "1080p", "transition": "none", "title_mode": "burn"},
            "item": {
                "index": 1,
                "title": "标题",
                "segments": [{"role": "body", "file": "C:/assets/a.mp4"}],
                "variant": {"mirror": false, "color": false, "speed": 1.0}
            },
            "probes": [{"duration": 1.0, "width": 640, "height": 360, "has_audio": true}],
            "font": ""
        }),
    )
    .expect_err("missing font must fail");
    assert_eq!(err.code, "render_error");
    assert!(err.message.contains("字体"));
    assert!(!err.hint.is_empty());
}

#[test]
fn publish_parse_tags_matches_contract() {
    let tags = call("publish.parse_tags", &json!({"raw": "#美食, 旅行 美食  #好物推荐"})).unwrap();
    assert_eq!(tags, json!(["美食", "旅行", "好物推荐"]));
    let empty = call("publish.parse_tags", &json!({"raw": ""})).unwrap();
    assert_eq!(empty, json!([]));
}

#[test]
fn plan_summary_projects_normalized_config() {
    let summary = call(
        "plan.summary",
        &json!({
            "config": {
                "count": 3,
                "aspect": "9:16",
                "resolution": "1080p",
                "transition": "fade",
                "transition_duration": 0.5,
                "title_mode": "burn",
                "titles": ["a", "b", "c"],
                "bgm_dir": "C:/assets/bgm",
                "variant_mirror": true,
                "variant_speed": true
            }
        }),
    )
    .unwrap();
    assert_eq!(summary["count"], json!(3));
    assert_eq!(summary["titles"], json!(3));
    assert_eq!(summary["bgm"], json!(true));
    assert_eq!(summary["variants"], json!(["mirror", "speed"]));
}