"""Account management mixin: platform accounts, QR login jobs, login-status checks."""
from __future__ import annotations

import copy
import time
import traceback
from pathlib import Path
from typing import Any

from .errors import ApiError
from .pipeline.runner import RunControl
from .publish import platforms
from .publish.platforms import PublishValidationError
from .publish.sau import SauRuntime, SauUnavailableError, resolve_sau
from .util import clip_text, clean_log_line, iso, new_id


def last_meaningful_line(text: str) -> str:
    for line in reversed((text or "").splitlines()):
        cleaned = clean_log_line(line, 240)
        if cleaned and not cleaned.startswith("="):
            return cleaned
    return ""


def login_failure_hint(output: str, tail: str) -> tuple[str, str]:
    lowered = (output or "").lower()
    message = f"登录失败：{tail}" if tail else "登录失败（sau 没有返回详细原因）。"
    if "executable doesn't exist" in lowered or "playwright install" in lowered or "browser" in lowered and "not found" in lowered:
        return (
            "未找到可用的 Chromium 浏览器，无法打开平台登录页。",
            "源码运行时请执行 patchright install chromium；绿色包已内嵌浏览器，可直接重试。",
        )
    if "modulenotfounderror" in lowered or "no module named" in lowered:
        return (
            "发布底座运行环境不完整，缺少 Python 依赖。",
            "请按 README 重新安装 social-auto-upload 的依赖，或使用绿色包。",
        )
    if "timeout" in lowered or "timed out" in lowered:
        return (
            "打开平台登录页超时。",
            "请检查网络连接后重试；首次启动需要准备浏览器，可能稍慢。",
        )
    if "net::err" in lowered or "connection" in lowered or "proxy" in lowered:
        return (
            "登录页无法访问（网络连接失败）。",
            "请检查网络或代理设置后重试。",
        )
    return (message, "展开日志查看详细报错；确认网络可访问平台后点击「扫码登录」重试。")


