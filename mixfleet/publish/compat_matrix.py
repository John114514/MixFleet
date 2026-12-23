"""Compatibility matrix core (issue 09): candidates × five platforms × real launch modes.

The matrix turns browser/platform compatibility into a continuously verifiable
report. A *cell* is one (browser candidate, platform) pair probed with the
platform's real engine launch mode (see ``PLATFORM_LOGIN_PLAN`` — launch
options mirror ``uploader/<platform>/main.py`` in the vendored sau), measuring:

- ``login_page``: the platform login page loads;
- ``qr_render``: the platform's QR login element renders, with the elapsed
  time from page load to QR visible (``qr_ms``);
- ``cookie_reuse``: with a stored ``storage_state`` cookie file, the platform
  still considers the session logged in (``status``: ok / invalid / missing).

This module is platform-neutral on purpose: browser launches happen in the
desktop payload ``mixfleet/publish/_compat_probe.py`` and are injected here via
``cell_runner``. The report is plain data (``build_report`` / ``render_markdown``)
so callers can persist it under ``<data>/compat-matrix/`` and paste it into
review docs.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# ---------------------------------------------------------------------------
# Five-platform real launch plan. Launch options mirror the vendored uploaders
# (LOCAL_CHROME_HEADLESS=False → headed; douyin adds its anti-automation args;
# tencent launches system Chrome via its own channel default; kuaishou /
# xiaohongshu / douyin go through the patchright chromium channel, which the
# browser resolver pins to the bundled rev1208 slot or the pwshim forward).
# ---------------------------------------------------------------------------

PLATFORM_LOGIN_PLAN: dict[str, dict[str, Any]] = {
    "douyin": {
        "key": "douyin",
        "name": "抖音",
        "login_url": "https://creator.douyin.com/creator-micro/content/upload",
        "login_marker": "扫码登录",
        "qr_selectors": [
            'div#animate_qrcode_container img[src^="data:image"]',
            'div[class*="animate_qrcode_container"] img[src^="data:image"]',
            'div[class*="scan_qrcode_login_content"] img[src^="data:image"]',
            'img[aria-label="二维码"]',
        ],
        "launch": {"channel": "chromium", "args": ["--no-sandbox", "--disable-blink-features=AutomationControlled"]},
        "launch_mode": "headed channel=chromium + 防自动化参数（引擎同款）",
        "cookie_check": {
            "url": "https://creator.douyin.com/creator-micro/content/upload",
            "logged_out_marker": "扫码登录",
        },
    },
    "xiaohongshu": {
        "key": "xiaohongshu",
        "name": "小红书",
        "login_url": "https://creator.xiaohongshu.com/login",
        "login_marker": "login-box",
        "qr_selectors": [
            "div[class*='login-box']",
            "img.css-wemwzq",
        ],
        "launch": {"channel": "chromium"},
        "launch_mode": "headed channel=chromium（引擎同款）",
        "cookie_check": {
            "url": "https://creator.xiaohongshu.com/publish/video",
            "logged_out_url_hint": "/login",
        },
    },
    "tencent": {
        "key": "tencent",
        "name": "视频号",
        "login_url": "https://channels.weixin.qq.com",
        "login_marker": "扫码登录",
        "qr_selectors": [
            "iframe[src*='open.weixin.qq.com/connect/qrconnect']",
            "div.login-qrcode-wrap img.qrcode",
        ],
        "launch": {"channel": "chrome"},
        "launch_mode": "headed channel=chrome（上游固定走系统 Chrome）",
        "cookie_check": {
            "url": "https://channels.weixin.qq.com/platform/post/create",
            "logged_out_url_hint": "open.weixin.qq.com/connect/qrconnect",
        },
    },
    "kuaishou": {
        "key": "kuaishou",
        "name": "快手",
        "login_url": (
            "https://passport.kuaishou.com/pc/account/login/?sid=kuaishou.web.cp.api"
            "&callback=https%3A%2F%2Fcp.kuaishou.com%2Frest%2Finfra%2Fsts%3FfollowUrl%3D"
            "https%253A%252F%252Fcp.kuaishou.com%252Farticle%252Fpublish%252Fvideo%26setRootDomain%3Dtrue"
        ),
        "login_marker": "login-form",
        "qr_selectors": [
            "main#login-form div.qr-login img[alt='qrcode']",
            "main#login-form div.qr-login img",
        ],
        "launch": {"channel": "chromium"},
        "launch_mode": "headed channel=chromium（引擎同款）",
        "cookie_check": {
            "url": "https://cp.kuaishou.com/article/publish/video",
            "logged_out_url_hint": "passport.kuaishou.com",
        },
    },
    "baijiahao": {
        "key": "baijiahao",
        "name": "百家号",
        "login_url": "https://baijiahao.baidu.com/builder/theme/bjh/login",
        "login_marker": "登录",
        "qr_selectors": [
            'img[src^="https://passport.baidu.com/v2/api/qrcode"]',
        ],
        "launch": {},
        "launch_mode": "headed patchright 默认 chromium（无 channel 回退，引擎同款）",
        "click_texts": ["登录"],
        "cookie_check": {
            "url": "https://baijiahao.baidu.com/builder/rc/home",
            "logged_out_url_hint": "login",
        },
    },
}

# Ordered platform keys (matrix column order).
PLATFORM_ORDER = ("douyin", "xiaohongshu", "tencent", "kuaishou", "baijiahao")

# Documented combos that cannot pass today, with impact + alternative path.
KNOWN_LIMITATIONS: list[dict[str, str]] = [
    {
        "combo": "视频号 × 内置 rev1208",
        "impact": "上游 tencent 上传器固定 channel=chrome 启动，默认不使用内置浏览器；预检虽然通过内置候选，视频号发布实际仍走系统 Chrome。",
        "alternative": "设置环境变量 MIXFLEET_SYSTEM_BROWSER 指向内置浏览器主程序（runtime/chromium 内置浏览器目录下），发布前预检会校验该浏览器可用。",
    },
    {
        "combo": "视频号 × 系统 Edge 回退",
        "impact": "channel=chrome 只认系统 Chrome；当系统仅剩 Edge 时，视频号启动失败（其余四平台经垫片转发可正常使用 Edge）。",
        "alternative": "安装 Google Chrome，或设置 MIXFLEET_SYSTEM_BROWSER 指向 msedge 主程序后以 executable_path 方式启动。",
    },
    {
        "combo": "百家号 × 全离线（无任何浏览器）",
        "impact": "百家号上传器无 channel 回退，仅支持 executable_path；系统无 Chrome/Edge 且内置浏览器损坏时无法启动。",
        "alternative": "重装 MixFleet 恢复内置 rev1208，或安装任一系统 Chromium 系浏览器。",
    },
    {
        "combo": "快手 × 无头登录模式",
        "impact": "上游快手登录走无头 + 终端二维码路径，与其它平台的 headed 二维码窗口不同；矩阵探针按引擎真实模式（headed channel=chromium）测登录页，终端二维码路径未覆盖。",
        "alternative": "快手登录结果以实际扫码登录（live 模式或界面扫码）为准；canary 覆盖登录页与二维码渲染。",
    },
]

MATRIX_SCHEMA_VERSION = 1


CellRunner = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class MatrixCell:
    browser_key: str
    platform: str
    executable_path: str = ""
    channel_hint: str = ""
    cookie_state: str = ""  # path to storage_state json; "" = skip cookie reuse
    timeout_ms: int = 45000

    def payload(self) -> dict[str, Any]:
        return {
            "browser_key": self.browser_key,
            "platform": self.platform,
            "executable_path": self.executable_path,
            "channel_hint": self.channel_hint,
            "cookie_state": self.cookie_state,
            "timeout_ms": self.timeout_ms,
            "plan": PLATFORM_LOGIN_PLAN[self.platform],
        }


@dataclass
class MatrixReport:
    ok: bool
    cells: list[dict[str, Any]] = field(default_factory=list)
    browsers: list[str] = field(default_factory=list)
    platforms: list[str] = field(default_factory=list)
    started_at: str = ""
    duration_ms: int = 0
    douyin_publish: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False  # probe infrastructure unavailable (e.g. dev without patchright)
    known_limitations: list[dict[str, str]] = field(default_factory=lambda: [dict(x) for x in KNOWN_LIMITATIONS])

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": MATRIX_SCHEMA_VERSION,
            "ok": self.ok,
            "degraded": self.degraded,
            "browsers": self.browsers,
            "platforms": self.platforms,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "cells": self.cells,
            "douyin_publish": self.douyin_publish,
            "known_limitations": self.known_limitations,
        }


def matrix_cells(
    candidates: list[dict[str, Any]],
    *,
    platforms: list[str] | None = None,
    cookie_states: dict[str, str] | None = None,
    timeout_ms: int = 45000,
) -> list[MatrixCell]:
    """Build the cell grid. ``candidates`` items carry key/executable_path/channel_hint;
    ``cookie_states`` maps platform → storage_state json path (cells without one
    record cookie_reuse=missing)."""
    keys = list(platforms or PLATFORM_ORDER)
    cookies = cookie_states or {}
    cells: list[MatrixCell] = []
    for cand in candidates:
        for platform in keys:
            if platform not in PLATFORM_LOGIN_PLAN:
                raise ValueError(f"unknown platform: {platform}")
            cells.append(
                MatrixCell(
                    browser_key=str(cand.get("browser_key") or cand.get("key", "")),
                    platform=platform,
                    executable_path=str(cand.get("executable_path", "")),
                    channel_hint=str(cand.get("channel_hint", "")),
                    cookie_state=str(cookies.get(platform, "")),
                    timeout_ms=timeout_ms,
                )
            )
    return cells


def run_compat_matrix(
    candidates: list[dict[str, Any]],
    cell_runner: CellRunner,
    *,
    platforms: list[str] | None = None,
    cookie_states: dict[str, str] | None = None,
    timeout_ms: int = 45000,
    douyin_publish: dict[str, Any] | None = None,
    degraded: bool = False,
) -> MatrixReport:
    """Run every cell and aggregate into a report. ``cell_runner`` receives the
    cell payload (plan included) and returns a result dict with
    ``login_page``/``qr_render``/``cookie_reuse`` sections; infrastructure
    failures (``runner_error``) mark the run degraded instead of a cell fail."""
    keys = list(platforms or PLATFORM_ORDER)
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    t0 = time.perf_counter()
    cells: list[dict[str, Any]] = []
    for cell in matrix_cells(candidates, platforms=keys, cookie_states=cookie_states, timeout_ms=timeout_ms):
        payload = cell.payload()
        result: dict[str, Any] = {"browser_key": cell.browser_key, "platform": cell.platform}
        started_cell = time.perf_counter()
        try:
            outcome = cell_runner(payload)
        except Exception as exc:
            outcome = {"ok": False, "reason": f"cell-runner-error: {exc}", "runner_error": True}
        result["duration_ms"] = int((time.perf_counter() - started_cell) * 1000)
        if not isinstance(outcome, dict):
            outcome = {"ok": False, "reason": "cell-runner returned nothing", "runner_error": True}
        result["ok"] = bool(outcome.get("ok")) and not outcome.get("runner_error")
        result["runner_error"] = bool(outcome.get("runner_error"))
        for section in ("login_page", "qr_render", "cookie_reuse", "browser_version"):
            if section in outcome:
                result[section] = outcome[section]
        qr = outcome.get("qr_render") if isinstance(outcome.get("qr_render"), dict) else {}
        result["qr_ms"] = qr.get("elapsed_ms") if result["ok"] else None
        result["reason"] = str(outcome.get("reason", "")) if not result["ok"] else "passed"
        cells.append(result)
    ok = bool(cells) and all(item["ok"] for item in cells)
    return MatrixReport(
        ok=ok,
        cells=cells,
        browsers=[str(c.get("browser_key") or c.get("key", "")) for c in candidates],
        platforms=keys,
        started_at=started,
        duration_ms=int((time.perf_counter() - t0) * 1000),
        douyin_publish=dict(douyin_publish or {}),
        degraded=degraded or all(item.get("runner_error") for item in cells) if cells else degraded,
    )


def render_markdown(report: MatrixReport) -> str:
    """Human-readable matrix report (persisted next to the JSON artifact)."""
    lines: list[str] = []
    lines.append("# 兼容性矩阵报告（issue 09）")
    lines.append("")
    lines.append(f"- 生成时间：{report.started_at}；总耗时 {report.duration_ms} ms；结论：{'通过' if report.ok else '未通过'}{'（探针降级，候选未验证）' if report.degraded else ''}")
    lines.append("")
    lines.append("| 浏览器 | 平台 | 登录页 | 二维码 | 二维码耗时(ms) | Cookie 复用 | 耗时(ms) | 失败原因 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for cell in report.cells:
        login = cell.get("login_page") or {}
        qr = cell.get("qr_render") or {}
        reuse = cell.get("cookie_reuse") or {}
        reuse_status = str(reuse.get("status", "missing")) if reuse else "missing"
        lines.append(
            "| {browser} | {platform} | {login} | {qr} | {qr_ms} | {reuse} | {dur} | {reason} |".format(
                browser=cell.get("browser_key", ""),
                platform=cell.get("platform", ""),
                login="通过" if login.get("ok") else "失败",
                qr="渲染" if qr.get("ok") else "未渲染",
                qr_ms=cell.get("qr_ms") if cell.get("qr_ms") is not None else "-",
                reuse=reuse_status,
                dur=cell.get("duration_ms", 0),
                reason=str(cell.get("reason", "") or "-").replace("|", "/").replace("\n", " ")[:120],
            )
        )
    if report.douyin_publish:
        lines.append("")
        lines.append("## 抖音真实发布记录")
        lines.append("")
        pub = report.douyin_publish
        lines.append(f"- 结果：{pub.get('status', 'unknown')}")
        for key in ("account", "video", "title", "detail", "duration_s"):
            if pub.get(key):
                lines.append(f"- {key}: {pub[key]}")
    lines.append("")
    lines.append("## 已知不可解决组合与替代路径")
    lines.append("")
    for item in report.known_limitations:
        lines.append(f"- **{item.get('combo', '')}**：{item.get('impact', '')} 替代路径：{item.get('alternative', '')}")
    lines.append("")
    return "\n".join(lines)


def persist_report(report: MatrixReport, out_dir: Path) -> dict[str, str]:
    """Write report.json + report.md under ``out_dir``; returns the paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    json_path.write_text(json.dumps(report.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}
