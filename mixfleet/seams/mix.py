"""Seam for the mix pipeline: plan, render spec and render execution.

Issue #14: every method delegates to the shared core — ``contract_plan`` →
``plan.contract``, ``render_spec`` → ``render.spec``; ``render`` runs the
core-built spec through the FFmpeg CLI adapter (:mod:`mixfleet.pipeline.runner`)
and ``probe`` through the FFprobe CLI adapter. The class name is kept stable so
contract cases and golden tools keep working.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..adapters.core_ffi import CoreCallError, call_core
from ..pipeline import planner, probe, runner
from ..pipeline.builder import RenderError


def _translate_mix_error(error: CoreCallError) -> Exception:
    if error.code == "validation_error":
        return planner.MixValidationError(error.message, error.hint)
    if error.code == "render_error":
        return RenderError(error.message, error.hint)
    return error


class LegacyMixSeam:
    """Stable facade over the shared core mix pipeline + desktop CLI adapters."""

    # ---------------------------------------------------------------- planning

    def normalize_config(self, raw: dict[str, Any]) -> dict[str, Any]:
        return planner.normalize_config(raw)

    def build_plan(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return planner.build_plan(cfg)

    def contract_plan(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Return the platform-neutral ``mixfleet.mix-plan`` view (``plan.contract``)."""
        try:
            return call_core("plan.contract", raw)
        except CoreCallError as error:
            raise _translate_mix_error(error) from error

    # ------------------------------------------------------------ render spec

    def render_spec(
        self,
        *,
        config: dict[str, Any],
        item: dict[str, Any],
        probes: list[dict[str, Any]],
        ffmpeg: str = "<FFMPEG>",
        output: str | None = None,
        font: str | None = "<FONT>",
    ) -> dict[str, Any]:
        """Normalized ``mixfleet.render-spec`` view; paths are tokens, never host paths."""
        payload: dict[str, Any] = {
            "config": config,
            "item": item,
            "probes": probes,
            "ffmpeg": ffmpeg,
            "font": font,
        }
        if output is not None:
            payload["output"] = output
        try:
            return call_core("render.spec", payload)
        except CoreCallError as error:
            raise _translate_mix_error(error) from error

    # ----------------------------------------------------------- probe/render

    def probe(self, ffprobe_path: str | Path, media_ref: str | Path, *, require_video: bool = True) -> dict[str, Any]:
        return probe.probe_media(ffprobe_path, media_ref, require_video=require_video)

    def render(self, **kwargs: Any) -> dict[str, Any]:
        return runner.render_item(**kwargs)