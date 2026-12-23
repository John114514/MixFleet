"""Publishing mixin: publish task creation, scheduling/rate limits, receipts and retries."""
from __future__ import annotations

import copy
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from .accounts import last_meaningful_line
from .adapters.core_ffi import CoreCallError, call_core
from .errors import ApiError
from .pipeline.runner import RunControl
from .publish import platforms
from .publish.platforms import PublishValidationError
from .publish.sau import SauUnavailableError, resolve_sau
from .util import clip_text, clean_log_line, iso, new_id

PUBLISH_TIMEOUT_SECONDS = 600.0
LOG_LIMIT = 60
RATE_DECISIONS = ("reject", "override", "wait")

MSG_ACCOUNT_DELETED = ("账号已被删除，无法发布。", "请重新创建发布任务并选择现有账号。")
MSG_LOGIN_EXPIRED = ("登录已过期，请重新扫码登录后再发布。", "到「账号」页点击「扫码登录」，然后回来点击「重试失败」。")
MSG_NOT_LOGGED_IN = ("该账号尚未登录，无法发布。", "到「账号」页点击「扫码登录」，再回来点击「重试失败」。")
MSG_PLATFORM_UNSUPPORTED = ("平台不受支持。", "请重新创建发布任务并选择支持的平台。")
MSG_RUNNING = "正在提交到平台，请稍候……"
MSG_OK_IMMEDIATE = "发布成功，平台已受理。"
MSG_OK_SCHEDULED = "平台已受理，已按定时时间提交。"
MSG_CANCELLED = "已手动停止发布。"


def publish_failure_hint(output: str, schedule: str) -> tuple[str, str]:
    """Failure classification from the shared core (``publish.failure_hint``)."""
    result = call_core("publish.failure_hint", {"output": output or "", "schedule": schedule or ""})
    message = str(result.get("message", "")) if isinstance(result, dict) else ""
    hint = str(result.get("hint", "")) if isinstance(result, dict) else ""
    if not message:
        message, hint = "发布失败，平台未确认受理。", "展开日志查看失败原因，修正后点击「重试失败」。"
    return message, hint


def _tz_offset_minutes(at: datetime) -> int:
    dt = at if at.tzinfo else at.astimezone()
    offset = dt.utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


def _normalize_rate_decision(value: Any, *, default: str = "reject") -> str:
    decision = str(value if value is not None and str(value).strip() else default).strip().lower()
    if decision not in RATE_DECISIONS:
        raise ApiError("频率保护决策无效。", "可选值：reject / override / wait。")
    return decision


