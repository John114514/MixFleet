"""Seam 3: task queue and state persistence (restart recovery, pause, stop, retry)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FFMPEG, FFPROBE, make_assets, make_clip, wait_until

from mixfleet.core import AppCore
from mixfleet.pipeline.runner import CancelledError

STAMP = "2026-01-01T10:00:00+08:00"


class QueuePersistenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_queue_"))
        cls.assets = make_assets(cls.tmp / "assets")
        os.environ["MIXFLEET_FFMPEG"] = FFMPEG
        os.environ["MIXFLEET_FFPROBE"] = FFPROBE
        cls._data_counter = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def data_dir(self) -> Path:
        QueuePersistenceTest._data_counter += 1
        return self.tmp / ("data_%d" % self._data_counter)

    def payload(self, **over):
        base = {
            "hooks_dir": str(self.assets["hooks"]),
            "bodies_dir": str(self.assets["bodies"]),
            "endings_dir": str(self.assets["endings"]),
            "bgm_dir": "",
            "count": 2,
            "aspect": "source",
            "resolution": "480p",
            "transition": "none",
            "transition_duration": 0,
            "title_mode": "none",
            "titles_text": "",
            "variant_mirror": False,
            "variant_color": False,
            "name_prefix": "q",
        }
        base.update(over)
        return base

    def renderer(self, calls, gates=None):
        """Controlled stand-in for the FFmpeg renderer; optional gates block a named output."""
        gates = gates or {}

        def render(*, tools, cfg, item, output_path, workdir, control, probe_cache=None, on_progress=None, on_log=None):
            name = item["filename"]
            calls.append(name)
            gate = gates.get(name)
            if gate is not None:
                while not gate.is_set():
                    if control.stop_requested:
                        raise CancelledError("stopped by test")
                    time.sleep(0.02)
            if control.stop_requested:
                raise CancelledError("stopped by test")
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"stub:" + name.encode("utf-8"))
            if on_log:
                on_log("stub render " + name)
            if on_progress:
                on_progress(1.0)
            return {"duration": 1.0, "width": 320, "height": 240, "has_audio": True, "size": out.stat().st_size}

        return render

    # ------------------------------------------------------------------ persistence

    def test_completed_task_survives_restart(self):
        data = self.data_dir()
        core = AppCore(data_dir=data, start_worker=True)
        self.addCleanup(core.shutdown)
        task = core.create_mix_task(self.payload())
        self.assertTrue(core.wait_idle(120), "mix worker did not finish in time")
        done = core.get_mix_task(task["id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        out_dir = Path(done["output_dir"])
        self.assertTrue((out_dir / "q_001.mp4").is_file())
        self.assertTrue((out_dir / "q_002.mp4").is_file())
        core.shutdown()

        # state.json on disk is valid JSON and already contains the finished task.
        raw = json.loads((data / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["mix_tasks"][0]["id"], task["id"])
        self.assertEqual(raw["mix_tasks"][0]["status"], "completed")

        reopened = AppCore(data_dir=data, start_worker=False)
        self.addCleanup(reopened.shutdown)
        again = reopened.get_mix_task(task["id"])
        self.assertEqual(again["status"], "completed")
        self.assertEqual([it["status"] for it in again["items"]], ["success", "success"])
        self.assertEqual(again["output_dir"], done["output_dir"])
        self.assertAlmostEqual(again["progress"], 1.0)
        self.assertEqual(again["items"][0]["size"], done["items"][0]["size"])
        lib = reopened.library()
        self.assertEqual([row["filename"] for row in lib], ["q_001.mp4", "q_002.mp4"])
        listed = reopened.list_mix_tasks()
        self.assertEqual(listed[0]["id"], task["id"])
        self.assertEqual(listed[0]["counts"]["success"], 2)

    def test_queued_task_is_resumed_after_restart(self):
        data = self.data_dir()
        first = AppCore(data_dir=data, start_worker=False)
        task = first.create_mix_task(self.payload())
        self.assertEqual(task["status"], "queued")
        self.assertEqual([it["status"] for it in task["items"]], ["pending", "pending"])
        first.shutdown()

        second = AppCore(data_dir=data, start_worker=True)
        self.addCleanup(second.shutdown)
        self.assertTrue(second.wait_idle(120), "queued task was not picked up after restart")
        done = second.get_mix_task(task["id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual([it["status"] for it in done["items"]], ["success", "success"])
        out_dir = Path(done["output_dir"])
        self.assertTrue((out_dir / "q_001.mp4").is_file())
        self.assertTrue((out_dir / "q_002.mp4").is_file())

    def test_running_tasks_are_marked_interrupted_and_can_be_retried(self):
        data = self.data_dir()
        first = AppCore(data_dir=data, start_worker=False)
        task = first.create_mix_task(self.payload(count=3))
        task_id = task["id"]
        first.shutdown()

        raw = json.loads((data / "state.json").read_text(encoding="utf-8"))
        mix = raw["mix_tasks"][0]
        out_dir = Path(mix["output_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        seed = make_clip(out_dir / "q_001.mp4", 0.4, size="320x240", color="blue")
        seed_bytes = seed.read_bytes()
        mix.update({"status": "running", "current_item": 2, "started_at": STAMP})
        items = mix["items"]
        items[0].update(
            {"status": "success", "progress": 1.0, "output_path": str(seed), "size": len(seed_bytes), "finished_at": STAMP, "attempts": 1}
        )
        items[1].update({"status": "running", "progress": 0.5, "started_at": STAMP, "attempts": 1})
        raw["publish_tasks"] = [
            {
                "id": "pub_x",
                "kind": "publish",
                "status": "running",
                "created_at": STAMP,
                "started_at": STAMP,
                "finished_at": None,
                "pause_requested": False,
                "cancel_requested": False,
                "current_item": "rc_2",
                "error": "",
                "hint": "",
                "video_task_id": mix["id"],
                "video_index": 1,
                "video_path": str(seed),
                "video_name": seed.name,
                "video_url": "",
                "title": "中断测试",
                "desc": "",
                "tags": [],
                "schedule": "",
                "items": [
                    {
                        "id": "rc_1",
                        "platform": "douyin",
                        "platform_name": "抖音",
                        "account_id": "acc_1",
                        "alias": "主号",
                        "sau_account": "主号-0001",
                        "status": "success",
                        "message": "发布成功，平台已受理。",
                        "hint": "",
                        "schedule": "",
                        "returncode": 0,
                        "started_at": STAMP,
                        "finished_at": STAMP,
                        "attempts": [{"started_at": STAMP, "finished_at": STAMP, "status": "success", "returncode": 0, "message": "ok"}],
                        "log_tail": [],
                    },
                    {
                        "id": "rc_2",
                        "platform": "xiaohongshu",
                        "platform_name": "小红书",
                        "account_id": "acc_2",
                        "alias": "小号",
                        "sau_account": "小号-0002",
                        "status": "running",
                        "message": "正在提交到平台，请稍候……",
                        "hint": "",
                        "schedule": "",
                        "returncode": None,
                        "started_at": STAMP,
                        "finished_at": None,
                        "attempts": [{"started_at": STAMP, "finished_at": None, "status": "running", "returncode": None, "message": ""}],
                        "log_tail": [],
                    },
                ],
            }
        ]
        (data / "state.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        recovered = AppCore(data_dir=data, start_worker=False)
        self.addCleanup(recovered.shutdown)
        got = recovered.get_mix_task(task_id)
        self.assertEqual(got["status"], "interrupted")
        self.assertIn("中断", got["error"])
        self.assertTrue(got["hint"])
        self.assertIsNone(got["current_item"])
        self.assertEqual([it["status"] for it in got["items"]], ["success", "failed", "pending"])
        self.assertEqual(got["items"][0]["output_path"], str(seed))
        self.assertIn("中断", got["items"][1]["error"])
        self.assertTrue(got["items"][1]["hint"])
        self.assertEqual(got["items"][1]["progress"], 0.0)
        persisted = json.loads((data / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["mix_tasks"][0]["status"], "interrupted")

        pub = recovered.get_publish_task("pub_x")
        self.assertEqual(pub["status"], "interrupted")
        self.assertIn("中断", pub["error"])
        self.assertIsNone(pub["current_item"])
        receipts = {r["id"]: r for r in pub["items"]}
        self.assertEqual(receipts["rc_1"]["status"], "success")
        self.assertEqual(receipts["rc_2"]["status"], "failed")
        self.assertIn("中断", receipts["rc_2"]["message"])
        self.assertIn("平台后台", receipts["rc_2"]["hint"])
        self.assertEqual(receipts["rc_2"]["attempts"][-1]["status"], "failed")
        recovered.shutdown()

        # Re-open with a worker and a controlled renderer: retry regenerates only the unfinished items.
        reopened = AppCore(data_dir=data, start_worker=True)
        self.addCleanup(reopened.shutdown)
        calls: list[str] = []
        with mock.patch("mixfleet.core.render_item", new=self.renderer(calls)):
            retried = reopened.retry_mix_task(task_id)
            self.assertEqual(retried["status"], "queued")
            self.assertEqual([it["status"] for it in retried["items"]], ["success", "pending", "pending"])
            self.assertTrue(reopened.wait_idle(30), "worker did not finish the retried task")
        done = reopened.get_mix_task(task_id)
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual([it["status"] for it in done["items"]], ["success", "success", "success"])
        self.assertEqual(calls, ["q_002.mp4", "q_003.mp4"])
        self.assertEqual(seed.read_bytes(), seed_bytes, "already finished item must be kept untouched")
        self.assertTrue((out_dir / "q_002.mp4").is_file())
        self.assertTrue((out_dir / "q_003.mp4").is_file())
        self.assertEqual([it["attempts"] for it in done["items"]], [1, 2, 1])

    # ------------------------------------------------------------------ queue control

    def test_pause_resume_running_task(self):
        data = self.data_dir()
        core = AppCore(data_dir=data, start_worker=True)
        self.addCleanup(core.shutdown)
        calls: list[str] = []
        gates = {"q_001.mp4": threading.Event()}
        with mock.patch("mixfleet.core.render_item", new=self.renderer(calls, gates)):
            task = core.create_mix_task(self.payload(count=3))
            task_id = task["id"]
            wait_until(lambda: core.get_mix_task(task_id)["items"][0]["status"] == "running", timeout=10)
            paused = core.pause_mix_task(task_id)
            self.assertTrue(paused["pause_requested"])
            gates["q_001.mp4"].set()
            wait_until(lambda: core.get_mix_task(task_id)["status"] == "paused", timeout=10)
            mid = core.get_mix_task(task_id)
            self.assertEqual([it["status"] for it in mid["items"]], ["success", "pending", "pending"])
            self.assertFalse(mid["pause_requested"])
            self.assertIsNone(mid["current_item"])
            self.assertEqual(calls, ["q_001.mp4"])
            time.sleep(0.3)
            self.assertEqual(calls, ["q_001.mp4"], "paused task must not process more items")
            self.assertEqual(core.get_mix_task(task_id)["status"], "paused")

            resumed = core.resume_mix_task(task_id)
            self.assertEqual(resumed["status"], "queued")
            self.assertTrue(core.wait_idle(30))
        done = core.get_mix_task(task_id)
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual([it["status"] for it in done["items"]], ["success", "success", "success"])
        self.assertEqual(calls, ["q_001.mp4", "q_002.mp4", "q_003.mp4"])
        out_dir = Path(done["output_dir"])
        for name in ("q_001.mp4", "q_002.mp4", "q_003.mp4"):
            self.assertTrue((out_dir / name).is_file())

    def test_cancel_stops_running_task_and_retry_finishes_it(self):
        data = self.data_dir()
        core = AppCore(data_dir=data, start_worker=True)
        self.addCleanup(core.shutdown)
        calls: list[str] = []
        gates = {"s_001.mp4": threading.Event()}
        with mock.patch("mixfleet.core.render_item", new=self.renderer(calls, gates)):
            task = core.create_mix_task(self.payload(count=3, name_prefix="s"))
            task_id = task["id"]
            wait_until(lambda: core.get_mix_task(task_id)["items"][0]["status"] == "running", timeout=10)
            core.cancel_mix_task(task_id)
            wait_until(lambda: core.get_mix_task(task_id)["status"] == "cancelled", timeout=10)
            stopped = core.get_mix_task(task_id)
            self.assertEqual([it["status"] for it in stopped["items"]], ["cancelled", "cancelled", "cancelled"])
            self.assertEqual([it["progress"] for it in stopped["items"]], [0.0, 0.0, 0.0])
            self.assertIn("手动停止", stopped["error"])
            self.assertEqual(calls, ["s_001.mp4"])
            out_dir = Path(stopped["output_dir"])
            self.assertFalse((out_dir / "s_001.mp4").exists(), "cancelled item must not leave an output file")

            gates.pop("s_001.mp4")
            retried = core.retry_mix_task(task_id)
            self.assertEqual(retried["status"], "queued")
            self.assertEqual([it["status"] for it in retried["items"]], ["pending", "pending", "pending"])
            self.assertTrue(core.wait_idle(30))
        done = core.get_mix_task(task_id)
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual([it["status"] for it in done["items"]], ["success", "success", "success"])
        self.assertEqual(calls, ["s_001.mp4", "s_001.mp4", "s_002.mp4", "s_003.mp4"])
        self.assertEqual([it["attempts"] for it in done["items"]], [2, 1, 1])
        for name in ("s_001.mp4", "s_002.mp4", "s_003.mp4"):
            self.assertTrue((out_dir / name).is_file())

    def test_queued_task_can_be_cancelled_or_paused_before_it_runs(self):
        data = self.data_dir()
        core = AppCore(data_dir=data, start_worker=True)
        self.addCleanup(core.shutdown)
        calls: list[str] = []
        gates = {"b_001.mp4": threading.Event()}
        with mock.patch("mixfleet.core.render_item", new=self.renderer(calls, gates)):
            busy = core.create_mix_task(self.payload(count=1, name_prefix="b"))
            wait_until(lambda: core.get_mix_task(busy["id"])["items"][0]["status"] == "running", timeout=10)

            dropped = core.create_mix_task(self.payload(count=1, name_prefix="c"))
            self.assertEqual(core.cancel_mix_task(dropped["id"])["status"], "cancelled")
            held = core.create_mix_task(self.payload(count=1, name_prefix="d"))
            self.assertEqual(held["status"], "queued")
            paused = core.pause_mix_task(held["id"])
            self.assertEqual(paused["status"], "paused")
            self.assertEqual([it["status"] for it in paused["items"]], ["pending"])

            gates["b_001.mp4"].set()
            self.assertTrue(core.wait_idle(30))
            self.assertEqual(core.get_mix_task(busy["id"])["status"], "completed")
            self.assertEqual(core.get_mix_task(held["id"])["status"], "paused")
            self.assertEqual(calls, ["b_001.mp4"])
            dropped_out = Path(core.get_mix_task(dropped["id"])["output_dir"]) / "c_001.mp4"
            self.assertFalse(dropped_out.exists())

            core.resume_mix_task(held["id"])
            self.assertTrue(core.wait_idle(30))
            self.assertEqual(core.get_mix_task(held["id"])["status"], "completed")
            self.assertEqual(calls, ["b_001.mp4", "d_001.mp4"])
            self.assertEqual(core.get_mix_task(dropped["id"])["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
