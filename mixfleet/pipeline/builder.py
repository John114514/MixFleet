"""Build the FFmpeg invocation for one output video from a planned item."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .planner import target_size

FPS = 30


class RenderError(RuntimeError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


@dataclass
class RenderSpec:
    args: list[str]
    expected_duration: float
    filter_complex: str
    workdir: Path
    output_path: Path
    width: int
    height: int


def _escape_path_for_filter(path: str) -> str:
    value = str(path).replace("\\", "/")
    value = value.replace(":", "\\:")
    return value


def _char_units(ch: str) -> float:
    return 1.0 if ord(ch) > 0x2E7F else 0.56


def wrap_title(text: str, max_units: int, max_lines: int = 3) -> str:
    """Wrap title text into a few lines that fit the frame; long titles get an ellipsis."""
    text = " ".join(str(text).split())
    if not text:
        return ""
    max_units = max(4, int(max_units))
    lines: list[str] = []
    current = ""
    units = 0.0
    for ch in text:
        w = _char_units(ch)
        if current and units + w > max_units:
            lines.append(current.rstrip())
            current = ch
            units = w
        else:
            current += ch
            units += w
    if current.strip():
        lines.append(current.rstrip())
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and sum(_char_units(c) for c in last) + 1 > max_units:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return "\n".join(lines)


def _title_metrics(mode: str, width: int, height: int) -> tuple[int, int, int]:
    base = min(width, height)
    if mode == "burn":
        fontsize = max(26, int(round(base * 0.066)))
        return fontsize, int((width * 0.86) / fontsize), 3
    fontsize = max(18, int(round(base * 0.040)))
    return fontsize, int((width * 0.90) / fontsize), 2


def _drawtext_filter(font_path: str | Path, textfile: str, mode: str, width: int, height: int) -> str:
    fontsize, _, _ = _title_metrics(mode, width, height)
    y_expr = "h*0.10" if mode == "burn" else "h-text_h-h*0.10"
    border = max(7, fontsize // 4)
    line_spacing = max(6, fontsize // 5)
    font_escaped = _escape_path_for_filter(str(font_path))
    return (
        f"drawtext=fontfile='{font_escaped}':textfile='{textfile}':expansion=none:"
        f"fontsize={fontsize}:fontcolor=white:box=1:boxcolor=black@0.58:"
        f"boxborderw={border}:x=(w-text_w)/2:y={y_expr}:"
        f"line_spacing={line_spacing}:fix_bounds=1"
    )


def _write_title_file(workdir: Path, item_index: int, title: str, mode: str, width: int, height: int) -> str | None:
    _, max_units, max_lines = _title_metrics(mode, width, height)
    wrapped = wrap_title(title, max_units, max_lines)
    if not wrapped:
        return None
    name = f"title_{item_index:03d}.txt"
    (workdir / name).write_bytes(wrapped.encode("utf-8"))
    return name


def build_render_spec(
    *,
    ffmpeg_path: str | Path,
    output_path: str | Path,
    workdir: str | Path,
    cfg: dict[str, Any],
    item: dict[str, Any],
    probes: list[dict[str, Any]],
    font_path: str | Path | None,
) -> RenderSpec:
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    output_path = Path(output_path)
    segments = item["segments"]
    n = len(segments)
    if n == 0:
        raise RenderError("该成片没有可用的素材分段。")
    if len(probes) != n:
        raise RenderError("素材探测结果与分段数量不一致，无法生成。")

    if cfg.get("aspect") == "source":
        width, height = target_size(cfg, (int(probes[0]["width"]), int(probes[0]["height"])))
    else:
        width, height = target_size(cfg)

    transition = cfg.get("transition", "none") if n > 1 else "none"
    d = float(cfg.get("transition_duration", 0.0)) if transition != "none" else 0.0
    if transition != "none":
        shortest = min(float(p["duration"]) for p in probes)
        if d >= shortest - 0.05:
            raise RenderError(
                f"素材时长过短（{shortest:.2f} 秒），放不下 {d:.2f} 秒的转场。",
                "请缩短转场时长，或换用更长的素材。",
            )

    variant = item.get("variant") or {}
    speed = float(variant.get("speed", 1.0) or 1.0)
    base_duration = sum(float(p["duration"]) for p in probes) - (n - 1) * d
    total_duration = base_duration / speed
    if total_duration <= 0.1:
        raise RenderError("成片时长过短，请检查素材时长与转场设置。")

    inputs: list[str] = []
    for seg in segments:
        inputs += ["-i", str(seg["file"])]
    bgm = item.get("bgm")
    bgm_index: int | None = None
    if bgm:
        bgm_index = n
        inputs += ["-stream_loop", "-1", "-i", str(bgm)]

    filters: list[str] = []
    for i, probe in enumerate(probes):
        dur = float(probe["duration"])
        filters.append(
            f"[{i}:v:0]scale={width}:{height}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop={width}:{height},fps={FPS},setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{i}]"
        )
        if probe.get("has_audio"):
            filters.append(
                f"[{i}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"asetpts=PTS-STARTPTS,apad,atrim=start=0:end={dur:.3f}[a{i}]"
            )
        else:
            filters.append(
                f"anullsrc=r=48000:cl=stereo,atrim=start=0:end={dur:.3f},asetpts=PTS-STARTPTS[a{i}]"
            )

    if n == 1:
        video_label, audio_label = "v0", "a0"
    elif transition == "none":
        filters.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vj]")
        filters.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[aj]")
        video_label, audio_label = "vj", "aj"
    else:
        prev = "v0"
        offset = 0.0
        for i in range(1, n):
            offset += float(probes[i - 1]["duration"]) - d
            out = f"vx{i}"
            filters.append(
                f"[{prev}][v{i}]xfade=transition={transition}:duration={d:.3f}:offset={offset:.3f}[{out}]"
            )
            prev = out
        video_label = prev
        prev = "a0"
        for i in range(1, n):
            out = f"ax{i}"
            filters.append(f"[{prev}][a{i}]acrossfade=d={d:.3f}:c1=tri:c2=tri[{out}]")
            prev = out
        audio_label = prev

    vsteps: list[str] = []
    if variant.get("mirror"):
        vsteps.append("hflip")
    if variant.get("color"):
        vsteps.append("eq=contrast=1.06:saturation=1.16:brightness=0.015")
    if abs(speed - 1.0) > 1e-6:
        vsteps.append(f"setpts=PTS/{speed:.4f}")
    title_mode = cfg.get("title_mode", "none")
    title_text = str(item.get("title") or "").strip()
    if title_mode != "none" and title_text:
        if not font_path:
            raise RenderError(
                "找不到可用的中文字体，无法把标题烧录进视频。",
                "请在「设置」里指定字体文件（ttf/ttc），或把标题呈现改为「不显示标题」。",
            )
        name = _write_title_file(workdir, int(item["index"]), title_text, title_mode, width, height)
        if name:
            vsteps.append(_drawtext_filter(font_path, name, title_mode, width, height))
    if not vsteps:
        vsteps.append("null")
    filters.append(f"[{video_label}]" + ",".join(vsteps) + "[vout]")

    orig_vol = float(cfg.get("original_volume", 1.0))
    bgm_vol = float(cfg.get("bgm_volume", 0.25))
    asteps: list[str] = []
    if abs(speed - 1.0) > 1e-6:
        asteps.append(f"atempo={speed:.4f}")
    asteps.append(f"volume={orig_vol:.3f}")
    if bgm_index is not None:
        filters.append(f"[{audio_label}]" + ",".join(asteps) + "[aorig]")
        fade_d = min(1.0, total_duration / 4.0)
        fade_start = max(0.0, total_duration - fade_d)
        filters.append(
            f"[{bgm_index}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS,atrim=start=0:end={total_duration:.3f},volume={bgm_vol:.3f},"
            f"afade=t=out:st={fade_start:.3f}:d={fade_d:.3f}[abgm]"
        )
        filters.append(
            "[aorig][abgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.95:level=disabled[aout]"
        )
    else:
        filters.append(f"[{audio_label}]" + ",".join(asteps) + "[aout]")

    filter_complex = ";".join(filters)
    args: list[str] = [
        str(ffmpeg_path),
        "-y",
        "-hide_banner",
        "-loglevel",
        "info",
        "-nostats",
        "-progress",
        "pipe:1",
        *inputs,
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        "[aout]",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(FPS),
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-t",
        f"{total_duration:.3f}",
        "-movflags",
        "+faststart",
    ]
    if title_text:
        args += ["-metadata", f"title={title_text}"]
    args += ["-f", "mp4", str(output_path)]

    return RenderSpec(
        args=args,
        expected_duration=total_duration,
        filter_complex=filter_complex,
        workdir=workdir,
        output_path=output_path,
        width=width,
        height=height,
    )
