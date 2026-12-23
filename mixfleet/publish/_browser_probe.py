"""Browser preflight probe (issue 08) — runs INSIDE the publish engine's Python.

Invoked by ``mixfleet/publish/sau.make_probe_runner`` with one JSON argument
(the candidate: ``executable_path`` for the bundled browser, ``channel`` for
system Chrome/Edge). Checks, in order:

- ``handshake``: patchright can actually launch the candidate (Playwright
  handshake over the CDP pipe);
- ``browser_version``: the binary reports a version (recorded for diagnostics);
- ``fingerprints``: automation tells on a real page context —
  ``navigator.webdriver`` must not be exposed, ``navigator.plugins`` must not
  be empty, and the UA must parse as a Chromium browser;
- ``login_page`` + ``qr_render`` (deep probe, only when online): load the
  douyin creator login flow the way the engine does and wait for the
  "扫码登录" card and the QR element the engine itself waits for
  (same selectors as ``uploader/douyin_uploader/main.py``).

The probe launches headed (the engine's real launch mode,
``LOCAL_CHROME_HEADLESS=False``) so fingerprints are truthful; the window is
brief and only appears on the first resolution (or when the cache is
invalidated). Output: a single JSON line on stdout.

This module is desktop-specific (imports patchright, touches the network) and
is only ever executed as a subprocess script; it is not imported by shared
code.
"""
from __future__ import annotations

import json
import socket
import sys

PROBE_URL = "https://creator.douyin.com/creator-micro/content/upload"
# Same selectors the engine's douyin login flow waits for.
QR_SELECTORS = [
    'div#animate_qrcode_container img[src^="data:image"]',
    'div[class*="animate_qrcode_container"] img[src^="data:image"]',
    'div[class*="scan_qrcode_login_content"] img[src^="data:image"]',
    'img[aria-label="二维码"]',
]
LOGIN_CARD_TEXT = "扫码登录"


def parse_args(argv: list[str]) -> dict:
    try:
        data = json.loads(argv[1] if len(argv) > 1 else "{}")
    except (IndexError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "executable_path": str(data.get("executable_path", "") or ""),
        "channel": str(data.get("channel", "") or ""),
        "deep": bool(data.get("deep", True)),
        "deep_timeout_ms": int(data.get("deep_timeout_ms", 45000)),
    }


def online(timeout: float = 3.0) -> bool:
    try:
        sock = socket.create_connection(("creator.douyin.com", 443), timeout=timeout)
        sock.close()
        return True
    except OSError:
        return False


def check_fingerprints(page) -> dict:
    stats = page.evaluate(
        """() => ({
            webdriver: navigator.webdriver,
            plugins: navigator.plugins ? navigator.plugins.length : -1,
            ua: navigator.userAgent,
            languages: (navigator.languages || []).length,
        })"""
    )
    ua = str(stats.get("ua", ""))
    webdriver_exposed = stats.get("webdriver") is True
    plugins_empty = stats.get("plugins", -1) == 0
    looks_like_chromium = "Chrome/" in ua or "Chromium" in ua
    ok = (not webdriver_exposed) and (not plugins_empty) and looks_like_chromium
    detail = {
        "ok": ok,
        "webdriver": bool(webdriver_exposed),
        "plugins": stats.get("plugins"),
        "ua": ua[:180],
    }
    if not ok:
        if webdriver_exposed:
            detail["why"] = "navigator.webdriver 被暴露（自动化特征泄漏）"
        elif plugins_empty:
            detail["why"] = "navigator.plugins 为空（自动化特征）"
        elif not looks_like_chromium:
            detail["why"] = "UA 不是 Chromium 内核"
    return detail


def deep_probe(context, timeout_ms: int) -> dict:
    result: dict = {"ok": False, "login_page": {"ok": False, "value": ""}, "qr_render": {"ok": False, "value": ""}}
    page = context.new_page()
    try:
        page.goto(PROBE_URL, wait_until="domcontentloaded", timeout=timeout_ms)
        page.get_by_text(LOGIN_CARD_TEXT, exact=True).first.wait_for(state="attached", timeout=30000)
        result["login_page"] = {"ok": True, "value": page.url[:160]}
        qr_hit = ""
        for selector in QR_SELECTORS:
            try:
                element = page.locator(selector).first
                element.wait_for(state="attached", timeout=10000)
                if element.get_attribute("src"):
                    qr_hit = selector
                    break
            except Exception:
                continue
        if qr_hit:
            result["qr_render"] = {"ok": True, "value": qr_hit}
        else:
            result["qr_render"] = {"ok": False, "value": "未捕获到二维码元素", "why": "登录卡出现但二维码未渲染（可能被自动化检测拦截）"}
    except Exception as exc:
        result["login_page"] = {"ok": False, "value": str(exc)[:180], "why": "登录页加载或登录卡等待失败"}
    finally:
        try:
            page.close()
        except Exception:
            pass
    return result


def run_probe(options: dict) -> dict:
    checks: dict[str, dict] = {}
    try:
        from patchright.sync_api import sync_playwright
    except Exception as exc:
        return {"ok": False, "reason": f"patchright-missing: {exc}", "runner_error": True, "checks": checks}

    with sync_playwright() as pw:
        launch_options: dict = {"headless": False}
        if options["executable_path"]:
            launch_options["executable_path"] = options["executable_path"]
        if options["channel"]:
            launch_options["channel"] = options["channel"]
        try:
            browser = pw.chromium.launch(**launch_options)
        except Exception as exc:
            return {"ok": False, "reason": f"launch-failed: {exc}", "checks": checks}

        try:
            checks["handshake"] = {"ok": True, "value": "playwright-handshake"}
            version = browser.version
            checks["browser_version"] = {"ok": bool(version), "value": version}
            context = browser.new_context()
            try:
                page = context.new_page()
                page.goto("about:blank")
                checks["fingerprints"] = check_fingerprints(page)
                page.close()
            finally:
                context.close()
            if options["deep"]:
                if online():
                    checks.update(deep_probe(browser.new_context(), options["deep_timeout_ms"]))
                else:
                    checks["login_page"] = {"ok": True, "value": "offline-skipped"}
                    checks["qr_render"] = {"ok": True, "value": "offline-skipped"}
            else:
                checks["login_page"] = {"ok": True, "value": "deep-disabled"}
                checks["qr_render"] = {"ok": True, "value": "deep-disabled"}
        finally:
            try:
                browser.close()
            except Exception:
                pass

    ok = all(checks.get(name, {}).get("ok") for name in ("handshake", "browser_version", "fingerprints", "login_page", "qr_render"))
    reason = ""
    if not ok:
        failed = [name for name in ("handshake", "browser_version", "fingerprints", "login_page", "qr_render") if not checks.get(name, {}).get("ok")]
        reason = "failed: " + ", ".join(failed)
        for name in failed:
            why = checks[name].get("why")
            if why:
                reason = f"failed: {why}"
                break
    return {"ok": ok, "reason": reason, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    options = parse_args(argv)
    try:
        result = run_probe(options)
    except Exception as exc:  # unexpected — report as runner error, not candidate failure
        result = {"ok": False, "reason": f"probe-crash: {exc}", "runner_error": True, "checks": {}}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
