"""Desktop composition root adapters for stack probe A (CPython + FFmpeg CLI + fake publish engine)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any


class DesktopAdapters:
    """Implements the JSON-string adapter boundary consumed by ``mixfleet_slice.run_slice``."""

    def __init__(self, *, ffmpeg: str, ffprobe: str, material_source: str, fake_engine: dict[str, Any]):
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.material_source = material_source
        self.fake_engine = dict(fake_engine)
        self.calls: list[str] = []

    # -- boundary methods (return JSON strings, same as the Kotlin adapters) --

    def importMaterial(self, name: str) -> str:
        self.calls.append("importMaterial")
        dest_dir = Path(self.material_source).parent
        dest = dest_dir / name
        if Path(self.material_source).resolve() != dest.resolve():
            shutil.copyfile(self.material_source, dest)
        return json.dumps(
            {"path": str(dest), "bytes": dest.stat().st_size, "source": f"file://{Path(self.material_source).as_posix()}"}
        )

    def probe(self, media_path: str) -> str:
        self.calls.append("probe")
        from mixfleet.pipeline import probe as probe_mod

        return json.dumps(probe_mod.probe_media(self.ffprobe, media_path))

    def render(self, spec_json: str, output_path: str, workdir: str) -> str:
        self.calls.append("render")
        spec = json.loads(spec_json)
        args = list(spec["args"])
        args[0] = self.ffmpeg
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
        if proc.returncode != 0:
            tail = proc.stdout.decode("utf-8", "replace")[-1200:]
            raise RuntimeError(f"ffmpeg failed rc={proc.returncode}: {tail}")
        from mixfleet.pipeline import probe as probe_mod

        info = probe_mod.probe_media(self.ffprobe, output_path)
        return json.dumps(
            {
                "duration": info["duration"],
                "width": info["width"],
                "height": info["height"],
                "has_audio": info["has_audio"],
                "size": os.path.getsize(output_path),
                "engine": "desktop-ffmpeg-cli",
            }
        )

    def publish(self, payload_json: str) -> str:
        self.calls.append("publish")
        payload = json.loads(payload_json)
        result = dict(self.fake_engine)
        result.setdefault("qr_path", "")
        result.setdefault("timed_out", False)
        result.setdefault("cancelled", False)
        result["output"] = f"{result.get('output', '')} [platform={payload['platform']} account={payload['account']} video={os.path.basename(payload['video_ref'])}]".strip()
        return json.dumps(result)

    def nowIso(self) -> str:
        self.calls.append("nowIso")
        return json.dumps(datetime.now().astimezone().isoformat(timespec="seconds"))
