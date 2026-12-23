"""Publish browser resolver (issue 08): pick the browser the publish engine uses.

Candidate order (defaults decided for issue 08):

1. ``bundled-rev1208`` — the Chromium pinned by ``publish-runtime.lock``
   (``runtime/chromium/chromium-1208/chrome-win64/``, real browser only: a
   pwshim stand-in does not count);
2. ``chrome`` — system Google Chrome;
3. ``msedge`` — system Microsoft Edge.

Each candidate is probed with the engine's real launch path (patchright,
``executable_path`` for bundled / system channel for the others): Playwright
handshake, browser version, automation fingerprints (``navigator.webdriver``,
UA, plugins), and — when the machine is online — a deep probe that loads the
douyin login page and checks the QR code element renders. The first candidate
that passes is selected; failures and reasons are recorded to
``<data>/browser-resolution.json`` (cache) and ``<data>/browser-resolution.log``
(diagnostics). Removing/renaming the bundled directory invalidates the cache
and falls back to the next candidate; when every candidate fails the caller
gets an actionable hint instead of a silent failure.

Platform-neutral on purpose: subprocess calls and registry/filesystem discovery
of system browsers are injected (``probe_runner`` / ``system_browser_finder``
provided by the desktop wrapper ``mixfleet/publish/sau.py`` /
``mixfleet/adapters/desktop.py``).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

RESOLUTION_SCHEMA_VERSION = 1
CACHE_FILENAME = "browser-resolution.json"
LOG_FILENAME = "browser-resolution.log"
SHIM_LAYOUT = "runtime/chromium/chromium-1208/chrome-win64/chrome.exe"
SHIM_SOURCE = "runtime/pwshim/pwshim.exe"
BUNDLED_LAYOUT = "runtime/chromium/chromium-1208/chrome-win64"
BROWSER_DIR = "runtime/chromium"
# Playwright's install-completion marker written next to (not inside) the
# chrome-win64 layout; a browser dir without it is a torn/partial install.
INSTALLATION_MARKER = "INSTALLATION_COMPLETE"

CANDIDATE_ORDER = ("bundled-rev1208", "chrome", "msedge")

# Mandatory probe checks; deep checks (login page + QR render) are recorded but
# skipped gracefully when the machine is offline.
MANDATORY_CHECKS = ("handshake", "browser_version", "fingerprints")

ProbeRunner = Callable[[dict[str, Any]], dict[str, Any]]
SystemBrowserFinder = Callable[[], list[dict[str, Any]]]

ALL_FAILED_HINT = (
    "所有浏览器候选都不可用，无法扫码登录或发布。可尝试："
    "① 重新安装 MixFleet（恢复内置浏览器）；"
    "② 安装 Google Chrome 或 Microsoft Edge 后点「重新检测」；"
    "③ 使用仅系统浏览器模式构建的安装包。详细原因见 browser-resolution.log。"
)


@dataclass
class Candidate:
    key: str
    label: str
    kind: str  # "bundled" | "system"
    executable_path: str = ""
    channel: str = ""  # patchright channel for system candidates
    browser_layout: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "executable_path": self.executable_path,
            "channel": self.channel,
        }


@dataclass
class Resolution:
    ok: bool
    selected: str = ""
    unverified: bool = False
    candidates: list[dict[str, Any]] = field(default_factory=list)
    hint: str = ""
    duration_ms: int = 0
    cached: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "selected": self.selected,
            "unverified": self.unverified,
            "candidates": self.candidates,
            "hint": self.hint,
            "duration_ms": self.duration_ms,
            "cached": self.cached,
        }


def _log(data_dir: Path, message: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with (data_dir / LOG_FILENAME).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def bundled_installation_complete(root: Path) -> bool:
    """The bundled slot counts as a real browser only when the Playwright
    install marker is present as well (guards torn/partial installs)."""
    root = Path(root)
    revision_dir = root / BUNDLED_LAYOUT
    revision_dir = revision_dir.parent if revision_dir.name == "chrome-win64" else revision_dir
    return (revision_dir / INSTALLATION_MARKER).is_file()


def default_candidates(root: Path, finder: SystemBrowserFinder | None = None) -> list[Candidate]:
    """Build the candidate list: bundled rev1208 (real browser) → system Chrome → Edge."""
    root = Path(root)
    out: list[Candidate] = []
    bundled_exe = root / BUNDLED_LAYOUT / "chrome.exe"
    is_real_browser = (root / BUNDLED_LAYOUT / "chrome.dll").is_file() and bundled_installation_complete(root)
    if bundled_exe.is_file() and is_real_browser:
        out.append(
            Candidate(
                key="bundled-rev1208",
                label="内置 Chromium (rev1208)",
                kind="bundled",
                executable_path=str(bundled_exe),
                browser_layout=str(root / BROWSER_DIR),
            )
        )
    for found in (finder or (lambda: []))():
        key = str(found.get("key", "")).strip()
        if key not in ("chrome", "msedge"):
            continue
        out.append(
            Candidate(
                key=key,
                label=str(found.get("label") or ("系统 Google Chrome" if key == "chrome" else "系统 Microsoft Edge")),
                kind="system",
                executable_path=str(found.get("path", "")),
                channel="chrome" if key == "chrome" else "msedge",
            )
        )
    return out


def _cache_path(data_dir: Path) -> Path:
    return Path(data_dir) / CACHE_FILENAME


def load_cached(data_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(_cache_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("schema_version") == RESOLUTION_SCHEMA_VERSION else None


def cache_valid(cached: dict[str, Any], root: Path, candidates: list[Candidate], lock: dict[str, Any] | None) -> bool:
    """The cached selection stays valid only while its candidate still exists
    and the lock's browser baseline is unchanged."""
    if not cached.get("ok") or not cached.get("selected"):
        return False
    lock_browser = (lock or {}).get("browser") or {}
    if cached.get("browser_fingerprint") != {
        "revision": str(lock_browser.get("revision", "")),
        "version": str(lock_browser.get("version", "")),
        "mode": str(lock_browser.get("default_mode", "")),
    }:
        return False
    key = str(cached.get("selected"))
    if key == "bundled-rev1208":
        root = Path(root)
        if not (
            (root / BUNDLED_LAYOUT / "chrome.exe").is_file()
            and (root / BUNDLED_LAYOUT / "chrome.dll").is_file()
            and bundled_installation_complete(root)
        ):
            return False
        return True
    for candidate in candidates:
        if candidate.key == key:
            return bool(candidate.executable_path) and Path(candidate.executable_path).is_file()
    return False


