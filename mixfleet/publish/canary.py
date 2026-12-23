"""Five-platform login-page canary (issue 09).

A canary run checks the five platform login pages with the *currently selected*
publish browser: page loads, the engine's login marker appears, and the QR
element renders — exactly the checks that break when a platform redesigns its
login flow. It is a compatibility matrix restricted to one browser (the one the
resolver selected), so failures point at the affected platform + page rather
than at browser candidates.

Platform-neutral: browser launches are injected via ``cell_runner`` (the
desktop wrapper passes the subprocess payload runner).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import compat_matrix

CellRunner = Callable[[dict[str, Any]], dict[str, Any]]

CANARY_SCHEMA_VERSION = 1


@dataclass
class CanaryReport:
    ok: bool
    results: list[dict[str, Any]] = field(default_factory=list)
    browser_key: str = ""
    started_at: str = ""
    duration_ms: int = 0
    degraded: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": CANARY_SCHEMA_VERSION,
            "ok": self.ok,
            "degraded": self.degraded,
            "browser_key": self.browser_key,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "results": self.results,
        }

    @property
    def failed_platforms(self) -> list[dict[str, str]]:
        return [
            {"platform": item["platform"], "name": item["name"], "page": item["page"], "reason": item["reason"]}
            for item in self.results
            if not item["ok"]
        ]


def run_canary(
    candidate: dict[str, Any],
    cell_runner: CellRunner,
    *,
    platforms: list[str] | None = None,
    cookie_states: dict[str, str] | None = None,
    timeout_ms: int = 45000,
) -> CanaryReport:
    """Run the login-page canary for one browser candidate across platforms."""
    keys = list(platforms or compat_matrix.PLATFORM_ORDER)
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    t0 = time.perf_counter()
    cells = compat_matrix.matrix_cells([candidate], platforms=keys, cookie_states=cookie_states, timeout_ms=timeout_ms)
    browser_key = str(candidate.get("browser_key") or candidate.get("key", ""))
    degraded = False
    results: list[dict[str, Any]] = []
    for cell in cells:
        plan = compat_matrix.PLATFORM_LOGIN_PLAN[cell.platform]
        entry: dict[str, Any] = {
            "platform": cell.platform,
            "name": plan["name"],
            "page": plan["login_url"],
            "ok": False,
            "qr_ms": None,
            "reason": "",
            "cookie_reuse": "",
        }
        cell_started = time.perf_counter()
        try:
            outcome = cell_runner(cell.payload())
        except Exception as exc:
            outcome = {"ok": False, "reason": f"cell-runner-error: {exc}", "runner_error": True}
        entry["duration_ms"] = int((time.perf_counter() - cell_started) * 1000)
        if not isinstance(outcome, dict):
            outcome = {"ok": False, "reason": "cell-runner returned nothing", "runner_error": True}
        if outcome.get("runner_error"):
            degraded = True
            entry["reason"] = str(outcome.get("reason", "探针基础设施不可用"))
        else:
            entry["ok"] = bool(outcome.get("ok"))
            qr = outcome.get("qr_render") if isinstance(outcome.get("qr_render"), dict) else {}
            entry["qr_ms"] = qr.get("elapsed_ms") if entry["ok"] else None
            entry["reason"] = "passed" if entry["ok"] else str(outcome.get("reason", "") or "登录页或二维码检查未通过")
            reuse = outcome.get("cookie_reuse")
            if isinstance(reuse, dict):
                entry["cookie_reuse"] = str(reuse.get("status", ""))
        results.append(entry)
    ok = bool(results) and all(item["ok"] for item in results)
    return CanaryReport(
        ok=ok,
        results=results,
        browser_key=browser_key,
        started_at=started,
        duration_ms=int((time.perf_counter() - t0) * 1000),
        degraded=degraded,
    )


def render_canary_markdown(report: CanaryReport) -> str:
    lines: list[str] = []
    lines.append("# 五平台登录页 canary 报告")
    lines.append("")
    verdict = "通过" if report.ok else "失败"
    suffix = "（探针降级，结果不可信，请安装 patchright 后重试）" if report.degraded else ""
    lines.append(f"- 生成时间：{report.started_at}；浏览器：{report.browser_key}；结论：{verdict}{suffix}")
    lines.append("")
    lines.append("| 平台 | 登录页 | 结果 | 二维码耗时(ms) | Cookie 复用 | 失败原因 |")
    lines.append("|---|---|---|---|---|---|")
    for item in report.results:
        lines.append(
            "| {name} | {page} | {ok} | {qr} | {reuse} | {reason} |".format(
                name=item["name"],
                page=item["page"],
                ok="通过" if item["ok"] else "失败",
                qr=item["qr_ms"] if item["qr_ms"] is not None else "-",
                reuse=item.get("cookie_reuse") or "-",
                reason=str(item.get("reason", "") or "-").replace("|", "/")[:140],
            )
        )
    if report.failed_platforms:
        lines.append("")
        lines.append("## 受影响的平台与页面")
        lines.append("")
        for item in report.failed_platforms:
            lines.append(f"- **{item['name']}**（{item['page']}）：{item['reason']}")
        lines.append("")
        lines.append("以上平台的扫码登录/发布可能受改版影响，请对照 uploader 对应选择器更新后重跑 canary。")
    lines.append("")
    return "\n".join(lines)


def persist_canary_report(report: CanaryReport, out_dir: Path) -> dict[str, str]:
    import json

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "canary-report.json"
    md_path = out_dir / "canary-report.md"
    json_path.write_text(json.dumps(report.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_canary_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}
