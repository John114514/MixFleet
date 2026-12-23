"""Issue 08: publish browser resolver — candidates, probing, cache, fallback.

The probe itself (patchright launch) is injected as a stub so tests never touch
a real browser; the probe payload script is smoke-tested separately and skips
itself when patchright is actually installed.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401  (adds repo root to sys.path)

from mixfleet.publish import browser_resolver as br

PROBE_PAYLOAD = ROOT / "mixfleet" / "publish" / "_browser_probe.py"


def candidate(key: str, kind: str, exe: str = "", channel: str = "") -> br.Candidate:
    return br.Candidate(key=key, label=key, kind=kind, executable_path=exe, channel=channel)


def passing_probe(key: str) -> br.ProbeRunner:
    def runner(cand: dict) -> dict:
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

    return runner


def failing_probe(reason: str) -> br.ProbeRunner:
    def runner(cand: dict) -> dict:
        return {"ok": False, "reason": reason, "checks": {"handshake": {"ok": False}, "browser_version": {"ok": False}, "fingerprints": {"ok": False}}}

    return runner


def runner_error_probe() -> br.ProbeRunner:
    def runner(cand: dict) -> dict:
        return {"ok": False, "reason": "patchright-missing", "runner_error": True, "checks": {}}

    return runner


class CandidateOrderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_browser_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _bundled(self, real: bool = True, marker: bool = True) -> None:
        slot = self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64"
        slot.mkdir(parents=True, exist_ok=True)
        (slot / "chrome.exe").write_bytes(b"")
        if real:
            (slot / "chrome.dll").write_bytes(b"")
        if marker:
            (slot.parent / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")

    def test_bundled_real_browser_first(self):
        self._bundled()
        candidates = br.default_candidates(self.tmp, lambda: [{"key": "chrome", "path": "C:/chrome.exe", "label": "Chrome"}, {"key": "msedge", "path": "C:/msedge.exe", "label": "Edge"}])
        self.assertEqual([c.key for c in candidates], ["bundled-rev1208", "chrome", "msedge"])
        self.assertEqual(candidates[0].kind, "bundled")
        self.assertTrue(candidates[0].executable_path.endswith("chrome.exe"))

    def test_shim_slot_is_not_a_bundled_candidate(self):
        self._bundled(real=False)  # pwshim slot (chrome.exe without chrome.dll)
        candidates = br.default_candidates(self.tmp, lambda: [{"key": "msedge", "path": "C:/msedge.exe", "label": "Edge"}])
        self.assertEqual([c.key for c in candidates], ["msedge"])

    def test_unknown_finder_keys_are_ignored(self):
        candidates = br.default_candidates(self.tmp, lambda: [{"key": "firefox", "path": "C:/ff.exe", "label": "FF"}])
        self.assertEqual(candidates, [])

    def test_missing_installation_marker_rejects_bundled_candidate(self):
        # Issue 09 fault injection: torn/partial install (INSTALLATION_COMPLETE
        # missing) must not be offered as the bundled candidate.
        self._bundled(real=True, marker=False)
        candidates = br.default_candidates(self.tmp, lambda: [])
        self.assertEqual(candidates, [])


class ResolutionFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_browser_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data_dir = self.tmp / "data"

    def _bundled(self, marker: bool = True) -> None:
        slot = self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64"
        slot.mkdir(parents=True, exist_ok=True)
        (slot / "chrome.exe").write_bytes(b"")
        (slot / "chrome.dll").write_bytes(b"")
        if marker:
            (slot.parent / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")

    def _candidates(self) -> list[br.Candidate]:
        return [
            candidate("bundled-rev1208", "bundled", str(self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64" / "chrome.exe")),
            candidate("chrome", "system", "C:/chrome.exe", "chrome"),
            candidate("msedge", "system", "C:/msedge.exe", "msedge"),
        ]

    def test_first_passing_candidate_is_selected_and_cached(self):
        self._bundled()
        resolution = br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=passing_probe("bundled"), lock={"browser": {"revision": "1208", "version": "145.0.7632.6", "default_mode": "bundled-chromium"}})
        self.assertTrue(resolution.ok)
        self.assertEqual(resolution.selected, "bundled-rev1208")
        self.assertFalse(resolution.cached)
        again = br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=passing_probe("bundled"), lock={"browser": {"revision": "1208", "version": "145.0.7632.6", "default_mode": "bundled-chromium"}})
        self.assertTrue(again.cached)
        self.assertEqual(again.selected, "bundled-rev1208")
        self.assertEqual(again.duration_ms, 0)

    def test_failed_candidate_falls_back_with_recorded_reason(self):
        calls: list[str] = []

        def runner(cand: dict) -> dict:
            calls.append(cand["key"])
            if cand["key"] == "bundled-rev1208":
                return {"ok": False, "reason": "launch-failed: crashed", "checks": {"handshake": {"ok": False}, "browser_version": {"ok": False}, "fingerprints": {"ok": False}}}
            return passing_probe("chrome")(cand)

        resolution = br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=runner, lock=None)
        self.assertEqual(resolution.selected, "chrome")
        self.assertEqual(calls, ["bundled-rev1208", "chrome"])
        bundled_result = next(c for c in resolution.candidates if c["key"] == "bundled-rev1208")
        self.assertFalse(bundled_result["ok"])
        self.assertIn("crashed", bundled_result["reason"])

    def test_all_candidates_fail_gives_actionable_hint(self):
        resolution = br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=failing_probe("launch-failed: no such file"), lock=None)
        self.assertFalse(resolution.ok)
        self.assertEqual(resolution.selected, "")
        self.assertIn("重新安装", resolution.hint)
        self.assertEqual(len(resolution.candidates), 3)

    def test_probe_runner_unavailable_selects_unverified(self):
        resolution = br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=runner_error_probe(), lock=None)
        self.assertTrue(resolution.ok)
        self.assertTrue(resolution.unverified)
        self.assertEqual(resolution.selected, "bundled-rev1208")

    def test_removing_bundled_browser_invalidates_cache_and_falls_back(self):
        self._bundled()
        lock = {"browser": {"revision": "1208", "version": "145.0.7632.6", "default_mode": "bundled-chromium"}}
        first = br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=passing_probe("bundled"), lock=lock)
        self.assertEqual(first.selected, "bundled-rev1208")
        # Simulate "remove/rename the bundled browser directory" on the next run.
        shutil.rmtree(self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64")
        self.assertIsNone(br.peek(self.tmp, self.data_dir, candidates=self._candidates(), lock=lock))
        # The resolver rebuilds candidates each run: without the bundled layout
        # the candidate list starts at system Chrome.
        remaining = [c for c in self._candidates() if c.key != "bundled-rev1208"]
        second = br.resolve(self.tmp, self.data_dir, candidates=remaining, probe_runner=passing_probe("chrome"), lock=lock)
        self.assertEqual(second.selected, "chrome")
        self.assertFalse(second.cached)

    def test_lock_browser_fingerprint_change_invalidates_cache(self):
        self._bundled()
        lock = {"browser": {"revision": "1208", "version": "145.0.7632.6", "default_mode": "bundled-chromium"}}
        br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=passing_probe("bundled"), lock=lock)
        new_lock = {"browser": {"revision": "1209", "version": "146.0.0.0", "default_mode": "bundled-chromium"}}
        self.assertIsNone(br.peek(self.tmp, self.data_dir, candidates=self._candidates(), lock=new_lock))

    def test_diagnostics_log_records_selection_and_reasons(self):
        br.resolve(self.tmp, self.data_dir, candidates=self._candidates(), probe_runner=failing_probe("boom"), lock=None)
        log = (self.data_dir / br.LOG_FILENAME).read_text(encoding="utf-8")
        self.assertIn("selected=none", log)
        self.assertIn("boom", log)
        cache = json.loads((self.data_dir / br.CACHE_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(cache["selected"], "")
        for item in cache["candidates"]:
            self.assertIn("duration_ms", item)


class ApplyResolutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_apply_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "runtime" / "chromium").mkdir(parents=True)
        (self.tmp / "runtime" / "pwshim").mkdir(parents=True)
        (self.tmp / "runtime" / "pwshim" / "pwshim.exe").write_bytes(b"shim")

    def test_bundled_selection_sets_browsers_path_only(self):
        env = {"MIXFLEET_SAU_BROWSER": "chrome"}
        resolution = br.Resolution(ok=True, selected="bundled-rev1208")
        br.apply_resolution(env, self.tmp, resolution)
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(self.tmp / "runtime" / "chromium"))
        self.assertNotIn("MIXFLEET_SAU_BROWSER", env)

    def test_system_selection_materializes_shim_and_sets_target(self):
        env: dict[str, str] = {}
        resolution = br.Resolution(ok=True, selected="chrome")
        br.apply_resolution(env, self.tmp, resolution)
        slot = self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64" / "chrome.exe"
        self.assertTrue(slot.is_file())
        self.assertTrue((slot.parent / ".mixfleet-shim").is_file())
        self.assertEqual(env["MIXFLEET_SAU_BROWSER"], "chrome")
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(self.tmp / "runtime" / "chromium"))

    def test_missing_shim_source_degrades_with_hint(self):
        (self.tmp / "runtime" / "pwshim" / "pwshim.exe").unlink()
        env: dict[str, str] = {}
        resolution = br.Resolution(ok=True, selected="msedge")
        br.apply_resolution(env, self.tmp, resolution, self.tmp / "data")
        self.assertNotIn("MIXFLEET_SAU_BROWSER", env)
        self.assertTrue(resolution.unverified)
        self.assertIn("垫片", resolution.hint)
        self.assertIn("垫片", (self.tmp / "data" / br.LOG_FILENAME).read_text(encoding="utf-8"))

    def test_real_bundled_browser_blocking_the_slot_reports_repair_hint(self):
        slot = self.tmp / "runtime" / "chromium" / "chromium-1208" / "chrome-win64"
        slot.mkdir(parents=True, exist_ok=True)
        (slot / "chrome.exe").write_bytes(b"broken-browser")
        (slot / "chrome.dll").write_bytes(b"")
        env: dict[str, str] = {}
        resolution = br.Resolution(ok=True, selected="chrome")
        br.apply_resolution(env, self.tmp, resolution)
        self.assertNotIn("MIXFLEET_SAU_BROWSER", env)
        self.assertTrue(resolution.unverified)
        self.assertIn("重新安装", resolution.hint)


class ProbePayloadSmokeTest(unittest.TestCase):
    def test_payload_reports_missing_patchright_as_runner_error(self):
        try:
            import patchright  # noqa: F401
        except ImportError:
            pass
        else:
            self.skipTest("patchright installed; real launch probe would run a browser")
        proc = subprocess.run(
            [sys.executable, str(PROBE_PAYLOAD), json.dumps({"channel": "chrome", "deep": False})],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        data = json.loads(proc.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("runner_error"))
        self.assertTrue(str(data.get("reason", "")).startswith("patchright-missing"))

    def test_payload_arg_parsing(self):
        sys.path.insert(0, str(ROOT / "mixfleet" / "publish"))
        try:
            import _browser_probe as probe

            self.assertEqual(
                probe.parse_args(["probe", json.dumps({"channel": "msedge"})]),
                {"executable_path": "", "channel": "msedge", "deep": True, "deep_timeout_ms": 45000},
            )
            self.assertEqual(probe.parse_args(["probe"]), {"executable_path": "", "channel": "", "deep": True, "deep_timeout_ms": 45000})
            self.assertEqual(probe.QR_SELECTORS[0], 'div#animate_qrcode_container img[src^="data:image"]')
        finally:
            sys.path.pop(0)


if __name__ == "__main__":
    unittest.main()
