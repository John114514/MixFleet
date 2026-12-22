"""Publishing mixin: publish task creation, scheduling/rate limits, receipts and retries."""
from __future__ import annotations

import copy
import math
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .accounts import last_meaningful_line
from .errors import ApiError
from .pipeline.runner import RunControl
from .publish import platforms
from .publish.platforms import PublishValidationError
from .publish.sau import SauUnavailableError, resolve_sau
from .util import clip_text, clean_log_line, iso, new_id, parse_iso

PUBLISH_TIMEOUT_SECONDS = 600.0
LOG_LIMIT = 60

MSG_ACCOUNT_DELETED = ("账号已被删除，无法发布。", "请重新创建发布任务并选择现有账号。")
MSG_LOGIN_EXPIRED = ("登录已过期，请重新扫码登录后再发布。", "到「账号」页点击「扫码登录」，然后回来点击「重试失败」。")
MSG_NOT_LOGGED_IN = ("该账号尚未登录，无法发布。", "到「账号」页点击「扫码登录」，再回来点击「重试失败」。")
MSG_PLATFORM_UNSUPPORTED = ("平台不受支持。", "请重新创建发布任务并选择支持的平台。")
MSG_RUNNING = "正在提交到平台，请稍候……"
MSG_OK_IMMEDIATE = "发布成功，平台已受理。"
MSG_OK_SCHEDULED = "平台已受理，已按定时时间提交。"
MSG_CANCELLED = "已手动停止发布。"


def publish_failure_hint(output: str, schedule: str) -> tuple[str, str]:
    lowered = (output or "").lower()
    login_words = ("cookie", "login", "expired", "invalid", "扫码", "登录")
    if any(w in lowered for w in login_words):
        return (
            "登录状态无效或已过期，发布被平台拒绝。",
            "请到「账号」页重新扫码登录（或先点「检测」确认状态），再回来点击「重试失败」。",
        )
    if any(w in lowered for w in ("timeout", "timed out", "net::err", "connection", "proxy")):
        return (
            "提交超时或网络异常，结果未知。",
            "请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」，避免重复发布。",
        )
    if "schedule" in lowered or "定时" in lowered:
        return (
            "平台的定时设置未通过。",
            "请调整定时时间（一般需晚于当前时间数小时、且不超过两周）后重试，或清空定时改为立即发布。",
        )
    if any(w in lowered for w in ("video", "format", "duration", "resolution", "视频")):
        return (
            "视频文件可能不符合平台要求，发布被拒绝。",
            "请检查成片格式、时长与大小是否符合平台限制，必要时重新生成后再试。",
        )
    return (
        "发布失败，平台未确认受理。",
        "展开日志查看失败原因，修正后点击「重试失败」。",
    )


