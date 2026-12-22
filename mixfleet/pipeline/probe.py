"""FFprobe wrapper: extract duration, dimensions and audio presence."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ..util import hidden_process_kwargs


class MediaProbeError(RuntimeError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


def _parse_rate(raw: str | None) -> float:
    if not raw or "/" not in raw:
        return 0.0
    try:
        num, den = raw.split("/", 1)
        den_f = float(den)
        return float(num) / den_f if den_f else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe_media(ffprobe_path: str | Path, file_path: str | Path, timeout: float = 30.0, require_video: bool = True) -> dict[str, Any]:
    source = Path(file_path)
    if not source.is_file():
        raise MediaProbeError(f"素材文件不存在：{source}", "请确认素材未被移动或删除。")
    cmd = [
        str(ffprobe_path),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(source),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **hidden_process_kwargs(),
        )
    except FileNotFoundError as exc:
        raise MediaProbeError("未找到 FFprobe，无法读取素材信息。", "请在「设置」里检查 FFprobe 路径，或使用绿色包。") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaProbeError(f"读取素材信息超时：{source.name}", "素材可能损坏，请尝试用播放器打开确认。") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else ""
        raise MediaProbeError(f"无法读取素材（可能已损坏或不是视频）：{source.name}", (tail[:200] if tail else "请尝试重新导出该素材。"))
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise MediaProbeError(f"FFprobe 返回了无法解析的结果：{source.name}") from exc

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None and require_video:
        raise MediaProbeError(f"素材里没有视频画面：{source.name}", "请确认选择的是视频文件，而不是音频或图片。")
    if video is None and audio is None:
        raise MediaProbeError(f"文件里没有可用的音视频轨道：{source.name}", "请更换为普通的音频或视频文件。")

    duration = 0.0
    for candidate in (
        (video or {}).get("duration"),
        (audio or {}).get("duration"),
        fmt.get("duration"),
    ):
        try:
            duration = float(candidate)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            break
    if duration <= 0:
        raise MediaProbeError(f"无法确定素材时长：{source.name}", "素材可能损坏，请用播放器确认能否正常播放。")

    try:
        width = int((video or {}).get("width") or 0)
        height = int((video or {}).get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0
    if video is not None and (width <= 0 or height <= 0):
        raise MediaProbeError(f"无法确定素材分辨率：{source.name}")

    return {
        "duration": duration,
        "width": width,
        "height": height,
        "has_audio": audio is not None,
        "has_video": video is not None,
        "fps": _parse_rate((video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate")),
    }
