"""Seam 1: mix pipeline entry -> artifacts, real FFmpeg on tiny clips."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import FFMPEG, FFPROBE, byte_diff_ratio, frame_rgb, make_assets, make_clip

from mixfleet.core import AppCore
from mixfleet.errors import ApiError
from mixfleet.pipeline.probe import probe_media


class MixPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_pipe_"))
        cls.assets = make_assets(cls.tmp / "assets")
        os.environ["MIXFLEET_FFMPEG"] = FFMPEG
        os.environ["MIXFLEET_FFPROBE"] = FFPROBE
        cls._data_counter = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def new_core(self) -> AppCore:
        MixPipelineTest._data_counter += 1
        core = AppCore(data_dir=self.tmp / ("data_%d" % self._data_counter), start_worker=True)
        self.addCleanup(core.shutdown)
        return core

    def payload(self, **over):
        base = {
            "hooks_dir": str(self.assets["hooks"]),
            "bodies_dir": str(self.assets["bodies"]),
            "endings_dir": str(self.assets["endings"]),
            "bgm_dir": str(self.assets["bgm"]),
            "count": 4,
            "aspect": "9:16",
            "resolution": "480p",
            "transition": "fade",
            "transition_duration": 0.25,
            "title_mode": "burn",
            "titles_text": "标题甲\n标题乙",
            "bgm_volume": 0.3,
            "original_volume": 0.8,
            "variant_mirror": True,
            "variant_color": True,
            "name_prefix": "t",
        }
        base.update(over)
        return base

    def run_task(self, core: AppCore, **over) -> dict:
        task = core.create_mix_task(self.payload(**over))
        self.assertTrue(core.wait_idle(150), "mix worker did not finish in time")
        return core.get_mix_task(task["id"])

    # ------------------------------------------------------------------ planning

    def test_plan_is_deterministic_and_pairs_materials_in_order(self):
        core = self.new_core()
        plan = core.plan_preview(self.payload(count=12))
        summary = plan["summary"]
        self.assertEqual(summary["count"], 12)
        self.assertEqual(summary["combinations_total"], 4)
        self.assertEqual(summary["variant_patterns"], 4)
        self.assertEqual(summary["distinct_max"], 16)
        rows = plan["rows"]
        self.assertEqual(len(rows), 12)
        self.assertEqual([r["filename"] for r in rows], ["t_%03d.mp4" % i for i in range(1, 13)])
        self.assertEqual(rows[0]["sources"], ["hook1.mp4", "body1.mp4", "ending1.mp4"])
        self.assertEqual(rows[1]["sources"], ["hook1.mp4", "body2.mp4", "ending1.mp4"])
        self.assertEqual(rows[2]["sources"], ["hook2.mp4", "body1.mp4", "ending1.mp4"])
        self.assertEqual(rows[3]["sources"], ["hook2.mp4", "body2.mp4", "ending1.mp4"])
        self.assertEqual(rows[4]["sources"], ["hook1.mp4", "body1.mp4", "ending1.mp4"])
        # Round 1 (first 4 items) has no variant; round 2 mirrors every combo; round 3 grades color.
        self.assertEqual([r["variants"] for r in rows[:4]], [[], [], [], []])
        self.assertEqual([r["variants"] for r in rows[4:8]], [["镜像"]] * 4)
        self.assertEqual([r["variants"] for r in rows[8:12]], [["调色"]] * 4)
        self.assertEqual([r["title"] for r in rows[:3]], ["标题甲", "标题乙", "标题甲"])
        self.assertTrue(any("标题表只有 2 条" in w for w in summary["warnings"]))
        self.assertEqual(rows[0]["bgm"], "track1.mp3")
        upper = core.plan_preview(self.payload(count=20))["summary"]
        self.assertTrue(any("只能产生 16 条不同成片" in w for w in upper["warnings"]))

    def test_plan_validation_errors_are_readable(self):
        core = self.new_core()
        with self.assertRaises(ApiError) as ctx:
            core.plan_preview(self.payload(bodies_dir=""))
        self.assertIn("正文", ctx.exception.message)
        self.assertTrue(ctx.exception.hint)
        with self.assertRaises(ApiError) as ctx:
            core.plan_preview(self.payload(title_mode="burn", titles_text="  \n "))
        self.assertIn("标题表是空的", ctx.exception.message)
        with self.assertRaises(ApiError) as ctx:
            core.plan_preview(self.payload(speed_factor=1.0))
        self.assertIn("变速倍率", ctx.exception.message)
        with self.assertRaises(ApiError) as ctx:
            core.plan_preview(self.payload(count=0))
        self.assertIn("生成条数", ctx.exception.message)
        self.assertTrue(ctx.exception.hint)

    # ------------------------------------------------------------------ rendering

    def test_end_to_end_render_produces_expected_artifacts(self):
        core = self.new_core()
        task = self.run_task(core)
        self.assertEqual(task["status"], "completed", task.get("error"))
        self.assertEqual([it["status"] for it in task["items"]], ["success"] * 4)
        out_dir = Path(task["output_dir"])
        produced = sorted(p.name for p in out_dir.glob("*.mp4"))
        self.assertEqual(produced, ["t_001.mp4", "t_002.mp4", "t_003.mp4", "t_004.mp4"])
        expected = [2.5, 2.3, 2.7, 2.5]  # clip sums minus two 0.25s transitions
        for it, want in zip(task["items"], expected):
            path = out_dir / it["filename"]
            info = probe_media(FFPROBE, path)
            self.assertEqual((info["width"], info["height"]), (480, 854))
            self.assertTrue(info["has_audio"])
            self.assertAlmostEqual(info["duration"], want, delta=0.35)
            self.assertGreater(path.stat().st_size, 8000)
            self.assertEqual((it["width"], it["height"]), (480, 854))
        lib = core.library()
        self.assertEqual([row["filename"] for row in lib], ["t_001.mp4", "t_002.mp4", "t_003.mp4", "t_004.mp4"])
        self.assertTrue(all(row["video_url"].startswith("/api/mix/tasks/") for row in lib))
        self.assertEqual(task["progress"], 1.0)

    def test_title_burn_and_subtitle_are_visible_in_the_right_region(self):
        base = dict(hooks_dir="", endings_dir="", bgm_dir="", count=1, transition="none",
                    transition_duration=0, aspect="9:16", resolution="480p",
                    titles_text="标题文字ABC", variant_mirror=False, variant_color=False)
        frames = {}
        for mode, prefix in (("none", "plain"), ("burn", "burn"), ("subtitle", "sub")):
            core = self.new_core()
            task = self.run_task(core, title_mode=mode, name_prefix=prefix, **base)
            self.assertEqual(task["status"], "completed", task.get("error"))
            video = Path(task["output_dir"]) / task["items"][0]["filename"]
            top = frame_rgb(video, 0.5, 240, 120, crop="crop=iw:ih*0.28:0:0")
            bottom = frame_rgb(video, 0.5, 240, 110, crop="crop=iw:ih*0.25:0:ih*0.75")
            frames[mode] = (top, bottom)
        self.assertGreater(byte_diff_ratio(frames["none"][0], frames["burn"][0]), 0.02, "burned title should show near the top")
        self.assertGreater(byte_diff_ratio(frames["none"][1], frames["subtitle"][1]), 0.02, "subtitle should show near the bottom")
        self.assertLess(byte_diff_ratio(frames["none"][0], frames["subtitle"][0]), 0.004)
        self.assertLess(byte_diff_ratio(frames["none"][1], frames["burn"][1]), 0.004)

    def test_silent_clip_gets_audio_track_and_landscape_aspect_is_applied(self):
        core = self.new_core()
        task = self.run_task(core, hooks_dir="", endings_dir="", bgm_dir="", count=2, aspect="16:9",
                             transition="none", transition_duration=0, title_mode="none", name_prefix="land")
        self.assertEqual(task["status"], "completed", task.get("error"))
        out_dir = Path(task["output_dir"])
        for name, want in (("land_001.mp4", 1.2), ("land_002.mp4", 1.0)):
            info = probe_media(FFPROBE, out_dir / name)
            self.assertEqual((info["width"], info["height"]), (854, 480))
            self.assertTrue(info["has_audio"], "silent source clip must still carry an audio track")
            self.assertAlmostEqual(info["duration"], want, delta=0.3)

    def test_render_failures_are_readable_and_leave_no_partial_output(self):
        tiny = self.tmp / "tiny" / "endings"
        make_clip(tiny / "short.mp4", 0.5, color="white")
        core = self.new_core()
        task = self.run_task(core, endings_dir=str(tiny), hooks_dir="", bgm_dir="",
                             count=1, transition="fade", transition_duration=1.0, title_mode="none", name_prefix="bad")
        self.assertEqual(task["status"], "failed")
        item = task["items"][0]
        self.assertEqual(item["status"], "failed")
        self.assertTrue(item["error"])
        self.assertTrue(item["hint"])
        self.assertIn("转场", item["error"] + item["hint"])
        self.assertFalse((Path(task["output_dir"]) / "bad_001.mp4").exists())


if __name__ == "__main__":
    unittest.main()