class PublishingMixin:
    """Mixed into AppCore. Relies on self.state/self._lock/self.settings/self._queue."""

    def _rate_limit_locked(self, acc: dict[str, Any], at: datetime) -> tuple[str, str] | None:
        minutes = int(self.settings.get("min_interval_minutes", 10))
        daily_max = int(self.settings.get("max_per_account_per_day", 5))
        starts: list[datetime] = []
        for task in self.state.get("publish_tasks", []):
            for rc in task.get("items", []):
                if rc.get("account_id") != acc["id"] or rc.get("platform") != acc["platform"]:
                    continue
                for att in rc.get("attempts") or []:
                    if att.get("status") == "cancelled":
                        continue
                    dt = parse_iso(att.get("started_at"))
                    if dt is not None:
                        starts.append(dt if dt.tzinfo else dt.astimezone())
        if not starts:
            return None
        now = at if at.tzinfo else at.astimezone()
        alias = acc["alias"]
        if minutes > 0:
            last = max(starts)
            elapsed = (now - last).total_seconds() / 60.0
            if elapsed < minutes:
                earliest = (last + timedelta(minutes=minutes)).strftime("%H:%M")
                wait = max(1, int(math.ceil(minutes - elapsed)))
                return (
                    f"频率保护：账号「{alias}」距上次发布不足 {minutes} 分钟。",
                    f"请约 {earliest} 后（约 {wait} 分钟后）再发布该账号；可在「设置」里调整间隔。",
                )
        recent = [s for s in starts if now - timedelta(hours=24) < s <= now + timedelta(minutes=1)]
        if len(recent) >= daily_max:
            return (
                f"频率保护：账号「{alias}」24 小时内已尝试发布 {len(recent)} 次，达到每日上限 {daily_max} 次。",
                "请稍后再试；不建议频繁批量发布，确有需要可在「设置」里调整上限。",
            )
        return None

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
            "counts": {
                "total": len(states),
                "success": states.count("success"),
                "failed": states.count("failed"),
                "blocked": states.count("blocked"),
                "cancelled": states.count("cancelled"),
                "pending": states.count("pending"),
                "running": states.count("running"),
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

    def _validate_target_locked(self, target: Any, fields: dict[str, Any], now: datetime) -> dict[str, Any]:
        if not isinstance(target, dict):
            raise ApiError("发布目标格式不正确。")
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
        if not schedule:
            blocked = self._rate_limit_locked(acc, now)
            if blocked is not None:
                raise ApiError(blocked[0], blocked[1], status=409, code="rate_limited")
        return self._new_receipt(spec, acc, schedule)

    def _prepare_publish_item_locked(self, raw: Any, library: dict[str, dict[str, Any]], now: datetime) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ApiError("发布条目格式不正确。")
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
        receipts: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for target in targets_raw:
            receipt = self._validate_target_locked(target, fields, now)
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
        created: list[dict[str, Any]] = []
        with self._lock:
            library = {row["id"]: row for row in self.library()}
            now = self.now()
            prepared = [self._prepare_publish_item_locked(raw, library, now) for raw in raw_items]
            stamp = iso(now)
            for prep in prepared:
                lib = prep["lib"]
                created.append(
                    {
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
                        "hint": "",
                        "video_task_id": lib["task_id"],
                        "video_index": lib["index"],
                        "video_path": lib["path"],
                        "video_name": lib["filename"],
                        "video_url": lib["video_url"],
                        "title": prep["title"],
                        "desc": prep["desc"],
                        "tags": prep["tags"],
                        "schedule": prep["schedule"],
                        "items": prep["receipts"],
                    }
                )
            self.state["publish_tasks"][0:0] = created
            self._save_locked()
            summaries = [self._publish_summary(t) for t in created]
            payloads = [(t["id"], [r["id"] for r in t["items"]]) for t in created]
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
            ids = [rc["id"] for rc in task.get("items", []) if rc.get("status") == "pending"]
            if not ids:
                raise ApiError("没有待发布的项需要继续。")
            task.update({"status": "queued", "pause_requested": False, "cancel_requested": False})
            self._save_locked()
            summary = self._publish_summary(task)
        self._queue.put(("publish", (task_id, ids)))
        return summary

    def cancel_publish_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._publish_task_locked(task_id)
            status = task.get("status")
            stamp = iso(self.now())
            if status in ("queued", "paused"):
                for rc in task["items"]:
                    if rc["status"] == "pending":
                        rc.update({"status": "cancelled", "message": "任务已手动停止。", "hint": "", "finished_at": stamp})
                task.update(
                    {
                        "status": "cancelled",
                        "finished_at": stamp,
                        "pause_requested": False,
                        "current_item": None,
                        "error": "任务已手动停止。",
                        "hint": "已成功的回执会保留。",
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
                        }
                    )
            ids = [rc["id"] for rc in task["items"] if rc["status"] == "pending"]
            if not ids:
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
            blocked = self._rate_limit_locked(acc, self.now())
            if blocked is not None:
                rc.update({"status": "blocked", "message": blocked[0], "hint": blocked[1], "finished_at": stamp()})
                self._save_locked()
                return None, True
            started = stamp()
            attempt = {"started_at": started, "finished_at": None, "status": "running", "returncode": None, "message": ""}
            rc["attempts"] = list(rc.get("attempts") or []) + [attempt]
            rc.update({"status": "running", "message": MSG_RUNNING, "hint": "", "returncode": None, "log_tail": [], "started_at": started, "finished_at": None})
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
                if states.count("pending") == 0:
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
            runtime = resolve_sau(self.settings, self.root)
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
