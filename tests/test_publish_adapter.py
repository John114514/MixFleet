"""Seam 2: publish adapter driven through a recording fake `sau` (never touches the network)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from helpers import FakeSau, make_clip, seeded_library_state, wait_until

from mixfleet.core import AppCore
from mixfleet.errors import ApiError

class PublishAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_pub_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake = FakeSau(self.tmp).start()
        self.addCleanup(self.fake.stop)
        self.video = make_clip(self.tmp / "videos" / "seed_001.mp4", 1.0, size="320x240")
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir()
        self.data_dir.joinpath("state.json").write_text(json.dumps(seeded_library_state(self.video), ensure_ascii=False), encoding="utf-8")
        self.core = AppCore(data_dir=self.data_dir, start_worker=True)
        self.addCleanup(self.core.shutdown)
        self.core.update_settings({
            "min_interval_minutes": 0,
            "max_per_account_per_day": 50,
        })

    def account(self, acc_id):
        return [a for a in self.core.list_accounts() if a["id"] == acc_id][0]

    def login(self, acc):
        """Drive the real login flow against the fake sau and wait until the account is valid."""
        self.fake.set_rules([{"match": [acc["platform"], "login"], "write_qr": True, "returncode": 0}])
        self.core.start_login(acc["id"])
        wait_until(lambda: self.account(acc["id"])["status"] == "valid", timeout=20)
        return self.account(acc["id"])

    def add_account(self, platform, alias):
        return self.core.add_account({"platform": platform, "alias": alias})

    def wait_pub(self, task_id, timeout=30.0):
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] not in ("queued", "running"), timeout=timeout)
        return self.core.get_publish_task(task_id)

    def publish(self, targets, **fields):
        item = {"video_task_id": "mix_seed", "video_index": 1, "targets": targets}
        item.update(fields)
        return self.core.create_publish_tasks({"items": [item]})

    def upload_calls(self, platform):
        return [c for c in self.fake.calls() if c[:2] == [platform, "upload-video"]]

    def test_login_shows_qr_and_saves_cookie_locally(self):
        self.fake.set_rules([{"match": ["douyin", "login"], "write_qr": True, "sleep": 0.6, "returncode": 0}])
        acc = self.add_account("douyin", "主号")
        self.assertRegex(acc["sau_account"], r"^主号-[0-9a-f]{4}$")
        self.core.start_login(acc["id"])
        wait_until(lambda: (self.account(acc["id"])["login"] or {}).get("qr_found"), timeout=15)
        qr_path = self.core.login_qr_path(acc["id"])
        self.assertTrue(qr_path.is_file())
        self.assertTrue(qr_path.name.startswith("douyin_" + acc["sau_account"] + "_login_qrcode_"))
        wait_until(lambda: self.account(acc["id"])["status"] == "valid", timeout=15)
        row = self.account(acc["id"])
        self.assertEqual(row["login"]["status"], "succeeded")
        self.assertTrue(row["cookie_present"])
        self.assertIn("douyin_" + acc["sau_account"] + ".json", self.fake.cookie_files())
        self.assertEqual(self.fake.calls()[-1], ["douyin", "login", "--account", acc["sau_account"]])

    def test_upload_maps_arguments_and_retries_only_failed_receipts(self):
        self.fake.set_rules([
            {"match": ["douyin", "login"], "write_qr": True, "returncode": 0},
            {"match": ["xiaohongshu", "login"], "write_qr": True, "returncode": 0},
            {"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"},
            {"match": ["xiaohongshu", "upload-video"], "returncode": 1, "stderr": "cookie is expired", "stdout": ""},
        ])
        dy = self.add_account("douyin", "主号")
        xhs = self.add_account("xiaohongshu", "小号")
        for acc in (dy, xhs):
            self.core.start_login(acc["id"])
        wait_until(lambda: all((self.account(a["id"])["login"] or {}).get("status") == "succeeded" for a in (dy, xhs)), timeout=20)
        created = self.publish([{"platform": "douyin", "account_id": dy["id"]}, {"platform": "xiaohongshu", "account_id": xhs["id"]}],
                               title="发布标题", desc="描述文案", tags="#测试, demo 生活")
        self.assertEqual(len(created), 1)
        task_id = created[0]["id"]
        task = self.wait_pub(task_id)
        self.assertEqual(task["status"], "partial")
        receipts = {r["platform"]: r for r in task["items"]}
        self.assertEqual(receipts["douyin"]["status"], "success")
        self.assertEqual(receipts["xiaohongshu"]["status"], "failed")
        self.assertIn("cookie is expired", receipts["xiaohongshu"]["message"])
        self.assertTrue(receipts["xiaohongshu"]["hint"])
        calls = self.upload_calls("douyin")
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call[call.index("--account") + 1], dy["sau_account"])
        self.assertEqual(call[call.index("--file") + 1], str(self.video))
        self.assertEqual(call[call.index("--title") + 1], "发布标题")
        self.assertEqual(call[call.index("--desc") + 1], "描述文案")
        self.assertEqual(call[call.index("--tags") + 1], "测试,demo,生活")
        self.assertNotIn("--schedule", call)
        self.assertEqual(len(self.upload_calls("xiaohongshu")), 1)
        # A login/cookie failure marks the account expired; the user must re-login before retrying.
        self.assertEqual(self.account(xhs["id"])["status"], "expired")
        self.login(xhs)
        self.fake.set_rules([{"match": ["xiaohongshu", "upload-video"], "returncode": 0, "stdout": "upload submitted"}])
        self.core.retry_publish_task(task_id)
        task = self.wait_pub(task_id)
        self.assertEqual(task["status"], "completed")
        receipts = {r["platform"]: r for r in task["items"]}
        self.assertEqual(receipts["xiaohongshu"]["status"], "success")
        self.assertEqual(len(self.upload_calls("douyin")), 1)
        self.assertEqual(len(self.upload_calls("xiaohongshu")), 2)
        full = self.core.get_publish_task(task_id)
        xrc = [r for r in full["items"] if r["platform"] == "xiaohongshu"][0]
        self.assertEqual([a["status"] for a in xrc["attempts"]], ["failed", "success"])
    def test_check_maps_valid_and_expired(self):
        acc = self.add_account("douyin", "主号")
        self.fake.set_rules([{"match": ["douyin", "check"], "returncode": 0, "stdout": "valid"}])
        self.core.start_check([acc["id"]])
        wait_until(lambda: not self.account(acc["id"])["checking"], timeout=15)
        self.assertEqual(self.account(acc["id"])["status"], "valid")
        self.fake.set_rules([{"match": ["douyin", "check"], "returncode": 0, "stdout": "invalid"}])
        self.core.start_check([acc["id"]])
        wait_until(lambda: self.account(acc["id"])["status"] == "expired", timeout=15)
        self.assertIn("重新扫码", self.account(acc["id"])["status_message"])
        self.assertEqual(self.fake.calls()[-1], ["douyin", "check", "--account", acc["sau_account"]])

    def test_scheduled_upload_and_platform_limits(self):
        dy = self.add_account("douyin", "主号")
        self.login(dy)
        self.fake.set_rules([{"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"}])
        bjh = self.add_account("baijiahao", "百家号")
        sched = (self.core.now() + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        created = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="定时标题", schedule=sched)
        task = self.wait_pub(created[0]["id"])
        self.assertEqual(task["status"], "completed")
        self.assertIn("定时", task["items"][0]["message"])
        call = self.upload_calls("douyin")[0]
        self.assertEqual(call[call.index("--schedule") + 1], sched)
        with self.assertRaises(ApiError) as ctx:
            self.publish([{"platform": "baijiahao", "account_id": bjh["id"]}], title="标题", schedule=sched)
        self.assertIn("不支持定时", ctx.exception.message)
        self.assertTrue(ctx.exception.hint)
        xhs = self.add_account("xiaohongshu", "小号")
        with self.assertRaises(ApiError) as ctx:
            self.publish([{"platform": "xiaohongshu", "account_id": xhs["id"]}], title="这是一条超过二十个字的标题用来测试小红书标题上限")
        self.assertIn("20", ctx.exception.message)
        self.assertTrue(ctx.exception.hint)
        with self.assertRaises(ApiError) as ctx:
            self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="   ")
        self.assertIn("标题", ctx.exception.message)

    def test_rate_limit_protects_accounts_even_for_scheduled_items(self):
        dy = self.add_account("douyin", "主号")
        self.login(dy)
        self.fake.set_rules([{"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"}])
        self.core.update_settings({"min_interval_minutes": 10, "max_per_account_per_day": 5})
        created = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        task = self.wait_pub(created[0]["id"])
        self.assertEqual(task["status"], "completed")
        # Default API callers keep the legacy 409 / rate_limited behavior.
        with self.assertRaises(ApiError) as ctx:
            self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="紧接着又发")
        self.assertEqual(ctx.exception.code, "rate_limited")
        self.assertIn("频率保护", ctx.exception.message)
        self.assertTrue(ctx.exception.hint)
        self.core.update_settings({"min_interval_minutes": 0, "max_per_account_per_day": 1})
        sched = (self.core.now() + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        # Scheduled creation skips the current cooldown; a submit-time hit becomes
        # 「需要用户决策」 instead of silently blocking the receipt.
        scheduled = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="定时第二条", schedule=sched)
        task2 = self.wait_pub(scheduled[0]["id"])
        self.assertEqual(task2["status"], "needs_decision")
        rc = task2["items"][0]
        self.assertEqual(rc["status"], "needs_decision")
        self.assertIn("频率保护", rc["message"])
        self.assertIn("现在仍要发", rc["hint"])
        self.assertIn("到点自动发", rc["hint"])
        self.assertEqual(rc["attempts"], [])
        self.assertEqual(len(self.upload_calls("douyin")), 1)

    def test_receipts_persist_across_restart(self):
        dy = self.add_account("douyin", "主号")
        self.login(dy)
        self.fake.set_rules([{"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"}])
        created = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="持久化标题")
        task_id = created[0]["id"]
        self.wait_pub(task_id)
        self.core.shutdown()
        reopened = AppCore(data_dir=self.data_dir, start_worker=False)
        try:
            task = reopened.get_publish_task(task_id)
            self.assertEqual(task["title"], "持久化标题")
            self.assertEqual(task["items"][0]["status"], "success")
            self.assertEqual(task["items"][0]["returncode"], 0)
            self.assertEqual(task["items"][0]["attempts"][-1]["status"], "success")
            listed = reopened.list_publish_tasks()
            self.assertTrue(any(x["id"] == task_id and x["counts"]["success"] == 1 for x in listed))
            self.assertEqual([a["alias"] for a in reopened.list_accounts()], ["主号"])
        finally:
            reopened.shutdown()


if __name__ == "__main__":
    unittest.main()
