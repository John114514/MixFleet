"""AppCore: local state, sequential job queue, mix/publish/account orchestration.

The HTTP layer is a thin wrapper over this class. Tests drive the same methods
directly with a temporary data directory and a fake `sau` command.
"""
from __future__ import annotations

import copy
import os
import queue
import shutil
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .accounts import AccountsMixin
from .adapters.core_ffi import CoreCallError, call_core
from .adapters.desktop import DesktopFolderOpener
from .composition import build_desktop_composition, upgrade_legacy_data_dir
from .composition import _overlay_adapter_fields as overlay_adapter_fields
from .config import APP_ROOT, Settings, get_brand, resolve_ffmpeg, resolve_ffprobe, resolve_font, tools_status
from .errors import ApiError
from .pipeline import planner
from .pipeline.builder import RenderError
from .pipeline.probe import MediaProbeError
from .pipeline.runner import CancelledError, RunControl, render_item
from .publish import platforms
from .publish import runtime_lock
from .publish.sau import SauRuntime, SauUnavailableError, resolve_sau, runtime_lock_report
from .publishing import PublishingMixin
from .util import atomic_write_json, clean_log_line, clip_text, iso, new_id, now_local, parse_iso, read_json

PUBLISH_TIMEOUT_SECONDS = 600.0
LOG_TAIL_LIMIT = 60


def empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "schema_version": 1,
        "mix_tasks": [],
        "publish_tasks": [],
        "accounts": [],
        "templates": [],
        "previews": [],
        "login": {},
    }


