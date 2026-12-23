"""Issue 09: five-platform login-page canary — pass/fail report names affected platforms + pages."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401

from mixfleet.publish import canary


def passing_cell(payload: dict) -> dict:
    return {
        "ok": True,
        "reason": "passed",
        "qr_render": {"ok": True, "value": "sel", "elapsed_ms": 900},
        "cookie_reuse": {"status": "ok", "ok": True, "detail": ""},
    }


def candidate() -> dict:
    return {"browser_key": "bundled-rev1208", "executable_path": "C:/x/chrome.exe", "channel_hint": ""}


class CanaryRunTest(unittest.TestCase):
    def test_all_platforms_pass(self):
        report = canary.run_canary(candidate(), passing_cell)
        self.assertTrue(report.ok)
        self.assertFalse(report.degraded)
        self.assertEqual([r["platform"] for r in report.results], list(canary.compat_matrix.PLATFORM_ORDER))
        self.assertTrue(all(r["page"].startswith("https://") for r in report.results))
        self.assertEqual([r["qr_ms"] for r in report.results], [900] * 5)

    def test_redesigned_page_fails_only_that_platform(self):
        def runner(payload: dict) -> dict:
            if payload["platform"] == "kuaishou":
                return {"ok": False, "reason": "failed: 登录表单未出现", "login_page": {"ok": False}, "qr_render": {"ok": False}}
            return passing_cell(payload)

        report = canary.run_canary(candidate(), runner)
        self.assertFalse(report.ok)
        failed = report.failed_platforms
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["platform"], "kuaishou")
        self.assertIn("passport.kuaishou.com", failed[0]["page"])
        self.assertIn("登录表单未出现", failed[0]["reason"])

    def test_probe_infrastructure_failure_is_degraded_not_a_page_failure(self):
        def runner(payload: dict) -> dict:
            return {"ok": False, "reason": "patchright-missing: ...", "runner_error": True}

        report = canary.run_canary(candidate(), runner)
        self.assertFalse(report.ok)
        self.assertTrue(report.degraded)
        self.assertTrue(all("patchright-missing" in r["reason"] for r in report.results))

    def test_missing_browser_candidate(self):
        report = canary.run_canary({"browser_key": "", "missing": True}, passing_cell)
        # The runner says pass; the canary itself does not judge candidate
        # existence — that is the resolver's job (covered in fault-injection tests).
        self.assertTrue(report.ok)


class CanaryReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_canary_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_markdown_names_affected_platform_and_page(self):
        def runner(payload: dict) -> dict:
            if payload["platform"] == "tencent":
                return {"ok": False, "reason": "failed: qr_render, login_page", "login_page": {"ok": False}, "qr_render": {"ok": False}}
            return passing_cell(payload)

        report = canary.run_canary(candidate(), runner)
        text = canary.render_canary_markdown(report)
        self.assertIn("五平台登录页 canary 报告", text)
        self.assertIn("受影响的平台与页面", text)
        self.assertIn("视频号", text)
        self.assertIn("channels.weixin.qq.com", text)
        paths = canary.persist_canary_report(report, self.tmp / "canary")
        data = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertFalse(data["ok"])
        self.assertEqual(len(data["results"]), 5)


if __name__ == "__main__":
    unittest.main()
