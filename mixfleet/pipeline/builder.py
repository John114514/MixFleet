"""Build the FFmpeg invocation for one output video from a planned item.

Issue #14: the render spec — filter graph, FFmpeg arguments, target size, title
wrapping and the `title_XXX.txt` file — is produced by the Rust shared core
(``render.build`` → ``shared-core/src/render.rs``). This module is the thin
desktop facade that keeps the ``RenderSpec`` / ``RenderError`` contract used by
:mod:`mixfleet.pipeline.runner` (the FFmpeg CLI adapter) and the seams.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters.core_ffi import CoreCallError, call_core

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
    payload = {
        "ffmpeg": str(ffmpeg_path),
        "output": str(output_path),
        "workdir": str(workdir),
        "config": cfg,
        "item": item,
        "probes": probes,
        "font": str(font_path) if font_path else "",
    }
    try:
        result = call_core("render.build", payload)
    except CoreCallError as error:
        if error.code == "render_error":
            raise RenderError(error.message, error.hint) from error
        raise
    return RenderSpec(
        args=[str(arg) for arg in (result.get("args") or [])],
        expected_duration=float(result.get("expected_duration") or 0.0),
        filter_complex=str(result.get("filter_complex") or ""),
        workdir=workdir,
        output_path=output_path,
        width=int(result.get("width") or 0),
        height=int(result.get("height") or 0),
    )