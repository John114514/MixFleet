#!/usr/bin/env python3
"""Cross-platform artifact comparison (issue 10).

Compares the Android-rendered vertical slice against the desktop golden slice
of the same material + plan, using the documented golden tolerance
(contracts/golden/artifact_baseline.golden.json):

    codec fields   exact match (width/height/h264/yuv420p/aac/48k/stereo)
    fps            within 0.01
    duration       within tolerance.duration_seconds (0.15 s)
    frame samples  16x16 gray grids at t=0.25T / t=0.60T
                   gray MAD <= 10.0, outlier(|d|>48) ratio <= 0.12

This is the perceptual-hash comparison mandated by the issue: frame sha256 is
recorded for evidence, but cross-platform builds are not required to match
byte-for-byte; the gray MAD / outlier thresholds are the documented tolerance.

Usage:
    python contracts/tools/compare_cross_platform.py \
        --desktop <desktop_slice.mp4> --android <android_slice.mp4> \
        [--write-report <report.json>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contracts.tools.generate_golden import (  # noqa: E402
    DEFAULT_TOLERANCE,
    compare_frames,
    extract_gray_frame,
    find_tool,
    probe_details,
    resolve_tools,
)

FRAME_SAMPLES = (("0.25T", 0.25), ("0.60T", 0.60))


def measure(tools: dict[str, str], path: Path) -> dict:
    details = probe_details(tools["ffprobe"], path)
    frames = []
    for label, ratio in FRAME_SAMPLES:
        t = round(details["duration"] * ratio, 3)
        raw = extract_gray_frame(tools["ffmpeg"], path, t)
        frames.append(
            {
                "at": label,
                "t_seconds": t,
                "grid": "16x16",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "gray": list(raw),
            }
        )
    artifact = {"filename": Path(path).name, "size": Path(path).stat().st_size}
    artifact.update(details)
    artifact["frames"] = frames
    artifact["sha256"] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return artifact


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare Android artifact against the desktop golden slice.")
    parser.add_argument("--desktop", required=True)
    parser.add_argument("--android", required=True)
    parser.add_argument("--write-report", default=None)
    parser.add_argument("--tolerance-file", default=str(ROOT / "contracts/golden/artifact_baseline.golden.json"))
    args = parser.parse_args(argv)

    tolerance = dict(DEFAULT_TOLERANCE)
    tol_path = Path(args.tolerance_file)
    if tol_path.is_file():
        stored = json.loads(tol_path.read_text(encoding="utf-8"))
        tolerance = stored.get("tolerance") or tolerance

    tools = resolve_tools()
    desktop_path = Path(args.desktop)
    android_path = Path(args.android)
    desktop = measure(tools, desktop_path)
    android = measure(tools, android_path)

    # compare_artifact semantics, keyed on the artifact fields we care about.
    expected = dict(desktop)
    expected["id"] = "desktop-golden"
    actual = dict(android)
    actual["id"] = "android-slice"
    errors: list[str] = []
    for field in ("width", "height", "video_codec", "pix_fmt", "has_audio", "audio_codec", "audio_sample_rate", "audio_channels"):
        if expected.get(field) != actual.get(field):
            errors.append(f"{field}: expected {expected.get(field)!r}, got {actual.get(field)!r}")
    if abs(float(expected.get("fps", 0)) - float(actual.get("fps", 0))) > 0.01:
        errors.append(f"fps: expected {expected.get('fps')!r}, got {actual.get('fps')!r}")
    dur_tol = float(tolerance["duration_seconds"])
    dur_diff = abs(float(expected.get("duration", 0)) - float(actual.get("duration", 0)))
    if dur_diff > dur_tol:
        errors.append(f"duration: expected {expected.get('duration')!r}, got {actual.get('duration')!r} (diff {dur_diff:.3f}s > {dur_tol}s)")
    errors.extend(compare_frames(expected.get("frames") or [], actual.get("frames") or [], tolerance))

    report = {
        "contract": "mixfleet.cross-platform-compare",
        "version": 1,
        "tolerance": tolerance,
        "desktop": desktop,
        "android": android,
        "duration_diff_seconds": round(dur_diff, 3),
        "frame_mad": [
            round(sum(abs(int(x) - int(y)) for x, y in zip(a["gray"], b["gray"])) / len(a["gray"]), 3)
            for a, b in zip(desktop["frames"], android["frames"])
        ],
        "errors": errors,
        "verdict": "PASS" if not errors else "FAIL",
    }
    if args.write_report:
        out = Path(args.write_report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"report: {out}")
    for err in errors:
        print("MISMATCH:", err, file=sys.stderr)
    print(f"verdict: {report['verdict']}  (duration_diff={report['duration_diff_seconds']}s, frame_mad={report['frame_mad']})")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
