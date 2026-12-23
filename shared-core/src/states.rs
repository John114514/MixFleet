//! Task / step / receipt state machines and crash-recovery semantics (contract v1).
//! Pure data + pure functions, ported 1:1 from `mixfleet/contracts/states.py`.

use serde_json::{json, Value};

pub const CONTRACT: &str = "mixfleet.task-state";
pub const VERSION: i64 = 1;

pub const TASK_STATUSES: &[&str] = &[
    "queued",
    "running",
    "paused",
    "cancelled",
    "completed",
    "partial",
    "failed",
    "interrupted",
    "needs_decision",
];
pub const MIX_ITEM_STATUSES: &[&str] = &["pending", "running", "success", "failed", "cancelled"];
pub const RECEIPT_STATUSES: &[&str] = &[
    "pending",
    "running",
    "success",
    "failed",
    "blocked",
    "cancelled",
    "needs_decision",
];
pub const PREVIEW_STATUSES: &[&str] = &["queued", "running", "ready", "failed"];
pub const LOGIN_STATUSES: &[&str] = &["running", "succeeded", "failed", "cancelled"];
pub const ACCOUNT_STATUSES: &[&str] = &["unknown", "valid", "expired", "error"];

pub const ACTIVE_TASK_STATES: &[&str] = &["queued", "running"];

/// Look up the sorted target list of a transition. Returns None when the
/// kind/source pair is unknown.
fn targets(kind: &str, src: &str) -> Option<&'static [&'static str]> {
    let task = |s: &str| -> Option<&'static [&'static str]> {
        match s {
            "queued" => Some(&["running", "paused", "cancelled"]),
            "running" => Some(&["paused", "cancelled", "completed", "partial", "failed", "interrupted", "needs_decision"]),
            "paused" => Some(&["queued", "cancelled"]),
            "interrupted" => Some(&["queued"]),
            "failed" => Some(&["queued"]),
            "partial" => Some(&["queued"]),
            "cancelled" => Some(&["queued"]),
            "needs_decision" => Some(&["queued", "cancelled"]),
            "completed" => Some(&[]),
            _ => None,
        }
    };
    match kind {
        "mix_task" | "publish_task" => task(src),
        "mix_item" => match src {
            "pending" => Some(&["running", "cancelled"]),
            "running" => Some(&["success", "failed", "cancelled"]),
            "failed" => Some(&["pending"]),
            "cancelled" => Some(&["pending"]),
            "success" => Some(&[]),
            _ => None,
        },
        "receipt" => match src {
            "pending" => Some(&["running", "failed", "blocked", "cancelled", "needs_decision"]),
            "running" => Some(&["success", "failed", "cancelled"]),
            "failed" => Some(&["pending"]),
            "blocked" => Some(&["pending"]),
            "needs_decision" => Some(&["pending", "cancelled"]),
            "cancelled" => Some(&["pending"]),
            "success" => Some(&[]),
            _ => None,
        },
        "preview" => match src {
            "queued" => Some(&["running", "failed"]),
            "running" => Some(&["ready", "failed"]),
            "ready" => Some(&[]),
            "failed" => Some(&[]),
            _ => None,
        },
        "login" => match src {
            "running" => Some(&["succeeded", "failed", "cancelled"]),
            "succeeded" => Some(&[]),
            "failed" => Some(&[]),
            "cancelled" => Some(&[]),
            _ => None,
        },
        "account" => match src {
            "unknown" => Some(&["unknown", "valid", "expired", "error"]),
            "valid" => Some(&["valid", "expired", "error"]),
            "expired" => Some(&["expired", "valid", "error"]),
            "error" => Some(&["error", "valid", "expired"]),
            _ => None,
        },
        _ => None,
    }
}

pub fn vocabularies() -> Vec<(&'static str, Vec<&'static str>)> {
    vec![
        ("mix_task", TASK_STATUSES.to_vec()),
        ("publish_task", TASK_STATUSES.to_vec()),
        ("mix_item", MIX_ITEM_STATUSES.to_vec()),
        ("receipt", RECEIPT_STATUSES.to_vec()),
        ("preview", PREVIEW_STATUSES.to_vec()),
        ("login", LOGIN_STATUSES.to_vec()),
        ("account", ACCOUNT_STATUSES.to_vec()),
    ]
}

