"""Desktop-side regression for stack probe A (runs the shared slice with real FFmpeg + fake publish engine)."""
from __future__ import annotations

import ast
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROBE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PROBE_ROOT.parent.parent
for p in (str(PROBE_ROOT / "shared"), str(PROBE_ROOT / "desktop"), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from mixfleet_slice import recover_persisted_task, run_slice  # noqa: E402
from run_slice import find_tool, load_schemas, make_material  # noqa: E402
from desktop_ports import DesktopAdapters  # noqa: E402


def _tool_or_none(name: str) -> str | None:
    try:
        return find_tool(name)
    except SystemExit:
        return None


FFMPEG = _tool_or_none("ffmpeg")
FFPROBE = _tool_or_none("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe not available for stack probe desktop slice")
class DesktopSliceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_probe_a_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fixture = json.loads((PROBE_ROOT / "fixtures" / "slice.fixture.json").read_text(encoding="utf-8"))
        self.material = self.tmp / "input" / self.fixture["material"]["name"]
        make_material(FFMPEG, self.material, 6.0)
        self.adapters = DesktopAdapters(
            ffmpeg=FFMPEG,
            ffprobe=FFPROBE,
            material_source=str(self.material),
            fake_engine=self.fixture["publish"]["fake_engine"],
        )

    def test_slice_import_mix_publish_receipt(self):
        result = run_slice(self.fixture, self.adapters, str(self.tmp / "run"), load_schemas())
        self.assertTrue(result["ok"])
        self.assertEqual(result["steps"]["import"]["imported_name"], self.fixture["material"]["name"])
        self.assertEqual(result["steps"]["probe"]["width"], 480)
        self.assertEqual(result["steps"]["probe"]["height"], 854)
        self.assertAlmostEqual(result["steps"]["probe"]["duration"], 6.0, delta=0.05)
        plan = result["steps"]["plan"]
        self.assertEqual(plan["contract"], "mixfleet.mix-plan")
        self.assertEqual(len(plan["items"]), 1)
        self.assertEqual(plan["items"][0]["filename"], "probe_001.mp4")
        self.assertEqual(plan["items"][0]["segments"], [{"role": "body", "material": self.fixture["material"]["name"]}])
        render = result["steps"]["render"]
        self.assertEqual((render["width"], render["height"]), (480, 854))
        self.assertAlmostEqual(render["duration"], 6.0, delta=0.15)
        self.assertGreater(render["bytes"], 0)
        self.assertTrue((self.tmp / "run" / "probe_001.mp4").is_file())
        receipt = result["steps"]["publish"]["receipt"]
        self.assertEqual(receipt["status"], "success")
        self.assertEqual(receipt["platform"], "douyin")
        self.assertEqual(receipt["alias"], "探针号")
        self.assertFalse(receipt["outcome_unknown"])
        self.assertEqual(result["steps"]["publish"]["payload"]["tags"], ["探针", "竖切"])
        self.assertEqual(
            result["transitions"],
            [
                {"kind": "receipt", "from": "pending", "to": "running"},
                {"kind": "receipt", "from": "running", "to": "success"},
            ],
        )
        methods = [c["method"] for c in result["boundary_calls"]]
        self.assertEqual(methods[0], "importMaterial")
        self.assertIn("probe", methods)
        self.assertIn("render", methods)
        self.assertIn("publish", methods)
        events = [e["event"] for e in result["task_log"]]
        self.assertIn("task.created", events)
        self.assertIn("step.succeeded", events)
        self.assertIn("task.completed", events)

    def test_shared_slice_stays_platform_neutral(self):
        tree = ast.parse((PROBE_ROOT / "shared" / "mixfleet_slice.py").read_text(encoding="utf-8"))
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        self.assertFalse({"subprocess", "ctypes", "winreg", "sys", "shutil", "threading"} & roots, roots)


class RecoveryRuleTest(unittest.TestCase):
    def test_running_mix_task_is_interrupted_and_retryable(self):
        out = recover_persisted_task({"task_id": "t", "kind": "mix_task", "status": "running"})
        self.assertEqual(out["status"], "interrupted")
        self.assertEqual(out["recovery"]["step_action"], "fail_retryable")

    def test_running_publish_task_is_outcome_unknown(self):
        out = recover_persisted_task({"task_id": "t", "kind": "publish_task", "status": "running"})
        self.assertEqual(out["status"], "interrupted")
        self.assertEqual(out["recovery"]["step_action"], "fail_outcome_unknown")

    def test_completed_task_is_kept(self):
        out = recover_persisted_task({"task_id": "t", "kind": "mix_task", "status": "completed"})
        self.assertEqual(out["status"], "completed")
        self.assertTrue(out["terminal"])


if __name__ == "__main__":
    unittest.main()
