"""Shared helpers for MixFleet tests (stdlib + real FFmpeg)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _tool(name: str) -> str:
    env = os.environ.get("MIXFLEET_TEST_" + name.upper()) or os.environ.get("MIXFLEET_" + name.upper())
    if env and Path(env).is_file():
        return env
    local = ROOT / "runtime" / "ffmpeg" / "bin" / (name + ".exe")
    if local.is_file():
        return str(local)
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError("missing " + name + " for tests")


FFMPEG = _tool("ffmpeg")
FFPROBE = _tool("ffprobe")


def run(cmd: list[str], timeout: float = 120.0) -> str:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    out = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise AssertionError("command failed (%s): %s\n%s" % (proc.returncode, " ".join(cmd[:4]), out[-1500:]))
    return out


def make_clip(path: Path | str, seconds: float = 1.0, size: str = "320x240", color: str = "red", audio: bool = True, fps: int = 25) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", "color=c=%s:s=%s:r=%d:d=%.2f" % (color, size, fps, seconds)]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=%.2f" % seconds,
                "-shortest", "-c:a", "aac", "-b:a", "64k"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-t", "%.3f" % seconds, str(path)]
    run(cmd)
    return path


def make_audio(path: Path | str, seconds: float = 2.0, freq: int = 330) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "sine=frequency=%d:sample_rate=48000:duration=%.2f" % (freq, seconds), "-c:a", "libmp3lame", "-b:a", "96k", str(path)])
    return path


def make_assets(base: Path) -> dict[str, Path]:
    """Create a small asset tree: hooks(2), bodies(2, one silent), endings(1), bgm(1)."""
    base = Path(base)
    hooks = base / "hooks"
    bodies = base / "bodies"
    endings = base / "endings"
    bgm = base / "bgm"
    make_clip(hooks / "hook1.mp4", 1.0, color="blue")
    make_clip(hooks / "hook2.mp4", 1.2, color="navy")
    make_clip(bodies / "body1.mp4", 1.2, color="red")
    make_clip(bodies / "body2.mp4", 1.0, color="green", audio=False)
    make_clip(endings / "ending1.mp4", 0.8, color="purple")
    make_audio(bgm / "track1.mp3", 2.0)
    return {"hooks": hooks, "bodies": bodies, "endings": endings, "bgm": bgm}


def frame_rgb(video: Path | str, t: float, width: int, height: int, crop: str | None = None) -> bytes:
    """Decode one frame at time t as raw RGB24 (optionally cropped via a filter prefix)."""
    vf = []
    if crop:
        vf.append(crop)
    vf.append("scale=%d:%d" % (width, height))
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", "%.3f" % t, "-i", str(video), "-frames:v", "1",
           "-vf", ",".join(vf), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if proc.returncode != 0 or not proc.stdout:
        raise AssertionError("frame extraction failed: %s" % proc.stderr.decode("utf-8", "replace")[-500:])
    return proc.stdout


def byte_diff_ratio(a: bytes, b: bytes) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    diff = sum(1 for i in range(n) if abs(a[i] - b[i]) > 24)
    return diff / n


class FakeSau:
    """Recording fake `sau` environment for adapter tests (never touches the network)."""

    def __init__(self, base: Path):
        self.env_dir = Path(base) / "fake_sau"
        self.cookies = self.env_dir / "cookies"
        self.cookies.mkdir(parents=True, exist_ok=True)
        self.log = self.env_dir / "calls.jsonl"
        self.rules_path = self.env_dir / "rules.json"
        self._old: dict[str, str | None] = {}
        self.set_rules([])

    def start(self) -> "FakeSau":
        # Since issue 07 the publish engine is not user-configurable any more:
        # tests inject the recording fake via the dev/test env overrides.
        values = {
            "MIXFLEET_SAU": '"%s" "%s"' % (sys.executable, ROOT / "tests" / "fake_sau.py"),
            "MIXFLEET_SAU_COOKIES_DIR": str(self.cookies),
            "FAKE_SAU_RULES": str(self.rules_path),
            "FAKE_SAU_LOG": str(self.log),
            "FAKE_SAU_COOKIES_DIR": str(self.cookies),
        }
        for key, value in values.items():
            self._old.setdefault(key, os.environ.get(key))
            os.environ[key] = value
        return self

    def stop(self) -> None:
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._old.clear()

    def set_rules(self, rules: list[dict]) -> None:
        self.rules_path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")

    def calls(self) -> list[list[str]]:
        if not self.log.is_file():
            return []
        rows = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line)["argv"])
        return rows

    def command(self) -> list[str]:
        return [sys.executable, str(ROOT / "tests" / "fake_sau.py")]

    def cookie_files(self) -> list[str]:
        return sorted(p.name for p in self.cookies.glob("*.json"))


def wait_until(predicate, timeout: float = 60.0, interval: float = 0.05) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("condition not met within %.1fs" % timeout)


def seeded_library_state(video: Path, title: str = "种子标题") -> dict:
    """Minimal persisted state so publishing can reference one finished video."""
    return {
        "version": 1,
        "mix_tasks": [
            {
                "id": "mix_seed",
                "name": "种子任务",
                "created_at": "2026-01-01T10:00:00+08:00",
                "status": "completed",
                "progress": 1.0,
                "output_dir": str(Path(video).parent),
                "items": [
                    {
                        "index": 1,
                        "filename": Path(video).name,
                        "title": title,
                        "status": "success",
                        "progress": 1.0,
                        "output_path": str(video),
                        "duration": 1.2,
                        "width": 480,
                        "height": 854,
                        "size": Path(video).stat().st_size,
                        "has_audio": True,
                        "log_tail": [],
                        "error": "",
                        "hint": "",
                    }
                ],
            }
        ],
        "publish_tasks": [],
        "accounts": [],
        "templates": [],
        "previews": [],
        "login": {},
    }
