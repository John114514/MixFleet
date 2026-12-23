"""Issue 09 offline drill: fault injection + upgrade/rollback on an isolated sandbox.

Runs the *real* resolver / lock / upgrade code against a synthetic staged
runtime (dummy browser layout, INSTALLATION_COMPLETE marker, publish-runtime.lock,
pwshim stub) so nothing on the machine is touched:

Fault-injection scenarios (each must be intercepted/fall back with an
actionable, loggable diagnosis before any login happens):
  1. delete the bundled browser        → resolver falls back to the next candidate
  2. corrupt browser-resolution.json   → cache ignored, candidates re-probed
  3. delete INSTALLATION_COMPLETE      → bundled candidate rejected (torn install)
  4. block system browsers (+1)        → all candidates fail, actionable hint, login blocked
  5. patchright bumped, browser not    → lock preflight reports the revision mismatch
                                         (the same check accounts.py raises on pre-login)

Upgrade/rollback drill:
  6. staged candidate passes the matrix gate  → atomic switch, lock replaced
  7. gate reports failure                     → no switch; previous runtime untouched
  8. explicit rollback after a promotion      → previous runtime restored & re-verified

Usage:
    python packaging/compat_drill.py [--out <dir>]

Exit code 0 = every scenario behaved as expected. The drill runs fully
offline with stub probe runners (no patchright / browser needed).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mixfleet.publish import browser_resolver as br  # noqa: E402
from mixfleet.publish import runtime_lock as rl  # noqa: E402
from mixfleet.publish import upgrade_orchestrator as up  # noqa: E402

LOCK_BROWSER = {"revision": "1208", "version": "145.0.7632.6", "default_mode": "bundled-chromium"}


def passing_probe(candidate: dict) -> dict:
    return {
        "ok": True,
        "reason": "passed",
        "checks": {
            "handshake": {"ok": True, "value": "playwright-handshake"},
            "browser_version": {"ok": True, "value": "145.0.7632.6"},
            "fingerprints": {"ok": True},
            "login_page": {"ok": True, "value": "offline-skipped"},
            "qr_render": {"ok": True, "value": "offline-skipped"},
        },
    }


def failing_probe(reason: str):
    def runner(candidate: dict) -> dict:
        return {"ok": False, "reason": reason, "checks": {"handshake": {"ok": False}, "browser_version": {"ok": False}, "fingerprints": {"ok": False}}}

    return runner


def build_runtime(root: Path) -> None:
    """A minimal but structurally truthful staged runtime."""
    slot = root / "runtime" / "chromium" / "chromium-1208" / "chrome-win64"
    slot.mkdir(parents=True, exist_ok=True)
    (slot / "chrome.exe").write_bytes(b"MZdummy")
    (slot / "chrome.dll").write_bytes(b"dummy")
    (slot.parent / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")
    shim = root / "runtime" / "pwshim"
    shim.mkdir(parents=True, exist_ok=True)
    (shim / "pwshim.exe").write_bytes(b"shim")
    lock = {
        "contract": rl.LOCK_CONTRACT,
        "version": rl.LOCK_VERSION,
        "sau": {"commit": "cafebabe"},
        "dependencies": {"patchright": "1.58.2"},
        "browser": dict(LOCK_BROWSER),
        "platforms": {},
    }
    (root / "publish-runtime.lock").write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")
    marker = root / "third_party" / "social-auto-upload" / ".mixfleet-vendor.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"commit": "cafebabe"}), encoding="utf-8")


def finder(chrome: bool = True, edge: bool = True):
    out = []
    if chrome:
        out.append({"key": "chrome", "path": "C:/Program Files/Google/Chrome/Application/chrome.exe", "label": "系统 Google Chrome"})
    if edge:
        out.append({"key": "msedge", "path": "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "label": "系统 Microsoft Edge"})
    return lambda: out


class Scenario:
    def __init__(self, name: str, expectation: str):
        self.name = name
        self.expectation = expectation
        self.ok = False
        self.detail = ""

    def run(self) -> "Scenario":
        raise NotImplementedError


def run_matrix_report(cells: list[dict]) -> dict:
    """Compact fake matrix report for upgrade gates in the drill."""
    return {"ok": all(c["ok"] for c in cells), "cells": cells}


# ---------------------------------------------------------------------------
# Fault-injection scenarios
# ---------------------------------------------------------------------------

class DeleteBundledBrowser(Scenario):
    def __init__(self):
        super().__init__("fault/delete-bundled-browser", "内置浏览器被删除 → 缓存失效，自动回退到系统候选并记录原因")

    def run(self):
        root = Path(tempfile.mkdtemp(prefix="drill_del_"))
        data = root / "data"
        build_runtime(root)
        candidates = br.default_candidates(root, finder())
        first = br.resolve(root, data, candidates=candidates, probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
        shutil.rmtree(root / "runtime" / "chromium" / "chromium-1208")
        second = br.resolve(
            root,
            data,
            candidates=[c for c in br.default_candidates(root, finder())],
            probe_runner=passing_probe,
            lock={"browser": dict(LOCK_BROWSER)},
        )
        log = (data / br.LOG_FILENAME).read_text(encoding="utf-8")
        self.ok = first.ok and first.selected == "bundled-rev1208" and second.ok and second.selected == "chrome" and not second.cached
        self.detail = f"first={first.selected} second={second.selected} cached={second.cached} log-records-chrome={'chrome' in log}"
        shutil.rmtree(root, ignore_errors=True)


class CorruptResolutionCache(Scenario):
    def __init__(self):
        super().__init__("fault/corrupt-browser-resolution-json", "损坏 browser-resolution.json → 缓存被忽略，重新探针后恢复")

    def run(self):
        root = Path(tempfile.mkdtemp(prefix="drill_cache_"))
        data = root / "data"
        build_runtime(root)
        candidates = br.default_candidates(root, finder())
        br.resolve(root, data, candidates=candidates, probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
        (data / br.CACHE_FILENAME).write_text("{corrupted!!", encoding="utf-8")
        self.ok = br.peek(root, data, candidates=candidates, lock={"browser": dict(LOCK_BROWSER)}) is None
        again = br.resolve(root, data, candidates=candidates, probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
        self.ok = self.ok and again.ok and again.selected == "bundled-rev1208"
        self.detail = f"peek-miss={self.ok} re-resolved={again.selected}"
        shutil.rmtree(root, ignore_errors=True)


class CorruptInstallationMarker(Scenario):
    def __init__(self):
        super().__init__("fault/delete-INSTALLATION_COMPLETE", "损坏 INSTALLATION_COMPLETE → 内置候选按残缺安装拒绝并回退")

    def run(self):
        root = Path(tempfile.mkdtemp(prefix="drill_marker_"))
        build_runtime(root)
        (root / "runtime" / "chromium" / "chromium-1208" / "INSTALLATION_COMPLETE").unlink()
        candidates = br.default_candidates(root, finder())
        self.ok = [c.key for c in candidates] == ["chrome", "msedge"]
        data = root / "data"
        resolution = br.resolve(root, data, candidates=candidates, probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
        self.ok = self.ok and resolution.ok and resolution.selected == "chrome"
        self.detail = f"candidates={[c.key for c in candidates]} selected={resolution.selected}"
        shutil.rmtree(root, ignore_errors=True)


class BlockAllBrowsers(Scenario):
    def __init__(self):
        super().__init__("fault/block-all-browsers", "屏蔽系统浏览器 → 全部候选失败/无候选，给出可行动提示（登录被预检拦截）")

    def run(self):
        root = Path(tempfile.mkdtemp(prefix="drill_block_"))
        build_runtime(root)
        # (a) bundled broken (probe fails) + no system browsers → both candidates
        # fail, per-candidate reasons land in cache/log, hint is actionable.
        candidates = br.default_candidates(root, finder(False, False))
        resolution = br.resolve(root, root / "data", candidates=candidates, probe_runner=failing_probe("launch-failed: no such file"), lock={"browser": dict(LOCK_BROWSER)})
        cache = json.loads((root / "data" / br.CACHE_FILENAME).read_text(encoding="utf-8"))
        reasons = [c["reason"] for c in cache["candidates"]]
        part_a = (not resolution.ok) and ("重新安装" in resolution.hint) and len(reasons) == 1 and all("launch-failed" in r for r in reasons)
        # (b) bundled removed as well → no candidates at all, still actionable.
        shutil.rmtree(root / "runtime" / "chromium")
        none_left = br.default_candidates(root, finder(False, False))
        resolution_b = br.resolve(root, root / "data2", candidates=none_left, probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
        part_b = (not resolution_b.ok) and ("重新安装" in resolution_b.hint) and len(resolution_b.candidates) == 0
        self.ok = part_a and part_b
        self.detail = f"a-ok={part_a} reasons={reasons[:2]} b-ok={part_b}"
        shutil.rmtree(root, ignore_errors=True)


class RevisionMismatch(Scenario):
    def __init__(self):
        super().__init__("fault/patchright-bumped-browser-not", "patchright 升版而浏览器未升 → 登录前被锁预检拦截并给出期望/实际")

    def run(self):
        root = Path(tempfile.mkdtemp(prefix="drill_mismatch_"))
        build_runtime(root)
        # (a) Test branch bumped patchright (and the lock's expected browser
        # revision, since the new patchright wants a newer build) but the
        # staged browser is still rev1208 → browser-revision mismatch.
        lock = json.loads((root / "publish-runtime.lock").read_text(encoding="utf-8"))
        lock["dependencies"]["patchright"] = "1.99.0"
        lock["browser"]["revision"] = "1209"
        engine = {
            "available": True,
            "source": "bundled",
            "patchright_version": "1.99.0",
            "browser_revision": "1208",
            "browser_version": "145.0.7632.6",
        }
        report = rl.verify_lock(lock, root, engine=engine)
        mismatches = rl.preflight_lock_mismatches(report)
        names_a = sorted(c["name"] for c in mismatches)
        rev = next((c for c in mismatches if c["name"] == "browser-revision"), None)
        part_a = names_a == ["browser-revision"] and rev is not None and str(rev.get("expected")) == "1209" and str(rev.get("actual")) == "1208"
        # (b) patchright upgraded in the environment only, lock not regenerated
        # → patchright-version mismatch.
        report_b = rl.verify_lock(json.loads((root / "publish-runtime.lock").read_text(encoding="utf-8")), root, engine={**engine, "patchright_version": "1.99.0"})
        mismatches_b = rl.preflight_lock_mismatches(report_b)
        part_b = any(c["name"] == "patchright-version" and str(c.get("expected")) == "1.58.2" and str(c.get("actual")) == "1.99.0" for c in mismatches_b)
        self.ok = part_a and part_b
        self.detail = f"a-failed={names_a} b-patchright-mismatch={part_b}"
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# Upgrade / rollback drill
# ---------------------------------------------------------------------------

def _prepare_upgrade_roots(base: Path) -> tuple[Path, Path, Path]:
    current = base / "current"
    build_runtime(current)
    data = current / "data"
    candidates = br.default_candidates(current, finder())
    # The current runtime proves it can "login & publish" (offline probe stand-in).
    resolution = br.resolve(current, data, candidates=candidates, probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
    assert resolution.ok and resolution.selected == "bundled-rev1208"
    staging_source = base / "candidate"
    build_runtime(staging_source)
    lock = json.loads((staging_source / "publish-runtime.lock").read_text(encoding="utf-8"))
    lock["dependencies"]["patchright"] = "1.60.0"
    (staging_source / "publish-runtime.lock").write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    staging = up.stage_candidate(base / "staging", staging_source)
    return current, data, staging


class UpgradePassSwitch(Scenario):
    def __init__(self):
        super().__init__("upgrade/gate-pass-atomic-switch", "矩阵门禁通过 → 原子切换 + 锁文件替换")

    def run(self):
        base = Path(tempfile.mkdtemp(prefix="drill_up_"))
        current, data, staging = _prepare_upgrade_roots(base)

        def gate(staged_root: Path) -> dict:
            cells = [{"ok": True, "browser_key": "bundled-rev1208", "platform": p} for p in ("douyin", "xiaohongshu", "tencent", "kuaishou", "baijiahao")]
            return run_matrix_report(cells)

        result = up.upgrade(current, staging, gate)
        lock_now = json.loads((current / "publish-runtime.lock").read_text(encoding="utf-8"))
        runtime_backup = list(current.glob("runtime.backup-*"))
        self.ok = result.ok and result.promoted and not result.rolled_back and lock_now["dependencies"]["patchright"] == "1.60.0"
        self.ok = self.ok and (current / "runtime").is_dir() and bool(runtime_backup)
        self.detail = f"promoted={result.promoted} lock-patchedright={lock_now['dependencies']['patchright']} backup={bool(runtime_backup)}"
        shutil.rmtree(base, ignore_errors=True)


class UpgradeFailNoSwitch(Scenario):
    def __init__(self):
        super().__init__("upgrade/gate-fail-keeps-current", "矩阵门禁失败 → 不切换，当前运行时保持可用")

    def run(self):
        base = Path(tempfile.mkdtemp(prefix="drill_fail_"))
        current, data, staging = _prepare_upgrade_roots(base)

        def gate(staged_root: Path) -> dict:
            cells = [
                {"ok": True, "browser_key": "bundled-rev1208", "platform": "douyin"},
                {"ok": False, "browser_key": "bundled-rev1208", "platform": "tencent", "reason": "launch-failed"},
            ]
            return run_matrix_report(cells)

        result = up.upgrade(current, staging, gate)
        runtime_entries = sorted(p.name for p in current.iterdir() if p.name.startswith("runtime"))
        self.ok = (not result.ok) and (not result.promoted) and runtime_entries == ["runtime"]
        lock_now = json.loads((current / "publish-runtime.lock").read_text(encoding="utf-8"))
        self.ok = self.ok and lock_now["dependencies"]["patchright"] == "1.58.2"
        # Previous runtime still "logs in" (offline probe stand-in).
        resolution = br.resolve(current, data, candidates=br.default_candidates(current, finder()), probe_runner=passing_probe, lock=lock_now)
        self.ok = self.ok and resolution.ok
        self.detail = f"promoted={result.promoted} runtime={runtime_entries} still-login-capable={resolution.ok}"
        shutil.rmtree(base, ignore_errors=True)


class RollbackRestoresPrevious(Scenario):
    def __init__(self):
        super().__init__("upgrade/rollback-restores-previous", "升级后显式回滚 → 上一套运行时恢复且仍可登录发布")

    def run(self):
        base = Path(tempfile.mkdtemp(prefix="drill_rb_"))
        current, data, staging = _prepare_upgrade_roots(base)

        def gate(staged_root: Path) -> dict:
            return run_matrix_report([{"ok": True, "browser_key": "bundled-rev1208", "platform": p} for p in ("douyin", "xiaohongshu", "tencent", "kuaishou", "baijiahao")])

        result = up.upgrade(current, staging, gate)
        backup = Path(result.backup_dir)
        up.rollback(current, backup)
        lock_now = json.loads((current / "publish-runtime.lock").read_text(encoding="utf-8"))
        resolution = br.resolve(current, data, candidates=br.default_candidates(current, finder()), probe_runner=passing_probe, lock={"browser": dict(LOCK_BROWSER)})
        leftovers = list(current.glob("runtime.backup-*"))
        self.ok = (
            result.ok
            and not leftovers
            and lock_now["dependencies"]["patchright"] == "1.58.2"
            and resolution.ok
            and resolution.selected == "bundled-rev1208"
        )
        self.detail = f"rolled-back={not result.rolled_back} lock={lock_now['dependencies']['patchright']} login-capable={resolution.ok}"
        shutil.rmtree(base, ignore_errors=True)


SCENARIOS = [
    DeleteBundledBrowser,
    CorruptResolutionCache,
    CorruptInstallationMarker,
    BlockAllBrowsers,
    RevisionMismatch,
    UpgradePassSwitch,
    UpgradeFailNoSwitch,
    RollbackRestoresPrevious,
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="", help="drill report output directory (default: <repo>/docs/reports)")
    args = parser.parse_args(argv)

    results = []
    for cls in SCENARIOS:
        scenario = cls()
        started = time.perf_counter()
        try:
            scenario.run()
        except Exception as exc:  # a crash is a scenario failure, not a drill crash
            scenario.ok = False
            scenario.detail = f"scenario-crash: {exc}"
        results.append(
            {
                "name": scenario.name,
                "expectation": scenario.expectation,
                "ok": scenario.ok,
                "detail": scenario.detail,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        )

    out_dir = Path(args.out) if args.out else ROOT / "docs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    payload = {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": "offline-sandbox",
        "ok": all(r["ok"] for r in results),
        "scenarios": results,
    }
    (out_dir / f"drill-{stamp}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Issue 09 离线演练报告（故障注入 + 升级回滚）", ""]
    for r in results:
        lines.append(f"- {'✅' if r['ok'] else '❌'} **{r['name']}**：{r['expectation']}")
        lines.append(f"  - {r['detail']}（{r['duration_ms']} ms）")
    (out_dir / f"drill-{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for r in results:
        mark = "PASS" if r["ok"] else "FAIL"
        print(f"[{mark}] {r['name']} — {r['detail']}")
    print(f"report: {out_dir / f'drill-{stamp}.md'}")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