class AccountsMixin:
    """Mixed into AppCore. Relies on self.state/self._lock/self.settings/self.root."""

    def _account_public(self, acc: dict[str, Any], runtime: SauRuntime | None = None) -> dict[str, Any]:
        if runtime is None:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
        spec = platforms.PLATFORMS.get(acc.get("platform", ""))
        cookie = None
        if spec is not None:
            cookie = runtime.find_cookie_file(spec.sau, acc.get("sau_account", acc.get("alias", "")))
        login = self.state.get("login", {}).get(acc["id"])
        return {
            "id": acc["id"],
            "platform": acc["platform"],
            "platform_name": spec.name if spec else acc["platform"],
            "alias": acc["alias"],
            "sau_account": acc.get("sau_account", acc["alias"]),
            "status": acc.get("status", "unknown"),
            "status_message": acc.get("status_message", ""),
            "last_checked": acc.get("last_checked"),
            "checking": bool(acc.get("checking")),
            "created_at": acc.get("created_at"),
            "cookie_present": bool(cookie),
            "cookie_file": str(cookie) if cookie else "",
            "login": copy.deepcopy(login) if isinstance(login, dict) else None,
        }

    def _account_locked(self, account_id: str) -> dict[str, Any]:
        acc = self._find(self.state["accounts"], account_id)
        if acc is None:
            raise ApiError("账号不存在或已被删除。", "请刷新账号列表后重试。", status=404, code="not_found")
        return acc

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            return [self._account_public(acc, runtime) for acc in self.state["accounts"]]

    def add_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError("账号参数格式不正确。")
        try:
            spec = platforms.get_platform(str(payload.get("platform") or ""))
            alias = platforms.validate_alias(spec.key, str(payload.get("alias") or ""))
        except PublishValidationError as exc:
            raise ApiError(exc.message, exc.hint) from exc
        with self._lock:
            for acc in self.state["accounts"]:
                if acc["platform"] == spec.key and acc["alias"].lower() == alias.lower():
                    raise ApiError(
                        f"「{spec.name}」下已经有名为「{alias}」的账号。",
                        "同一平台下别名必须唯一；不同平台可以使用相同别名。",
                    )
            acc_id = new_id("acc")
            # sau_account is stable across alias renames so the cookie file keeps working.
            suffix = acc_id.rsplit("_", 1)[-1][:4]
            acc = {
                "id": acc_id,
                "platform": spec.key,
                "alias": alias,
                "sau_account": f"{alias}-{suffix}",
                "status": "unknown",
                "status_message": "尚未登录，请点击「扫码登录」。",
                "last_checked": None,
                "checking": False,
                "created_at": iso(self.now()),
            }
            self.state["accounts"].append(acc)
            self._save_locked()
            return self._account_public(acc)

    def rename_account(self, account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError("账号参数格式不正确。")
        with self._lock:
            acc = self._account_locked(account_id)
            alias_raw = str(payload.get("alias") or "")
            try:
                alias = platforms.validate_alias(acc["platform"], alias_raw)
            except PublishValidationError as exc:
                raise ApiError(exc.message, exc.hint) from exc
            for other in self.state["accounts"]:
                if other["id"] != account_id and other["platform"] == acc["platform"] and other["alias"].lower() == alias.lower():
                    raise ApiError(
                        f"「{platforms.PLATFORMS[acc['platform']].name}」下已经有名为「{alias}」的账号。",
                        "请换一个别名。",
                    )
            acc["alias"] = alias
            self._save_locked()
            return self._account_public(acc)

    def delete_account(self, account_id: str, delete_cookie: bool = False) -> dict[str, Any]:
        with self._lock:
            acc = self._account_locked(account_id)
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            spec = platforms.PLATFORMS.get(acc["platform"])
            cookie = runtime.find_cookie_file(spec.sau, acc["sau_account"]) if spec else None
            removed_cookie = False
            if delete_cookie and cookie is not None:
                try:
                    cookie.unlink()
                    removed_cookie = True
                except OSError as exc:
                    raise ApiError(
                        "账号未删除：Cookie 文件正被占用，无法移除。",
                        f"请关闭正在使用该登录态的浏览器后重试，或手动删除：{cookie}",
                    ) from exc
            self.state["accounts"] = [a for a in self.state["accounts"] if a["id"] != account_id]
            self.state["login"].pop(account_id, None)
            self._save_locked()
            return {
                "deleted": True,
                "alias": acc["alias"],
                "cookie_file": str(cookie) if cookie else "",
                "cookie_removed": removed_cookie,
            }

    # ------------------------------------------------------------------ login / check entry points

    def _preflight_publish_browser(self, runtime: Any) -> Any:
        """Issue 08: probe the publish browser once (cached afterwards) before
        the first real browser launch, so a broken candidate falls back with a
        recorded reason and total failure becomes an actionable error.
        Issue 09: a runtime/lock mismatch (e.g. patchright upgraded while the
        staged browser revision was not, or vice versa) is intercepted here,
        before the login window opens."""
        from .publish import browser_resolver
        from .publish.sau import engine_python, resolve_browser, runtime_lock_report
        from .publish.runtime_lock import preflight_lock_mismatches

        browser = runtime.browser or {}
        if browser.get("selected") and not browser.get("pending"):
            return runtime
        resolution = resolve_browser(self.root, self.data_dir, engine_python(runtime))
        browser_resolver.apply_resolution(runtime.env, self.root, resolution, self.data_dir)
        runtime.browser = browser_resolver.resolution_summary(resolution)
        if not resolution.ok:
            raise ApiError(
                "浏览器预检失败：内置 Chromium / 系统 Chrome / 系统 Edge 都没有通过预检。",
                resolution.hint,
            )
        lock_report = runtime_lock_report(runtime, self.root)
        mismatches = preflight_lock_mismatches(lock_report)
        if mismatches:
            detail = "；".join(
                f"{check.get('name')}：期望 {check.get('expected')}，实际 {check.get('actual')}" for check in mismatches
            )
            raise ApiError(
                "发布运行时与锁文件不一致，已在登录前拦截（避免引擎与浏览器 revision 失配导致登录中途失败）。",
                f"{detail}。请恢复与 publish-runtime.lock 匹配的 patchright / 内置浏览器（重新安装 MixFleet，"
                "或按 third_party/social-auto-upload/VENDOR.md 的升级流程同时更新两者后重试）。",
            )
        return runtime

    def start_login(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            acc = self._account_locked(account_id)
            existing = self.state["login"].get(account_id)
            if isinstance(existing, dict) and existing.get("status") == "running":
                raise ApiError("该账号正在等待扫码登录。", "请先完成扫码，或点击「取消登录」后再重试。")
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            if not runtime.available:
                message, hint = runtime.missing_message()
                raise ApiError(message, hint)
            spec = platforms.PLATFORMS[acc["platform"]]
            login_state = {
                "status": "running",
                "message": f"正在启动浏览器并获取「{spec.name}」登录二维码，请稍候……",
                "hint": "",
                "started_at": iso(self.now()),
                "finished_at": None,
                "qr_found": False,
                "log_tail": [],
            }
            self.state["login"][account_id] = login_state
            acc["status_message"] = "正在扫码登录……"
            self._save_locked()
            account_public = self._account_public(acc, runtime)
            login_copy = copy.deepcopy(login_state)
        # Issue 08: run the browser preflight probe before the login window
        # opens (cached after the first run; the queued worker re-reads it).
        runtime = self._preflight_publish_browser(runtime)
        self._queue.put(("login", account_id))
        return {"account": account_public, "login": login_copy}

    def cancel_login(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            acc = self._account_locked(account_id)
            login = self.state["login"].get(account_id)
            if not isinstance(login, dict) or login.get("status") != "running":
                raise ApiError("该账号当前没有进行中的登录。")
            control = self._controls.get(f"login:{account_id}")
            if control is not None:
                control.request_stop()
                login["message"] = "正在取消登录……"
            else:
                login.update({"status": "cancelled", "message": "已取消登录。", "hint": "", "finished_at": iso(self.now())})
                if acc.get("status") == "unknown":
                    acc["status_message"] = "登录已取消，可重新点击「扫码登录」。"
            self._save_locked()
            return self._account_public(acc)

    def login_qr_path(self, account_id: str) -> Path:
        with self._lock:
            acc = self._account_locked(account_id)
            spec = platforms.PLATFORMS[acc["platform"]]
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            found = runtime.find_qr(spec.sau, acc["sau_account"])
            if found is None or not found.is_file():
                raise ApiError(
                    "登录二维码尚未生成。",
                    "浏览器启动需要几秒钟，请稍候重试；若已弹出浏览器窗口，也可以直接在窗口中扫码。",
                    status=404,
                    code="not_found",
                )
            return found

    def start_check(self, account_ids: list[str] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            if not runtime.available:
                message, hint = runtime.missing_message()
                raise ApiError(message, hint)
            if account_ids is None:
                ids = [acc["id"] for acc in self.state["accounts"]]
            else:
                ids = []
                for raw in account_ids:
                    acc = self._find(self.state["accounts"], str(raw))
                    if acc is None:
                        raise ApiError("要检测的账号不存在或已被删除。", status=404, code="not_found")
                    if acc["id"] not in ids:
                        ids.append(acc["id"])
            if not ids:
                raise ApiError("还没有可检测的账号。", "请先在账号页添加账号并扫码登录。")
            for acc in self.state["accounts"]:
                if acc["id"] in ids:
                    acc["checking"] = True
                    acc["status_message"] = "正在检测登录状态……"
            self._save_locked()
            accounts_public = [self._account_public(acc, runtime) for acc in self.state["accounts"] if acc["id"] in ids]
        self._queue.put(("check", ids))
        return accounts_public

    # ------------------------------------------------------------------ job runners

    def _run_login_job(self, account_id: str) -> None:
        with self._lock:
            acc = self._find(self.state["accounts"], account_id)
            login = self.state["login"].get(account_id)
            if acc is None or not isinstance(login, dict) or login.get("status") != "running":
                return
            runtime = resolve_sau(self.settings, self.root, self.data_dir)
            spec = platforms.PLATFORMS.get(acc["platform"])
            sau_account = acc["sau_account"]
            if spec is None or not runtime.available:
                if spec is None:
                    message, hint = "账号所属平台不受支持。", "请删除该账号后重新添加。"
                else:
                    message, hint = runtime.missing_message()
                login.update({"status": "failed", "message": message, "hint": hint, "finished_at": iso(self.now())})
                acc["status_message"] = message
                self._save_locked()
                return

        control = RunControl()
        key = f"login:{account_id}"
        with self._lock:
            self._controls[key] = control
        timeout = float(self.settings.get("login_timeout_seconds", 180))

        def on_log(line: str) -> None:
            with self._lock:
                current = self.state["login"].get(account_id)
                if not isinstance(current, dict):
                    return
                tail = current.setdefault("log_tail", [])
                tail.append(clip_text(clean_log_line(line), 300))
                if len(tail) > 40:
                    del tail[: len(tail) - 40]

        def on_qr(path: Path) -> None:
            with self._lock:
                current = self.state["login"].get(account_id)
                if not isinstance(current, dict) or current.get("status") != "running":
                    return
                current["qr_found"] = True
                current["qr_path"] = str(path)
                current["message"] = f"二维码已生成，请用「{spec.name}」App 扫码登录。"
                self._save_locked()

        result = None
        failure: tuple[str, str] | None = None
        try:
            result = runtime.run(
                platforms.login_args(spec, sau_account),
                timeout=timeout,
                control=control,
                on_log=on_log,
                qr_for=(spec.sau, sau_account),
                on_qr=on_qr,
            )
        except SauUnavailableError as exc:
            failure = (exc.message, exc.hint)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            failure = (f"启动登录流程失败：{exc}", "请查看运行窗口的报错信息，或重新安装发布底座后重试。")

        with self._lock:
            self._controls.pop(key, None)
            acc = self._find(self.state["accounts"], account_id)
            login = self.state["login"].get(account_id)
            if acc is None or not isinstance(login, dict):
                self._save_locked()
                return
            stamp = iso(self.now())
            login["finished_at"] = stamp
            if result is None:
                message, hint = failure or ("登录失败。", "请重试。")
                login.update({"status": "failed", "message": message, "hint": hint})
                if acc.get("status") == "unknown":
                    acc["status_message"] = message
            elif result.cancelled:
                login.update({"status": "cancelled", "message": "已取消登录。", "hint": ""})
                if acc.get("status") == "unknown":
                    acc["status_message"] = "登录已取消，可重新点击「扫码登录」。"
            elif result.timed_out:
                login.update(
                    {
                        "status": "failed",
                        "message": f"登录超时：{int(timeout)} 秒内没有完成扫码。",
                        "hint": "请点击「扫码登录」重试；二维码生成后请尽快用 App 扫描。",
                    }
                )
                if acc.get("status") == "unknown":
                    acc["status_message"] = "登录超时，请重新扫码。"
            elif result.ok:
                if result.qr_path:
                    login["qr_found"] = True
                    login["qr_path"] = result.qr_path
                login.update({"status": "succeeded", "message": "登录成功，登录态已保存到本机。", "hint": ""})
                acc.update({"status": "valid", "last_checked": stamp, "status_message": "扫码登录成功，登录态有效。"})
            else:
                if result.qr_path:
                    login["qr_found"] = True
                    login["qr_path"] = result.qr_path
                tail = last_meaningful_line(result.combined_output()) or f"sau 退出码 {result.returncode}"
                message, hint = login_failure_hint(result.combined_output(), tail)
                login.update({"status": "failed", "message": message, "hint": hint})
                if acc.get("status") == "unknown":
                    acc["status_message"] = f"登录未完成：{clip_text(tail, 80)}"
            self._save_locked()

    def _run_check_job(self, account_ids: list[str]) -> None:
        runtime = resolve_sau(self.settings, self.root, self.data_dir)
        key = f"check:{'__all__' if len(account_ids) > 1 else account_ids[0]}"
        control = RunControl()
        with self._lock:
            self._controls[key] = control
        try:
            for account_id in account_ids:
                if control.stop_requested:
                    break
                with self._lock:
                    acc = self._find(self.state["accounts"], account_id)
                    if acc is None:
                        continue
                    spec = platforms.PLATFORMS.get(acc["platform"])
                    sau_account = acc["sau_account"]
                if spec is None:
                    with self._lock:
                        acc = self._find(self.state["accounts"], account_id)
                        if acc is not None:
                            acc.update({"checking": False, "status": "error", "status_message": "账号所属平台不受支持。", "last_checked": iso(self.now())})
                            self._save_locked()
                    continue
                if not runtime.available:
                    with self._lock:
                        acc = self._find(self.state["accounts"], account_id)
                        if acc is not None:
                            message, _ = runtime.missing_message()
                            acc.update({"checking": False, "status": "error", "status_message": message, "last_checked": iso(self.now())})
                            self._save_locked()
                    continue
                result = None
                run_error = ""
                try:
                    result = runtime.run(platforms.check_args(spec, sau_account), timeout=120.0, control=control)
                except SauUnavailableError as exc:
                    run_error = exc.message
                except Exception as exc:  # noqa: BLE001
                    traceback.print_exc()
                    run_error = f"检测失败：{clip_text(str(exc), 100)}"
                with self._lock:
                    acc = self._find(self.state["accounts"], account_id)
                    if acc is None:
                        continue
                    acc["checking"] = False
                    acc["last_checked"] = iso(self.now())
                    if run_error:
                        acc.update({"status": "error", "status_message": run_error})
                    elif result is None:
                        acc.update({"status": "error", "status_message": "未检测到发布底座 sau。"})
                    elif result.cancelled:
                        acc["status_message"] = "检测已取消，登录状态未更新。"
                    elif result.timed_out:
                        acc.update({"status": "error", "status_message": "检测超时，请稍后重试。"})
                    else:
                        lines = [ln.strip().lower() for ln in result.stdout.splitlines() if ln.strip()]
                        last_out = lines[-1] if lines else ""
                        if result.ok and last_out != "invalid":
                            acc.update({"status": "valid", "status_message": "登录状态有效。"})
                        elif last_out == "invalid":
                            acc.update({"status": "expired", "status_message": "登录已过期，请重新扫码登录。"})
                        else:
                            tail = last_meaningful_line(result.combined_output()) or f"sau 退出码 {result.returncode}"
                            acc.update({"status": "error", "status_message": f"检测失败：{clip_text(tail, 120)}"})
                    self._save_locked()
        finally:
            with self._lock:
                for account_id in account_ids:
                    acc = self._find(self.state["accounts"], account_id)
                    if acc is not None and acc.get("checking"):
                        acc["checking"] = False
                self._controls.pop(key, None)
                self._save_locked()
