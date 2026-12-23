//! Architecture fitness tests for the shared core: platform-specific code and
//! process spawning must stay inside their declared adapter modules, so the
//! core itself remains platform-neutral and every port can be faked in tests.
//!
//! This mirrors (for the Rust core) the architecture-fitness rule that the
//! Python suite enforces for `contracts/`.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

fn src_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("src")
}

/// Strip `//` line comments and `/* */` block comments so doc mentions of
/// "Windows"/"Android" don't count as API usage.
fn strip_comments(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '/' && chars.peek() == Some(&'/') {
            for next in chars.by_ref() {
                if next == '\n' {
                    out.push('\n');
                    break;
                }
            }
        } else if c == '/' && chars.peek() == Some(&'*') {
            chars.next();
            let mut depth = 1;
            while let Some(next) = chars.next() {
                if next == '*' && chars.peek() == Some(&'/') {
                    chars.next();
                    depth -= 1;
                    if depth == 0 {
                        break;
                    }
                } else if next == '/' && chars.peek() == Some(&'*') {
                    chars.next();
                    depth += 1;
                }
            }
        } else {
            out.push(c);
        }
    }
    out
}

fn load_sources() -> BTreeMap<String, String> {
    let dir = src_dir();
    let mut files = BTreeMap::new();
    for entry in fs::read_dir(&dir).expect("read src dir") {
        let entry = entry.expect("dir entry");
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) == Some("rs") {
            let name = path.file_name().unwrap().to_string_lossy().to_string();
            let text = fs::read_to_string(&path).unwrap_or_default();
            files.insert(name, strip_comments(&text));
        }
        // One nested bin dir (mixfleet-cli).
        if path.is_dir() {
            for inner in fs::read_dir(&path).expect("read bin dir") {
                let inner = inner.expect("dir entry");
                let ipath = inner.path();
                if ipath.extension().and_then(|e| e.to_str()) == Some("rs") {
                    let name = format!("bin/{}", ipath.file_name().unwrap().to_string_lossy());
                    let text = fs::read_to_string(&ipath).unwrap_or_default();
                    files.insert(name, strip_comments(&text));
                }
            }
        }
    }
    files
}

/// token → the only files allowed to contain it (code, comments stripped).
const FORBIDDEN_OUTSIDE: &[(&str, &[&str])] = &[
    // Process spawning stays in the FFmpeg CLI adapter module only.
    ("std::process::Command", &["cli_tools.rs"]),
    ("Command::new", &["cli_tools.rs"]),
    ("creation_flags", &["cli_tools.rs"]),
    ("os::windows", &["cli_tools.rs"]),
    ("os::android", &[]),
    // JNI stays in the JNI bridge module only.
    ("jni::", &["jni_bridge.rs"]),
    ("JNIEnv", &["jni_bridge.rs"]),
    ("extern \"system\"", &["jni_bridge.rs"]),
    // FFI stays in the C ABI surface only.
    ("extern \"C\"", &["lib.rs"]),
    ("no_mangle", &["lib.rs", "jni_bridge.rs"]),
    // Storage must keep writing atomically but never from the dispatcher.
    // `package.rs` (issue #13) writes migration packages / extracted media via
    // temp file + rename so an interrupted export/import never leaves a
    // half-written package or video behind.
    ("fs::rename", &["storage.rs", "upgrade.rs", "package.rs"]),
];

#[test]
fn platform_specific_code_stays_in_declared_adapters() {
    let sources = load_sources();
    assert!(sources.contains_key("lib.rs"), "src listing: {:?}", sources.keys());
    assert!(sources.contains_key("ports.rs"), "ports module must exist");

    for (token, allowed) in FORBIDDEN_OUTSIDE {
        for (file, text) in &sources {
            if text.contains(token) && !allowed.contains(&file.as_str()) {
                panic!(
                    "适应度违规：{file} 含平台/边界专用代码「{token}」；允许的文件：{allowed:?}"
                );
            }
        }
    }
}

#[test]
fn core_modules_never_spawn_processes() {
    let sources = load_sources();
    // Every module except the CLI adapter and the two FFI bridges must be free
    // of any subprocess capability.
    let always_clean = [
        "planner.rs",
        "render.rs",
        "platforms.rs",
        "states.rs",
        "settings.rs",
        "storage.rs",
        "publish.rs",
        "tasks.rs",
        "upgrade.rs",
        "migration.rs",
        "package.rs",
        "zip.rs",
        "ports.rs",
        "error.rs",
        "slice.rs",
    ];
    for name in always_clean {
        let text = sources
            .get(name)
            .unwrap_or_else(|| panic!("missing core module {name}"));
        for token in ["Command", "process::Command", "creation_flags"] {
            if text.contains(token) {
                panic!("适应度违规：核心模块 {name} 不允许出现「{token}」（进程能力只属于 cli_tools.rs）");
            }
        }
    }
}

#[test]
fn ports_are_trait_based_and_fakes_exist() {
    let ports = &sources_of("ports.rs");
    assert!(ports.contains("pub trait MediaTools"), "MediaTools port must be a trait");
    let publish = &sources_of("publish.rs");
    assert!(publish.contains("pub trait PublishEngine"), "PublishEngine port must be a trait");
    assert!(publish.contains("struct FakePublishEngine"), "fake engine must ship with the core");
    assert!(sources_of("ports.rs").contains("struct FakeMediaTools"), "fake media tools must ship with the core");
    // The core's public task runners accept injected ports.
    let tasks_src = sources_of("tasks.rs");
    assert!(tasks_src.contains("&dyn MediaTools"), "task runner takes the MediaTools port");
    assert!(tasks_src.contains("&mut dyn PublishEngine"), "task runner takes the PublishEngine port");
}

fn sources_of(name: &str) -> String {
    load_sources()
        .get(name)
        .unwrap_or_else(|| panic!("missing {name}"))
        .clone()
}

#[test]
fn tasks_log_every_step_transition() {
    // 每个步骤迁移都必须写任务日志：resume/create/runner 三条路径都要有 append。
    let tasks_src = sources_of("tasks.rs");
    for event in ["step.started", "step.succeeded", "step.failed", "task.started", "task.completed"] {
        assert!(tasks_src.contains(event), "tasks.rs 必须记录任务日志事件 {event}");
    }
    let publish_src = sources_of("publish.rs");
    for event in ["step.started", "step.succeeded", "step.failed"] {
        assert!(publish_src.contains(event), "publish.rs 必须记录任务日志事件 {event}");
    }
}