class PublishingMixin:
    """Mixed into AppCore. Relies on self.state/self._lock/self.settings/self._queue."""

    def _rate_limit_preflight_locked(self, acc: dict[str, Any], at: datetime) -> dict[str, Any]:
        """Single-source read-only rate-limit preflight evaluated by the shared core."""
        payload = {
            "state": self.state,
            "settings": self.settings.as_dict(),
            "account_id": acc["id"],
            "platform": acc["platform"],
            "now": iso(at),
            "tz_offset_minutes": _tz_offset_minutes(at),
        }
        try:
            result = call_core("publish.rate_limit_preflight", payload)
        except CoreCallError as exc:
            raise ApiError(f"频率保护预检失败：{exc.message}", exc.hint) from exc
        if not isinstance(result, dict):
            raise ApiError("频率保护预检返回格式异常。", "请重新构建或重新安装 MixFleet。")
        return result

    @staticmethod
    def _receipt_rate_decision(rc: dict[str, Any], task: dict[str, Any]) -> str:
        rl = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
        decision = rl.get("decision")
        if decision in ("override", "wait"):
            return str(decision)
        if decision == "reject":
            return "reject"
        task_decision = task.get("rate_limit_decision")
        if task_decision in ("override", "wait"):
            return str(task_decision)
        return "reject"

    @staticmethod
    def _publish_summary(task: dict[str, Any]) -> dict[str, Any]:
        receipts = task.get("items", [])
        states = [r.get("status") for r in receipts]
        compact = (
            "id",
            "platform",
            "platform_name",
            "account_id",
            "alias",
            "status",
            "message",
            "hint",
            "schedule",
            "returncode",
            "started_at",
            "finished_at",
            "wait_until",
            "wait_until_epoch_seconds",
            "rate_limit",
        )
        return {
            "id": task["id"],
            "status": task.get("status"),
            "created_at": task.get("created_at"),
            "started_at": task.get("started_at"),
            "finished_at": task.get("finished_at"),
            "error": task.get("error", ""),
            "hint": task.get("hint", ""),
            "pause_requested": bool(task.get("pause_requested")),
            "video_task_id": task.get("video_task_id", ""),
            "video_index": task.get("video_index"),
            "video_name": task.get("video_name", ""),
            "video_url": task.get("video_url", ""),
            "title": task.get("title", ""),
            "desc": task.get("desc", ""),
            "tags": task.get("tags", []),
            "schedule": task.get("schedule", ""),
            "current_item": task.get("current_item"),
            "rate_limit_decision": task.get("rate_limit_decision", "reject"),
            "rate_limit": task.get("rate_limit"),
            "rate_limit_override": task.get("rate_limit_override"),
            "wait_until": task.get("wait_until"),
            "wait_until_epoch_seconds": task.get("wait_until_epoch_seconds"),
            "counts": {
                "total": len(states),
                "success": states.count("success"),
                "failed": states.count("failed"),
                "blocked": states.count("blocked"),
                "cancelled": states.count("cancelled"),
                "pending": states.count("pending"),
                "running": states.count("running"),
                "needs_decision": states.count("needs_decision"),
            },
            "items": [{k: rc.get(k) for k in compact} for rc in receipts],
        }

    def list_publish_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._publish_summary(t) for t in self.state["publish_tasks"]]

    def _publish_task_locked(self, task_id: str) -> dict[str, Any]:
        task = self._find(self.state["publish_tasks"], task_id)
        if task is None:
            raise ApiError("发布任务不存在或已被删除。", status=404, code="not_found")
        return task

    def get_publish_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._publish_task_locked(task_id))

    # ------------------------------------------------------------------ rate-limit preflight / decisions / bookings

    def preflight_publish_targets(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Read-only batch rate-limit preflight for the accounts picked in the composer."""
        if not isinstance(payload, dict):
            raise ApiError("发布参数格式不正确。")
        targets = payload.get("targets")
        if not isinstance(targets, list) or not targets:
            raise ApiError("请至少选择一个发布账号。", "在发布表单中勾选要发布的账号。")
        if len(targets) > 30:
            raise ApiError("单条成片一次最多发布到 30 个账号。")
        with self._lock:
            now = self.now()
            items: list[dict[str, Any]] = []
            for target in targets:
                if not isinstance(target, dict):
                    raise ApiError("发布目标格式不正确。")
                acc = self._find(self.state["accounts"], str(target.get("account_id") or ""))
                if acc is None:
                    raise ApiError("所选账号不存在或已被删除。", "请刷新账号列表后重新选择。")
                platform = str(target.get("platform") or acc["platform"])
                if platform != acc["platform"]:
                    raise ApiError(f"账号「{acc['alias']}」不属于所选平台，请重新选择发布目标。")
                items.append(self._rate_limit_preflight_locked(acc, now))
            return {"items": items, "now": iso(now)}

    def list_publish_bookings(self) -> list[dict[str, Any]]:
        """Rate-limit wait bookings (pending auto-publish) and bookings awaiting a decision."""
        with self._lock:
            now_epoch = int(self.now().timestamp())
            rows: list[dict[str, Any]] = []
            for task in self.state.get("publish_tasks", []):
                for rc in task.get("items", []):
                    rl = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
                    status = rc.get("status")
                    if status not in ("pending", "needs_decision"):
                        continue
                    wait_epoch = rc.get("wait_until_epoch_seconds")
                    missed = bool(rl.get("wait_missed"))
                    due_hit = bool(rl.get("wait_due_hit"))
                    booking = rl.get("wait_booking") if isinstance(rl.get("wait_booking"), dict) else {}
                    if status == "pending":
                        if wait_epoch is None:
                            continue
                        state_name = "due" if int(wait_epoch) <= now_epoch else "waiting"
                    else:
                        if missed:
                            state_name = "missed"
                        elif due_hit or booking:
                            state_name = "due_hit"
                        else:
                            state_name = "needs_decision"
                    wait_until = rc.get("wait_until") or booking.get("wait_until") or rl.get("previous_wait_until")
                    if missed or due_hit:
                        wait_epoch = wait_epoch if wait_epoch is not None else booking.get("wait_until_epoch_seconds")
                    rows.append(
                        {
                            "id": f"{task['id']}:{rc['id']}",
                            "task_id": task["id"],
                            "receipt_id": rc["id"],
                            "account_id": rc.get("account_id"),
                            "platform": rc.get("platform"),
                            "platform_name": rc.get("platform_name") or rc.get("platform"),
                            "alias": rc.get("alias"),
                            "video_name": task.get("video_name", ""),
                            "title": task.get("title", ""),
                            "wait_until": wait_until,
                            "wait_until_epoch_seconds": wait_epoch,
                            "due": bool(wait_epoch is not None and int(wait_epoch) <= now_epoch),
                            "overdue": bool(missed or (wait_epoch is not None and int(wait_epoch) <= now_epoch)),
                            "state": state_name,
                            "message": rc.get("message", ""),
                            "hint": rc.get("hint", ""),
                            "rate_limit": rl,
                        }
                    )
            rows.sort(key=lambda row: (row.get("wait_until_epoch_seconds") is None, row.get("wait_until_epoch_seconds") or 0, row.get("id") or ""))
            return rows

    @staticmethod
    def _sync_task_booking_locked(task: dict[str, Any]) -> None:
        bookings = [
            rc
            for rc in task.get("items", [])
            if rc.get("status") == "pending" and rc.get("wait_until_epoch_seconds") is not None
        ]
        if bookings:
            first = min(bookings, key=lambda rc: int(rc.get("wait_until_epoch_seconds") or 0))
            task["wait_until"] = first.get("wait_until")
            task["wait_until_epoch_seconds"] = first.get("wait_until_epoch_seconds")
        else:
            task["wait_until"] = None
            task["wait_until_epoch_seconds"] = None

    def _record_override_locked(
        self,
        task: dict[str, Any],
        rc: dict[str, Any],
        snapshot: dict[str, Any] | None,
        stamp: str,
        source: str,
        reason: str,
        *,
        action: str = "explicit_override",
    ) -> dict[str, Any]:
        prev = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
        record = dict(prev)
        if isinstance(snapshot, dict):
            record.update(snapshot)
        record["decision"] = "override"
        record["source"] = source
        record["reason"] = reason
        event = {
            "at": stamp,
            "action": action,
            "decision": "override",
            "source": source,
            "user_reason": reason,
            "account_id": rc.get("account_id", ""),
            "alias": rc.get("alias", ""),
            "receipt_id": rc.get("id", ""),
            "message": "用户显式覆盖频率保护",
            "rate_limit_reason": snapshot.get("reason", "") if isinstance(snapshot, dict) else "",
            "remaining_minutes": snapshot.get("remaining_minutes", 0) if isinstance(snapshot, dict) else 0,
            "earliest_at": snapshot.get("earliest_at", "") if isinstance(snapshot, dict) else "",
            "hit": bool(snapshot.get("hit")) if isinstance(snapshot, dict) else False,
        }
        record["override_event"] = event
        rc["rate_limit"] = record
        audit = task.get("rate_limit_override") if isinstance(task.get("rate_limit_override"), dict) else {}
        events = list(audit.get("events") or [])
        events.append(event)
        audit.update(
            {
                "at": stamp,
                "decision": "override",
                "source": source,
                "user_reason": reason,
                "message": "用户显式覆盖频率保护",
                "account_id": rc.get("account_id", ""),
                "alias": rc.get("alias", ""),
                "receipt_id": rc.get("id", ""),
                "events": events,
                "snapshot": snapshot if isinstance(snapshot, dict) else {},
            }
        )
        task["rate_limit_override"] = audit
        task["rate_limit_decision"] = "override"
        task["rate_limit_source"] = source
        task["rate_limit_reason"] = reason
        tail = list(rc.get("log_tail") or [])
        tail.append(
            "[频率保护] 用户显式覆盖频率保护："
            f"命中 {event['rate_limit_reason'] or '—'}，剩余约 {event['remaining_minutes']} 分钟，"
            f"最早可发 {event['earliest_at'] or '—'}（本地时间），来源 {source or 'user'}。"
        )
        rc["log_tail"] = tail[-LOG_LIMIT:]
        return event

    def _mark_receipt_needs_decision_locked(
        self,
        task: dict[str, Any],
        rc: dict[str, Any],
        snapshot: dict[str, Any],
        stamp: str,
    ) -> None:
        prev = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
        was_booking = rc.get("wait_until_epoch_seconds") is not None
        snap = dict(snapshot)
        for key in ("decision", "source", "reason", "wait_booking", "wait_missed"):
            if key in prev and key not in snap:
                snap[key] = prev[key]
        if was_booking:
            snap["wait_due_hit"] = True
            snap["previous_wait_until"] = rc.get("wait_until")
        rc.update(
            {
                "status": "needs_decision",
                "message": str(snapshot.get("message") or "频率保护命中，需要用户决策。"),
                "hint": str(snapshot.get("decision_hint") or "请选择「现在仍要发」或「到点自动发」。"),
                "rate_limit": snap,
                "wait_until": None,
                "wait_until_epoch_seconds": None,
                "finished_at": stamp,
            }
        )
        self._sync_task_booking_locked(task)

    def _startup_mark_missed_booking_locked(self, task: dict[str, Any], rc: dict[str, Any], stamp: str) -> None:
        """Recovery: a wait booking fell due while the app was not running.

        The user is prompted on the next launch to choose 「立即发送」 or 「丢弃」.
        The original wait time is preserved for display; the receipt is no longer
        pending, so the scheduler will not auto-submit it.
        """
        now = self.now()
        acc = self._find(self.state.get("accounts", []), rc.get("account_id"))
        snap: dict[str, Any] = {}
        if acc is not None:
            try:
                snap = dict(self._rate_limit_preflight_locked(acc, now))
            except ApiError:
                snap = {}
        prev = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
        for key in ("decision", "source", "reason", "wait_booking", "wait_until"):
            if key in prev and key not in snap:
                snap[key] = prev[key]
        if isinstance(prev.get("wait_booking"), dict):
            snap["wait_booking"] = prev["wait_booking"]
        snap["decision"] = "wait"
        snap["wait_missed"] = True
        snap["wait_missed_at"] = stamp
        snap["previous_wait_until"] = rc.get("wait_until")
        rc.update(
            {
                "status": "needs_decision",
                "message": f"预约已到点（{rc.get('wait_until') or '—'}，本地时间），应用当时未运行。",
                "hint": "请选择「立即发送」或「丢弃」。",
                "rate_limit": snap,
                "finished_at": None,
            }
        )

    def _recompute_task_after_decision_locked(self, task: dict[str, Any], stamp: str) -> None:
        statuses = [rc.get("status") for rc in task.get("items", [])]
        needs = [rc for rc in task.get("items", []) if rc.get("status") == "needs_decision"]
        pending = [rc for rc in task.get("items", []) if rc.get("status") == "pending"]
        booked = [rc for rc in pending if rc.get("wait_until_epoch_seconds") is not None]
        self._sync_task_booking_locked(task)
        task["current_item"] = None
        task["pause_requested"] = False
        task["cancel_requested"] = False
        if needs:
            task.update(
                {
                    "status": "needs_decision",
                    "error": "需要用户决策：发布频率保护命中。",
                    "hint": needs[0].get("hint") or "请选择「现在仍要发」或「到点自动发」。",
                    "finished_at": None,
                    "rate_limit": needs[0].get("rate_limit"),
                }
            )
        elif any(s == "running" for s in statuses):
            task.update({"status": "running", "error": "", "hint": "", "finished_at": None})
        elif pending:
            task.update(
                {
                    "status": "queued",
                    "error": "",
                    "hint": booked[0].get("message", "") if booked else "",
                    "finished_at": None,
                }
            )
        elif statuses and all(s == "success" for s in statuses):
            task.update({"status": "completed", "error": "", "hint": "", "finished_at": stamp})
        elif "success" in statuses:
            task.update(
                {
                    "status": "partial",
                    "error": "部分发布项未成功。",
                    "hint": "展开失败回执查看原因，修正后点击「重试失败」。",
                    "finished_at": stamp,
                }
            )
        elif statuses and all(s == "cancelled" for s in statuses):
            task.update({"status": "cancelled", "error": "预约已丢弃。", "hint": "", "finished_at": stamp})
        else:
            task.update(
                {
                    "status": "failed",
                    "error": "全部发布项均未成功。",
                    "hint": "展开回执日志查看原因，修正后点击「重试失败」。",
                    "finished_at": stamp,
                }
            )

    def decide_publish_rate_limit(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply a user's rate-limit choice to one receipt or all pending receipts of a task."""
        if not isinstance(payload, dict):
            raise ApiError("参数格式不正确。")
        raw_decision = str(payload.get("decision") or "").strip().lower()
        if raw_decision not in ("override", "send_now", "wait", "discard"):
            raise ApiError("频率保护决策无效。", "可选值：override / send_now / wait / discard（也可用中文按钮对应的操作）。")
        action = "send_now" if raw_decision == "send_now" else raw_decision
        effective = "override" if action in ("override", "send_now") else action
        receipt_id = str(payload.get("receipt_id") or "").strip()
        due_payload: tuple[str, list[str]] | None = None
        with self._lock:
            task = self._publish_task_locked(task_id)
            if receipt_id:
                rc = self._find(task.get("items", []), receipt_id)
                if rc is None:
                    raise ApiError("发布回执不存在。", status=404, code="not_found")
                if rc.get("status") != "needs_decision" and not (
                    effective == "discard" and rc.get("status") == "pending" and rc.get("wait_until_epoch_seconds") is not None
                ):
                    raise ApiError("该发布项当前不需要频率保护决策。", f"当前状态：{rc.get('status')}。")
                targets = [rc]
            else:
                targets = [rc for rc in task.get("items", []) if rc.get("status") == "needs_decision"]
                if not targets:
                    raise ApiError("没有待决策的发布项。", "当前没有需要处理的频率保护提醒。")
            now = self.now()
            stamp = iso(now)
            due_ids: list[str] = []
            user_source = str(payload.get("rate_limit_source") or "").strip()
            user_reason = str(payload.get("rate_limit_reason") or "").strip()
            for rc in targets:
                acc = self._find(self.state.get("accounts", []), rc.get("account_id"))
                snapshot = self._rate_limit_preflight_locked(acc, now) if acc is not None else None
                if effective == "override":
                    source = user_source or ("missed_booking" if action == "send_now" else "user")
                    if snapshot is not None and snapshot.get("hit"):
                        snapshot = dict(snapshot)
                    self._record_override_locked(
                        task,
                        rc,
                        snapshot,
                        stamp,
                        source,
                        user_reason,
                        action="explicit_override" if action == "override" else "missed_booking_send_now",
                    )
                    rc.update(
                        {
                            "status": "pending",
                            "message": "等待发布",
                            "hint": "",
                            "returncode": None,
                            "started_at": None,
                            "finished_at": None,
                            "wait_until": None,
                            "wait_until_epoch_seconds": None,
                        }
                    )
                    due_ids.append(rc["id"])
                    self._booking_enqueued.discard(f"{task['id']}:{rc['id']}")
                elif effective == "wait":
                    if snapshot is not None and snapshot.get("hit"):
                        wait_until = str(snapshot.get("earliest_at") or "")
                        epoch = int(snapshot.get("earliest_epoch_seconds") or 0)
                        record = dict(snapshot)
                        record["decision"] = "wait"
                        if user_source:
                            record["source"] = user_source
                        if user_reason:
                            record["reason"] = user_reason
                        record["wait_booking"] = {
                            "registered_at": stamp,
                            "wait_until": wait_until,
                            "wait_until_epoch_seconds": epoch,
                            "auto": True,
                        }
                        rc.update(
                            {
                                "status": "pending",
                                "message": f"已登记到点自动发布：将于 {wait_until}（本地时间）自动提交。",
                                "hint": f"约 {snapshot.get('remaining_minutes', 0)} 分钟后到点自动提交；可在预约列表中取消。",
                                "returncode": None,
                                "started_at": None,
                                "finished_at": None,
                                "wait_until": wait_until,
                                "wait_until_epoch_seconds": epoch,
                                "rate_limit": record,
                            }
                        )
                        self._booking_enqueued.discard(f"{task['id']}:{rc['id']}")
                    else:
                        record = dict(snapshot) if isinstance(snapshot, dict) else {}
                        rc.update(
                            {
                                "status": "pending",
                                "message": "等待发布",
                                "hint": "",
                                "returncode": None,
                                "started_at": None,
                                "finished_at": None,
                                "wait_until": None,
                                "wait_until_epoch_seconds": None,
                                "rate_limit": record or None,
                            }
                        )
                        due_ids.append(rc["id"])
                else:  # discard
                    rc.update(
                        {
                            "status": "cancelled",
                            "message": "已丢弃这次预约。",
                            "hint": "",
                            "finished_at": stamp,
                            "wait_until": None,
                            "wait_until_epoch_seconds": None,
                        }
                    )
                    self._booking_enqueued.discard(f"{task['id']}:{rc['id']}")
            if due_ids:
                task.update(
                    {
                        "status": "queued",
                        "error": "",
                        "hint": "",
                        "finished_at": None,
                        "current_item": None,
                        "pause_requested": False,
                        "cancel_requested": False,
                    }
                )
                self._sync_task_booking_locked(task)
                bookings = [rc for rc in task.get("items", []) if rc.get("status") == "pending" and rc.get("wait_until_epoch_seconds") is not None]
                if bookings:
                    task["hint"] = bookings[0].get("message", "")
            else:
                self._recompute_task_after_decision_locked(task, stamp)
            self._save_locked()
            summary = self._publish_summary(task)
            if due_ids:
                due_payload = (task_id, due_ids)
        if due_payload is not None:
            self._queue.put(("publish", due_payload))
        return summary

    def _tick_publish_bookings(self) -> None:
        """Scheduler hook (called by the worker loop): enqueue due wait bookings once."""
        due_payloads: list[tuple[str, list[str]]] = []
        with self._lock:
            if not getattr(self, "_booking_enqueued", None):
                self._booking_enqueued: set[str] = set()
            now_epoch = int(self.now().timestamp())
            for task in self.state.get("publish_tasks", []):
                if task.get("status") != "queued":
                    continue
                ids: list[str] = []
                for rc in task.get("items", []):
                    if rc.get("status") != "pending":
                        continue
                    epoch = rc.get("wait_until_epoch_seconds")
                    if epoch is None:
                        continue
                    key = f"{task['id']}:{rc['id']}"
                    if int(epoch) <= now_epoch and key not in self._booking_enqueued:
                        self._booking_enqueued.add(key)
                        ids.append(rc["id"])
                if ids:
                    due_payloads.append((task["id"], ids))
        for task_id, ids in due_payloads:
            self._queue.put(("publish", (task_id, ids)))

    @staticmethod
    def _new_receipt(spec: Any, acc: dict[str, Any], schedule: str) -> dict[str, Any]:
        return {
            "id": new_id("rcpt"),
            "platform": spec.key,
            "platform_name": spec.name,
            "account_id": acc["id"],
            "alias": acc["alias"],
            "sau_account": acc["sau_account"],
            "status": "pending",
            "message": "等待发布",
            "hint": "",
            "schedule": schedule,
            "returncode": None,
            "attempts": [],
            "log_tail": [],
            "started_at": None,
            "finished_at": None,
        }

    def _validate_target_locked(
        self,
        target: Any,
        fields: dict[str, Any],
        now: datetime,
        decision: str = "reject",
        source: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        if not isinstance(target, dict):
            raise ApiError("发布目标格式不正确。")
        decision = _normalize_rate_decision(decision)
        try:
            spec = platforms.get_platform(str(target.get("platform") or ""))
        except PublishValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        acc = self._find(self.state["accounts"], str(target.get("account_id") or ""))
        if acc is None:
            raise ApiError("所选账号不存在或已被删除。", "请刷新账号列表后重新选择。")
        if acc["platform"] != spec.key:
            raise ApiError(f"账号「{acc['alias']}」不属于「{spec.name}」，请重新选择发布目标。")
        try:
            platforms.validate_publish_fields(spec, fields["title"], fields["desc"], fields["tags"])
            schedule = platforms.validate_schedule(spec, fields["schedule"], now)
        except PublishValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        receipt = self._new_receipt(spec, acc, schedule)
        meta: dict[str, Any] = {}
        if source:
            meta["source"] = str(source)
        if reason:
            meta["reason"] = str(reason)
        if not schedule:
            # Immediate publish: the shared core preflight decides whether this
            # account is rate-limited. Default `reject` keeps the legacy 409.
            snapshot = self._rate_limit_preflight_locked(acc, now)
            if snapshot.get("hit"):
                if decision == "reject":
                    raise ApiError(str(snapshot.get("message") or "频率保护命中。"), str(snapshot.get("hint") or ""), status=409, code="rate_limited")
                record = dict(snapshot)
                record["decision"] = decision
                record.update(meta)
                if decision == "override":
                    record["override_intent"] = True
                    receipt["rate_limit"] = record
                elif decision == "wait":
                    wait_until = str(snapshot.get("earliest_at") or "")
                    epoch = int(snapshot.get("earliest_epoch_seconds") or 0)
                    record["wait_booking"] = {
                        "registered_at": iso(now),
                        "wait_until": wait_until,
                        "wait_until_epoch_seconds": epoch,
                        "auto": True,
                    }
                    receipt["rate_limit"] = record
                    receipt["wait_until"] = wait_until
                    receipt["wait_until_epoch_seconds"] = epoch
                    receipt["message"] = f"已登记到点自动发布：将于 {wait_until}（本地时间）自动提交。"
                    receipt["hint"] = f"约 {snapshot.get('remaining_minutes', 0)} 分钟后到点自动提交；可在预约列表中取消。"
            elif decision != "reject":
                record = dict(meta)
                record["decision"] = decision
                record["hit"] = False
                receipt["rate_limit"] = record
        else:
            # Scheduled create never checks the current cooldown; the submit-time
            # precheck will remind the user if rate protection still hits.
            if decision != "reject":
                record = dict(meta)
                record["decision"] = decision
                record["hit"] = False
                receipt["rate_limit"] = record
        return receipt

    def _prepare_publish_item_locked(
        self,
        raw: Any,
        library: dict[str, dict[str, Any]],
        now: datetime,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ApiError("发布条目格式不正确。")
        payload = payload if isinstance(payload, dict) else {}
        task_id = str(raw.get("video_task_id") or "")
        try:
            video_index = int(raw.get("video_index"))
        except (TypeError, ValueError) as exc:
            raise ApiError("成片编号无效。") from exc
        lib = library.get(f"{task_id}:{video_index}")
        if lib is None:
            raise ApiError("所选成片不存在或已被删除。", "请刷新成片库后重新选择。")
        targets_raw = raw.get("targets")
        if not isinstance(targets_raw, list) or not targets_raw:
            raise ApiError(f"请为成片「{lib['filename']}」至少选择一个发布账号。", "还没有账号时，请先到账号页添加并扫码登录。")
        if len(targets_raw) > 30:
            raise ApiError("单条成片一次最多发布到 30 个账号。")
        fields = {
            "title": raw.get("title") if raw.get("title") is not None else lib.get("title", ""),
            "desc": raw.get("desc") or "",
            "tags": raw.get("tags") or "",
            "schedule": raw.get("schedule") or "",
        }
        item_decision = raw.get("rate_limit_decision", payload.get("rate_limit_decision", "reject"))
        item_source = raw.get("rate_limit_source", payload.get("rate_limit_source", ""))
        item_reason = raw.get("rate_limit_reason", payload.get("rate_limit_reason", ""))
        receipts: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for target in targets_raw:
            target_decision = target.get("rate_limit_decision", item_decision) if isinstance(target, dict) else item_decision
            target_source = target.get("rate_limit_source", item_source) if isinstance(target, dict) else item_source
            target_reason = target.get("rate_limit_reason", item_reason) if isinstance(target, dict) else item_reason
            receipt = self._validate_target_locked(
                target, fields, now, _normalize_rate_decision(target_decision), str(target_source or ""), str(target_reason or "")
            )
            key = (receipt["platform"], receipt["account_id"])
            if key in seen:
                continue
            seen.add(key)
            receipts.append(receipt)
        if not receipts:
            raise ApiError("没有有效的发布目标。")
        return {
            "lib": lib,
            "title": str(fields["title"] or "").strip(),
            "desc": str(fields["desc"] or "").strip(),
            "tags": platforms.parse_tags(fields["tags"]),
            "schedule": next((r["schedule"] for r in receipts if r["schedule"]), ""),
            "decision": _normalize_rate_decision(item_decision),
            "source": str(item_source or ""),
            "reason": str(item_reason or ""),
            "receipts": receipts,
        }

    def create_publish_tasks(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            raise ApiError("发布参数格式不正确。")
        raw_items = payload.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise ApiError("请至少选择一条成片再发布。", "在「成片库」勾选成片后点击「发布所选」。")
        if len(raw_items) > 50:
            raise ApiError("一次最多提交 50 条成片。", "请分批发布。")
        _normalize_rate_decision(payload.get("rate_limit_decision", "reject"))
        created: list[dict[str, Any]] = []
        with self._lock:
            library = {row["id"]: row for row in self.library()}
            now = self.now()
            prepared = [self._prepare_publish_item_locked(raw, library, now, payload) for raw in raw_items]
            stamp = iso(now)
            tz_offset = _tz_offset_minutes(now)
            for prep in prepared:
                lib = prep["lib"]
                receipts = prep["receipts"]
                wait_receipts = [rc for rc in receipts if rc.get("wait_until_epoch_seconds")]
                decisions = [((rc.get("rate_limit") or {}).get("decision") or "reject") for rc in receipts if isinstance(rc.get("rate_limit"), dict)]
                task_decision = next((d for d in ("wait", "override") if d in decisions), prep["decision"])
                first_rate = next((rc.get("rate_limit") for rc in receipts if isinstance(rc.get("rate_limit"), dict) and (rc["rate_limit"].get("hit") or rc["rate_limit"].get("wait_booking"))), None)
                task = {
                    "id": new_id("pub"),
                    "kind": "publish",
                    "created_at": stamp,
                    "started_at": None,
                    "finished_at": None,
                    "status": "queued",
                    "pause_requested": False,
                    "cancel_requested": False,
                    "current_item": None,
                    "error": "",
                    "hint": wait_receipts[0]["message"] if wait_receipts else "",
                    "video_task_id": lib["task_id"],
                    "video_index": lib["index"],
                    "video_path": lib["path"],
                    "video_name": lib["filename"],
                    "video_url": lib["video_url"],
                    "title": prep["title"],
                    "desc": prep["desc"],
                    "tags": prep["tags"],
                    "schedule": prep["schedule"],
                    "items": receipts,
                    "rate_limit_decision": task_decision,
                    "rate_limit_source": prep["source"],
                    "rate_limit_reason": prep["reason"],
                    "rate_limit": first_rate,
                    "rate_limit_override": None,
                    "wait_until": None,
                    "wait_until_epoch_seconds": None,
                    "tz_offset_minutes": tz_offset,
                }
                self._sync_task_booking_locked(task)
                created.append(task)
            self.state["publish_tasks"][0:0] = created
            self._save_locked()
            summaries = [self._publish_summary(t) for t in created]
            payloads = []
            for t in created:
                ids = [r["id"] for r in t["items"] if r["status"] == "pending" and not r.get("wait_until_epoch_seconds")]
                if ids:
                    payloads.append((t["id"], ids))
        for task_id, ids in payloads:
            self._queue.put(("publish", (task_id, ids)))
        return summaries

    def pause_publish_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._publish_task_locked(task_id)
            status = task.get("status")
            if status == "queued":
                task["status"] = "paused"
                task["pause_requested"] = False
                self._save_locked()
            elif status == "running":
                task["pause_requested"] = True
                control = self._controls.get(f"publish:{task_id}")
                if control is not None:
                    control.request_pause()
                self._save_locked()
            elif status == "paused":
                pass
            else:
                raise ApiError("当前任务状态不能暂停。", "任务已结束，无需暂停。")
            return self._publish_summary(task)

    def resume_publish_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._publish_task_locked(task_id)
            if task.get("status") != "paused":
                raise ApiError("只有已暂停的任务可以继续。", f"当前状态：{task.get('status')}。")
            pending = [rc for rc in task.get("items", []) if rc.get("status") == "pending"]
            booked = [rc for rc in pending if rc.get("wait_until_epoch_seconds") is not None]
            ids = [rc["id"] for rc in pending if rc.get("wait_until_epoch_seconds") is None]
            if not pending:
                raise ApiError("没有待发布的项需要继续。")
            task.update({"status": "queued", "pause_requested": False, "cancel_requested": False})
            if booked and not ids:
                task["hint"] = booked[0].get("message", "")
            self._save_locked()
            summary = self._publish_summary(task)
        if ids:
            self._queue.put(("publish", (task_id, ids)))
        return summary

    def cancel_publish_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._publish_task_locked(task_id)
            status = task.get("status")
            stamp = iso(self.now())
            if status in ("queued", "paused"):
                for rc in task["items"]:
                    if rc["status"] in ("pending", "needs_decision"):
                        rc.update(
                            {
                                "status": "cancelled",
                                "message": "任务已手动停止。",
                                "hint": "",
                                "finished_at": stamp,
                                "wait_until": None,
                                "wait_until_epoch_seconds": None,
                            }
                        )
                task.update(
                    {
                        "status": "cancelled",
                        "finished_at": stamp,
                        "pause_requested": False,
                        "current_item": None,
                        "error": "任务已手动停止。",
                        "hint": "已成功的回执会保留。",
                        "wait_until": None,
                        "wait_until_epoch_seconds": None,
                    }
                )
                self._save_locked()
            elif status == "running":
                task["cancel_requested"] = True
                control = self._controls.get(f"publish:{task_id}")
                if control is not None:
                    control.request_stop()
                self._save_locked()
            else:
                raise ApiError("任务已经结束，无需停止。")
            return self._publish_summary(task)

    def retry_publish_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._publish_task_locked(task_id)
            status = task.get("status")
            if status in ("running", "queued"):
                raise ApiError("任务正在运行或排队中，无需重试。")
            if status == "paused":
                return self.resume_publish_task(task_id)
            for rc in task["items"]:
                if rc["status"] in ("failed", "blocked", "cancelled"):
                    rc.update(
                        {
                            "status": "pending",
                            "message": "等待重试",
                            "hint": "",
                            "returncode": None,
                            "log_tail": [],
                            "started_at": None,
                            "finished_at": None,
                            "wait_until": None,
                            "wait_until_epoch_seconds": None,
                        }
                    )
            ids = [rc["id"] for rc in task["items"] if rc["status"] == "pending"]
            if not ids:
                if status == "needs_decision" or any(rc["status"] == "needs_decision" for rc in task["items"]):
                    raise ApiError("当前有待决策的发布项。", "请在频率保护提醒中选择「现在仍要发」或「到点自动发」。")
                raise ApiError("没有失败或未完成的发布项需要重试。", "所有账号都已发布成功。")
            task.update(
                {
                    "status": "queued",
                    "error": "",
                    "hint": "",
                    "finished_at": None,
                    "current_item": None,
                    "pause_requested": False,
                    "cancel_requested": False,
                }
            )
            self._save_locked()
            summary = self._publish_summary(task)
        self._queue.put(("publish", (task_id, ids)))
        return summary

    # ------------------------------------------------------------------ publish execution

    def _begin_receipt(self, task_id: str, rc_id: str, runtime: Any, stamp: Any) -> tuple[dict[str, Any] | None, bool]:
        """Apply pre-checks and mark one receipt running. Returns (context, should_continue)."""
        with self._lock:
            task = self._find(self.state["publish_tasks"], task_id)
            if task is None:
                return None, False
            rc = self._find(task["items"], rc_id)
            if rc is None or rc["status"] != "pending":
                return None, True
            acc = self._find(self.state["accounts"], rc["account_id"])
            if acc is None:
                rc.update({"status": "failed", "message": MSG_ACCOUNT_DELETED[0], "hint": MSG_ACCOUNT_DELETED[1], "finished_at": stamp()})
                self._save_locked()
                return None, True
            spec = platforms.PLATFORMS.get(rc["platform"])
            if spec is None:
                rc.update({"status": "failed", "message": MSG_PLATFORM_UNSUPPORTED[0], "hint": MSG_PLATFORM_UNSUPPORTED[1], "finished_at": stamp()})
                self._save_locked()
                return None, True
            if acc.get("status") == "expired":
                rc.update({"status": "failed", "message": MSG_LOGIN_EXPIRED[0], "hint": MSG_LOGIN_EXPIRED[1], "finished_at": stamp()})
                self._save_locked()
                return None, True
            cookie = runtime.find_cookie_file(spec.sau, rc["sau_account"])
            if cookie is None and acc.get("status") != "valid":
                rc.update({"status": "failed", "message": MSG_NOT_LOGGED_IN[0], "hint": MSG_NOT_LOGGED_IN[1], "finished_at": stamp()})
                self._save_locked()
                return None, True
            now = self.now()
            snapshot = self._rate_limit_preflight_locked(acc, now)
            decision = self._receipt_rate_decision(rc, task)
            override_meta: tuple[dict[str, Any], str, str, str] | None = None
            if snapshot.get("hit"):
                if decision == "override":
                    rl = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
                    source = str(rl.get("source") or task.get("rate_limit_source") or "user")
                    reason = str(rl.get("reason") or task.get("rate_limit_reason") or "")
                    override_meta = (snapshot, source, reason, "explicit_override")
                elif decision == "reject" and not rc.get("schedule"):
                    # Legacy default: an immediate task that hits protection before
                    # submission is still blocked without calling the publish port.
                    rc.update(
                        {
                            "status": "blocked",
                            "message": str(snapshot.get("message") or "频率保护命中。"),
                            "hint": str(snapshot.get("hint") or ""),
                            "rate_limit": snapshot,
                            "finished_at": stamp(),
                        }
                    )
                    self._save_locked()
                    return None, True
                else:
                    # Scheduled submit-time hits (and due wait bookings that hit again)
                    # become "needs_decision" instead of being blocked silently.
                    self._mark_receipt_needs_decision_locked(task, rc, snapshot, stamp())
                    self._save_locked()
                    return None, True
            started = stamp()
            prev_rl = rc.get("rate_limit") if isinstance(rc.get("rate_limit"), dict) else {}
            if isinstance(prev_rl.get("wait_booking"), dict):
                prev_rl = dict(prev_rl)
                booking = dict(prev_rl["wait_booking"])
                booking["submitted_at"] = started
                prev_rl["wait_booking"] = booking
                rc["rate_limit"] = prev_rl
            attempt = {"started_at": started, "finished_at": None, "status": "running", "returncode": None, "message": ""}
            rc["attempts"] = list(rc.get("attempts") or []) + [attempt]
            rc.update(
                {
                    "status": "running",
                    "message": MSG_RUNNING,
                    "hint": "",
                    "returncode": None,
                    "log_tail": [],
                    "started_at": started,
                    "finished_at": None,
                    "wait_until": None,
                    "wait_until_epoch_seconds": None,
                }
            )
            if override_meta is not None:
                self._record_override_locked(task, rc, override_meta[0], started, override_meta[1], override_meta[2], action=override_meta[3])
            self._sync_task_booking_locked(task)
            task["current_item"] = rc_id
            args = platforms.upload_args(spec, account=rc["sau_account"], video_path=task["video_path"], title=task["title"], desc=task["desc"], tags=task["tags"], schedule=rc.get("schedule", ""))
            self._save_locked()
            return {"task_id": task_id, "rc_id": rc_id, "spec": spec, "schedule": rc.get("schedule", ""), "args": args}, True

    def _complete_receipt(self, ctx: dict[str, Any], result: Any, failure: tuple[str, str] | None, stamp: Any) -> None:
        task_id, rc_id, schedule = ctx["task_id"], ctx["rc_id"], ctx["schedule"]
        with self._lock:
            task = self._find(self.state["publish_tasks"], task_id)
            rc = self._find(task["items"], rc_id) if task is not None else None
            if task is None or rc is None:
                return
            finished = stamp()
            attempts = rc.get("attempts") or []
            attempt = attempts[-1] if attempts else None
            output = result.combined_output() if result is not None else ""
            rc["finished_at"] = finished
            rc["returncode"] = None if result is None else int(result.returncode)
            if result is None:
                message, hint = failure or ("发布失败。", "请查看运行日志后重试。")
                rc.update({"status": "failed", "message": message, "hint": hint})
            elif result.cancelled:
                rc.update({"status": "cancelled", "message": MSG_CANCELLED, "hint": "如平台已收到提交，请到平台后台确认是否已发出，避免重复发布。"})
            elif result.timed_out:
                rc.update({"status": "failed", "message": "提交超时，平台是否受理未知。", "hint": "请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」。"})
            elif result.ok:
                rc.update({"status": "success", "message": MSG_OK_SCHEDULED if schedule else MSG_OK_IMMEDIATE, "hint": ""})
            else:
                tail = last_meaningful_line(output) or f"sau 退出码 {result.returncode}"
                _msg, hint = publish_failure_hint(output, schedule)
                rc.update({"status": "failed", "message": f"发布失败：{clip_text(tail, 160)}", "hint": hint})
                low = output.lower()
                if any(w in low for w in ("cookie", "expired", "invalid", "login", "扫码", "登录")):
                    acc = self._find(self.state["accounts"], rc["account_id"])
                    if acc is not None:
                        acc.update({"status": "expired", "last_checked": finished, "status_message": "发布时提示登录态失效，请重新扫码登录。"})
            if attempt is not None:
                attempt.update({"finished_at": finished, "status": rc["status"], "returncode": rc.get("returncode"), "message": clip_text(rc.get("message", ""), 160)})
            task["current_item"] = None
            self._save_locked()

    def _run_publish_receipt(self, task_id: str, rc_id: str, control: RunControl, runtime: Any, stamp: Any) -> bool:
        ctx, proceed = self._begin_receipt(task_id, rc_id, runtime, stamp)
        if not proceed:
            return False
        if ctx is None:
            return True
        last = {"at": 0.0}

        def on_log(line: str) -> None:
            with self._lock:
                task = self._find(self.state["publish_tasks"], task_id)
                if task is None:
                    return
                cur = self._find(task["items"], rc_id)
                if cur is None:
                    return
                tail = cur.setdefault("log_tail", [])
                tail.append(clip_text(clean_log_line(line), 300))
                if len(tail) > LOG_LIMIT:
                    del tail[: len(tail) - LOG_LIMIT]
                now_ts = time.monotonic()
                if now_ts - last["at"] >= 1.0:
                    last["at"] = now_ts
                    self._save_locked()

        result = None
        failure: tuple[str, str] | None = None
        try:
            result = runtime.run(ctx["args"], timeout=PUBLISH_TIMEOUT_SECONDS, control=control, on_log=on_log)
        except SauUnavailableError as exc:
            failure = (exc.message, exc.hint)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            failure = (f"启动发布命令失败：{exc}", "请查看运行窗口的报错信息，检查「设置」里的 sau 配置后重试。")
        self._complete_receipt(ctx, result, failure, stamp)
        return True

    def _finalize_publish_task(self, task_id: str, control: RunControl, stamp: Any) -> None:
        with self._lock:
            task = self._find(self.state["publish_tasks"], task_id)
            if task is None:
                return
            finished = stamp()
            stopped = bool(task.get("cancel_requested")) or control.stop_requested
            if stopped:
                for rc in task["items"]:
                    if rc["status"] in ("pending", "running"):
                        rc.update({"status": "cancelled", "message": MSG_CANCELLED, "hint": "", "finished_at": finished})
                        attempts = rc.get("attempts") or []
                        if attempts and attempts[-1].get("status") == "running":
                            attempts[-1].update({"status": "cancelled", "finished_at": finished, "message": "已手动停止"})
                task.update(
                    {
                        "status": "cancelled",
                        "error": "任务已手动停止。",
                        "hint": "已成功的回执会保留；被停止的发布若已进入平台提交，请到平台后台确认是否已发出。",
                    }
                )
            elif task.get("pause_requested") or control.pause_requested:
                task.update({"status": "paused", "pause_requested": False})
                self._save_locked()
                return
            else:
                states = [rc["status"] for rc in task["items"]]
                needs = [rc for rc in task["items"] if rc["status"] == "needs_decision"]
                pending = [rc for rc in task["items"] if rc["status"] == "pending"]
                booked = [rc for rc in pending if rc.get("wait_until_epoch_seconds") is not None]
                if needs:
                    first = needs[0]
                    task.update(
                        {
                            "status": "needs_decision",
                            "error": "需要用户决策：发布频率保护命中。",
                            "hint": first.get("hint") or "请选择「现在仍要发」或「到点自动发」。",
                            "rate_limit": first.get("rate_limit"),
                            "finished_at": None,
                        }
                    )
                elif pending and booked:
                    task.update(
                        {
                            "status": "queued",
                            "error": "",
                            "hint": booked[0].get("message", ""),
                            "finished_at": None,
                        }
                    )
                elif states.count("pending") == 0:
                    if states and all(s == "success" for s in states):
                        task.update({"status": "completed", "error": "", "hint": ""})
                    elif "success" in states:
                        task.update(
                            {
                                "status": "partial",
                                "error": "部分发布项未成功。",
                                "hint": "展开失败回执查看原因，修正后点击「重试失败」。",
                            }
                        )
                    else:
                        task.update(
                            {
                                "status": "failed",
                                "error": "全部发布项均未成功。",
                                "hint": "展开回执日志查看原因，修正后点击「重试失败」。",
                            }
                        )
                else:
                    task.update(
                        {
                            "status": "failed",
                            "error": "发布任务异常结束。",
                            "hint": "点击「重试失败」继续未完成的发布项。",
                        }
                    )
            task["current_item"] = None
            task["pause_requested"] = False
            task["cancel_requested"] = False
            self._sync_task_booking_locked(task)
            if task.get("status") in ("needs_decision", "queued"):
                task["finished_at"] = None
            else:
                task["finished_at"] = finished
            self._save_locked()

    def _run_publish_job(self, task_id: str, item_ids: list[str]) -> None:
        def stamp() -> str:
            return iso(self.now())

        control = RunControl()
        key = f"publish:{task_id}"
        with self._lock:
            task = self._find(self.state["publish_tasks"], task_id)
            if task is None or task.get("status") != "queued":
                return
            task.update(
                {
                    "status": "running",
                    "started_at": task.get("started_at") or stamp(),
                    "finished_at": None,
                    "cancel_requested": False,
                    "pause_requested": False,
                    "error": "",
                    "hint": "",
                    "current_item": None,
                }
            )
            self._controls[key] = control
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            if not runtime.available:
                message, hint = runtime.missing_message()
                finished = stamp()
                for rc in task["items"]:
                    if rc["status"] in ("pending", "running"):
                        rc.update({"status": "failed", "message": message, "hint": hint, "finished_at": finished})
                task.update({"status": "failed", "error": message, "hint": hint, "finished_at": finished})
                self._controls.pop(key, None)
                self._save_locked()
                return
            self._save_locked()
        try:
            for rc_id in item_ids:
                if control.stop_requested:
                    break
                if not self._run_publish_receipt(task_id, rc_id, control, runtime, stamp):
                    break
                with self._lock:
                    current = self._find(self.state["publish_tasks"], task_id)
                    pause_now = bool(current and current.get("pause_requested"))
                if pause_now or control.pause_requested:
                    break
        finally:
            self._finalize_publish_task(task_id, control, stamp)
            with self._lock:
                self._controls.pop(key, None)
