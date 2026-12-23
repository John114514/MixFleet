#!/usr/bin/env python3
"""Generate / verify MixFleet golden baselines (issue 01).

Usage (from repository root):

    python contracts/tools/generate_golden.py --write   # regenerate contracts/golden/*
    python contracts/tools/generate_golden.py --check   # verify baselines are reproducible

Golden files:
    contracts/golden/assets.fixture.json        deterministic synthetic assets
    contracts/golden/mix_plan.golden.json       planner output (mix-plan.v1)
    contracts/golden/render_spec.golden.json    render specs (render-spec.v1, token paths only)
    contracts/golden/artifact_baseline.golden.json  ffprobe params + 16x16 gray frame samples

The script needs FFmpeg/FFprobe (env MIXFLEET_TEST_FFMPEG / MIXFLEET_FFMPEG, the repo
runtime folders, or PATH) and a CJK font for the subtitle-title case (env MIXFLEET_FONT
or the platform font candidates in mixfleet.adapters.desktop). It never touches the network.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GOLDEN_DIR = ROOT / "contracts" / "golden"
SCHEMA_DIR = ROOT / "contracts" / "schema"

FIXTURE_FILE = "assets.fixture.json"
PLAN_FILE = "mix_plan.golden.json"
RENDER_SPEC_FILE = "render_spec.golden.json"
ARTIFACT_FILE = "artifact_baseline.golden.json"

FRAME_GRID = 16
FRAME_SAMPLES = (("0.25T", 0.25), ("0.60T", 0.60))

DEFAULT_TOLERANCE = {
    "duration_seconds": 0.15,
    "frame_grid": FRAME_GRID,
    "frame_mad_max": 10.0,
    "frame_outlier_pixel_delta": 48,
    "frame_outlier_ratio_max": 0.12,
}

PLAN_INPUT: dict[str, Any] = {
    "fixture_dirs": {"hooks": "hooks", "bodies": "bodies", "endings": "endings", "bgm": "bgm"},
    "options": {
        "count": 6,
        "aspect": "9:16",
        "resolution": "480p",
        "transition": "fade",
        "transition_duration": 0.25,
        "title_mode": "none",
        "titles": ["黄金标题甲", "黄金标题乙"],
        "variant_mirror": True,
        "variant_color": True,
        "variant_speed": True,
        "speed_factor": 1.1,
        "bgm_volume": 0.3,
        "original_volume": 0.8,
        "name_prefix": "gold",
    },
}

RENDER_CASES: list[dict[str, Any]] = [
    {
        "id": "complex-xfade-variants-bgm",
        "description": "Vertical 480p with hook+body+ending, fade transitions, mirror+color+speed variants and BGM.",
        "config": {
            "aspect": "9:16",
            "resolution": "480p",
            "transition": "fade",
            "transition_duration": 0.25,
            "title_mode": "none",
            "original_volume": 0.8,
            "bgm_volume": 0.3,
        },
        "item": {
            "index": 7,
            "filename": "gold_fade_007.mp4",
            "title": "",
            "segments": [
                {"role": "hook", "material": "hook1.mp4"},
                {"role": "body", "material": "body1.mp4"},
                {"role": "ending", "material": "ending1.mp4"},
            ],
            "variant": {"mirror": True, "color": True, "speed": 1.1},
            "bgm": "bgm1.mp3",
        },
    },
    {
        "id": "subtitle-title",
        "description": "Vertical 480p single body with subtitle-style burned title at the bottom.",
        "config": {
            "aspect": "9:16",
            "resolution": "480p",
            "transition": "none",
            "transition_duration": 0,
            "title_mode": "subtitle",
            "original_volume": 1.0,
            "bgm_volume": 0.25,
        },
        "item": {
            "index": 2,
            "filename": "gold_title_002.mp4",
            "title": "黄金基线标题",
            "segments": [{"role": "body", "material": "body1.mp4"}],
            "variant": {"mirror": False, "color": False, "speed": 1.0},
            "bgm": None,
        },
    },
    {
        "id": "silent-landscape-color",
        "description": "Horizontal 480p single silent body with color grade variant (anullsrc audio path).",
        "config": {
            "aspect": "16:9",
            "resolution": "480p",
            "transition": "none",
            "transition_duration": 0,
            "title_mode": "none",
            "original_volume": 1.0,
            "bgm_volume": 0.25,
        },
        "item": {
            "index": 1,
            "filename": "gold_land_001.mp4",
            "title": "",
            "segments": [{"role": "body", "material": "body2.mp4"}],
            "variant": {"mirror": False, "color": True, "speed": 1.0},
            "bgm": None,
        },
    },
]


# --------------------------------------------------------------------------- tools


def _exe_name(kind: str) -> str:
    return kind + (".exe" if os.name == "nt" else "")


def find_tool(kind: str) -> str:
    env_names = ["MIXFLEET_TEST_" + kind.upper(), "MIXFLEET_" + kind.upper()]
    for name in env_names:
        value = os.environ.get(name, "").strip().strip('"')
        if value and Path(value).is_file():
            return str(Path(value))
    rels = [
        ROOT / "runtime" / "ffmpeg" / "bin" / _exe_name(kind),
        ROOT / "build" / "installer" / "stage" / "runtime" / "ffmpeg" / "bin" / _exe_name(kind),
    ]
    for rel in rels:
        if rel.is_file():
            return str(rel)
    found = shutil.which(kind)
    if found:
        return found
    raise RuntimeError(f"cannot find {kind}: set MIXFLEET_{kind.upper()} or MIXFLEET_TEST_{kind.upper()}")


def resolve_tools() -> dict[str, str]:
    return {"ffmpeg": find_tool("ffmpeg"), "ffprobe": find_tool("ffprobe")}


def resolve_font_path() -> str | None:
    value = (os.environ.get("MIXFLEET_TEST_FONT") or os.environ.get("MIXFLEET_FONT") or "").strip().strip('"')
    if value and Path(value).is_file():
        return value
    from mixfleet.adapters.desktop import DesktopFontLocator

    return DesktopFontLocator().resolve()


def run(cmd: list[str], timeout: float = 180.0) -> bytes:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode("utf-8", "replace")[-1200:]
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd[:6])}\n{tail}")
    return proc.stdout


# ----------------------------------------------------------------------- fixtures


def load_fixture(golden_dir: Path = GOLDEN_DIR) -> dict[str, Any]:
    return json.loads((Path(golden_dir) / FIXTURE_FILE).read_text(encoding="utf-8"))


def materialize_fixture(fixture: dict[str, Any], dest: Path, ffmpeg: str) -> dict[str, Path]:
    """Create the deterministic synthetic asset files; returns ``{asset_name: path}``."""
    dest = Path(dest)
    v = fixture["video"]
    a = fixture["audio"]
    assets: dict[str, Path] = {}
    for spec in fixture["assets"]:
        target = dest / spec["group"] / spec["name"]
        target.parent.mkdir(parents=True, exist_ok=True)
        duration = float(spec["duration"])
        if spec["kind"] == "video":
            cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c={spec['color']}:s={v['width']}x{v['height']}:r={v['fps']}:d={duration:.2f}",
            ]
            if spec.get("audio", True):
                cmd += [
                    "-f", "lavfi", "-i",
                    f"sine=frequency={v['audio_frequency']}:sample_rate={v['audio_sample_rate']}:duration={duration:.2f}",
                    "-shortest", "-c:a", v["audio_codec"], "-b:a", v["audio_bitrate"],
                ]
            cmd += [
                "-c:v", v["video_codec"], "-preset", v["preset"], "-pix_fmt", v["pix_fmt"],
                "-t", f"{duration:.3f}", str(target),
            ]
        else:
            cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i",
                f"sine=frequency={a['frequency']}:sample_rate={a['sample_rate']}:duration={duration:.2f}",
                "-c:a", a["codec"], "-b:a", a["bitrate"], str(target),
            ]
        run(cmd)
        assets[spec["name"]] = target
    return assets


# ------------------------------------------------------------------------ probing


def clean_probe(raw: dict[str, Any]) -> dict[str, Any]:
    """Round a probe result to a stable, JSON-friendly subset."""
    return {
        "duration": round(float(raw["duration"]), 3),
        "width": int(raw["width"]),
        "height": int(raw["height"]),
        "has_audio": bool(raw["has_audio"]),
        "has_video": bool(raw.get("has_video", True)),
        "fps": round(float(raw.get("fps") or 0.0), 3),
    }


def _parse_rate(raw: Any) -> float:
    if not raw or "/" not in str(raw):
        return 0.0
    num, den = str(raw).split("/", 1)
    try:
        den_f = float(den)
        return float(num) / den_f if den_f else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe_details(ffprobe: str, path: Path) -> dict[str, Any]:
    """Container / codec parameters of a rendered artifact."""
    out = run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    data = json.loads(out.decode("utf-8", "replace"))
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = 0.0
    for candidate in (fmt.get("duration"), video.get("duration")):
        try:
            duration = float(candidate)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            break
    sample_rate = None
    channels = None
    if audio is not None:
        try:
            sample_rate = int(audio.get("sample_rate"))
        except (TypeError, ValueError):
            sample_rate = None
        try:
            channels = int(audio.get("channels"))
        except (TypeError, ValueError):
            channels = None
    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": round(_parse_rate(video.get("avg_frame_rate") or video.get("r_frame_rate")), 3),
        "duration": round(duration, 3),
        "video_codec": str(video.get("codec_name") or ""),
        "pix_fmt": str(video.get("pix_fmt") or ""),
        "has_audio": audio is not None,
        "audio_codec": (str(audio.get("codec_name")) if audio and audio.get("codec_name") else None),
        "audio_sample_rate": sample_rate,
        "audio_channels": channels,
    }


def extract_gray_frame(ffmpeg: str, video: Path, t_seconds: float, grid: int = FRAME_GRID) -> bytes:
    """Decode one frame at ``t_seconds`` downscaled to a ``grid x grid`` 8-bit gray sample."""
    vf = f"scale={grid}:{grid}:flags=area,format=gray"
    raw = run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{t_seconds:.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", vf, "-f", "rawvideo", "pipe:1",
        ],
        timeout=60.0,
    )
    if len(raw) != grid * grid:
        raise RuntimeError(f"expected {grid * grid} gray bytes at t={t_seconds:.3f}s of {video.name}, got {len(raw)}")
    return raw


# ------------------------------------------------------------------- golden builders


def _raw_plan_config(asset_root: Path, options: dict[str, Any], fixture_dirs: dict[str, str]) -> dict[str, Any]:
    raw = dict(options)
    raw["hooks_dir"] = str(asset_root / fixture_dirs["hooks"])
    raw["bodies_dir"] = str(asset_root / fixture_dirs["bodies"])
    raw["endings_dir"] = str(asset_root / fixture_dirs["endings"])
    raw["bgm_dir"] = str(asset_root / fixture_dirs["bgm"])
    return raw


def build_plan_document(asset_root: Path, seam: Any) -> dict[str, Any]:
    raw = _raw_plan_config(asset_root, PLAN_INPUT["options"], PLAN_INPUT["fixture_dirs"])
    expect = seam.contract_plan(raw)
    return {
        "contract": "mixfleet.golden-mix-plan",
        "version": 1,
        "notes": "Planner golden: input options + fixture asset names -> mixfleet.mix-plan document. Any platform implementation must reproduce expect exactly (material names are logical, never host paths).",
        "fixture": FIXTURE_FILE,
        "input": json.loads(json.dumps(PLAN_INPUT)),
        "expect": expect,
    }


def _probes_for_item(item: dict[str, Any], assets: dict[str, Path], ffprobe: str, seam: Any) -> list[dict[str, Any]]:
    probes: list[dict[str, Any]] = []
    for seg in item["segments"]:
        material = assets[seg["material"]]
        probes.append(clean_probe(seam.probe(ffprobe, material)))
    return probes


def build_render_spec_document(assets: dict[str, Path], ffprobe: str, seam: Any) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for case in RENDER_CASES:
        probes = _probes_for_item(case["item"], assets, ffprobe, seam)
        expect = seam.render_spec(
            config=case["config"],
            item=case["item"],
            probes=probes,
            ffmpeg="<FFMPEG>",
            output=f"<OUT>/{case['item']['filename']}",
            font="<FONT>",
        )
        cases.append(
            {
                "id": case["id"],
                "description": case["description"],
                "config": case["config"],
                "item": case["item"],
                "probes": probes,
                "expect": expect,
            }
        )
    return {
        "contract": "mixfleet.golden-render-specs",
        "version": 1,
        "notes": "Render spec golden: probes are clean_probe() of the fixture assets; expect is a complete mixfleet.render-spec with token paths only (<FFMPEG>/<ASSETS>/<OUT>/<FONT>).",
        "fixture": FIXTURE_FILE,
        "cases": cases,
    }


def render_artifact(
    *,
    tools: dict[str, str],
    font: str | None,
    assets: dict[str, Path],
    case: dict[str, Any],
    out_dir: Path,
    work_root: Path,
    seam: Any,
    tolerance: dict[str, Any],
) -> dict[str, Any]:
    from mixfleet.pipeline.runner import RunControl

    item = case["item"]
    legacy_item = {
        "index": item["index"],
        "filename": item["filename"],
        "title": item["title"],
        "segments": [{"role": seg["role"], "file": str(assets[seg["material"]])} for seg in item["segments"]],
        "variant": dict(item["variant"]),
        "bgm": str(assets[item["bgm"]]) if item.get("bgm") else None,
    }
    output_path = out_dir / item["filename"]
    seam.render(
        tools={"ffmpeg": tools["ffmpeg"], "ffprobe": tools["ffprobe"], "font": font},
        cfg=dict(case["config"]),
        item=legacy_item,
        output_path=output_path,
        workdir=work_root / case["id"],
        control=RunControl(),
    )
    details = probe_details(tools["ffprobe"], output_path)
    frames: list[dict[str, Any]] = []
    grid = int(tolerance["frame_grid"])
    for label, ratio in FRAME_SAMPLES:
        t_seconds = round(details["duration"] * ratio, 3)
        raw = extract_gray_frame(tools["ffmpeg"], output_path, t_seconds, grid)
        frames.append(
            {
                "at": label,
                "t_seconds": t_seconds,
                "grid": f"{grid}x{grid}",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "gray": list(raw),
            }
        )
    artifact = {
        "id": case["id"],
        "source_case": case["id"],
        "filename": item["filename"],
    }
    artifact.update(details)
    artifact["frames"] = frames
    return artifact


def build_artifact_document(
    *,
    tools: dict[str, str],
    font: str | None,
    assets: dict[str, Path],
    work_root: Path,
    seam: Any,
    tolerance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tol = dict(tolerance or DEFAULT_TOLERANCE)
    out_dir = work_root / "outputs"
    artifacts = [
        render_artifact(
            tools=tools,
            font=font,
            assets=assets,
            case=case,
            out_dir=out_dir,
            work_root=work_root / "work",
            seam=seam,
            tolerance=tol,
        )
        for case in RENDER_CASES
    ]
    return {
        "contract": "mixfleet.golden-artifacts",
        "version": 1,
        "notes": "Artifact baseline: ffprobe container/codec parameters + two 16x16 gray frame samples (t=0.25T and t=0.60T). Desktop legacy and Android must match codec fields exactly, duration within tolerance.duration_seconds, and frame samples within the gray MAD / outlier thresholds.",
        "tolerance": tol,
        "artifacts": artifacts,
    }


def build_all_documents(
    *,
    tools: dict[str, str],
    font: str | None,
    fixture: dict[str, Any] | None = None,
    work_root: Path | None = None,
) -> dict[str, dict[str, Any]]:
    from mixfleet.seams import LegacyMixSeam

    fixture = fixture or load_fixture()
    seam = LegacyMixSeam()
    tmp = Path(tempfile.mkdtemp(prefix="mixfleet_golden_")) if work_root is None else Path(work_root)
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        asset_root = tmp / "assets"
        assets = materialize_fixture(fixture, asset_root, tools["ffmpeg"])
        return {
            PLAN_FILE: build_plan_document(asset_root, seam),
            RENDER_SPEC_FILE: build_render_spec_document(assets, tools["ffprobe"], seam),
            ARTIFACT_FILE: build_artifact_document(
                tools=tools, font=font, assets=assets, work_root=tmp, seam=seam
            ),
        }
    finally:
        if work_root is None:
            shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------- compare


def compare_frames(expected_frames: list[dict[str, Any]], actual_frames: list[dict[str, Any]], tolerance: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if len(actual_frames) != len(expected_frames):
        return [f"frame sample count mismatch: expected {len(expected_frames)}, got {len(actual_frames)}"]
    mad_max = float(tolerance["frame_mad_max"])
    delta = int(tolerance["frame_outlier_pixel_delta"])
    ratio_max = float(tolerance["frame_outlier_ratio_max"])
    for exp, act in zip(expected_frames, actual_frames):
        label = exp.get("at", "?")
        if act.get("at") != exp.get("at"):
            errors.append(f"frame[{label}] label mismatch: {act.get('at')!r}")
            continue
        a, b = exp.get("gray") or [], act.get("gray") or []
        if len(a) != FRAME_GRID * FRAME_GRID or len(b) != FRAME_GRID * FRAME_GRID:
            errors.append(f"frame[{label}] must hold {FRAME_GRID * FRAME_GRID} gray values")
            continue
        diffs = [abs(int(x) - int(y)) for x, y in zip(a, b)]
        mad = sum(diffs) / len(diffs)
        outlier_ratio = sum(1 for d in diffs if d > delta) / len(diffs)
        if mad > mad_max:
            errors.append(f"frame[{label}] gray MAD {mad:.3f} exceeds {mad_max}")
        if outlier_ratio > ratio_max:
            errors.append(f"frame[{label}] outlier ratio {outlier_ratio:.3f} exceeds {ratio_max}")
    return errors


def compare_artifact(expected: dict[str, Any], actual: dict[str, Any], tolerance: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for field in ("width", "height", "video_codec", "pix_fmt", "has_audio", "audio_codec", "audio_sample_rate", "audio_channels"):
        if expected.get(field) != actual.get(field):
            errors.append(f"{expected.get('id')}: {field} expected {expected.get(field)!r}, got {actual.get(field)!r}")
    if abs(float(expected.get("fps", 0)) - float(actual.get("fps", 0))) > 0.01:
        errors.append(f"{expected.get('id')}: fps expected {expected.get('fps')!r}, got {actual.get('fps')!r}")
    dur_tol = float(tolerance["duration_seconds"])
    dur_diff = abs(float(expected.get("duration", 0)) - float(actual.get("duration", 0)))
    if dur_diff > dur_tol:
        errors.append(f"{expected.get('id')}: duration expected {expected.get('duration')!r}, got {actual.get('duration')!r} (diff {dur_diff:.3f}s > {dur_tol}s)")
    errors.extend(
        f"{expected.get('id')}: {msg}"
        for msg in compare_frames(expected.get("frames") or [], actual.get("frames") or [], tolerance)
    )
    return errors


# ------------------------------------------------------------------------ schemas


def load_schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def validate_golden_documents(docs: dict[str, dict[str, Any]]) -> list[str]:
    from mixfleet.contracts.schema_lite import validate as validate_schema

    errors: list[str] = []
    plan = docs[PLAN_FILE]
    errors.extend(f"{PLAN_FILE}: {e}" for e in validate_schema(plan["expect"], load_schema("mix-plan.v1.schema.json")))
    specs = docs[RENDER_SPEC_FILE]
    for case in specs["cases"]:
        errors.extend(
            f"{RENDER_SPEC_FILE}[{case['id']}]: {e}"
            for e in validate_schema(case["expect"], load_schema("render-spec.v1.schema.json"))
        )
    artifacts = docs[ARTIFACT_FILE]
    errors.extend(
        f"{ARTIFACT_FILE}: {e}"
        for e in validate_schema(artifacts, load_schema("golden-artifact.v1.schema.json"))
    )
    return errors


def check_documents(stored: dict[str, dict[str, Any]], computed: dict[str, dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    schema_errors = validate_golden_documents(stored)
    errors.extend(schema_errors)

    if stored[PLAN_FILE].get("input") != computed[PLAN_FILE].get("input"):
        errors.append(f"{PLAN_FILE}: stored input differs from generator input")
    if stored[PLAN_FILE].get("expect") != computed[PLAN_FILE].get("expect"):
        errors.append(f"{PLAN_FILE}: stored expect differs from regenerated mix-plan")

    stored_cases = {c["id"]: c for c in stored[RENDER_SPEC_FILE].get("cases", [])}
    computed_cases = {c["id"]: c for c in computed[RENDER_SPEC_FILE].get("cases", [])}
    if list(stored_cases) != list(computed_cases):
        errors.append(f"{RENDER_SPEC_FILE}: case ids differ: stored={list(stored_cases)} computed={list(computed_cases)}")
    for cid, computed_case in computed_cases.items():
        stored_case = stored_cases.get(cid)
        if stored_case is None:
            continue
        for field in ("config", "item"):
            if stored_case.get(field) != computed_case.get(field):
                errors.append(f"{RENDER_SPEC_FILE}[{cid}]: stored {field} differs from generator definition")
        if stored_case.get("probes") != computed_case.get("probes"):
            errors.append(f"{RENDER_SPEC_FILE}[{cid}]: probes differ: stored={stored_case.get('probes')} computed={computed_case.get('probes')}")
        if stored_case.get("expect") != computed_case.get("expect"):
            errors.append(f"{RENDER_SPEC_FILE}[{cid}]: stored expect differs from regenerated render-spec")

    stored_artifacts = {a["id"]: a for a in stored[ARTIFACT_FILE].get("artifacts", [])}
    computed_artifacts = {a["id"]: a for a in computed[ARTIFACT_FILE].get("artifacts", [])}
    if list(stored_artifacts) != list(computed_artifacts):
        errors.append(f"{ARTIFACT_FILE}: artifact ids differ: stored={list(stored_artifacts)} computed={list(computed_artifacts)}")
    tolerance = stored[ARTIFACT_FILE].get("tolerance") or computed[ARTIFACT_FILE]["tolerance"]
    if stored[ARTIFACT_FILE].get("tolerance") != computed[ARTIFACT_FILE].get("tolerance"):
        errors.append(f"{ARTIFACT_FILE}: tolerance differs from generator defaults")
    for aid, actual in computed_artifacts.items():
        expected = stored_artifacts.get(aid)
        if expected is None:
            continue
        errors.extend(compare_artifact(expected, actual, tolerance))
    return errors


# ---------------------------------------------------------------------------- CLI


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_stored(golden_dir: Path = GOLDEN_DIR) -> dict[str, dict[str, Any]]:
    return {
        name: json.loads((Path(golden_dir) / name).read_text(encoding="utf-8"))
        for name in (PLAN_FILE, RENDER_SPEC_FILE, ARTIFACT_FILE)
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or verify MixFleet golden baselines.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="regenerate contracts/golden/*")
    group.add_argument("--check", action="store_true", help="verify stored golden baselines are reproducible")
    parser.add_argument("--golden-dir", default=str(GOLDEN_DIR), help="directory holding golden files")
    args = parser.parse_args(argv)

    golden_dir = Path(args.golden_dir)
    tools = resolve_tools()
    font = resolve_font_path()

    if args.write:
        fixture = load_fixture(golden_dir)
        docs = build_all_documents(tools=tools, font=font, fixture=fixture)
        errors = validate_golden_documents(docs)
        if errors:
            for err in errors:
                print("INVALID:", err, file=sys.stderr)
            return 1
        for name, doc in docs.items():
            write_json(golden_dir / name, doc)
            print(f"wrote {name}")
        print(f"golden baselines written to {golden_dir}")
        return 0

    if not font:
        print("WARNING: no CJK font found; title rendering will fail. Set MIXFLEET_FONT.", file=sys.stderr)
    stored = load_stored(golden_dir)
    computed = build_all_documents(tools=tools, font=font, fixture=load_fixture(golden_dir))
    errors = check_documents(stored, computed)
    if errors:
        print("GOLDEN CHECK FAILED:", file=sys.stderr)
        for err in errors:
            print(" -", err, file=sys.stderr)
        return 1
    print("golden check OK: plan, render specs and artifact baselines are reproducible")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
