"""publish-runtime.lock: load, validate and verify the vendored publish runtime.

The lock (repo root / app root, staged by the installer) pins the vendored
social-auto-upload commit, the patchright version, the browser baseline and the
five-platform launch baseline. The preflight re-derives the platform baseline
from ``mixfleet.publish.platforms`` and compares the actual installation
(engine facts provided by ``mixfleet.publish.sau``) against the lock, so a
drifted or partially-staged runtime is reported instead of failing at login
time.

This module stays platform-neutral: no subprocess, no OS-specific paths. The
desktop wrapper in ``mixfleet.publish.sau`` (allow-listed) gathers engine facts
and calls :func:`verify_lock`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import platforms

LOCK_CONTRACT = "mixfleet.publish-runtime-lock"
LOCK_VERSION = 1
LOCK_FILENAME = "publish-runtime.lock"

VENDOR_DIRNAME = "third_party/social-auto-upload"
BUNDLED_DIRNAME = "runtime/sau"
MARKER_FILENAME = ".mixfleet-vendor.json"


def lock_path(root: Path | str) -> Path:
    return Path(root) / LOCK_FILENAME


def load_lock(root: Path | str) -> dict[str, Any] | None:
    """Return the parsed lock document, or None when it is missing/unreadable."""
    path = lock_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_vendor_marker(root: Path | str) -> dict[str, Any] | None:
    """Read the vendored provenance marker (repo checkout or staged runtime/sau)."""
    base = Path(root)
    for relative in (VENDOR_DIRNAME, BUNDLED_DIRNAME):
        marker = base / relative / MARKER_FILENAME
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None


def platform_baseline() -> dict[str, Any]:
    """Five-platform launch baseline derived from the live platform adapters.

    Uses the real argv builders with placeholder tokens so the lock matches the
    code byte-for-byte at preflight time.
    """
    spec_by_key = platforms.PLATFORMS
    ordered = list(spec_by_key.values())
    baseline: dict[str, Any] = {}
    for spec in ordered:
        account = "{account}"
        upload = platforms.upload_args(
            spec,
            account=account,
            video_path="{video}",
            title="{title}",
            desc="{desc}",
            tags=["{tags}"],
            schedule="{schedule}" if spec.supports_schedule else "",
        )
        baseline[spec.key] = {
            "sau_key": spec.sau,
            "name": spec.name,
            "supports_schedule": spec.supports_schedule,
            "actions": {
                "login": platforms.login_args(spec, account),
                "check": platforms.check_args(spec, account),
                "upload-video": upload,
            },
            "cookie_file": platforms.get_platform(spec.key).sau + "_" + account + ".json",
            "qr_pattern": {
                "prefix": platforms.get_platform(spec.key).sau + "_" + account + "_",
                "contains": "qrcode",
                "suffix": ".png",
            },
        }
    return baseline


def _check(name: str, *, ok: bool, detail: str, expected: Any = None, actual: Any = None) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "ok": bool(ok), "detail": detail}
    if expected is not None:
        item["expected"] = expected
    if actual is not None:
        item["actual"] = actual
    return item


def verify_lock(lock: dict[str, Any] | None, root: Path | str, engine: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compare the actual installation against the lock document.

    ``engine`` carries desktop-side facts gathered by ``mixfleet.publish.sau``:
    ``command`` / ``source`` / ``cookies_dirs`` (optional), ``patchright_version``,
    ``browser_revision`` and ``browser_version``. Missing facts are reported as
    skipped checks rather than failures.
    """
    engine = engine or {}
    checks: list[dict[str, Any]] = []
    if not isinstance(lock, dict) or lock.get("contract") != LOCK_CONTRACT or lock.get("version") != LOCK_VERSION:
        checks.append(
            _check(
                "lock-document",
                ok=False,
                detail="publish-runtime.lock 缺失、损坏或版本不符；发布底座可能未随包交付。",
                expected={"contract": LOCK_CONTRACT, "version": LOCK_VERSION},
                actual=None if lock is None else {"contract": lock.get("contract"), "version": lock.get("version")},
            )
        )
        return {"ok": False, "lock_found": isinstance(lock, dict), "checks": checks}

    # 1. Vendored source provenance.
    marker = load_vendor_marker(root)
    expected_commit = (lock.get("sau") or {}).get("commit", "")
    actual_commit = str(marker.get("commit", "")) if isinstance(marker, dict) else ""
    checks.append(
        _check(
            "sau-commit",
            ok=bool(actual_commit) and actual_commit == expected_commit,
            detail="vendored social-auto-upload 的 commit 与锁文件一致" if actual_commit == expected_commit else "未找到 vendored 源码标记或 commit 与锁文件不一致",
            expected=expected_commit,
            actual=actual_commit or None,
        )
    )

    # 2. Platform launch baseline must still match the code.
    expected_platforms = platform_baseline()
    actual_platforms = lock.get("platforms")
    checks.append(
        _check(
            "platforms-baseline",
            ok=actual_platforms == expected_platforms,
            detail="五平台启动方式基线与代码一致" if actual_platforms == expected_platforms else "锁文件中的平台基线与代码不一致（平台契约已漂移，需重新生成锁文件）",
        )
    )

    # 3. patchright pin vs actual installation (skipped when not probeable).
    expected_patchright = (lock.get("dependencies") or {}).get("patchright", "")
    actual_patchright = engine.get("patchright_version")
    if actual_patchright:
        checks.append(
            _check(
                "patchright-version",
                ok=str(actual_patchright) == expected_patchright,
                detail="patchright 版本与锁文件一致" if str(actual_patchright) == expected_patchright else "实际安装的 patchright 版本与锁文件不一致",
                expected=expected_patchright,
                actual=str(actual_patchright),
            )
        )
    else:
        checks.append(_check("patchright-version", ok=True, detail="无法探测 patchright 版本（开发环境未安装或未使用内置运行时），已跳过。"))

    # 4. Browser baseline vs staged layout / reported facts.
    browser_lock = lock.get("browser") or {}
    actual_revision = engine.get("browser_revision")
    if actual_revision:
        checks.append(
            _check(
                "browser-revision",
                ok=str(actual_revision) == str(browser_lock.get("revision", "")),
                detail="浏览器 revision 与锁文件一致" if str(actual_revision) == str(browser_lock.get("revision", "")) else "实际浏览器 revision 与锁文件不一致",
                expected=browser_lock.get("revision"),
                actual=str(actual_revision),
            )
        )
    else:
        checks.append(_check("browser-revision", ok=True, detail="未探测到浏览器 revision（默认系统浏览器转发模式），已跳过。"))

    # 4b. Browser candidate resolution (issue 08): bundled rev1208 → Chrome → Edge.
    resolution = engine.get("browser_resolution") or {}
    if isinstance(resolution, dict) and resolution.get("selected"):
        if resolution.get("unverified"):
            checks.append(_check("browser-candidate", ok=True, detail=f"探针不可用，候选未验证：{resolution.get('selected')}（诊断见 browser-resolution.log）", actual=resolution.get("selected")))
        else:
            checks.append(_check("browser-candidate", ok=bool(resolution.get("ok")), detail=f"发布浏览器预检{'通过' if resolution.get('ok') else '失败'}：{resolution.get('selected')}", expected="bundled-rev1208 → chrome → msedge 中通过预检者", actual=resolution.get("selected")))
    else:
        checks.append(_check("browser-candidate", ok=True, detail="尚未执行浏览器解析（引擎不可用或未缓存），已跳过。"))

    # 5. Engine availability itself.
    checks.append(_check("engine-available", ok=bool(engine.get("available")), detail="发布引擎可用" if engine.get("available") else "未找到可用的发布引擎（bundled/vendored/PATH 均未命中）"))

    return {
        "ok": all(item["ok"] for item in checks),
        "lock_found": True,
        "checks": checks,
    }


def lock_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Compact projection for the /api tools payload and the UI."""
    return {
        "ok": bool(report.get("ok")),
        "lock_found": bool(report.get("lock_found")),
        "failed": [item["name"] for item in report.get("checks", []) if not item["ok"]],
        "checks": report.get("checks", []),
    }


# Checks whose mismatch must block login *before* the browser opens (issue 09):
# an engine/browser revision pair that disagrees with the lock fails mid-login
# otherwise. Everything else (commit drift, engine missing…) is reported on the
# tools page instead of hard-blocking.
LOGIN_BLOCKING_CHECKS = ("patchright-version", "browser-revision")


def preflight_lock_mismatches(lock_report: dict[str, Any]) -> list[dict[str, Any]]:
    """The lock-report checks that must intercept login, with expected/actual."""
    return [
        check
        for check in (lock_report or {}).get("checks", [])
        if not check.get("ok") and check.get("name") in LOGIN_BLOCKING_CHECKS
    ]