def peek(root: Path | str, data_dir: Path | str, *, candidates: list[Candidate], lock: dict[str, Any] | None = None) -> Resolution | None:
    """Cache-only resolution (no probing). Returns None when there is no valid
    cache — callers then either probe (recheck / before first login) or run
    with the default bundled layout and a pending summary."""
    root = Path(root)
    cached = load_cached(Path(data_dir))
    if cached and cache_valid(cached, root, candidates, lock):
        return Resolution(
            ok=True,
            selected=str(cached.get("selected")),
            unverified=bool(cached.get("unverified")),
            candidates=list(cached.get("candidates") or []),
            cached=True,
        )
    return None


def pending_summary(hint: str = "") -> dict[str, Any]:
    """Summary shape for "not probed yet" (peek miss)."""
    return {
        "ok": False,
        "selected": "",
        "unverified": False,
        "pending": True,
        "cached": False,
        "duration_ms": 0,
        "hint": hint or "浏览器尚未预检：首次扫码登录或点击「重新检测工具」时自动执行。",
        "candidates": [],
    }


def resolve(
    root: Path | str,
    data_dir: Path | str,
    *,
    candidates: list[Candidate],
    probe_runner: ProbeRunner,
    lock: dict[str, Any] | None = None,
    force: bool = False,
) -> Resolution:
    """Probe candidates in order, select the first passing one, cache + log."""
    root = Path(root)
    data_dir = Path(data_dir)
    t0 = time.perf_counter()
    cached = None if force else load_cached(data_dir)
    if cached and cache_valid(cached, root, candidates, lock):
        resolution = Resolution(
            ok=True,
            selected=str(cached.get("selected")),
            unverified=bool(cached.get("unverified")),
            candidates=list(cached.get("candidates") or []),
            duration_ms=0,
            cached=True,
        )
        return resolution

    lock_browser = (lock or {}).get("browser") or {}
    fingerprint = {
        "revision": str(lock_browser.get("revision", "")),
        "version": str(lock_browser.get("version", "")),
        "mode": str(lock_browser.get("default_mode", "")),
    }
    results: list[dict[str, Any]] = []
    runner_errors = 0
    selected: Candidate | None = None
    unverified = False
    for candidate in candidates:
        result: dict[str, Any] = {"key": candidate.key, "kind": candidate.kind, "ok": False, "checks": {}, "reason": ""}
        started = time.perf_counter()
        try:
            payload = probe_runner(candidate.to_json())
        except Exception as exc:  # probe runner itself failed (interpreter/env problem)
            payload = {"ok": False, "reason": f"probe-runner-error: {exc}", "runner_error": True}
        result["duration_ms"] = int((time.perf_counter() - started) * 1000)
        checks = payload.get("checks") if isinstance(payload, dict) else None
        result["checks"] = checks if isinstance(checks, dict) else {}
        reason = str(payload.get("reason", "")) if isinstance(payload, dict) else "probe-runner returned nothing"
        missing = [name for name in MANDATORY_CHECKS if not result["checks"].get(name, {}).get("ok")]
        if isinstance(payload, dict) and payload.get("runner_error"):
            runner_errors += 1
            result["reason"] = reason
            results.append(result)
            continue
        if payload.get("ok") and not missing:
            result["ok"] = True
            result["browser_version"] = str(result["checks"].get("browser_version", {}).get("value", ""))
            result["reason"] = "passed"
            results.append(result)
            selected = candidate
            break
        result["reason"] = reason or (f"failed checks: {', '.join(missing)}" if missing else "probe reported failure")
        results.append(result)

    duration_ms = int((time.perf_counter() - t0) * 1000)
    if selected is None and runner_errors and runner_errors == len(candidates):
        # The probe infrastructure itself is unavailable (e.g. patchright not
        # installed in the dev interpreter). Nothing we can verify — pick the
        # first candidate unverified so the engine still runs, and say so.
        if candidates:
            selected = candidates[0]
            unverified = True
            if results:
                # Annotate the first candidate in place instead of inserting a
                # duplicate summary entry.
                results[0].update({
                    "unverified": True,
                    "reason": "探针不可用（patchright 未安装于当前解释器），候选未验证",
                })
            else:
                results.append({"key": selected.key, "kind": selected.kind, "ok": False, "unverified": True, "checks": {}, "reason": "探针不可用（patchright 未安装于当前解释器），候选未验证", "duration_ms": 0})

    resolution = Resolution(
        ok=selected is not None,
        selected=selected.key if selected else "",
        unverified=unverified,
        candidates=results,
        duration_ms=duration_ms,
    )
    if selected is None:
        resolution.hint = ALL_FAILED_HINT
    _log(data_dir, "browser resolution: selected=%s unverified=%s duration_ms=%d candidates=%s" % (
        resolution.selected or "none",
        resolution.unverified,
        resolution.duration_ms,
        json.dumps([{k: v for k, v in r.items() if k in ("key", "ok", "reason", "duration_ms")} for r in results], ensure_ascii=False),
    ))
    cache = {
        "schema_version": RESOLUTION_SCHEMA_VERSION,
        "selected": resolution.selected,
        "unverified": resolution.unverified,
        "ok": resolution.ok,
        "candidates": results,
        "browser_fingerprint": fingerprint,
        "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "duration_ms": resolution.duration_ms,
    }
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        _cache_path(data_dir).write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return resolution


