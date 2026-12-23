"""Issue 09: fault injection — every broken state is intercepted before login
with an actionable diagnosis, at resolver level and at the login preflight level."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from helpers import ROOT  # noqa: F401

from mixfleet.errors import ApiError
from mixfleet.publish import browser_resolver as br
from mixfleet.publish import runtime_lock as rl


def passing_probe(candidate: dict) -> dict:
    return {
        "ok": True,
        "reason": "passed",
        "checks": {
            "handshake": {"ok": True, "value": "playwright-handshake"},
            "browser_version": {"ok": True, "value": "145.0"},
            "fingerprints": {"ok": True},
            "login_page": {"ok": True, "value": "offline-skipped"},
            "qr_render": {"ok": True, "value": "offline-skipped"},
        },
    }


def failing_probe(reason: str):
    def runner(candidate: dict) -> dict:
        return {"ok": False, "reason": reason, "checks": {"handshake": {"ok": False}, "browser_version": {"ok": False}, "fingerprints": {"ok": False}}}

    return runner


class FaultInjectionResolverTest(unittest.TestCase):
    """Each scenario mutates a sandboxed runtime the way real breakage does."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_fault_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.tmp / "data"
        slot = self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64"
        slot.mkdir(parents=True, exist_ok=True)
        (slot / "chrome.exe").write_bytes(b"MZ")
        (slot / "chrome.dll").write_bytes(b"dll")
        (slot.parent / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")
        pwshim = self.tmp / "runtime" / "pwshim"
        pwshim.mkdir(parents=True, exist_ok=True)
        (pwshim / "pwshim.exe").write_bytes(b"shim")
        self.lock = {"browser": {"revision": "1208", "version": "145.0", "default_mode": "bundled-chromium"}}
        self.finder = lambda: [
            {"key": "chrome", "path": "C:/chrome.exe", "label": "Chrome"},
            {"key": "msedge", "path": "C:/msedge.exe", "label": "Edge"},
        ]

    def _candidates(self) -> list[br.Candidate]:
        return br.default_candidates(self.tmp, self.finder)

    def test_scenario_delete_bundled_browser_falls_back_and_logs(self):
        first = br.resolve(self.tmp, self.data, candidates=self._candidates(), probe_runner=passing_probe, lock=self.lock)
        self.assertEqual(first.selected, "bundled-rev1208")
        shutil.rmtree(self.tmp / "runtime" / "chromium" / "chromium-1208")
        second = br.resolve(self.tmp, self.data, candidates=br.default_candidates(self.tmp, self.finder), probe_runner=passing_probe, lock=self.lock)
        self.assertTrue(second.ok)
        self.assertEqual(second.selected, "chrome")
        self.assertFalse(second.cached, "removed browser must invalidate the cache")
        log = (self.data / br.LOG_FILENAME).read_text(encoding="utf-8")
        self.assertIn("chrome", log)

    def test_scenario_corrupt_cache_is_ignored_and_reprobed(self):
        br.resolve(self.tmp, self.data, candidates=self._candidates(), probe_runner=passing_probe, lock=self.lock)
        (self.data / br.CACHE_FILENAME).write_text("{not json", encoding="utf-8")
        self.assertIsNone(br.peek(self.tmp, self.data, candidates=self._candidates(), lock=self.lock))
        again = br.resolve(self.tmp, self.data, candidates=self._candidates(), probe_runner=passing_probe, lock=self.lock)
        self.assertTrue(again.ok and again.selected == "bundled-rev1208")

    def test_scenario_corrupt_installation_marker_rejects_bundled(self):
        (self.tmp / "runtime" / "chromium" / "chromium-1208" / "INSTALLATION_COMPLETE").unlink()
        self.assertEqual([c.key for c in br.default_candidates(self.tmp, self.finder)], ["chrome", "msedge"])
        # A cached bundled selection is invalidated by the torn install, too.
        br.resolve(self.tmp, self.data, candidates=br.default_candidates(self.tmp, self.finder), probe_runner=passing_probe, lock=self.lock)
        self.assertIsNone(br.peek(self.tmp, self.data, candidates=br.default_candidates(self.tmp, self.finder), lock=self.lock))

    def test_scenario_all_browsers_blocked_blocks_preflight_with_hint(self):
        resolution = br.resolve(self.tmp, self.data, candidates=self._candidates(), probe_runner=failing_probe("launch-failed: no such file"), lock=self.lock)
        self.assertFalse(resolution.ok)
        self.assertIn("重新安装", resolution.hint)
        cache = json.loads((self.data / br.CACHE_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(cache["selected"], "")
        for item in cache["candidates"]:
            self.assertIn("launch-failed", item["reason"])

    def test_scenario_revision_mismatch_reported_with_expected_actual(self):
        lock = {
            "contract": rl.LOCK_CONTRACT,
            "version": rl.LOCK_VERSION,
            "sau": {"commit": "cafe"},
            "dependencies": {"patchright": "1.99.0"},
            "browser": {"revision": "1209", "version": "146.0", "default_mode": "bundled-chromium"},
            "platforms": {},
        }
        engine = {"available": True, "patchright_version": "1.99.0", "browser_revision": "1208", "browser_version": "145.0"}
        report = rl.verify_lock(lock, self.tmp, engine=engine)
        mismatches = rl.preflight_lock_mismatches(report)
        names = sorted(c["name"] for c in mismatches)
        self.assertEqual(names, ["browser-revision"])
        rev = mismatches[0]
        self.assertEqual(str(rev["expected"]), "1209")
        self.assertEqual(str(rev["actual"]), "1208")


class LoginPreflightInterceptionTest(unittest.TestCase):
    """accounts._preflight_publish_browser must raise ApiError before the login
    window opens when resolution fails or the runtime/lock revisions mismatch."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_preflight_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        from mixfleet.core import AppCore

        self.core = AppCore(data_dir=self.tmp / "data", start_worker=False)
        # A minimal stand-in for SauRuntime (engine_python only reads .command).
        self.runtime = SimpleNamespace(browser={}, env={}, command=["python", "sau_cli.py"])

    def _patch(self, resolution, lock_report=None):
        import mixfleet.publish.sau as sau_mod

        patchers = [
            patch.object(sau_mod, "resolve_browser", lambda *a, **k: resolution, create=True),
            patch.object(sau_mod, "runtime_lock_report", lambda *a, **k: lock_report or {"ok": True, "checks": []}, create=True),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_failed_resolution_blocks_login_with_hint(self):
        self._patch(br.Resolution(ok=False, hint=br.ALL_FAILED_HINT))
        with self.assertRaises(ApiError) as ctx:
            self.core._preflight_publish_browser(self.runtime)
        self.assertIn("预检失败", ctx.exception.message)
        self.assertIn("重新安装", ctx.exception.hint)
        self.assertTrue(self.runtime.browser.get("pending") is False)

    def test_revision_mismatch_blocks_login_with_expected_actual(self):
        resolution = br.Resolution(ok=True, selected="bundled-rev1208")
        lock_report = {
            "ok": False,
            "checks": [
                {"name": "patchright-version", "ok": True, "detail": "ok", "expected": "1.58.2", "actual": "1.58.2"},
                {"name": "browser-revision", "ok": False, "detail": "不一致", "expected": "1209", "actual": "1208"},
            ],
        }
        self._patch(resolution, lock_report)
        with self.assertRaises(ApiError) as ctx:
            self.core._preflight_publish_browser(self.runtime)
        self.assertIn("锁文件不一致", ctx.exception.message)
        self.assertIn("1209", ctx.exception.hint)
        self.assertIn("1208", ctx.exception.hint)

    def test_matching_lock_passes_preflight(self):
        resolution = br.Resolution(ok=True, selected="bundled-rev1208")
        lock_report = {
            "ok": True,
            "checks": [
                {"name": "patchright-version", "ok": True, "detail": "ok", "expected": "1.58.2", "actual": "1.58.2"},
                {"name": "browser-revision", "ok": True, "detail": "ok", "expected": "1208", "actual": "1208"},
            ],
        }
        self._patch(resolution, lock_report)
        runtime = self.core._preflight_publish_browser(self.runtime)
        self.assertEqual(runtime.browser.get("selected"), "bundled-rev1208")


if __name__ == "__main__":
    unittest.main()