pub fn states_for_kind(kind: &str) -> Option<&'static [&'static str]> {
    match kind {
        "mix_task" | "publish_task" => Some(TASK_STATUSES),
        "mix_item" => Some(MIX_ITEM_STATUSES),
        "receipt" => Some(RECEIPT_STATUSES),
        "preview" => Some(PREVIEW_STATUSES),
        "login" => Some(LOGIN_STATUSES),
        "account" => Some(ACCOUNT_STATUSES),
        _ => None,
    }
}

pub fn can_transition(kind: &str, src: &str, dst: &str) -> bool {
    let Some(states) = states_for_kind(kind) else {
        return false;
    };
    if !states.contains(&dst) {
        return false;
    }
    match targets(kind, src) {
        Some(list) => list.contains(&dst),
        None => false,
    }
}

pub fn is_terminal(kind: &str, status: &str) -> bool {
    let Some(states) = states_for_kind(kind) else {
        return false;
    };
    if !states.contains(&status) {
        return false;
    }
    match targets(kind, status) {
        Some(list) => list.is_empty(),
        None => false,
    }
}

pub fn is_active_task(status: &str) -> bool {
    ACTIVE_TASK_STATES.contains(&status)
}

pub fn render_step_key(task_id: &str, index: i64) -> String {
    format!("mix:{task_id}:item:{index}")
}

pub fn publish_step_key(task_id: &str, receipt_id: &str) -> String {
    format!("publish:{task_id}:receipt:{receipt_id}")
}

pub fn step_execution(step_type: &str) -> Option<&'static str> {
    match step_type {
        "render" => Some("at_least_once"),
        "publish" => Some("at_most_once_after_submit"),
        _ => None,
    }
}

pub fn crash_step_outcome(step_type: &str) -> Option<&'static str> {
    match step_type {
        "render" => Some("retryable"),
        "publish" => Some("manual_confirm"),
        _ => None,
    }
}

pub fn step_policy(step_type: &str) -> Option<Value> {
    match step_type {
        "render" => Some(json!({
            "idempotency_key": "mix:{task_id}:item:{index}",
            "execution": "at_least_once",
            "on_crash_while_running": "retryable",
            "on_retry": "rerun_only_non_success",
            "note": "渲染是幂等的：同一步重跑会覆盖临时文件并原子替换目标成片；已成功项永不重跑。"
        })),
        "publish" => Some(json!({
            "idempotency_key": "publish:{task_id}:receipt:{receipt_id}",
            "execution": "at_most_once_after_submit",
            "on_crash_while_running": "manual_confirm",
            "on_retry": "rerun_only_non_success",
            "note": "发布提交后结果可能未知：running 中崩溃记为 failed + outcome_unknown，禁止自动重试，必须人工确认后手动重试。"
        })),
        _ => None,
    }
}

/// Recovery outcome for a persisted item/task status found at startup.
pub fn recovery_rule(kind: &str, status: &str) -> Result<Value, String> {
    let value = match kind {
        "mix_task" | "publish_task" => match status {
            "queued" => json!({"action": "requeue", "new_status": "queued", "step_action": "none"}),
            "running" => {
                let step_action = if kind == "mix_task" { "fail_retryable" } else { "fail_outcome_unknown" };
                json!({"action": "interrupt", "new_status": "interrupted", "step_action": step_action})
            }
            "paused" => json!({"action": "keep_paused", "new_status": "paused", "step_action": "none"}),
            other => json!({"action": "keep", "new_status": other, "step_action": "none"}),
        },
        "preview" | "login" => match status {
            "queued" | "running" => json!({"action": "fail", "new_status": "failed", "step_action": "fail_retryable"}),
            other => json!({"action": "keep", "new_status": other, "step_action": "none"}),
        },
        "account_check" => match status {
            "checking" => json!({"action": "clear_flag", "new_status": "idle", "step_action": "none"}),
            _ => json!({"action": "keep", "new_status": "idle", "step_action": "none"}),
        },
        _ => return Err(format!("unknown task kind: {kind}")),
    };
    Ok(value)
}

/// Contract field `outcome_unknown` for a failed/cancelled receipt.
pub fn receipt_outcome_unknown(status: &str, message: &str, hint: &str) -> bool {
    if status != "failed" && status != "cancelled" {
        return false;
    }
    let text = format!("{message} {hint}");
    let markers = ["结果未知", "是否已发出", "平台后台确认", "平台是否受理未知"];
    markers.iter().any(|marker| text.contains(marker))
}