def ensure_shim_for_system(root: Path) -> str:
    """Materialize the pwshim at the patchright chromium layout so a system
    candidate can be launched through channel="chromium". Returns "" on success,
    otherwise a failure reason. Writing may fail on admin installs — callers
    record the reason and treat the candidate as unusable."""
    root = Path(root)
    target = root / SHIM_LAYOUT
    source = root / SHIM_SOURCE
    try:
        if target.is_file():
            if (target.parent / "chrome.dll").is_file():
                # A real (but probe-failed) bundled browser occupies the slot;
                # overwriting it is not something we do silently.
                return "内置浏览器文件占据 chromium-1208 槽位但未通过预检：请重新安装，或删除 runtime/chromium/chromium-1208 后重试"
            return ""
        if not source.is_file():
            return "缺少运行时浏览器转发垫片（runtime/pwshim/pwshim.exe），无法回退到系统浏览器"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        (target.parent / ".mixfleet-shim").write_text(
            "Created by the browser resolver: system-browser fallback shim (was bundled build or bundled browser removed).\n",
            encoding="utf-8",
        )
        return ""
    except OSError as exc:
        return f"无法在安装目录创建浏览器转发垫片（{exc}）"


def apply_resolution(env: dict[str, str], root: Path | str, resolution: Resolution, data_dir: Path | str | None = None) -> None:
    """Translate the resolution into the child-process environment."""
    root = Path(root)
    log_dir = Path(data_dir) if data_dir is not None else None
    if resolution.ok and resolution.selected in ("chrome", "msedge"):
        failure = ensure_shim_for_system(root)
        if failure:
            # Candidate won but the shim cannot be installed; keep the env for
            # the bundled layout and surface the degradation in the summary.
            if log_dir is not None:
                _log(log_dir, f"shim materialization failed for {resolution.selected}: {failure}")
            resolution.unverified = True
            resolution.hint = (resolution.hint + "; " if resolution.hint else "") + "系统浏览器回退垫片创建失败：" + failure
            env.pop("MIXFLEET_SAU_BROWSER", None)
            env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(root / BROWSER_DIR))
            return
        chromium = root / BROWSER_DIR
        if chromium.is_dir():
            env["PLAYWRIGHT_BROWSERS_PATH"] = str(chromium)
        env["MIXFLEET_SAU_BROWSER"] = resolution.selected
    else:
        chromium = root / BROWSER_DIR
        if chromium.is_dir():
            env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(chromium))
        env.pop("MIXFLEET_SAU_BROWSER", None)


def resolution_summary(resolution: Resolution | None) -> dict[str, Any]:
    """Compact projection for the /api tools payload and the UI."""
    if resolution is None:
        return pending_summary()
    return {
        "ok": bool(resolution.ok),
        "selected": resolution.selected,
        "unverified": bool(resolution.unverified),
        "pending": False,
        "cached": bool(resolution.cached),
        "duration_ms": resolution.duration_ms,
        "hint": resolution.hint,
        "candidates": [
            {k: v for k, v in item.items() if k in ("key", "kind", "ok", "reason", "duration_ms", "browser_version", "unverified")}
            for item in resolution.candidates
        ],
    }
