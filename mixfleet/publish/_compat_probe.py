"""Compatibility-matrix / canary probe payload (issue 09) — runs INSIDE the publish engine's Python.

Invoked by ``mixfleet/publish/sau.make_compat_probe_runner`` with one JSON
argument (the cell payload built by ``mixfleet/publish/compat_matrix.py``).
Per (browser candidate, platform) it launches patchright the way the engine
really launches that platform (per-platform channel/args from the plan, headed,
env carries PLAYWRIGHT_BROWSERS_PATH / MIXFLEET_SAU_BROWSER so the bundled
rev1208 slot or the pwshim forward is used), then:

- loads the platform login page (plan ``login_url``), waits for the login
  marker the engine itself waits for (``login_marker``), and tries the
  platform's QR selectors (plan ``qr_selectors``); records the elapsed time
  from page load start until the QR element renders;
- light fingerprint check (``navigator.webdriver`` must not be exposed);
- when ``cookie_state`` points at a stored storage_state json, additionally
  performs the cookie-reuse check headless with that storage state and
  reports ok / invalid / missing.

Output: a single JSON line on stdout. Never raises — every failure becomes a
``reason``; infrastructure problems (patchright missing) are reported with
``runner_error: true`` so the matrix run is marked degraded rather than a
plain cell failure.

This module is desktop-specific (imports patchright, touches the network) and
is only ever executed as a subprocess script; it is not imported by shared code.
"""
from __future__ import annotations

import json
import sys
import time


def parse_args(argv: list[str]) -> dict:
    try:
        data = json.loads(argv[1] if len(argv) > 1 else "{}")
    except (IndexError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "browser_key": str(data.get("browser_key", "") or ""),
        "platform": str(data.get("platform", "") or ""),
        "executable_path": str(data.get("executable_path", "") or ""),
        "channel_hint": str(data.get("channel_hint", "") or ""),
        "cookie_state": str(data.get("cookie_state", "") or ""),
        "timeout_ms": int(data.get("timeout_ms", 45000)),
        "plan": data.get("plan") if isinstance(data.get("plan"), dict) else {},
    }


def check_webdriver(page) -> dict:
    try:
        exposed = page.evaluate("() => navigator.webdriver === true")
    except Exception:
        exposed = None
    return {"ok": exposed is not True, "webdriver": bool(exposed)}


def _find_qr(page, selectors: list[str]) -> tuple[bool, str, float]:
    """Wait for the first QR selector that renders with content; returns (hit, selector, elapsed_ms)."""
    started = time.perf_counter()
    for selector in selectors:
        try:
            element = page.locator(selector).first
            element.wait_for(state="attached", timeout=10000)
            src = ""
            try:
                src = element.get_attribute("src") or ""
            except Exception:
                src = ""
            if src or selector.startswith("iframe"):
                return True, selector, (time.perf_counter() - started) * 1000
        except Exception:
            continue
    return False, "", (time.perf_counter() - started) * 1000


def _open_xhs_qr_panel(page, timeout_ms: int) -> str:
    """Mirror uploader/xiaohongshu_uploader/main.py: wait for the login box,
    switch to the 扫一扫 panel, then locate the QR image."""
    login_box = page.locator("div[class*='login-box']").first
    login_box.wait_for(state="visible", timeout=min(30000, timeout_ms))
    scan_text = login_box.locator("div:has-text('扫一扫')").first
    try:
        if scan_text.count():
            pass
        else:
            switch_img = login_box.locator("img.css-wemwzq").first
            switch_img.wait_for(state="visible", timeout=10000)
            switch_img.click()
    except Exception:
        pass
    container = page.locator(".login-box-container")
    container.get_by_text("APP扫一扫登录").filter(visible=True).first.wait_for(state="attached", timeout=15000)
    qr = container.get_by_text("APP扫一扫登录").filter(visible=True).locator("xpath=..//following-sibling::div//img").nth(0)
    qr.wait_for(state="attached", timeout=10000)
    src = qr.get_attribute("src") or ""
    return src[:60]