class AppCore(AccountsMixin, PublishingMixin):
    def __init__(
        self,
        root: Path | str | None = None,
        data_dir: Path | str | None = None,
        now: Callable[[], datetime] | None = None,
        start_worker: bool = True,
        folder_opener: Any | None = None,
        composition: Any | None = None,
    ):
        self.root = Path(root).resolve() if root else APP_ROOT
        env_data = os.environ.get("MIXFLEET_DATA_DIR", "").strip()
        self.data_dir = Path(data_dir or env_data or (self.root / "data")).expanduser().resolve()
        self.output_root = self.data_dir / "output"
        self.preview_root = self.data_dir / "previews"
        self.work_root = self.data_dir / "work"
        for folder in (self.data_dir, self.output_root, self.preview_root, self.work_root):
            folder.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "state.json"
        # Issue #14: pre-v1 desktop data is upgraded before anything reads it
        # (state/settings), through the shared core's migration ops.
        self.migration_report = upgrade_legacy_data_dir(self.data_dir)
        self.settings = Settings(self.data_dir / "settings.json")
        self.composition = composition or build_desktop_composition(
            root=self.root,
            data_dir=self.data_dir,
            settings=self.settings,
            render_fn=lambda: render_item,
        )
        self.now: Callable[[], datetime] = now or self.composition.clock.now
        self.folder_opener = folder_opener or self.composition.folder_opener
        self._lock = threading.RLock()
        self._queue: queue.Queue = queue.Queue()
        self._controls: dict[str, RunControl] = {}
        self._booking_enqueued: set[str] = set()
        self._busy = threading.Event()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

        loaded = read_json(self.state_path, default=None)
        self.state = empty_state()
        if isinstance(loaded, dict):
            for key in self.state:
                if key in loaded and isinstance(loaded[key], type(self.state[key])):
                    self.state[key] = loaded[key]
        jobs = self._recover_locked()
        with self._lock:
            self._save_locked()
        self._thread = None
        if start_worker:
            self._thread = threading.Thread(target=self._worker_loop, name="mixfleet-worker", daemon=True)
            self._thread.start()
        for kind, payload in jobs:
            self._queue.put((kind, payload))

    def _save_locked(self) -> None:
        self.composition.storage.save_state(self.state)

    def core_info(self) -> dict[str, Any]:
        """Identity of the shared core the desktop composition root runs on."""
        return self.composition.core_info()

    # ------------------------------------------------------------------ migration package

    def export_migration_package(
        self,
        package_path: str | Path | None = None,
        *,
        include_media: bool = True,
    ) -> dict[str, Any]:
        """Export a cross-device migration package (shared core ``migration.export``)."""
        exports = self.data_dir / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        if package_path:
            target = Path(package_path).expanduser().resolve()
        else:
            stamp = self.now().strftime("%Y%m%d-%H%M%S")
            target = exports / f"MixFleet-migration-{stamp}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = call_core(
                "migration.export",
                {
                    "data_dir": str(self.data_dir),
                    "output_dir": str(self.output_root),
                    "package_path": str(target),
                    "source": "desktop",
                    "include_media": bool(include_media),
                    "created_at": iso(self.now()),
                },
            )
        except CoreCallError as error:
            raise ApiError(f"导出迁移包失败：{error.message}", error.hint) from error
        return result if isinstance(result, dict) else {}

    def import_migration_package(self, package_path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
        """Import a migration package into this data dir (shared core ``migration.import``)."""
        path = Path(package_path).expanduser().resolve()
        if not path.is_file():
            raise ApiError(f"找不到迁移包：{path}", "请确认文件路径是否正确。")
        if self._busy.is_set():
            raise ApiError("当前有任务正在运行，请等待完成后再导入迁移包。", "等任务结束后再导入，避免状态互相覆盖。")
        with self._lock:
            original_state = copy.deepcopy(self.state)
            try:
                result = call_core(
                    "migration.import",
                    {
                        "package_path": str(path),
                        "data_dir": str(self.data_dir),
                        "output_dir": str(self.output_root),
                        "dry_run": bool(dry_run),
                        "now": iso(self.now()),
                    },
                )
            except CoreCallError as error:
                raise ApiError(f"导入迁移包失败：{error.message}", error.hint) from error
            if not dry_run and isinstance(result, dict) and result.get("state_changed"):
                self._reload_state_locked(overlay=original_state)
        return result if isinstance(result, dict) else {}

    def inspect_migration_package(self, package_path: str | Path) -> dict[str, Any]:
        """Validate a migration package without touching the data dir (``migration.inspect``)."""
        path = Path(package_path).expanduser().resolve()
        try:
            result = call_core("migration.inspect", {"package_path": str(path)})
        except CoreCallError as error:
            raise ApiError(f"无法检查迁移包：{error.message}", error.hint) from error
        return result if isinstance(result, dict) else {}

    def _reload_state_locked(self, overlay: dict[str, Any] | None = None) -> list[tuple[str, Any]]:
        loaded = read_json(self.state_path, default=None)
        if isinstance(loaded, dict):
            if isinstance(overlay, dict):
                # Keep desktop-private fields (sau_account, login map, log tails) of
                # local records: the core's import merge only writes shared fields.
                loaded = overlay_adapter_fields(loaded, overlay)
            for key in self.state:
                if key in loaded and isinstance(loaded[key], type(self.state[key])):
                    self.state[key] = loaded[key]
            self.state.setdefault("schema_version", 1)
        try:
            self.settings.reload()
        except Exception:  # pragma: no cover - settings stay readable if reload fails
            pass
        jobs = self._recover_locked()
        self._save_locked()
        for job in jobs:
            self._queue.put(job)
        return jobs

    def _snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.state)

    def _tools(self) -> dict[str, Any]:
        ffmpeg = resolve_ffmpeg(self.settings, self.root)
        ffprobe = resolve_ffprobe(self.settings, self.root, ffmpeg)
        font = resolve_font(self.settings, self.root)
        return {
            "ffmpeg": str(ffmpeg) if ffmpeg else None,
            "ffprobe": str(ffprobe) if ffprobe else None,
            "font": str(font) if font else None,
        }

    # ------------------------------------------------------------------ lifecycle

    @staticmethod
    def _find(items: list[dict[str, Any]], item_id: str) -> dict[str, Any] | None:
        for item in items:
            if item.get("id") == item_id:
                return item
        return None

    def _recover_locked(self) -> list[tuple[str, Any]]:
        """Make persisted state consistent after a restart; returns jobs to re-enqueue."""
        jobs: list[tuple[str, Any]] = []
        changed = False
        stamp = iso(self.now())
        for task in self.state.get("mix_tasks", []):
            status = task.get("status")
            if status == "running":
                for it in task.get("items", []):
                    if it.get("status") == "running":
                        it["status"] = "failed"
                        it["error"] = "程序上次退出导致该条成片中断。"
                        it["hint"] = "点击「重试失败」继续生成。"
                        it["finished_at"] = stamp
                        it["progress"] = 0.0
                task.update(
                    {
                        "status": "interrupted",
                        "current_item": None,
                        "pause_requested": False,
                        "cancel_requested": False,
                        "error": "程序上次退出导致任务中断。",
                        "hint": "点击「重试失败」继续生成未完成的成片。",
                        "finished_at": stamp,
                    }
                )
                changed = True
            elif status == "queued":
                task["pause_requested"] = False
                task["cancel_requested"] = False
                jobs.append(("mix", task["id"]))
            elif status == "paused":
                task["pause_requested"] = False
        for task in self.state.get("publish_tasks", []):
            status = task.get("status")
            if status == "running":
                for rc in task.get("items", []):
                    if rc.get("status") == "running":
                        rc["status"] = "failed"
                        rc["message"] = "程序上次退出导致发布中断，结果未知。"
                        rc["hint"] = "请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」。"
                        rc["outcome_unknown"] = True
                        rc["finished_at"] = stamp
                        attempts = rc.get("attempts") or []
                        if attempts and attempts[-1].get("status") == "running":
                            attempts[-1].update({"status": "failed", "finished_at": stamp, "message": "程序退出中断"})
                    elif rc.get("status") == "pending" and rc.get("wait_until_epoch_seconds") is not None:
                        # A future wait booking cannot survive an interrupted parent task.
                        rc.update(
                            {
                                "status": "cancelled",
                                "message": "程序上次退出导致任务中断，已取消到点自动发预约。",
                                "hint": "可在发布记录中重试未完成的账号。",
                                "finished_at": stamp,
                                "wait_until": None,
                                "wait_until_epoch_seconds": None,
                            }
                        )
                task.update(
                    {
                        "status": "interrupted",
                        "current_item": None,
                        "pause_requested": False,
                        "cancel_requested": False,
                        "error": "程序上次退出导致发布任务中断。",
                        "hint": "点击「重试失败」继续发布未完成的账号；已提交但未收到回执的，请先到平台后台确认。",
                        "finished_at": stamp,
                    }
                )
                self._sync_task_booking_locked(task)
                changed = True
            elif status == "queued":
                now_dt = self.now()
                now_epoch = int(now_dt.timestamp())
                now_stamp = iso(now_dt)
                run_ids: list[str] = []
                missed_any = False
                for rc in task.get("items", []):
                    if rc.get("status") != "pending":
                        continue
                    epoch = rc.get("wait_until_epoch_seconds")
                    if epoch is not None:
                        if int(epoch) <= now_epoch:
                            self._startup_mark_missed_booking_locked(task, rc, now_stamp)
                            missed_any = True
                        # future bookings stay queued; the worker scheduler picks them up when due
                    else:
                        run_ids.append(rc["id"])
                booked = [
                    rc
                    for rc in task.get("items", [])
                    if rc.get("status") == "pending" and rc.get("wait_until_epoch_seconds") is not None
                ]
                self._sync_task_booking_locked(task)
                if missed_any or any(rc.get("status") == "needs_decision" for rc in task.get("items", [])):
                    task.update(
                        {
                            "status": "needs_decision",
                            "error": "有预约已到点，应用当时未运行。",
                            "hint": "请选择「立即发送」或「丢弃」。",
                            "finished_at": None,
                        }
                    )
                    changed = True
                elif run_ids:
                    if booked:
                        task["hint"] = booked[0].get("message", "")
                    jobs.append(("publish", (task["id"], run_ids)))
                elif booked:
                    task["hint"] = booked[0].get("message", "")
                    changed = True
            elif status == "paused":
                task["pause_requested"] = False
        for pv in self.state.get("previews", []):
            if pv.get("status") in ("queued", "running"):
                pv["status"] = "failed"
                pv["error"] = "程序上次退出导致样例生成中断。"
                pv["hint"] = "请重新点击「生成样例」。"
                changed = True
        for acc in self.state.get("accounts", []):
            if acc.get("checking"):
                acc["checking"] = False
                changed = True
        for login in self.state.get("login", {}).values():
            if isinstance(login, dict) and login.get("status") == "running":
                login["status"] = "failed"
                login["message"] = "程序上次退出导致登录中断，请重新扫码。"
                login["finished_at"] = stamp
                changed = True
        if changed:
            self._save_locked()
        return jobs

    def _worker_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                kind, payload = self._queue.get(timeout=0.15)
            except queue.Empty:
                try:
                    self._tick_publish_bookings()
                except Exception:
                    traceback.print_exc()
                continue
            if kind == "stop":
                self._queue.task_done()
                break
            self._busy.set()
            try:
                if kind == "mix":
                    self._run_mix_job(payload)
                elif kind == "preview":
                    self._run_preview_job(payload)
                elif kind == "publish":
                    self._run_publish_job(payload[0], payload[1])
                elif kind == "login":
                    self._run_login_job(payload)
                elif kind == "check":
                    self._run_check_job(payload)
            except Exception:
                traceback.print_exc()
                try:
                    self._mark_job_crashed(kind, payload)
                except Exception:
                    traceback.print_exc()
            finally:
                self._busy.clear()
                self._queue.task_done()

    def _mark_job_crashed(self, kind: str, payload: Any) -> None:
        stamp = iso(self.now())
        message = "内部错误导致任务中断。"
        hint = "请查看运行窗口的报错信息，点击「重试失败」或重启工具后再试。"
        with self._lock:
            if kind == "mix":
                task = self._find(self.state["mix_tasks"], payload)
                if task is not None:
                    for it in task["items"]:
                        if it["status"] == "running":
                            it.update({"status": "failed", "error": message, "hint": hint, "finished_at": stamp})
                    task.update({"status": "failed", "current_item": None, "error": message, "hint": hint, "finished_at": stamp})
            elif kind == "publish":
                task_id, _ids = payload
                task = self._find(self.state["publish_tasks"], task_id)
                if task is not None:
                    for rc in task["items"]:
                        if rc["status"] == "running":
                            rc.update({"status": "failed", "message": message, "hint": hint, "finished_at": stamp})
                    task.update({"status": "failed", "current_item": None, "error": message, "hint": hint, "finished_at": stamp})
            elif kind == "preview":
                pv = self._find(self.state["previews"], payload)
                if pv is not None:
                    pv.update({"status": "failed", "error": message, "hint": hint})
            elif kind == "login":
                login = self.state["login"].get(payload)
                if login is not None and login.get("status") == "running":
                    login.update({"status": "failed", "message": message, "hint": hint, "finished_at": stamp})
            elif kind == "check":
                for acc in self.state["accounts"]:
                    if acc["id"] in payload:
                        acc["checking"] = False
            self._save_locked()

    def wait_idle(self, timeout: float = 60.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0 and not self._busy.is_set():
                return True
            time.sleep(0.02)
        return False

    def shutdown(self) -> None:
        self._stopping.set()
        with self._lock:
            controls = list(self._controls.values())
        for control in controls:
            control.request_stop()
        try:
            self._queue.put_nowait(("stop", None))
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=8)

    # ------------------------------------------------------------------ overview / settings

    def _current_job_locked(self) -> dict[str, Any] | None:
        for key in list(self._controls.keys()):
            kind, _, ident = key.partition(":")
            label = ""
            if kind == "mix":
                task = self._find(self.state["mix_tasks"], ident)
                label = f"混剪 · {(task or {}).get('name', '')}"
            elif kind == "publish":
                task = self._find(self.state["publish_tasks"], ident)
                label = f"发布 · {(task or {}).get('video_name', '')}"
            elif kind == "preview":
                label = "生成样例成片"
            elif kind == "login":
                acc = self._find(self.state["accounts"], ident)
                label = "扫码登录 · " + ((acc or {}).get("alias", ""))
            elif kind == "check":
                if ident == "__all__":
                    label = "检测全部账号的登录状态"
                else:
                    acc = self._find(self.state["accounts"], ident)
                    label = "检测登录状态 · " + ((acc or {}).get("alias", ""))
            return {"kind": kind, "id": ident, "label": label}
        return None

    def _risk_tips(self) -> list[dict[str, str]]:
        minutes = int(self.settings.get("min_interval_minutes", 10))
        daily = int(self.settings.get("max_per_account_per_day", 5))
        return [
            {
                "title": "仅发布自有内容",
                "text": "请只使用自己拍摄、制作或已获授权的内容；不要发布搬运、无授权素材。本工具不提供去水印、去 AI 标识或对抗查重的功能。",
            },
            {
                "title": "控制发布频率",
                "text": f"同一账号两次发布至少间隔 {minutes} 分钟、24 小时内最多 {daily} 条（可在「设置」调整）。新账号建议从更低频率开始。",
            },
            {
                "title": "账号风险自负",
                "text": "自动化发布可能触发平台二次验证、限流或封禁；登录态过期属正常现象，请重新扫码。使用本工具即表示你了解并自行承担相关风险。",
            },
        ]

    def overview(self) -> dict[str, Any]:
        with self._lock:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            tools = tools_status(self.settings, self.root)
            tools["sau"] = {
                "ok": runtime.available,
                "command": runtime.command,
                "source": runtime.source,
                "cookies_dirs": [str(d) for d in runtime.cookies_dirs],
                "browser": runtime.browser,
                "lock": runtime_lock.lock_summary(runtime_lock_report(runtime, self.root)),
            }
            accounts = [self._account_public(acc, runtime) for acc in self.state["accounts"]]
            return {
                "version": __version__,
                "brand": get_brand(self.root),
                "tools": tools,
                "platforms": platforms.platforms_public(),
                "settings": self.settings.as_dict(),
                "accounts": accounts,
                "queue": {"current": self._current_job_locked(), "waiting": self._queue.qsize()},
                "counts": {
                    "mix_tasks": len(self.state["mix_tasks"]),
                    "publish_tasks": len(self.state["publish_tasks"]),
                    "accounts": len(self.state["accounts"]),
                },
                "risk_tips": self._risk_tips(),
            }

    def post_tools_recheck(self) -> dict[str, Any]:
        """Issue 08: force the browser preflight probe and refresh tool status.

        Runs the browser resolver (bundled rev1208 → system Chrome → Edge) with
        real launches; every candidate result and fallback reason lands in
        <data>/browser-resolution.json / .log. Raises ApiError with an
        actionable hint when every candidate fails (never silent).
        """
        from .publish import browser_resolver
        from .publish.sau import engine_python, resolve_browser

        with self._lock:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            if not runtime.available:
                message, hint = runtime.missing_message()
                raise ApiError(message, hint)
        resolution = resolve_browser(self.root, self.data_dir, engine_python(runtime), force=True)
        browser_resolver.apply_resolution(runtime.env, self.root, resolution, self.data_dir)
        runtime.browser = browser_resolver.resolution_summary(resolution)
        if not resolution.ok:
            raise ApiError("所有浏览器候选都没有通过预检，无法扫码登录或发布。", resolution.hint)
        with self._lock:
            tools = tools_status(self.settings, self.root)
            tools["sau"] = {
                "ok": runtime.available,
                "command": runtime.command,
                "source": runtime.source,
                "cookies_dirs": [str(d) for d in runtime.cookies_dirs],
                "browser": runtime.browser,
                "lock": runtime_lock.lock_summary(runtime_lock_report(runtime, self.root)),
            }
        return {"ok": True, "browser": runtime.browser, "lock": tools["sau"]["lock"], "tools": tools}

    def post_tools_canary(self) -> dict[str, Any]:
        """Issue 09: one-click five-platform login-page canary on the selected
        publish browser. Pass/fail report names affected platforms + pages."""
        from .publish.sau import engine_python, run_platform_canary

        with self._lock:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            if not runtime.available:
                message, hint = runtime.missing_message()
                raise ApiError(message, hint)
        outcome = run_platform_canary(self.root, self.data_dir, engine_python(runtime))
        if outcome.get("reason") == "browser-resolution-failed":
            raise ApiError(
                "发布浏览器预检失败，无法运行五平台 canary。",
                str(outcome.get("hint") or "请先在工具页「重新检测工具」修复浏览器候选。"),
            )
        report = outcome.get("report") or {}
        return {
            "ok": bool(outcome.get("ok")),
            "degraded": bool(outcome.get("degraded")),
            "browser": outcome.get("browser", ""),
            "report": report,
            "paths": outcome.get("paths") or {},
            "hint": outcome.get("hint", ""),
        }

    def post_tools_compat_matrix(self) -> dict[str, Any]:
        """Issue 09: full compatibility matrix (canonical candidates × five
        platforms × real launch modes) with real launches; heavy (opens one
        browser window per cell), so it is only run on explicit request."""
        from .publish.sau import engine_python, run_compat_matrix_desktop

        with self._lock:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            if not runtime.available:
                message, hint = runtime.missing_message()
                raise ApiError(message, hint)
        outcome = run_compat_matrix_desktop(self.root, self.data_dir, engine_python(runtime))
        report = outcome.get("report") or {}
        return {
            "ok": bool(outcome.get("ok")),
            "degraded": bool(outcome.get("degraded")),
            "report": report,
            "paths": outcome.get("paths") or {},
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ApiError("设置格式不正确。")
        try:
            self.settings.update(patch)
        except OSError as exc:
            raise ApiError(f"保存设置失败：{exc}", "请检查数据目录是否可写。", status=500) from exc
        return self.overview()

    # ------------------------------------------------------------------ templates

    def list_templates(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.state["templates"])

    def create_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError("模板格式不正确。")
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ApiError("请填写模板名称。", "例如「9:16 口播混剪 · 10 条」。")
        if len(name) > 40:
            raise ApiError("模板名称最多 40 个字符。")
        try:
            cfg = planner.normalize_config(payload.get("config") or {})
        except planner.MixValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        template = {
            "id": new_id("tpl"),
            "name": name,
            "created_at": iso(self.now()),
            "config": cfg,
            "summary": planner.config_summary(cfg),
        }
        with self._lock:
            self.state["templates"].insert(0, template)
            self._save_locked()
            return copy.deepcopy(template)

    def delete_template(self, template_id: str) -> None:
        with self._lock:
            before = len(self.state["templates"])
            self.state["templates"] = [t for t in self.state["templates"] if t.get("id") != template_id]
            if len(self.state["templates"]) == before:
                raise ApiError("模板不存在或已被删除。", status=404, code="not_found")
            self._save_locked()

    # ------------------------------------------------------------------ mix tasks

    @staticmethod
    def _mix_item(task: dict[str, Any], index: int) -> dict[str, Any] | None:
        for it in task.get("items", []):
            if it.get("index") == index:
                return it
        return None

    @staticmethod
    def _recompute_mix_progress_locked(task: dict[str, Any]) -> None:
        items = task.get("items", [])
        total = len(items) or 1
        acc = 0.0
        for it in items:
            status = it.get("status")
            if status in ("success", "failed", "cancelled"):
                acc += 1.0
            elif status == "running":
                acc += float(it.get("progress") or 0.0) * 0.99
        task["progress"] = round(min(1.0, acc / total), 4)

    def _mix_summary(self, task: dict[str, Any]) -> dict[str, Any]:
        items = task.get("items", [])
        states = [it.get("status") for it in items]
        compact_keys = (
            "index",
            "filename",
            "title",
            "status",
            "progress",
            "error",
            "hint",
            "duration",
            "width",
            "height",
            "size",
            "started_at",
            "finished_at",
            "attempts",
            "variant",
        )
        return {
            "id": task["id"],
            "name": task.get("name", ""),
            "status": task.get("status"),
            "progress": task.get("progress", 0.0),
            "created_at": task.get("created_at"),
            "started_at": task.get("started_at"),
            "finished_at": task.get("finished_at"),
            "error": task.get("error", ""),
            "hint": task.get("hint", ""),
            "pause_requested": bool(task.get("pause_requested")),
            "output_dir": task.get("output_dir", ""),
            "summary": task.get("summary", {}),
            "current_item": task.get("current_item"),
            "counts": {
                "total": len(states),
                "success": states.count("success"),
                "failed": states.count("failed"),
                "cancelled": states.count("cancelled"),
                "pending": states.count("pending"),
                "running": states.count("running"),
            },
            "items": [{k: it.get(k) for k in compact_keys} for it in items],
        }

    def _mix_task_locked(self, task_id: str) -> dict[str, Any]:
        task = self._find(self.state["mix_tasks"], task_id)
        if task is None:
            raise ApiError("混剪任务不存在或已被删除。", status=404, code="not_found")
        return task

    def plan_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            cfg = planner.normalize_config(payload or {})
            plan = planner.build_plan(cfg)
        except planner.MixValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        return {
            "summary": plan["summary"],
            "rows": planner.plan_preview_rows(plan),
            "config": cfg,
        }

    def create_mix_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            cfg = planner.normalize_config(payload or {})
            plan = planner.build_plan(cfg)
        except planner.MixValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        task_id = new_id("mix")
        stamp = iso(self.now())
        output_dir = self.output_root / task_id
        items: list[dict[str, Any]] = []
        for planned in plan["items"]:
            row = dict(planned)
            row.update(
                {
                    "status": "pending",
                    "progress": 0.0,
                    "log_tail": [],
                    "error": "",
                    "hint": "",
                    "output_path": "",
                    "duration": None,
                    "width": None,
                    "height": None,
                    "has_audio": None,
                    "size": None,
                    "started_at": None,
                    "finished_at": None,
                    "attempts": 0,
                }
            )
            items.append(row)
        task = {
            "id": task_id,
            "name": f"混剪 · {len(items)} 条 · {cfg['aspect']} {cfg['resolution']}",
            "created_at": stamp,
            "started_at": None,
            "finished_at": None,
            "status": "queued",
            "progress": 0.0,
            "current_item": None,
            "error": "",
            "hint": "",
            "pause_requested": False,
            "cancel_requested": False,
            "config": cfg,
            "summary": plan["summary"],
            "output_dir": str(output_dir),
            "items": items,
        }
        with self._lock:
            self.state["mix_tasks"].insert(0, task)
            self._save_locked()
        self._queue.put(("mix", task_id))
        return self._mix_summary(task)

    def list_mix_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._mix_summary(t) for t in self.state["mix_tasks"]]

    def get_mix_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._mix_task_locked(task_id))

    def pause_mix_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._mix_task_locked(task_id)
            status = task.get("status")
            if status == "queued":
                task["status"] = "paused"
                task["pause_requested"] = False
                self._save_locked()
            elif status == "running":
                task["pause_requested"] = True
                control = self._controls.get(f"mix:{task_id}")
                if control is not None:
                    control.request_pause()
                self._save_locked()
            elif status == "paused":
                pass
            else:
                raise ApiError("当前任务状态不能暂停。", f"任务状态：{status}。已结束的任务无需暂停。")
            return self._mix_summary(task)

    def resume_mix_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._mix_task_locked(task_id)
            if task.get("status") != "paused":
                raise ApiError("只有已暂停的任务可以继续。", f"当前状态：{task.get('status')}。")
            task["status"] = "queued"
            task["pause_requested"] = False
            task["cancel_requested"] = False
            self._save_locked()
            summary = self._mix_summary(task)
        self._queue.put(("mix", task_id))
        return summary

    def cancel_mix_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._mix_task_locked(task_id)
            status = task.get("status")
            stamp = iso(self.now())
            if status in ("queued", "paused"):
                for it in task["items"]:
                    if it["status"] in ("pending", "running"):
                        it.update({"status": "cancelled", "error": "任务已停止。", "hint": "", "progress": 0.0, "finished_at": stamp})
                task.update(
                    {
                        "status": "cancelled",
                        "finished_at": stamp,
                        "pause_requested": False,
                        "current_item": None,
                        "error": "任务已手动停止。",
                        "hint": "已完成的成片会保留。",
                    }
                )
                self._recompute_mix_progress_locked(task)
                self._save_locked()
            elif status == "running":
                task["cancel_requested"] = True
                control = self._controls.get(f"mix:{task_id}")
                if control is not None:
                    control.request_stop()
                self._save_locked()
            else:
                raise ApiError("任务已经结束，无需停止。", "已完成的成片会保留在输出文件夹中。")
            return self._mix_summary(task)

    def retry_mix_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._mix_task_locked(task_id)
            status = task.get("status")
            if status in ("running", "queued"):
                raise ApiError("任务正在运行或排队中，无需重试。")
            if status == "paused":
                return self.resume_mix_task(task_id)
            for it in task["items"]:
                if it["status"] in ("failed", "cancelled"):
                    it.update(
                        {
                            "status": "pending",
                            "progress": 0.0,
                            "error": "",
                            "hint": "",
                            "log_tail": [],
                            "output_path": "",
                            "duration": None,
                            "size": None,
                            "started_at": None,
                            "finished_at": None,
                        }
                    )
            if not any(it["status"] == "pending" for it in task["items"]):
                raise ApiError("没有失败或未完成的成片需要重试。", "所有成片都已成功生成。")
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
            self._recompute_mix_progress_locked(task)
            self._save_locked()
            summary = self._mix_summary(task)
        self._queue.put(("mix", task_id))
        return summary

    def mix_item_video_path(self, task_id: str, index: int) -> Path:
        with self._lock:
            task = self._find(self.state["mix_tasks"], task_id)
            if task is None:
                raise ApiError("成片不存在。", status=404, code="not_found")
            it = self._mix_item(task, int(index))
            if it is None or it.get("status") != "success" or not it.get("output_path"):
                raise ApiError("该成片尚未生成完成或已生成失败。", status=404, code="not_found")
            path = Path(it["output_path"])
            if not path.is_file():
                raise ApiError("成片文件已不在磁盘上（可能被移动或删除）。", status=404, code="not_found")
            return path

    def library(self) -> list[dict[str, Any]]:
        with self._lock:
            rows: list[dict[str, Any]] = []
            for task in self.state["mix_tasks"]:
                for it in task.get("items", []):
                    if it.get("status") != "success" or not it.get("output_path"):
                        continue
                    path = Path(it["output_path"])
                    if not path.is_file():
                        continue
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    rows.append(
                        {
                            "id": f"{task['id']}:{it['index']}",
                            "task_id": task["id"],
                            "task_name": task.get("name", ""),
                            "index": it["index"],
                            "filename": it["filename"],
                            "title": it.get("title", ""),
                            "path": str(path),
                            "size": size,
                            "duration": it.get("duration"),
                            "width": it.get("width"),
                            "height": it.get("height"),
                            "has_audio": it.get("has_audio"),
                            "created_at": task.get("created_at"),
                            "finished_at": it.get("finished_at"),
                            "video_url": f"/api/mix/tasks/{task['id']}/items/{it['index']}/video",
                        }
                    )
            return rows

    def open_task_folder(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._mix_task_locked(task_id)
            folder = Path(task.get("output_dir") or "")
        try:
            self.folder_opener.open_folder(str(folder))
        except Exception as exc:
            raise ApiError("无法自动打开输出文件夹。", f"请手动打开：{folder}", status=500) from exc
        return {"path": str(folder)}

    # ------------------------------------------------------------------ mix execution

    def _run_mix_job(self, task_id: str) -> None:
        def stamp() -> str:
            return iso(self.now())

        with self._lock:
            task = self._find(self.state["mix_tasks"], task_id)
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
            output_dir = Path(task["output_dir"])
            output_dir.mkdir(parents=True, exist_ok=True)
            task["output_dir"] = str(output_dir)
            cfg = copy.deepcopy(task["config"])
            self._save_locked()

        control = RunControl()
        with self._lock:
            self._controls[f"mix:{task_id}"] = control
        tools = self._tools()
        probe_cache: dict[str, dict[str, Any]] = {}
        last_save = {"at": 0.0}
        try:
            while True:
                with self._lock:
                    task = self._find(self.state["mix_tasks"], task_id)
                    if task is None:
                        return
                    if task.get("cancel_requested") or control.stop_requested:
                        break
                    nxt = next((it for it in task["items"] if it.get("status") == "pending"), None)
                    if nxt is None:
                        break
                    index = int(nxt["index"])
                    nxt.update(
                        {
                            "status": "running",
                            "started_at": stamp(),
                            "progress": 0.0,
                            "log_tail": [],
                            "error": "",
                            "hint": "",
                            "attempts": int(nxt.get("attempts") or 0) + 1,
                        }
                    )
                    task["current_item"] = index
                    self._save_locked()
                    snapshot = copy.deepcopy(nxt)

                workdir = self.work_root / task_id / f"item_{index:03d}"
                out_path = output_dir / snapshot["filename"]

                def on_progress(value: float, idx: int = index) -> None:
                    with self._lock:
                        current = self._find(self.state["mix_tasks"], task_id)
                        if current is None:
                            return
                        it = self._mix_item(current, idx)
                        if it is None or it.get("status") != "running":
                            return
                        it["progress"] = round(max(0.0, min(1.0, float(value))), 4)
                        self._recompute_mix_progress_locked(current)
                        now_ts = time.monotonic()
                        if now_ts - last_save["at"] >= 0.6:
                            last_save["at"] = now_ts
                            self._save_locked()

                def on_log(line: str, idx: int = index) -> None:
                    with self._lock:
                        current = self._find(self.state["mix_tasks"], task_id)
                        if current is None:
                            return
                        it = self._mix_item(current, idx)
                        if it is None:
                            return
                        tail = it.setdefault("log_tail", [])
                        tail.append(clip_text(clean_log_line(line), 300))
                        if len(tail) > LOG_TAIL_LIMIT:
                            del tail[: len(tail) - LOG_TAIL_LIMIT]

                try:
                    result = self.composition.renderer.render(
                        tools=tools,
                        cfg=cfg,
                        item=snapshot,
                        output_path=out_path,
                        workdir=workdir,
                        control=control,
                        probe_cache=probe_cache,
                        on_progress=on_progress,
                        on_log=on_log,
                    )
                except CancelledError:
                    with self._lock:
                        current = self._find(self.state["mix_tasks"], task_id)
                        it = self._mix_item(current, index) if current else None
                        if current is not None and it is not None:
                            it.update({"status": "cancelled", "progress": 0.0, "error": "任务已手动停止。", "hint": "", "finished_at": stamp()})
                            current["current_item"] = None
                            self._recompute_mix_progress_locked(current)
                            self._save_locked()
                    break
                except (RenderError, MediaProbeError) as exc:
                    message, hint = exc.message, exc.hint
                    with self._lock:
                        current = self._find(self.state["mix_tasks"], task_id)
                        it = self._mix_item(current, index) if current else None
                        if current is None or it is None:
                            return
                        it.update({"status": "failed", "error": message, "hint": hint, "finished_at": stamp()})
                        current["current_item"] = None
                        self._recompute_mix_progress_locked(current)
                        self._save_locked()
                    continue
                except Exception as exc:  # noqa: BLE001 - report unexpected failures per item
                    traceback.print_exc()
                    with self._lock:
                        current = self._find(self.state["mix_tasks"], task_id)
                        it = self._mix_item(current, index) if current else None
                        if current is None or it is None:
                            return
                        it.update(
                            {
                                "status": "failed",
                                "error": f"内部错误：{exc}",
                                "hint": "展开日志或查看运行窗口的报错信息，然后重试。",
                                "finished_at": stamp(),
                            }
                        )
                        current["current_item"] = None
                        self._recompute_mix_progress_locked(current)
                        self._save_locked()
                    continue

                with self._lock:
                    current = self._find(self.state["mix_tasks"], task_id)
                    it = self._mix_item(current, index) if current else None
                    if current is None or it is None:
                        return
                    it.update(
                        {
                            "status": "success",
                            "progress": 1.0,
                            "output_path": str(out_path),
                            "duration": result["duration"],
                            "width": result["width"],
                            "height": result["height"],
                            "has_audio": result["has_audio"],
                            "size": result["size"],
                            "finished_at": stamp(),
                            "error": "",
                            "hint": "",
                        }
                    )
                    current["current_item"] = None
                    self._recompute_mix_progress_locked(current)
                    self._save_locked()

                if control.pause_requested and not control.stop_requested:
                    with self._lock:
                        current = self._find(self.state["mix_tasks"], task_id)
                        if current is not None:
                            current.update({"status": "paused", "pause_requested": False, "current_item": None})
                            self._save_locked()
                    return

            with self._lock:
                current = self._find(self.state["mix_tasks"], task_id)
                if current is None:
                    return
                stopped = bool(current.get("cancel_requested")) or control.stop_requested
                if stopped:
                    for it in current["items"]:
                        if it.get("status") == "pending":
                            it.update(
                                {
                                    "status": "cancelled",
                                    "error": "任务已手动停止。",
                                    "hint": "",
                                    "progress": 0.0,
                                    "finished_at": stamp(),
                                }
                            )
                    current.update(
                        {
                            "status": "cancelled",
                            "error": "任务已手动停止。",
                            "hint": "已完成的成片会保留在输出文件夹中；未生成的成片未产出，可稍后重试。",
                        }
                    )
                else:
                    statuses = [it.get("status") for it in current["items"]]
                    if statuses and all(s == "success" for s in statuses):
                        current.update({"status": "completed", "error": "", "hint": ""})
                    elif "success" in statuses:
                        current.update(
                            {
                                "status": "partial",
                                "error": "部分成片生成失败。",
                                "hint": "展开失败条目的日志查看原因，修正后点击「重试失败」。",
                            }
                        )
                    else:
                        current.update(
                            {
                                "status": "failed",
                                "error": current.get("error") or "全部成片生成失败。",
                                "hint": current.get("hint") or "展开日志查看原因，修正后点击「重试失败」。",
                            }
                        )
                current["current_item"] = None
                current["pause_requested"] = False
                current["cancel_requested"] = False
                current["finished_at"] = stamp()
                self._recompute_mix_progress_locked(current)
                self._save_locked()
        finally:
            with self._lock:
                self._controls.pop(f"mix:{task_id}", None)
            shutil.rmtree(self.work_root / task_id, ignore_errors=True)

    # ------------------------------------------------------------------ previews

    @staticmethod
    def _preview_public(pv: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "id",
            "status",
            "created_at",
            "filename",
            "title",
            "variants",
            "sources",
            "bgm",
            "error",
            "hint",
            "progress",
            "duration",
            "size",
            "log_tail",
        )
        out = {k: pv.get(k) for k in keys}
        out["video_url"] = f"/api/previews/{pv['id']}/video"
        return out

    def create_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            cfg = planner.normalize_config(payload or {})
            plan = planner.build_plan(cfg)
        except planner.MixValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        item = plan["items"][0]
        pv_id = new_id("pv")
        out_dir = self.preview_root / pv_id
        pv: dict[str, Any] = {
            "id": pv_id,
            "status": "queued",
            "created_at": iso(self.now()),
            "filename": item["filename"],
            "title": item.get("title", ""),
            "variants": planner.variant_labels(item.get("variant") or {}),
            "sources": [Path(seg["file"]).name for seg in item["segments"]],
            "bgm": Path(item["bgm"]).name if item.get("bgm") else "",
            "output_path": str(out_dir / "preview.mp4"),
            "error": "",
            "hint": "",
            "progress": 0.0,
            "duration": None,
            "size": None,
            "log_tail": [],
            "config": cfg,
            "item": item,
        }
        with self._lock:
            self.state["previews"].insert(0, pv)
            removed = self.state["previews"][10:]
            self.state["previews"] = self.state["previews"][:10]
            self._save_locked()
        for old in removed:
            shutil.rmtree(self.preview_root / old["id"], ignore_errors=True)
        self._queue.put(("preview", pv_id))
        return self._preview_public(pv)

    def get_preview(self, pv_id: str) -> dict[str, Any]:
        with self._lock:
            pv = self._find(self.state["previews"], pv_id)
            if pv is None:
                raise ApiError("样例记录不存在。", "请重新点击「生成样例」。", status=404, code="not_found")
            return self._preview_public(pv)

    def preview_video_path(self, pv_id: str) -> Path:
        with self._lock:
            pv = self._find(self.state["previews"], pv_id)
            if pv is None or pv.get("status") != "ready":
                raise ApiError("样例成片尚未生成完成。", "请等待样例生成完成，或查看是否生成失败。", status=404, code="not_found")
            path = Path(pv.get("output_path") or "")
            if not path.is_file():
                raise ApiError("样例成片文件已不存在。", "请重新点击「生成样例」。", status=404, code="not_found")
            return path

    def _run_preview_job(self, pv_id: str) -> None:
        with self._lock:
            pv = self._find(self.state["previews"], pv_id)
            if pv is None or pv.get("status") != "queued":
                return
            pv.update({"status": "running", "progress": 0.0, "error": "", "hint": ""})
            self._save_locked()
            cfg = copy.deepcopy(pv["config"])
            item = copy.deepcopy(pv["item"])
            out_path = Path(pv["output_path"])
        control = RunControl()
        with self._lock:
            self._controls[f"preview:{pv_id}"] = control
        workdir = self.work_root / f"preview_{pv_id}"
        last_save = {"at": 0.0}

        def on_progress(value: float) -> None:
            with self._lock:
                current = self._find(self.state["previews"], pv_id)
                if current is None:
                    return
                current["progress"] = round(max(0.0, min(1.0, float(value))), 4)
                now_ts = time.monotonic()
                if now_ts - last_save["at"] >= 0.5:
                    last_save["at"] = now_ts
                    self._save_locked()

        def on_log(line: str) -> None:
            with self._lock:
                current = self._find(self.state["previews"], pv_id)
                if current is None:
                    return
                tail = current.setdefault("log_tail", [])
                tail.append(clip_text(clean_log_line(line), 300))
                if len(tail) > LOG_TAIL_LIMIT:
                    del tail[: len(tail) - LOG_TAIL_LIMIT]

        try:
            result = self.composition.renderer.render(
                tools=self._tools(),
                cfg=cfg,
                item=item,
                output_path=out_path,
                workdir=workdir,
                control=control,
                on_progress=on_progress,
                on_log=on_log,
            )
            with self._lock:
                current = self._find(self.state["previews"], pv_id)
                if current is not None:
                    current.update(
                        {
                            "status": "ready",
                            "progress": 1.0,
                            "duration": result["duration"],
                            "size": result["size"],
                            "error": "",
                            "hint": "",
                        }
                    )
        except CancelledError:
            with self._lock:
                current = self._find(self.state["previews"], pv_id)
                if current is not None:
                    current.update({"status": "failed", "error": "样例生成已中断。", "hint": "请重新点击「生成样例」。"})
        except (RenderError, MediaProbeError) as exc:
            with self._lock:
                current = self._find(self.state["previews"], pv_id)
                if current is not None:
                    current.update({"status": "failed", "error": exc.message, "hint": exc.hint})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            with self._lock:
                current = self._find(self.state["previews"], pv_id)
                if current is not None:
                    current.update({"status": "failed", "error": f"内部错误：{exc}", "hint": "请查看运行窗口的报错信息后重试。"})
        finally:
            with self._lock:
                self._controls.pop(f"preview:{pv_id}", None)
                self._save_locked()
            shutil.rmtree(workdir, ignore_errors=True)
