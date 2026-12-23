#!/usr/bin/env python3
"""Issue 24: render the desktop reference slice for the 3+1 fixture set.

Desktop uses the directory-scan compatibility path (hooks/bodies/endings/bgm
dirs, one file each) through the shared core FFI (`LegacyMixSeam`), with the
same output options Android uses by default: 9:16 / 480p / no transition /
no title / bgm 25% / original 100% / name_prefix slice.

Usage (from repo root):
    python docs/reports/android-true-mix-3v1a/tools/desktop_render_24.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_FFMPEG = r"D:\MixFleetDev\ffmpeg\ffmpeg-9.1-essentials_build\bin\ffmpeg.exe"
DEFAULT_FFPROBE = r"D:\MixFleetDev\ffmpeg\ffmpeg-9.1-essentials_build\bin\ffprobe.exe"

os.environ.setdefault("MIXFLEET_CORE_DLL", str(ROOT / "shared-core" / "target" / "release" / "mixfleet_core.dll"))
if Path(DEFAULT_FFMPEG).is_file():
    os.environ.setdefault("MIXFLEET_FFMPEG", DEFAULT_FFMPEG)
if Path(DEFAULT_FFPROBE).is_file():
    os.environ.setdefault("MIXFLEET_FFPROBE", DEFAULT_FFPROBE)


def main() -> int:
    from mixfleet.pipeline.runner import RunControl
    from mixfleet.seams import LegacyMixSeam

    fixtures = ROOT / ".scratch" / "multi-platform-core" / "fixtures24"
    work = ROOT / ".scratch" / "multi-platform-core" / "desktop24"
    assets = work / "assets"
    for group, src, dst in (
        ("hooks", "hook.mp4", "hook.mp4"),
        ("bodies", "body.mp4", "body.mp4"),
        ("endings", "ending.mp4", "ending.mp4"),
        ("bgm", "bgm.mp3", "bgm.mp3"),
    ):
        (assets / group).mkdir(parents=True, exist_ok=True)
        shutil.copy2(fixtures / src, assets / group / dst)

    seam = LegacyMixSeam()
    raw = {
        "hooks_dir": str(assets / "hooks"),
        "bodies_dir": str(assets / "bodies"),
        "endings_dir": str(assets / "endings"),
        "bgm_dir": str(assets / "bgm"),
        "count": 1,
        "aspect": "9:16",
        "resolution": "480p",
        "transition": "none",
        "transition_duration": 0,
        "title_mode": "none",
        "titles": [],
        "bgm_volume": 0.25,
        "original_volume": 1.0,
        "variant_mirror": False,
        "variant_color": False,
        "variant_speed": False,
        "speed_factor": 1.08,
        "name_prefix": "slice",
    }
    plan = seam.contract_plan(raw)
    item = plan["items"][0]
    asset_paths = {
        "hook": assets / "hooks" / "hook.mp4",
        "body": assets / "bodies" / "body.mp4",
        "ending": assets / "endings" / "ending.mp4",
    }
    legacy_item = {
        "index": item["index"],
        "filename": item["filename"],
        "title": item.get("title", ""),
        "segments": [{"role": s["role"], "file": str(asset_paths[s["role"]])} for s in item["segments"]],
        "variant": dict(item["variant"]),
        "bgm": str(assets / "bgm" / item["bgm"]) if item.get("bgm") else None,
    }
    out_dir = work / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / item["filename"]
    seam.render(
        tools={
            "ffmpeg": os.environ["MIXFLEET_FFMPEG"],
            "ffprobe": os.environ["MIXFLEET_FFPROBE"],
            "font": None,
        },
        cfg=dict(plan["options"]),
        item=legacy_item,
        output_path=out_path,
        workdir=work / "work",
        control=RunControl(),
    )
    summary = {
        "contract": "mixfleet.issue24-desktop-reference",
        "version": 1,
        "raw_config": raw,
        "plan": plan,
        "legacy_item": legacy_item,
        "output": str(out_path),
        "output_bytes": out_path.stat().st_size,
    }
    (work / "desktop_plan_24.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(out_path), "bytes": out_path.stat().st_size, "segments": item["segments"], "bgm": item["bgm"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())