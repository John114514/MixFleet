"""Issue 09: upgrade/rollback orchestration — gate, atomic switch, rollback."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401

from mixfleet.publish import upgrade_orchestrator as up


def build_runtime(root: Path, patchright: str = "1.58.2") -> None:
    (root / "runtime" / "chromium" / "chromium-1208").mkdir(parents=True, exist_ok=True)
    (root / "runtime" / "chromium" / "chromium-1208" / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")
    lock = {
        "contract": "x",
        "version": 1,
        "dependencies": {"patchright": patchright},
        "browser": {"revision": "1208"},
    }
    (root / "publish-runtime.lock").write_text(json.dumps(lock), encoding="utf-8")


class StageCandidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_up_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_stage_copies_runtime_and_lock_fresh(self):
        source = self.tmp / "candidate"
        build_runtime(source, patchright="1.60.0")
        staging = up.stage_candidate(self.tmp / "staging", source)
        self.assertTrue((staging / "runtime" / "chromium" / "chromium-1208" / "INSTALLATION_COMPLETE").is_file())
        self.assertEqual(json.loads((staging / "publish-runtime.lock").read_text())["dependencies"]["patchright"], "1.60.0")
        # restage replaces, not merges
        build_runtime(source, patchright="1.61.0")
        staging = up.stage_candidate(self.tmp / "staging", source)
        self.assertEqual(json.loads((staging / "publish-runtime.lock").read_text())["dependencies"]["patchright"], "1.61.0")


class UpgradeFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_up_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.current = self.tmp / "current"
        build_runtime(self.current)
        self.staging_source = self.tmp / "candidate"
        build_runtime(self.staging_source, patchright="1.60.0")
        self.staging = up.stage_candidate(self.tmp / "staging", self.staging_source)

    def test_gate_pass_switches_atomically_and_replaces_lock(self):
        result = up.upgrade(self.current, self.staging, lambda staged: {"ok": True, "report": {"cells": 5}})
        self.assertTrue(result.ok)
        self.assertTrue(result.promoted)
        self.assertFalse(result.rolled_back)
        lock = json.loads((self.current / "publish-runtime.lock").read_text())
        self.assertEqual(lock["dependencies"]["patchright"], "1.60.0")
        self.assertTrue((self.current / "runtime").is_dir())
        self.assertTrue(list(self.current.glob("runtime.backup-*")))
        steps = [s["step"] for s in result.steps]
        self.assertEqual(steps, ["staged-tree-check", "compatibility-gate", "backup-current", "switch-runtime", "switch-lock"])

    def test_gate_fail_keeps_current_runtime_untouched(self):
        result = up.upgrade(self.current, self.staging, lambda staged: {"ok": False, "report": {"reason": "tencent cell failed"}})
        self.assertFalse(result.ok)
        self.assertFalse(result.promoted)
        self.assertIn("tencent cell failed", json.dumps(result.gate_report))
        self.assertFalse(list(self.current.glob("runtime.backup-*")))
        lock = json.loads((self.current / "publish-runtime.lock").read_text())
        self.assertEqual(lock["dependencies"]["patchright"], "1.58.2")
        self.assertIn("未通过", result.hint)

    def test_incomplete_staging_is_rejected_before_gate(self):
        staging = self.tmp / "bad-staging"
        staging.mkdir()
        result = up.upgrade(self.current, staging, lambda staged: {"ok": True})
        self.assertFalse(result.ok)
        self.assertFalse(result.promoted)
        self.assertEqual(result.gate_report, {})
        self.assertIn("staging", result.hint)

    def test_switch_failure_rolls_back(self):
        def gate(staged: Path) -> dict:
            staged_runtime = staged / "runtime"
            # Simulate a mid-switch failure: make the staged runtime unmovable
            # by holding a file open on Windows is not portable; instead delete
            # it so rename fails.
            shutil.rmtree(staged_runtime)
            return {"ok": True}

        result = up.upgrade(self.current, self.staging, gate)
        self.assertFalse(result.ok)
        self.assertFalse(result.promoted)
        self.assertTrue(result.rolled_back)
        self.assertTrue((self.current / "runtime").is_dir())
        lock = json.loads((self.current / "publish-runtime.lock").read_text())
        self.assertEqual(lock["dependencies"]["patchright"], "1.58.2")

    def test_rollback_restores_backup(self):
        result = up.upgrade(self.current, self.staging, lambda staged: {"ok": True})
        self.assertTrue(result.ok)
        up.rollback(self.current, Path(result.backup_dir))
        lock = json.loads((self.current / "publish-runtime.lock").read_text())
        self.assertEqual(lock["dependencies"]["patchright"], "1.58.2")
        self.assertFalse(list(self.current.glob("runtime.backup-*")))
        self.assertTrue((self.current / "runtime").is_dir())


if __name__ == "__main__":
    unittest.main()
