"""Issue #23: desktop rate-limit reminder/decision flow driven through the shared core preflight."""
from __future__ import annotations

import http.client
import json
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from helpers import FakeSau, make_clip, seeded_library_state, wait_until

from mixfleet.core import AppCore
from mixfleet.errors import ApiError
from mixfleet.server import create_server


class MutableClock:
    def __init__(self, start: datetime):
        self.value = start

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs) -> datetime:
        self.value = self.value + timedelta(**kwargs)
        return self.value


class DesktopRateLimitDecisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_rl_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake = FakeSau(self.tmp).start()
        self.addCleanup(self.fake.stop)
        self.video = make_clip(self.tmp / "videos" / "seed_001.mp4", 1.0, size="320x240")
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir()
        self.data_dir.joinpath("state.json").write_text(
            json.dumps(seeded_library_state(self.video), ensure_ascii=False), encoding="utf-8"
        )
        self.tz = timezone(timedelta(hours=8))
        self.clock = MutableClock(datetime(2026, 12, 23, 10, 0, 0, tzinfo=self.tz))
        self.fake.set_rules([
            {"match": ["douyin", "login"], "write_qr": True, "returncode": 0},
            {"match": ["xiaohongshu", "login"], "write_qr": True, "returncode": 0},
            {"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"},
            {"match": ["xiaohongshu", "upload-video"], "returncode": 0, "stdout": "upload submitted"},
        ])
        self.core = AppCore(data_dir=self.data_dir, now=self.clock, start_worker=True)
        self.addCleanup(lambda: self.core.shutdown())
        self.core.update_settings({"min_interval_minutes": 10, "max_per_account_per_day": 5})

    def reopen(self, start_worker: bool = True) -> AppCore:
        self.core.shutdown()
        self.core = AppCore(data_dir=self.data_dir, now=self.clock, start_worker=start_worker)
        return self.core

    def account(self, acc_id: str) -> dict:
        return [a for a in self.core.list_accounts() if a["id"] == acc_id][0]

    def add_and_login(self, platform: str, alias: str) -> dict:
        acc = self.core.add_account({"platform": platform, "alias": alias})
        self.core.start_login(acc["id"])
        wait_until(lambda: self.account(acc["id"])["status"] == "valid", timeout=20)
        return acc

    def publish(self, targets: list[dict], **fields) -> list[dict]:
        item = {"video_task_id": "mix_seed", "video_index": 1, "targets": targets}
        item.update(fields)
        return self.core.create_publish_tasks({"items": [item]})

    def wait_settled(self, task_id: str, timeout: float = 15.0) -> dict:
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] not in ("queued", "running"), timeout=timeout)
        return self.core.get_publish_task(task_id)

    def upload_calls(self, platform: str | None = None) -> list[list[str]]:
        calls = [c for c in self.fake.calls() if c[1:2] == ["upload-video"]]
        return [c for c in calls if platform is None or c[0] == platform]

    # ------------------------------------------------------------------ preflight / legacy reject

    def test_preflight_reports_hit_local_time_and_default_reject_still_409(self):
        dy = self.add_and_login("douyin", "主号")
        created = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.assertEqual(self.wait_settled(created[0]["id"])["status"], "completed")

        self.clock.advance(minutes=3)
        pre = self.core.preflight_publish_targets({"targets": [{"platform": "douyin", "account_id": dy["id"]}]})
        item = pre["items"][0]
        self.assertTrue(item["hit"])
        self.assertEqual(item["reason"], "interval")
        self.assertEqual(item["remaining_minutes"], 7)
        self.assertEqual(item["earliest_hms"], "10:10")
        self.assertEqual(item["earliest_at"], "2026-12-23 10:10")
        self.assertIn("本地时间", item["decision_hint"])
        self.assertIn("现在仍要发", item["decision_hint"])
        self.assertIn("到点自动发", item["decision_hint"])
        self.assertEqual(item["options"], ["override", "wait"])

        with self.assertRaises(ApiError) as ctx:
            self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="默认拒绝")
        self.assertEqual(ctx.exception.code, "rate_limited")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("频率保护", ctx.exception.message)
        self.assertTrue(ctx.exception.hint)

        self.clock.advance(minutes=10)
        pre = self.core.preflight_publish_targets({"targets": [{"platform": "douyin", "account_id": dy["id"]}]})
        self.assertFalse(pre["items"][0]["hit"])

    # ------------------------------------------------------------------ override

    def test_override_submits_attempt_counts_24h_resets_cooldown_and_records_event(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=2)

        created = self.publish(
            [
                {
                    "platform": "douyin",
                    "account_id": dy["id"],
                    "rate_limit_decision": "override",
                    "rate_limit_source": "desktop",
                    "rate_limit_reason": "活动截止前必须发出",
                }
            ],
            title="现在仍要发",
        )
        task = self.wait_settled(created[0]["id"])
        self.assertEqual(task["status"], "completed")
        rc = task["items"][0]
        self.assertEqual(rc["status"], "success")
        self.assertEqual(len(rc["attempts"]), 1)
        self.assertEqual(rc["rate_limit"]["decision"], "override")
        event = rc["rate_limit"]["override_event"]
        self.assertEqual(event["action"], "explicit_override")
        self.assertEqual(event["message"], "用户显式覆盖频率保护")
        self.assertEqual(event["source"], "desktop")
        self.assertEqual(event["user_reason"], "活动截止前必须发出")
        self.assertEqual(event["rate_limit_reason"], "interval")
        self.assertTrue(any("频率保护" in line for line in rc["log_tail"]))
        audit = task["rate_limit_override"]
        self.assertEqual(audit["message"], "用户显式覆盖频率保护")
        self.assertEqual(len(audit["events"]), 1)
        self.assertEqual(audit["events"][0]["receipt_id"], rc["id"])
        self.assertEqual(len(self.upload_calls("douyin")), 2)

        # The override attempt is counted: 24h count grows and cooldown restarts at 10:02.
        self.clock.advance(minutes=1)
        snap = self.core.preflight_publish_targets({"targets": [{"platform": "douyin", "account_id": dy["id"]}]})["items"][0]
        self.assertTrue(snap["hit"])
        self.assertEqual(snap["daily_count"], 2)
        self.assertEqual(snap["earliest_hms"], "10:12")
        self.assertEqual(snap["remaining_minutes"], 9)

    # ------------------------------------------------------------------ wait booking

    def test_wait_booking_persists_auto_submits_once_and_notifies(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=1)

        created = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            title="到点自动发",
        )
        task_id = created[0]["id"]
        task = self.core.get_publish_task(task_id)
        rc = task["items"][0]
        self.assertEqual(task["status"], "queued")
        self.assertEqual(rc["status"], "pending")
        self.assertEqual(rc["wait_until"], "2026-12-23 10:10")
        self.assertEqual(rc["wait_until_epoch_seconds"], int(datetime(2026, 12, 23, 10, 10, tzinfo=self.tz).timestamp()))
        self.assertIn("已登记到点自动发布", rc["message"])
        self.assertIn("10:10", task["hint"])
        bookings = self.core.list_publish_bookings()
        self.assertEqual(len(bookings), 1)
        self.assertEqual(bookings[0]["state"], "waiting")
        self.assertEqual(bookings[0]["wait_until"], "2026-12-23 10:10")
        self.assertEqual(len(self.upload_calls("douyin")), 1)

        self.clock.advance(minutes=2)
        import time
        time.sleep(0.4)
        self.assertEqual(self.core.get_publish_task(task_id)["items"][0]["status"], "pending")
        self.assertEqual(len(self.upload_calls("douyin")), 1)

        self.clock.advance(minutes=7)  # 10:10
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "completed", timeout=15)
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "completed")
        rc = task["items"][0]
        self.assertEqual(rc["attempts"][-1]["started_at"], "2026-12-23T10:10:00+08:00")
        self.assertEqual(rc["rate_limit"]["decision"], "wait")
        self.assertEqual(rc["rate_limit"]["wait_booking"]["submitted_at"], "2026-12-23T10:10:00+08:00")
        self.assertTrue(rc["rate_limit"]["wait_booking"]["auto"])
        self.assertEqual(len(self.upload_calls("douyin")), 2)
        time.sleep(0.5)
        self.assertEqual(len(self.upload_calls("douyin")), 2)
        self.assertEqual(self.core.list_publish_bookings(), [])

    def test_wait_booking_can_be_cancelled_and_never_submits(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=1)
        created = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            title="预约后取消",
        )
        task_id = created[0]["id"]
        rc_id = created[0]["items"][0]["id"]
        summary = self.core.decide_publish_rate_limit(task_id, {"receipt_id": rc_id, "decision": "discard"})
        self.assertEqual(summary["status"], "cancelled")
        self.assertEqual(summary["items"][0]["status"], "cancelled")
        self.assertIn("丢弃", summary["items"][0]["message"])
        self.assertEqual(self.core.list_publish_bookings(), [])

        self.clock.advance(minutes=20)
        import time
        time.sleep(0.4)
        self.assertEqual(self.core.get_publish_task(task_id)["items"][0]["status"], "cancelled")
        self.assertEqual(len(self.upload_calls("douyin")), 1)

    def test_booking_survives_restart_and_missed_due_prompts_send_now_or_discard(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=1)
        created = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            title="跨重启预约",
        )
        task_id = created[0]["id"]

        # Restart before due: booking still visible and fires when due.
        self.clock.advance(minutes=4)  # 10:05
        self.reopen(start_worker=True)
        bookings = self.core.list_publish_bookings()
        self.assertEqual(len(bookings), 1)
        self.assertEqual(bookings[0]["state"], "waiting")
        self.clock.advance(minutes=5)  # 10:10
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "completed", timeout=15)
        self.assertEqual(self.core.get_publish_task(task_id)["status"], "completed")
        self.assertEqual(len(self.upload_calls("douyin")), 2)

        # New booking missed while the app is closed -> next launch prompts 立即发送 / 丢弃.
        self.clock.advance(minutes=1)  # 10:11
        second = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            title="错过的预约",
        )
        missed_id = second[0]["id"]
        missed_rc = second[0]["items"][0]["id"]
        self.assertEqual(second[0]["items"][0]["wait_until"], "2026-12-23 10:20")
        self.clock.advance(minutes=15)  # 10:26, past due while "closed"
        self.reopen(start_worker=True)
        task = self.core.get_publish_task(missed_id)
        self.assertEqual(task["status"], "needs_decision")
        rc = task["items"][0]
        self.assertEqual(rc["status"], "needs_decision")
        self.assertTrue(rc["rate_limit"]["wait_missed"])
        self.assertIn("应用当时未运行", rc["message"])
        self.assertIn("立即发送", rc["hint"])
        self.assertIn("丢弃", rc["hint"])
        bookings = self.core.list_publish_bookings()
        self.assertEqual(len(bookings), 1)
        self.assertEqual(bookings[0]["state"], "missed")
        self.assertEqual(bookings[0]["wait_until"], "2026-12-23 10:20")
        import time
        time.sleep(0.4)
        self.assertEqual(len(self.upload_calls("douyin")), 2)  # not auto-submitted silently

        summary = self.core.decide_publish_rate_limit(missed_id, {"receipt_id": missed_rc, "decision": "send_now"})
        task = self.wait_settled(missed_id)
        self.assertEqual(task["status"], "completed")
        rc = task["items"][0]
        self.assertEqual(rc["status"], "success")
        self.assertEqual(rc["rate_limit"]["override_event"]["action"], "missed_booking_send_now")
        self.assertEqual(rc["attempts"][-1]["started_at"], "2026-12-23T10:26:00+08:00")
        self.assertEqual(len(self.upload_calls("douyin")), 3)
        self.assertEqual(self.core.list_publish_bookings(), [])

        # Another missed booking: choose 丢弃 -> cancelled, never submitted.
        self.clock.advance(minutes=1)  # 10:27
        third = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            title="丢弃的预约",
        )
        drop_id = third[0]["id"]
        drop_rc = third[0]["items"][0]["id"]
        self.clock.advance(minutes=10)  # past due
        self.reopen(start_worker=True)
        task = self.core.get_publish_task(drop_id)
        self.assertEqual(task["status"], "needs_decision")
        summary = self.core.decide_publish_rate_limit(drop_id, {"receipt_id": drop_rc, "decision": "discard"})
        self.assertEqual(summary["status"], "cancelled")
        self.assertEqual(summary["items"][0]["status"], "cancelled")
        self.assertIn("丢弃", summary["items"][0]["message"])
        self.assertEqual(len(self.upload_calls("douyin")), 3)
        self.assertEqual(self.core.list_publish_bookings(), [])

    def test_due_booking_hit_again_becomes_needs_decision_then_rebook_succeeds(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=1)  # 10:01
        booked = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            title="到点再命中",
        )
        task_id = booked[0]["id"]
        self.assertEqual(booked[0]["items"][0]["wait_until"], "2026-12-23 10:10")

        # Another explicit override at 10:08 pushes the cooldown out to 10:18.
        self.clock.advance(minutes=7)  # 10:08
        extra = self.publish(
            [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "override"}],
            title="插队一条",
        )
        self.assertEqual(self.wait_settled(extra[0]["id"])["status"], "completed")
        self.assertEqual(len(self.upload_calls("douyin")), 2)

        self.clock.advance(minutes=2)  # 10:10 -> booking fires, still cooling until 10:18
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "needs_decision", timeout=15)
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "needs_decision")
        rc = task["items"][0]
        self.assertEqual(rc["status"], "needs_decision")
        self.assertEqual(rc["attempts"], [])
        self.assertIn("频率保护", rc["message"])
        self.assertIn("现在仍要发", rc["hint"])
        self.assertIn("到点自动发", rc["hint"])
        self.assertIn("10:18", rc["hint"])
        self.assertTrue(rc["rate_limit"]["wait_due_hit"])
        self.assertEqual(rc["rate_limit"]["earliest_hms"], "10:18")
        self.assertEqual(rc["rate_limit"]["remaining_minutes"], 8)
        self.assertEqual(len(self.upload_calls("douyin")), 2)  # no silent submit or shift
        bookings = self.core.list_publish_bookings()
        self.assertEqual(len(bookings), 1)
        self.assertEqual(bookings[0]["state"], "due_hit")
        self.assertEqual(bookings[0]["wait_until"], "2026-12-23 10:10")

        # User picks 到点自动发 again -> new booking at 10:18, then submits exactly once.
        self.core.decide_publish_rate_limit(task_id, {"receipt_id": rc["id"], "decision": "wait"})
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "queued")
        self.assertEqual(task["items"][0]["wait_until"], "2026-12-23 10:18")
        self.assertEqual(self.core.list_publish_bookings()[0]["state"], "waiting")
        import time
        time.sleep(0.4)
        self.assertEqual(len(self.upload_calls("douyin")), 2)
        self.clock.advance(minutes=8)  # 10:18
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "completed", timeout=15)
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["items"][0]["rate_limit"]["wait_booking"]["wait_until"], "2026-12-23 10:18")
        self.assertEqual(len(self.upload_calls("douyin")), 3)
        time.sleep(0.4)
        self.assertEqual(len(self.upload_calls("douyin")), 3)

    # ------------------------------------------------------------------ scheduled / batch

    def test_scheduled_create_skips_cooldown_and_submit_hit_needs_decision(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=3)  # 10:03, still cooling until 10:10
        schedule = "2026-12-23 13:00"
        created = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="定时提醒", schedule=schedule)
        self.assertEqual(len(created), 1)  # scheduled create never fails with 409
        task_id = created[0]["id"]
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "needs_decision", timeout=15)
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "needs_decision")
        rc = task["items"][0]
        self.assertEqual(rc["status"], "needs_decision")
        self.assertEqual(rc["attempts"], [])
        self.assertIn("需要用户决策", task["error"])
        self.assertIn("现在仍要发", rc["hint"])
        self.assertIn("到点自动发", rc["hint"])
        self.assertEqual(rc["rate_limit"]["earliest_hms"], "10:10")
        self.assertEqual(len(self.upload_calls("douyin")), 1)  # no blocked submit, no port call

        # 现在仍要发 -> explicit override submits the scheduled post with --schedule.
        self.core.decide_publish_rate_limit(task_id, {"receipt_id": rc["id"], "decision": "override"})
        task = self.wait_settled(task_id)
        self.assertEqual(task["status"], "completed")
        rc = task["items"][0]
        self.assertEqual(rc["status"], "success")
        self.assertEqual(rc["rate_limit"]["override_event"]["action"], "explicit_override")
        call = self.upload_calls("douyin")[-1]
        self.assertEqual(call[call.index("--schedule") + 1], schedule)
        self.assertEqual(len(self.upload_calls("douyin")), 2)

        # A second scheduled task hitting at submit can choose 到点自动发 instead.
        self.clock.advance(minutes=1)  # 10:04
        schedule2 = "2026-12-23 14:00"
        second = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="定时预约", schedule=schedule2)
        task2 = second[0]["id"]
        wait_until(lambda: self.core.get_publish_task(task2)["status"] == "needs_decision", timeout=15)
        rc2 = self.core.get_publish_task(task2)["items"][0]
        self.core.decide_publish_rate_limit(task2, {"receipt_id": rc2["id"], "decision": "wait"})
        task2_view = self.core.get_publish_task(task2)
        self.assertEqual(task2_view["status"], "queued")
        self.assertEqual(task2_view["items"][0]["wait_until"], "2026-12-23 10:13")
        self.assertEqual(len(self.upload_calls("douyin")), 2)
        self.clock.advance(minutes=9)  # 10:13
        wait_until(lambda: self.core.get_publish_task(task2)["status"] == "completed", timeout=15)
        task2_view = self.core.get_publish_task(task2)
        self.assertEqual(task2_view["status"], "completed")
        call = self.upload_calls("douyin")[-1]
        self.assertEqual(call[call.index("--schedule") + 1], schedule2)
        self.assertEqual(len(self.upload_calls("douyin")), 3)

    def test_batch_limited_account_waits_while_other_account_submits(self):
        dy = self.add_and_login("douyin", "主号")
        xhs = self.add_and_login("xiaohongshu", "小号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="预热")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=1)  # 10:01

        created = self.publish(
            [
                {"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"},
                {"platform": "xiaohongshu", "account_id": xhs["id"]},
            ],
            title="批量测试",
        )
        task_id = created[0]["id"]
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "queued" and self.core.get_publish_task(task_id)["items"][1]["status"] == "success", timeout=15)
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "queued")  # xhs finished, dy wait booking stays
        dy_rc, xhs_rc = task["items"]
        self.assertEqual(dy_rc["status"], "pending")
        self.assertEqual(dy_rc["wait_until"], "2026-12-23 10:10")
        self.assertIn("已登记到点自动发布", dy_rc["message"])
        self.assertEqual(xhs_rc["status"], "success")
        self.assertEqual(len(self.upload_calls("xiaohongshu")), 1)
        self.assertEqual(len(self.upload_calls("douyin")), 1)

        self.clock.advance(minutes=9)  # 10:10
        wait_until(lambda: self.core.get_publish_task(task_id)["status"] == "completed", timeout=15)
        task = self.core.get_publish_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(len(self.upload_calls("douyin")), 2)
        self.assertEqual(len(self.upload_calls("xiaohongshu")), 1)

    # ------------------------------------------------------------------ HTTP routes

    def test_http_routes_preflight_bookings_and_decision(self):
        dy = self.add_and_login("douyin", "主号")
        first = self.publish([{"platform": "douyin", "account_id": dy["id"]}], title="第一条")
        self.wait_settled(first[0]["id"])
        self.clock.advance(minutes=1)
        stop = threading.Event()
        server = create_server(self.core, host="127.0.0.1", port=0, stop_event=stop)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        headers = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json", "Connection": "close"}

        def request(method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request(method, path, body=json.dumps(payload or {}).encode("utf-8"), headers=headers)
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()

        status, data = request("POST", "/api/publish/preflight", {"targets": [{"platform": "douyin", "account_id": dy["id"]}]})
        self.assertEqual(status, 200)
        self.assertTrue(data["items"][0]["hit"])
        status, data = request("POST", "/api/publish/tasks", {
            "items": [{
                "video_task_id": "mix_seed", "video_index": 1, "title": "HTTP 预约",
                "targets": [{"platform": "douyin", "account_id": dy["id"], "rate_limit_decision": "wait"}],
            }]
        })
        self.assertEqual(status, 201)
        task_id = data["tasks"][0]["id"]
        receipt_id = data["tasks"][0]["items"][0]["id"]
        status, data = request("GET", "/api/publish/bookings")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["bookings"]), 1)
        self.assertEqual(data["bookings"][0]["state"], "waiting")
        status, data = request("POST", f"/api/publish/tasks/{task_id}/decision", {"receipt_id": receipt_id, "decision": "discard"})
        self.assertEqual(status, 200)
        self.assertEqual(data["task"]["status"], "cancelled")
        status, data = request("GET", "/api/publish/bookings")
        self.assertEqual(data["bookings"], [])


if __name__ == "__main__":
    unittest.main()