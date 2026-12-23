"""Issue 09: compatibility matrix core — cells, aggregation, report rendering.

The real browser probe is injected as a stub so tests never touch a network or
a browser; the payload script itself is smoke-tested separately and skips when
patchright is missing.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401  (adds repo root to sys.path)

from mixfleet.publish import compat_matrix as cm

PROBE_PAYLOAD = ROOT / "mixfleet" / "publish" / "_compat_probe.py"


def passing_cell(payload: dict) -> dict:
    return {
        "ok": True,
        "reason": "passed",
        "browser_version": {"ok": True, "value": "145.0"},
        "login_page": {"ok": True, "value": "https://example/login", "elapsed_ms": 820},
        "qr_render": {"ok": True, "value": "selector-1", "elapsed_ms": 1450},
        "cookie_reuse": {"status": "ok", "ok": True, "detail": "still logged in"},
    }


def failing_cell(reason: str, *, runner_error: bool = False):
    def runner(payload: dict) -> dict:
        out = {"ok": False, "reason": reason, "login_page": {"ok": False, "value": ""}, "qr_render": {"ok": False, "value": ""}}
        if runner_error:
            out["runner_error"] = True
        return out

    return runner


def candidates() -> list[dict]:
    return [
        {"browser_key": "bundled-rev1208", "executable_path": "C:/x/chrome.exe", "channel_hint": ""},
        {"browser_key": "chrome", "executable_path": "", "channel_hint": "chrome"},
    ]


class MatrixCellsTest(unittest.TestCase):
    def test_grid_is_candidates_times_five_platforms(self):
        cells = cm.matrix_cells(candidates())
        self.assertEqual(len(cells), 10)
        self.assertEqual([c.platform for c in cells[:5]], list(cm.PLATFORM_ORDER))
        self.assertEqual(cells[0].browser_key, "bundled-rev1208")
        self.assertEqual(cells[5].browser_key, "chrome")

    def test_plan_covers_five_platforms_with_real_launch_modes(self):
        self.assertEqual(set(cm.PLATFORM_LOGIN_PLAN), {"douyin", "xiaohongshu", "tencent", "kuaishou", "baijiahao"})
        for key, plan in cm.PLATFORM_LOGIN_PLAN.items():
            with self.subTest(platform=key):
                self.assertTrue(plan["login_url"].startswith("https://"))
                self.assertTrue(plan["qr_selectors"])
                if plan["launch"]:
                    self.assertIn("channel", plan["launch"])
        # tencent keeps upstream's own system-Chrome channel default.
        self.assertEqual(cm.PLATFORM_LOGIN_PLAN["tencent"]["launch"]["channel"], "chrome")
        self.assertEqual(cm.PLATFORM_LOGIN_PLAN["douyin"]["launch"]["channel"], "chromium")
        self.assertIn("--disable-blink-features=AutomationControlled", cm.PLATFORM_LOGIN_PLAN["douyin"]["launch"]["args"])

    def test_cookie_states_flow_into_cells(self):
        cells = cm.matrix_cells([{"browser_key": "chrome"}], cookie_states={"douyin": "C:/cookies/douyin_x.json"})
        self.assertEqual(cells[0].cookie_state, "C:/cookies/douyin_x.json")
        self.assertEqual(cells[1].cookie_state, "")

    def test_unknown_platform_raises(self):
        with self.assertRaises(ValueError):
            cm.matrix_cells([{"browser_key": "chrome"}], platforms=["douyin", "nope"])


class MatrixRunTest(unittest.TestCase):
    def test_all_passing_cells_produce_ok_report_with_qr_timings(self):
        report = cm.run_compat_matrix(candidates(), passing_cell)
        self.assertTrue(report.ok)
        self.assertFalse(report.degraded)
        self.assertEqual(len(report.cells), 10)
        self.assertEqual(report.browsers, ["bundled-rev1208", "chrome"])
        qr_cells = [c for c in report.cells if c["qr_ms"] is not None]
        self.assertEqual(len(qr_cells), 10)
        self.assertEqual(report.cells[0]["cookie_reuse"]["status"], "ok")

    def test_failing_cell_records_reason_without_blocking_others(self):
        def runner(payload: dict) -> dict:
            if payload["browser_key"] == "chrome" and payload["platform"] == "tencent":
                return failing_cell("launch-failed: channel chrome not found")(payload)
            return passing_cell(payload)

        report = cm.run_compat_matrix(candidates(), runner)
        self.assertFalse(report.ok)
        bad = next(c for c in report.cells if c["browser_key"] == "chrome" and c["platform"] == "tencent")
        self.assertIn("channel chrome not found", bad["reason"])
        good = next(c for c in report.cells if c["browser_key"] == "bundled-rev1208" and c["platform"] == "tencent")
        self.assertTrue(good["ok"])

    def test_runner_errors_mark_report_degraded(self):
        report = cm.run_compat_matrix(candidates()[:1], failing_cell("patchright-missing", runner_error=True))
        self.assertFalse(report.ok)
        self.assertTrue(report.degraded)
        self.assertTrue(all(c["runner_error"] for c in report.cells))

    def test_cell_runner_crash_is_a_cell_failure_not_a_crash(self):
        def runner(payload: dict) -> dict:
            raise RuntimeError("boom")

        report = cm.run_compat_matrix(candidates()[:1], runner)
        self.assertFalse(report.ok)
        self.assertIn("boom", report.cells[0]["reason"])


class ReportRenderingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_matrix_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_markdown_contains_grid_limitations_and_publish_record(self):
        report = cm.run_compat_matrix(
            candidates()[:1],
            passing_cell,
            douyin_publish={"status": "success", "account": "主号", "title": "测试视频"},
        )
        text = cm.render_markdown(report)
        self.assertIn("兼容性矩阵报告", text)
        self.assertIn("| 浏览器 | 平台 |", text)
        self.assertIn("抖音真实发布记录", text)
        self.assertIn("已知不可解决组合", text)
        self.assertIn("视频号 × 内置 rev1208", text)
        self.assertIn("替代路径", text)

    def test_persist_writes_json_and_markdown(self):
        report = cm.run_compat_matrix(candidates()[:1], passing_cell)
        paths = cm.persist_report(report, self.tmp / "compat-matrix")
        data = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertTrue(data["ok"])
        self.assertTrue(Path(paths["markdown"]).is_file())
        self.assertEqual(len(data["cells"]), 5)
        self.assertTrue(data["known_limitations"])


class PayloadSmokeTest(unittest.TestCase):
    def test_payload_reports_missing_patchright_as_runner_error(self):
        try:
            import patchright  # noqa: F401
        except ImportError:
            pass
        else:
            self.skipTest("patchright installed; real probe would run a browser")
        import subprocess

        payload = {
            "browser_key": "chrome",
            "platform": "douyin",
            "plan": cm.PLATFORM_LOGIN_PLAN["douyin"],
        }
        proc = subprocess.run(
            [sys.executable, str(PROBE_PAYLOAD), json.dumps(payload)],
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
            import _compat_probe as probe

            plan = {"login_url": "https://x"}
            self.assertEqual(
                probe.parse_args(["probe", json.dumps({"platform": "douyin", "plan": plan, "timeout_ms": 9000})]),
                {"browser_key": "", "platform": "douyin", "executable_path": "", "channel_hint": "", "cookie_state": "", "timeout_ms": 9000, "plan": plan},
            )
            self.assertEqual(probe.parse_args(["probe"])["plan"], {})
        finally:
            sys.path.pop(0)


if __name__ == "__main__":
    unittest.main()
