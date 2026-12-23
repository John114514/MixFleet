//! Sidecar CLI over the same Rust core (no FFI; measures sidecar integration path).

use mixfleet_core::{call, envelope};
use serde_json::{json, Value};
use std::process::ExitCode;

fn usage() -> &'static str {
    "usage:\n  mixfleet-cli version\n  mixfleet-cli slice --assets <dir> --data <dir> --out <dir> --ffmpeg <exe> --ffprobe <exe> [--font <ttf>] [--platform douyin] [--alias 主号] [--title 标题] [--material name]\n  mixfleet-cli migration export --data <dir> --out <dir> --package <zip> [--source desktop|android] [--created-at <iso>] [--package-id <id>] [--no-media]\n  mixfleet-cli migration import --data <dir> --out <dir> --package <zip> [--dry-run] [--now <iso>]\n  mixfleet-cli migration inspect --package <zip>\n  mixfleet-cli call <op> <json>"
}

/// Parse `--key value` / `--flag` pairs against a field map.
fn parse_flags(args: &[String], fields: &[(&str, &str)], bool_flags: &[(&str, &str)], payload: &mut Value) {
    let mut i = 0;
    while i < args.len() {
        let key = args[i].as_str();
        if let Some((_, field)) = bool_flags.iter().find(|(flag, _)| *flag == key) {
            payload[*field] = json!(true);
            i += 1;
            continue;
        }
        if let Some((_, field)) = fields.iter().find(|(flag, _)| *flag == key) {
            let value = args.get(i + 1).cloned().unwrap_or_default();
            payload[*field] = json!(value);
            i += 2;
            continue;
        }
        i += 1;
    }
}

fn migration_command(args: &[String]) -> Result<Value, mixfleet_core::error::CoreError> {
    let Some(action) = args.first().map(|s| s.as_str()) else {
        return Err(mixfleet_core::error::CoreError::validation_hint(
            "migration 需要 export / import / inspect",
            usage(),
        ));
    };
    let rest = &args[1..];
    let mut payload = json!({});
    match action {
        "export" => {
            parse_flags(
                rest,
                &[
                    ("--data", "data_dir"),
                    ("--out", "output_dir"),
                    ("--package", "package_path"),
                    ("--source", "source"),
                    ("--created-at", "created_at"),
                    ("--package-id", "package_id"),
                ],
                &[("--no-media", "no_media")],
                &mut payload,
            );
            if payload.get("no_media").is_some() {
                payload["include_media"] = json!(false);
            }
            if payload.get("source").is_none() {
                payload["source"] = json!("desktop");
            }
            call("migration.export", &payload)
        }
        "import" => {
            parse_flags(
                rest,
                &[
                    ("--data", "data_dir"),
                    ("--out", "output_dir"),
                    ("--package", "package_path"),
                    ("--now", "now"),
                ],
                &[("--dry-run", "dry_run")],
                &mut payload,
            );
            call("migration.import", &payload)
        }
        "inspect" => {
            parse_flags(rest, &[("--package", "package_path")], &[], &mut payload);
            call("migration.inspect", &payload)
        }
        other => Err(mixfleet_core::error::CoreError::new(
            "bad_usage",
            format!("未知 migration 子命令：{other}"),
            usage(),
        )),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        eprintln!("{}", usage());
        return ExitCode::from(2);
    }
    let result: Result<Value, mixfleet_core::error::CoreError> = match args[0].as_str() {
        "version" => call("version", &json!({})),
        "call" => {
            if args.len() < 2 {
                Err(mixfleet_core::error::CoreError::validation_hint("缺少 op 参数", ""))
            } else {
                let payload: Value = match args.get(2) {
                    Some(text) => serde_json::from_str(text).unwrap_or_else(|_| json!({})),
                    None => json!({}),
                };
                call(&args[1], &payload)
            }
        }
        "slice" => {
            let mut payload = json!({});
            let mut i = 1;
            while i < args.len() {
                let key = args[i].as_str();
                let value = args.get(i + 1).cloned().unwrap_or_default();
                let field = match key {
                    "--assets" => Some("assets_dir"),
                    "--data" => Some("data_dir"),
                    "--out" => Some("output_dir"),
                    "--ffmpeg" => Some("ffmpeg"),
                    "--ffprobe" => Some("ffprobe"),
                    "--font" => Some("font"),
                    "--platform" => Some("platform"),
                    "--alias" => Some("alias"),
                    "--title" => Some("title"),
                    "--material" => Some("material"),
                    "--backend" => Some("backend"),
                    _ => None,
                };
                if let Some(field) = field {
                    if payload.get(field).is_none() {
                        payload[field] = json!(value);
                    }
                }
                i += 2;
            }
            call("slice.run", &payload)
        }
        "migration" => migration_command(&args[1..]),
        other => Err(mixfleet_core::error::CoreError::new(
            "bad_usage",
            format!("未知子命令：{other}"),
            usage(),
        )),
    };
    let envelope = envelope(result);
    let ok = envelope.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
    println!("{}", serde_json::to_string(&envelope).unwrap_or_else(|_| "{}".to_string()));
    if ok {
        ExitCode::SUCCESS
    } else {
        ExitCode::from(1)
    }
}
