"""Golden baseline tests: schemas, exact plan/render-spec reproduction and artifact tolerance."""
from __future__ import annotations

import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT

from mixfleet.contracts.schema_lite import validate as validate_schema
from mixfleet.seams import LegacyMixSeam

GOLDEN_DIR = ROOT / "contracts" / "golden"
SCHEMA_DIR = ROOT / "contracts" / "schema"
GENERATOR_PATH = ROOT / "contracts" / "tools" / "generate_golden.py"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_generator():
    spec = importlib.util.spec_from_file_location("mixfleet_generate_golden", GENERATOR_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class GoldenBaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = load_json(GOLDEN_DIR / "mix_plan.golden.json")
        cls.specs = load_json(GOLDEN_DIR / "render_spec.golden.json")
        cls.artifacts = load_json(GOLDEN_DIR / "artifact_baseline.golden.json")
        cls.fixture = load_json(GOLDEN_DIR / "assets.fixture.json")

    def test_golden_files_conform_to_schemas(self):
        plan_schema = load_json(SCHEMA_DIR / "mix-plan.v1.schema.json")
        spec_schema = load_json(SCHEMA_DIR / "render-spec.v1.schema.json")
        artifact_schema = load_json(SCHEMA_DIR / "golden-artifact.v1.schema.json")
        self.assertEqual(validate_schema(self.plan["expect"], plan_schema), [])
        for case in self.specs["cases"]:
            with self.subTest(case=case["id"]):
                self.assertEqual(validate_schema(case["expect"], spec_schema), [])
                self.assertEqual(case["expect"]["contract"], "mixfleet.render-spec")
        self.assertEqual(validate_schema(self.artifacts, artifact_schema), [])
        self.assertEqual(self.artifacts["tolerance"]["frame_grid"], 16)
        for artifact in self.artifacts["artifacts"]:
            for frame in artifact["frames"]:
                self.assertEqual(len(frame["gray"]), 256)
                self.assertEqual(frame["grid"], "16x16")
                self.assertLess(frame["t_seconds"], artifact["duration"])

    def test_fixture_is_deterministic_and_complete(self):
        names = [a["name"] for a in self.fixture["assets"]]
        self.assertEqual(len(names), len(set(names)))
        groups = {a["group"] for a in self.fixture["assets"]}
        self.assertEqual(groups, {"hooks", "bodies", "endings", "bgm"})
        for asset in self.fixture["assets"]:
            if asset["kind"] == "video":
                self.assertGreater(asset["duration"], 0)
                self.assertIn("color", asset)

    def test_plan_golden_reproduces(self):
        gen = load_generator()
        seam = LegacyMixSeam()
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_plan_golden_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        dirs = self.plan["input"]["fixture_dirs"]
        for asset in self.fixture["assets"]:
            directory = tmp / dirs[asset["group"]]
            directory.mkdir(parents=True, exist_ok=True)
            (directory / asset["name"]).write_bytes(b"")
        actual = gen.build_plan_document(tmp, seam)
        self.assertEqual(actual["input"], self.plan["input"])
        self.assertEqual(actual["expect"], self.plan["expect"])

    def test_render_spec_golden_reproduces_exactly(self):
        seam = LegacyMixSeam()
        stored = {c["id"]: c for c in self.specs["cases"]}
        for cid, case in stored.items():
            with self.subTest(case=cid):
                actual = seam.render_spec(
                    config=case["config"],
                    item=case["item"],
                    probes=case["probes"],
                    ffmpeg="<FFMPEG>",
                    output=f"<OUT>/{case['item']['filename']}",
                    font="<FONT>",
                )
                self.assertEqual(actual, case["expect"])
                dumped = json.dumps(actual, ensure_ascii=False)
                for token in ("<FFMPEG>", "<OUT>"):
                    self.assertIn(token, dumped)
                self.assertNotIn("\\\\", dumped)

    def test_expected_durations_match_plan_math(self):
        for artifact in self.artifacts["artifacts"]:
            with self.subTest(artifact=artifact["id"]):
                case = next(c for c in self.specs["cases"] if c["id"] == artifact["source_case"])
                self.assertEqual(artifact["filename"], case["item"]["filename"])
                tolerance = self.artifacts["tolerance"]
                self.assertLessEqual(
                    abs(artifact["duration"] - case["expect"]["expected_duration"]),
                    tolerance["duration_seconds"] + 0.1,
                )
                self.assertEqual(artifact["width"], case["expect"]["width"])
                self.assertEqual(artifact["height"], case["expect"]["height"])

    def test_artifact_baseline_is_reproducible(self):
        gen = load_generator()
        try:
            tools = gen.resolve_tools()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        font = gen.resolve_font_path()
        if not font:
            self.skipTest("no CJK font for the subtitle-title artifact")
        stored = {name: load_json(GOLDEN_DIR / name) for name in (gen.PLAN_FILE, gen.RENDER_SPEC_FILE, gen.ARTIFACT_FILE)}
        computed = gen.build_all_documents(tools=tools, font=font, fixture=self.fixture)
        errors = gen.check_documents(stored, computed)
        self.assertEqual(errors, [])
        for expected in stored[gen.ARTIFACT_FILE]["artifacts"]:
            actual = next(a for a in computed[gen.ARTIFACT_FILE]["artifacts"] if a["id"] == expected["id"])
            # Same machine / FFmpeg: frame samples should be identical or well inside tolerance.
            self.assertEqual(actual["video_codec"], expected["video_codec"])
            self.assertEqual(actual["pix_fmt"], expected["pix_fmt"])
            self.assertEqual(len(actual["frames"]), 2)

    def test_frame_tolerance_rules(self):
        gen = load_generator()
        tolerance = dict(self.artifacts["tolerance"])
        base = self.artifacts["artifacts"][0]
        same = json.loads(json.dumps(base))
        self.assertEqual(gen.compare_artifact(base, same, tolerance), [])

        shifted = json.loads(json.dumps(base))
        shifted["frames"][0]["gray"] = [min(255, v + 3) for v in shifted["frames"][0]["gray"]]
        self.assertEqual(gen.compare_artifact(base, shifted, tolerance), [])

        too_different = json.loads(json.dumps(base))
        too_different["frames"][0]["gray"] = [255 - v for v in too_different["frames"][0]["gray"]]
        self.assertTrue(gen.compare_artifact(base, too_different, tolerance))

        wrong_duration = json.loads(json.dumps(base))
        wrong_duration["duration"] = round(base["duration"] + tolerance["duration_seconds"] + 0.1, 3)
        self.assertTrue(any("duration" in e for e in gen.compare_artifact(base, wrong_duration, tolerance)))

        wrong_codec = json.loads(json.dumps(base))
        wrong_codec["video_codec"] = "hevc"
        self.assertTrue(any("video_codec" in e for e in gen.compare_artifact(base, wrong_codec, tolerance)))

        wrong_size = json.loads(json.dumps(base))
        wrong_size["height"] += 2
        self.assertTrue(any("height" in e for e in gen.compare_artifact(base, wrong_size, tolerance)))

        short_frames = json.loads(json.dumps(base))
        short_frames["frames"] = short_frames["frames"][:1]
        self.assertTrue(gen.compare_artifact(base, short_frames, tolerance))


if __name__ == "__main__":
    unittest.main()