def login_page_probe(pw, options: dict) -> dict:
    plan = options["plan"]
    platform = options["platform"]
    result: dict = {
        "login_page": {"ok": False, "value": ""},
        "qr_render": {"ok": False, "value": ""},
        "reason": "",
    }
    launch_options: dict = {"headless": False}
    if options["executable_path"]:
        launch_options["executable_path"] = options["executable_path"]
    for key, value in (plan.get("launch") or {}).items():
        launch_options[key] = value
    try:
        browser = pw.chromium.launch(**launch_options)
    except Exception as exc:
        result["reason"] = f"launch-failed: {exc}"
        return result
    try:
        result["browser_version"] = {"ok": bool(browser.version), "value": browser.version}
        context = browser.new_context()
        page = context.new_page()
        goto_started = time.perf_counter()
        try:
            page.goto(plan.get("login_url", ""), wait_until="domcontentloaded", timeout=options["timeout_ms"])
        except Exception as exc:
            result["reason"] = f"login-page-load-failed: {exc}"
            return result
        load_ms = int((time.perf_counter() - goto_started) * 1000)
        # Login marker the engine itself waits for.
        marker = str(plan.get("login_marker", "") or "")
        marker_hit = True
        if marker and platform == "douyin":
            try:
                page.get_by_text(marker, exact=True).first.wait_for(state="attached", timeout=30000)
            except Exception as exc:
                marker_hit = False
                result["reason"] = f"登录卡未出现：{exc}"
        elif marker and platform == "kuaishou":
            try:
                page.locator("main#login-form").first.wait_for(state="attached", timeout=30000)
            except Exception as exc:
                marker_hit = False
                result["reason"] = f"登录表单未出现：{exc}"
        if not marker_hit:
            result["login_page"] = {"ok": False, "value": page.url[:160]}
            return result
        result["login_page"] = {"ok": True, "value": page.url[:160], "elapsed_ms": load_ms}
        result["fingerprints"] = check_webdriver(page)
        # QR render.
        if platform == "xiaohongshu":
            try:
                src = _open_xhs_qr_panel(page, options["timeout_ms"])
                result["qr_render"] = {"ok": bool(src), "value": "xhs-scan-panel-img" if src else "二维码图片无 src"}
            except Exception as exc:
                result["qr_render"] = {"ok": False, "value": "未捕获到二维码元素", "why": str(exc)[:160]}
        else:
            for text in plan.get("click_texts") or []:
                try:
                    page.get_by_text(text, exact=True).first.click(timeout=5000)
                except Exception:
                    continue
            hit, selector, elapsed = _find_qr(page, plan.get("qr_selectors") or [])
            result["qr_render"] = (
                {"ok": True, "value": selector, "elapsed_ms": int(elapsed)}
                if hit
                else {"ok": False, "value": "未捕获到二维码元素", "why": "登录卡出现但二维码未渲染（可能被自动化检测拦截或页面改版）"}
            )
        return result
    finally:
        try:
            browser.close()
        except Exception:
            pass


def cookie_reuse_probe(pw, options: dict) -> dict:
    plan = options["plan"]
    check = plan.get("cookie_check") or {}
    state_path = options["cookie_state"]
    section: dict = {"status": "missing", "ok": False, "detail": ""}
    import os

    if not state_path or not os.path.isfile(state_path):
        section["detail"] = "无已存储的登录态，跳过 cookie 复用检查"
        return {"cookie_reuse": section}
    launch_options: dict = {"headless": True, "storage_state": state_path}
    if options["executable_path"]:
        launch_options["executable_path"] = options["executable_path"]
    for key, value in (plan.get("launch") or {}).items():
        # Cookie checks mirror the uploaders' cookie_auth: they run headless and
        # keep the same channel/executable choice as the login flow.
        if key != "args":
            launch_options[key] = value
    try:
        browser = pw.chromium.launch(**launch_options)
    except Exception as exc:
        section["status"] = "launch-failed"
        section["detail"] = str(exc)[:160]
        return {"cookie_reuse": section}
    try:
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(check.get("url", ""), wait_until="domcontentloaded", timeout=options["timeout_ms"])
        except Exception as exc:
            section["status"] = "error"
            section["detail"] = str(exc)[:160]
            return {"cookie_reuse": section}
        url_hint = str(check.get("logged_out_url_hint", "") or "")
        frames_text = " ".join(frame.url for frame in page.frames)
        if url_hint and (url_hint in page.url or url_hint in frames_text):
            section["status"] = "invalid"
            section["detail"] = f"cookie 已失效（出现登录页/扫码框）：{page.url[:120]}"
            return {"cookie_reuse": section}
        marker = str(plan.get("login_marker", "") or "")
        if marker and plan.get("login_marker") == "扫码登录":
            try:
                if page.get_by_text(marker, exact=True).first.count():
                    section["status"] = "invalid"
                    section["detail"] = "cookie 已失效（出现扫码登录卡片）"
                    return {"cookie_reuse": section}
            except Exception:
                pass
        section["status"] = "ok"
        section["ok"] = True
        section["detail"] = page.url[:160]
        return {"cookie_reuse": section}
    finally:
        try:
            browser.close()
        except Exception:
            pass


def run_probe(options: dict) -> dict:
    plan = options.get("plan") or {}
    if not plan:
        return {"ok": False, "reason": "missing platform plan", "runner_error": True}
    try:
        from patchright.sync_api import sync_playwright
    except Exception as exc:
        return {"ok": False, "reason": f"patchright-missing: {exc}", "runner_error": True}

    outcome: dict = {}
    with sync_playwright() as pw:
        outcome.update(login_page_probe(pw, options))
        if options.get("cookie_state"):
            outcome.update(cookie_reuse_probe(pw, options))
    ok = bool(outcome.get("login_page", {}).get("ok")) and bool(outcome.get("qr_render", {}).get("ok"))
    outcome["ok"] = ok
    if not ok and not outcome.get("reason"):
        failed = [name for name in ("login_page", "qr_render") if not outcome.get(name, {}).get("ok")]
        outcome["reason"] = "failed: " + ", ".join(failed)
    return outcome


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    options = parse_args(argv)
    try:
        result = run_probe(options)
    except Exception as exc:  # unexpected — report as runner error, not candidate failure
        result = {"ok": False, "reason": f"probe-crash: {exc}", "runner_error": True}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
