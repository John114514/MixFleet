"""Desktop runner for stack probe A vertical slice.

Usage (from the MixFleet repo root):
    python prototypes/stack-probe-a/desktop/run_slice.py --out prototypes/stack-probe-a/metrics/desktop-slice.json

The script is intentionally stdlib-only (plus the shared core). It generates a
deterministic synthetic material with FFmpeg when missing, then runs the same
``mixfleet_slice.run_slice`` that the Android app runs through Chaquopy.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROBE_ROOT = HERE.parent
REPO_ROOT = PROBE_ROOT.parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(PROBE_ROOT / "shared"))
sys.path.insert(0, str(HERE))

from desktop_ports import DesktopAdapters  # noqa: E402
from mixfleet_slice import run_slice  # noqa: E402

SCHEMA_NAMES = ("mix-plan.v1.schema.json", "publish-receipt.v1.schema.json", "task-log-event.v1.schema.json")


def find_tool(name: str) -> str:
    env = os.environ.get("MIXFLEET_TEST_" + name.upper()) or os.environ.get("MIXFLEET_" + name.upper())
    if env and Path(env).is_file():
        return env
    candidates = [
        REPO_ROOT / "runtime" / "ffmpeg" / "bin" / (name + ".exe"),
        REPO_ROOT / "build" / "installer" / "stage" / "runtime" / "ffmpeg" / "bin" / (name + ".exe"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise SystemExit(f"missing {name}: set MIXFLEET_TEST_{name.upper()} or put it on PATH")


def make_material(ffmpeg: str, path: Path, seconds: float, *, width: int = 480, height: int = 854, fps: int = 30) -> None:
    if path.is_file() and path.stat().st_size > 0:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={seconds:.2f}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds:.2f}",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(path),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        raise SystemExit("ffmpeg material generation failed: " + proc.stdout.decode("utf-8", "replace")[-800:])


def load_schemas() -> dict:
    out = {}
    for name in SCHEMA_NAMES:
        out[name] = json.loads((REPO_ROOT / "contracts" / "schema" / name).read_text(encoding="utf-8"))
    return out


def run_benchmark_60s(ffmpeg: str, ffprobe: str, workdir: Path) -> dict:
    """Single 60-second material through the same plan → spec → render path."""
    from mixfleet.pipeline import builder, planner, probe as probe_mod

    material = workdir / "input_60s" / "body_probe_9x16_60s.mp4"
    make_material(ffmpeg, material, 60.0)
    t0 = time.perf_counter()
    probe = probe_mod.probe_media(ffprobe, str(material))
    t_probe = time.perf_counter()
    cfg = planner.normalize_config(
        {
            "bodies_dir": str(material.parent),
            "count": 1,
            "aspect": "9:16",
            "resolution": "480p",
            "transition": "none",
            "transition_duration": 0,
            "title_mode": "none",
            "name_prefix": "bench",
        }
    )
    plan = planner.build_plan(cfg)
    item = plan["items"][0]
    out_path = workdir / "out_60s" / item["filename"]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    spec = builder.build_render_spec(
        ffmpeg_path=ffmpeg, output_path=str(out_path), workdir=str(workdir / "spec_60s"), cfg=cfg, item=item, probes=[probe], font_path=None
    )
    t_spec = time.perf_counter()
    proc = subprocess.run(spec.args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
    if proc.returncode != 0:
        raise SystemExit("benchmark render failed: " + proc.stdout.decode("utf-8", "replace")[-800:])
    t_render = time.perf_counter()
    info = probe_mod.probe_media(ffprobe, str(out_path))
    return {
        "material_seconds": 60.0,
        "material_bytes": material.stat().st_size,
        "output_bytes": out_path.stat().st_size,
        "output_duration": round(float(info["duration"]), 3),
        "output_size": f"{info['width']}x{info['height']}",
        "probe_ms": round((t_probe - t0) * 1000.0, 1),
        "spec_ms": round((t_spec - t_probe) * 1000.0, 1),
        "render_ms": round((t_render - t_spec) * 1000.0, 1),
        "engine": "desktop-ffmpeg-cli libx264 veryfast crf21 480x854@30",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(PROBE_ROOT / "metrics" / "desktop-slice.json"))
    parser.add_argument("--workdir", default=str(PROBE_ROOT / "work" / "desktop"))
    parser.add_argument("--ffmpeg", default="")
    parser.add_argument("--ffprobe", default="")
    parser.add_argument("--benchmark", action="store_true", help="also run the 60-second single-material render benchmark")
    args = parser.parse_args()

    ffmpeg = args.ffmpeg or find_tool("ffmpeg")
    ffprobe = args.ffprobe or find_tool("ffprobe")
    workdir = Path(args.workdir).resolve()
    input_dir = workdir / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    fixture = json.loads((PROBE_ROOT / "fixtures" / "slice.fixture.json").read_text(encoding="utf-8"))
    material = input_dir / fixture["material"]["name"]
    make_material(ffmpeg, material, 6.0)

    adapters = DesktopAdapters(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        material_source=str(material),
        fake_engine=fixture["publish"]["fake_engine"],
    )
    started = time.perf_counter()
    result = run_slice(fixture, adapters, str(workdir / "run"), load_schemas())
    wall_ms = round((time.perf_counter() - started) * 1000.0, 1)
    result["runtime"] = {
        "platform": "desktop-windows",
        "python": sys.version.split()[0],
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "wall_ms_including_harness": wall_ms,
    }
    if args.benchmark:
        result["benchmark_60s"] = run_benchmark_60s(ffmpeg, ffprobe, workdir)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": result["ok"], "out": str(out), "timings_ms": result["timings_ms"], "wall_ms": wall_ms}, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
