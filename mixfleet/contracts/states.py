"""Task / step / receipt state machines and crash-recovery semantics (contract v1).

Issue #14: the transition tables, terminal states, recovery rules and
``outcome_unknown`` classification are evaluated by the Rust shared core
(``shared-core/src/states.rs``). The Python tables below stay as the readable
contract documentation (and are cross-checked by the contract cases); every
query delegates to the core so desktop, Android and tests share one authority.
"""
from __future__ import annotations

from typing import Any

from ..adapters.core_ffi import CoreCallError, call_core

CONTRACT = "mixfleet.task-state"
VERSION = 1

# --- vocabularies ---------------------------------------------------------

TASK_STATUSES = (
    "queued",
    "running",
    "paused",
    "cancelled",
    "completed",
    "partial",
    "failed",
    "interrupted",
    "needs_decision",
)
MIX_ITEM_STATUSES = ("pending", "running", "success", "failed", "cancelled")
RECEIPT_STATUSES = ("pending", "running", "success", "failed", "blocked", "cancelled", "needs_decision")
PREVIEW_STATUSES = ("queued", "running", "ready", "failed")
LOGIN_STATUSES = ("running", "succeeded", "failed", "cancelled")
ACCOUNT_STATUSES = ("unknown", "valid", "expired", "error")

# --- transition tables ----------------------------------------------------

_TASK_TABLE: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "paused", "cancelled"}),
    "running": frozenset({"paused", "cancelled", "completed", "partial", "failed", "interrupted", "needs_decision"}),
    "paused": frozenset({"queued", "cancelled"}),
    "interrupted": frozenset({"queued"}),
    "failed": frozenset({"queued"}),
    "partial": frozenset({"queued"}),
    "cancelled": frozenset({"queued"}),
    "needs_decision": frozenset({"queued", "cancelled"}),
    "completed": frozenset(),
}

TRANSITIONS: dict[str, dict[str, frozenset[str]]] = {
    "mix_task": _TASK_TABLE,
    "publish_task": _TASK_TABLE,
    "mix_item": {
        "pending": frozenset({"running", "cancelled"}),
        "running": frozenset({"success", "failed", "cancelled"}),
        "failed": frozenset({"pending"}),
        "cancelled": frozenset({"pending"}),
        "success": frozenset(),
    },
    "receipt": {
        "pending": frozenset({"running", "failed", "blocked", "cancelled", "needs_decision"}),
        "running": frozenset({"success", "failed", "cancelled"}),
        "failed": frozenset({"pending"}),
        "blocked": frozenset({"pending"}),
        "needs_decision": frozenset({"pending", "cancelled"}),
        "cancelled": frozenset({"pending"}),
        "success": frozenset(),
    },
    "preview": {
        "queued": frozenset({"running", "failed"}),
        "running": frozenset({"ready", "failed"}),
        "ready": frozenset(),
        "failed": frozenset(),
    },
    "login": {
        "running": frozenset({"succeeded", "failed", "cancelled"}),
        "succeeded": frozenset(),
        "failed": frozenset(),
        "cancelled": frozenset(),
    },
    "account": {
        "unknown": frozenset({"unknown", "valid", "expired", "error"}),
        "valid": frozenset({"valid", "expired", "error"}),
        "expired": frozenset({"expired", "valid", "error"}),
        "error": frozenset({"error", "valid", "expired"}),
    },
}

STATES_BY_KIND: dict[str, tuple[str, ...]] = {
    "mix_task": TASK_STATUSES,
    "publish_task": TASK_STATUSES,
    "mix_item": MIX_ITEM_STATUSES,
    "receipt": RECEIPT_STATUSES,
    "preview": PREVIEW_STATUSES,
    "login": LOGIN_STATUSES,
    "account": ACCOUNT_STATUSES,
}

# States from which no transition is possible at all.
TERMINAL_STATES: dict[str, frozenset[str]] = {
    kind: frozenset(state for state, targets in table.items() if not targets)
    for kind, table in TRANSITIONS.items()
}

# States in which a task is still owned by the scheduler (not settled for a human).
ACTIVE_TASK_STATES = frozenset({"queued", "running"})

# --- idempotent step identity ---------------------------------------------


def render_step_key(task_id: str, index: int) -> str:
    """Idempotency key of a render step; retrying the same item reuses the same key."""
    return f"mix:{task_id}:item:{int(index)}"


def publish_step_key(task_id: str, receipt_id: str) -> str:
    """Idempotency key of a publish attempt group for one receipt."""
    return f"publish:{task_id}:receipt:{receipt_id}"


STEP_POLICIES: dict[str, dict[str, str]] = {
    "render": {
        "idempotency_key": "mix:{task_id}:item:{index}",
        "execution": "at_least_once",
        "on_crash_while_running": "retryable",
        "on_retry": "rerun_only_non_success",
        "note": "渲染是幂等的：同一步重跑会覆盖临时文件并原子替换目标成片；已成功项永不重跑。",
    },
    "publish": {
        "idempotency_key": "publish:{task_id}:receipt:{receipt_id}",
        "execution": "at_most_once_after_submit",
        "on_crash_while_running": "manual_confirm",
        "on_retry": "rerun_only_non_success",
        "note": "发布提交后结果可能未知：running 中崩溃记为 failed + outcome_unknown，禁止自动重试，必须人工确认后手动重试。",
    },
}


def crash_step_outcome(step_type: str) -> str:
    """What recovery must do with a step that was running when the process died."""
    return STEP_POLICIES[step_type]["on_crash_while_running"]


# --- queries --------------------------------------------------------------


def can_transition(kind: str, src: str, dst: str) -> bool:
    return bool(call_core("states.can_transition", {"kind": kind, "from": src, "to": dst}))


def is_terminal(kind: str, status: str) -> bool:
    return bool(call_core("states.is_terminal", {"kind": kind, "status": status}))


def is_active_task(status: str) -> bool:
    return status in ACTIVE_TASK_STATES


# --- crash recovery -------------------------------------------------------


def recovery_rule(kind: str, status: str) -> dict[str, Any]:
    """Recovery outcome for a persisted item/task status found at startup.

    ``action`` values:
      - ``requeue``      task goes back into the queue (status stays ``queued``)
      - ``interrupt``    task status becomes ``interrupted`` (human retry needed for failed steps)
      - ``keep_paused``  paused task stays paused
      - ``fail``         non-task job (preview/login) becomes ``failed``
      - ``clear_flag``   transient checking flag reset
      - ``keep``         settled state, untouched
    ``step_action`` values (for steps that were ``running``):
      - ``fail_retryable``        mark failed, safe to retry automatically or manually
      - ``fail_outcome_unknown``  mark failed + outcome_unknown, manual confirm before retry
      - ``none``                  no running step to settle
    """
    try:
        result = call_core("states.recovery_rule", {"kind": kind, "status": status})
    except CoreCallError as error:
        if error.code == "internal_error":
            raise ValueError(error.message) from error
        raise
    return result if isinstance(result, dict) else {}


def receipt_outcome_unknown(status: str, *, message: str = "", hint: str = "") -> bool:
    """Contract field ``outcome_unknown`` for a failed/cancelled receipt (``states.outcome_unknown``)."""
    return bool(
        call_core(
            "states.outcome_unknown",
            {"status": status, "message": message or "", "hint": hint or ""},
        )
    )
