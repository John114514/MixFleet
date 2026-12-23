"""Deterministic material pairing and option validation for the mix pipeline.

Issue #14: the planning logic now lives in the Rust shared core
(``shared-core/src/planner.rs``); this module is the desktop-facing facade:

- ``normalize_config`` / ``build_plan`` / ``config_summary`` / ``target_size``
  call the shared core over the FFI boundary (``plan.normalize`` /
  ``plan.build`` / ``plan.summary``).
- Only view helpers (preview rows, variant labels, title text parsing) and the
  ``MixValidationError`` domain error stay in Python so the rest of the desktop
  code keeps its existing contracts.

Planning is still pure: it only inspects folder listings, never runs FFmpeg and
never probes media. Given folders + options it returns exactly what will be
produced.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..adapters.core_ffi import CoreCallError, call_core

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".ts", ".wmv", ".mpg", ".mpeg"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".wma", ".opus"}

ASPECT_CHOICES = ["9:16", "16:9", "1:1", "source"]
RESOLUTIONS: dict[str, dict[str, tuple[int, int]]] = {
    "1080p": {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)},
    "720p": {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (720, 720)},
    "480p": {"9:16": (480, 854), "16:9": (854, 480), "1:1": (480, 480)},
}
TRANSITIONS = ["none", "fade", "dissolve", "fadeblack", "wipeleft", "slideleft", "circleopen"]
TITLE_MODES = ["none", "burn", "subtitle"]
VARIANTS = ["mirror", "color", "speed"]
MAX_COUNT = 200


class MixValidationError(ValueError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


def _raise_core_error(error: CoreCallError) -> None:
    if error.code == "validation_error":
        raise MixValidationError(error.message, error.hint) from error
    raise error


def parse_titles(raw: Any, titles_text: Any = None) -> list[str]:
    """Accept either a list of titles or newline-separated text."""
    lines: list[str] = []
    if isinstance(raw, list):
        lines = [str(x) for x in raw]
    elif isinstance(raw, str) and raw.strip():
        lines = raw.splitlines()
    elif isinstance(titles_text, str) and titles_text.strip():
        lines = titles_text.splitlines()
    cleaned: list[str] = []
    for line in lines:
        line = line.strip().lstrip("\ufeff").strip()
        if line:
            cleaned.append(line)
    return cleaned


def normalize_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and fill defaults via the shared core (``plan.normalize``)."""
    if not isinstance(raw, dict):
        raise MixValidationError("混剪参数格式不正确。")
    try:
        result = call_core("plan.normalize", raw)
    except CoreCallError as error:
        _raise_core_error(error)
        raise  # pragma: no cover - _raise_core_error always raises
    if not isinstance(result, dict):
        raise MixValidationError("混剪参数格式不正确。")
    return result


def config_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    """Option summary projection (``plan.summary``)."""
    try:
        result = call_core("plan.summary", {"config": cfg})
    except CoreCallError as error:
        _raise_core_error(error)
        raise  # pragma: no cover
    return result if isinstance(result, dict) else {}


def target_size(cfg: dict[str, Any], first_segment_size: tuple[int, int] | None = None) -> tuple[int, int]:
    """View helper kept for compatibility; the authoritative size comes from ``render.build``."""
    if cfg["aspect"] == "source":
        if not first_segment_size:
            return (1080, 1920)
        w, h = first_segment_size
        return (max(2, int(w) - int(w) % 2), max(2, int(h) - int(h) % 2))
    return RESOLUTIONS[cfg["resolution"]][cfg["aspect"]]


def build_plan(cfg: dict[str, Any]) -> dict[str, Any]:
    """Expand normalized config into concrete per-output items (``plan.build``)."""
    try:
        result = call_core("plan.build", {"config": cfg})
    except CoreCallError as error:
        _raise_core_error(error)
        raise  # pragma: no cover
    if not isinstance(result, dict):
        raise MixValidationError("无法生成混剪计划。")
    return result


def plan_preview_rows(plan: dict[str, Any], limit: int = 12) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in plan["items"][:limit]:
        rows.append(
            {
                "index": item["index"],
                "filename": item["filename"],
                "title": item["title"],
                "sources": [Path(seg["file"]).name for seg in item["segments"]],
                "variants": variant_labels(item["variant"]),
                "bgm": Path(item["bgm"]).name if item["bgm"] else "",
            }
        )
    return rows


def variant_labels(variant: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    if variant.get("mirror"):
        labels.append("镜像")
    if variant.get("color"):
        labels.append("调色")
    speed = float(variant.get("speed", 1.0) or 1.0)
    if abs(speed - 1.0) > 1e-6:
        labels.append(f"变速×{speed:g}")
    return labels