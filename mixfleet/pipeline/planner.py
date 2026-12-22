"""Deterministic material pairing and option validation for the mix pipeline.

Planning is pure: it only inspects folder listings, never runs FFmpeg and never
probes media. Given folders + options it returns exactly what will be produced.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..util import natural_key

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


def list_media_files(directory: str | Path, exts: set[str]) -> list[Path]:
    path = Path(directory).expanduser()
    if not path.exists():
        raise MixValidationError(f"文件夹不存在：{path}", "请检查路径是否填写正确，或重新选择文件夹。")
    if not path.is_dir():
        raise MixValidationError(f"不是文件夹：{path}", "请选择存放素材的文件夹，而不是单个文件。")
    try:
        entries = list(os.scandir(path))
    except OSError as exc:
        raise MixValidationError(f"无法读取文件夹：{path}（{exc}）", "请检查文件夹权限后重试。") from exc
    files: list[Path] = []
    for entry in entries:
        try:
            if entry.name.startswith(".") or not entry.is_file():
                continue
        except OSError:
            continue
        if Path(entry.name).suffix.lower() in exts:
            files.append(Path(entry.path))
    files.sort(key=lambda p: natural_key(p.name))
    return files


def _safe_prefix(value: Any) -> str:
    prefix = str(value if value is not None else "mix").strip() or "mix"
    bad = '<>:"/\\|?*'
    prefix = "".join(ch for ch in prefix if ch not in bad and ord(ch) >= 32).strip(" .")
    return prefix[:30] or "mix"


def _to_float(value: Any, default: float, name: str) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise MixValidationError(f"{name} 必须是数字。") from exc


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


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
    """Validate and fill defaults. Raises MixValidationError with readable Chinese text."""
    if not isinstance(raw, dict):
        raise MixValidationError("混剪参数格式不正确。")

    def folder(key: str) -> str:
        value = raw.get(key) or ""
        return str(value).strip().strip('"')

    hooks_dir = folder("hooks_dir")
    bodies_dir = folder("bodies_dir")
    endings_dir = folder("endings_dir")
    bgm_dir = folder("bgm_dir")

    if not bodies_dir:
        raise MixValidationError("请先选择「正文」素材文件夹。", "正文素材是每条成片的主体，必须至少包含一个视频文件。")
    hooks_dir = str(Path(hooks_dir).expanduser().resolve()) if hooks_dir else ""
    bodies_dir = str(Path(bodies_dir).expanduser().resolve())
    endings_dir = str(Path(endings_dir).expanduser().resolve()) if endings_dir else ""
    bgm_dir = str(Path(bgm_dir).expanduser().resolve()) if bgm_dir else ""

    try:
        count = int(raw.get("count", 1))
    except (TypeError, ValueError) as exc:
        raise MixValidationError("生成条数必须是整数。") from exc
    if count < 1 or count > MAX_COUNT:
        raise MixValidationError(f"生成条数需在 1 到 {MAX_COUNT} 之间。", "一次生成太多会占用大量磁盘和时间，建议分批。")

    aspect = str(raw.get("aspect", "9:16"))
    if aspect not in ASPECT_CHOICES:
        raise MixValidationError("画幅选项无效。", f"可选：{' / '.join(ASPECT_CHOICES)}")
    resolution = str(raw.get("resolution", "1080p"))
    if resolution not in RESOLUTIONS:
        raise MixValidationError("清晰度选项无效。", f"可选：{' / '.join(RESOLUTIONS)}")

    transition = str(raw.get("transition", "fade") or "none")
    if transition not in TRANSITIONS:
        raise MixValidationError("转场类型无效。", f"可选：{' / '.join(TRANSITIONS)}")
    td = _to_float(raw.get("transition_duration"), 0.5, "转场时长")
    if td < 0 or td > 2:
        raise MixValidationError("转场时长需在 0 到 2 秒之间。")
    if transition == "none":
        td = 0.0
    elif td <= 0:
        raise MixValidationError("已选择转场效果，转场时长必须大于 0 秒。", "不想使用转场时，请把转场类型改为「无」。")

    title_mode = str(raw.get("title_mode", "none") or "none")
    if title_mode not in TITLE_MODES:
        raise MixValidationError("标题呈现方式无效。", f"可选：{' / '.join(TITLE_MODES)}")
    titles = parse_titles(raw.get("titles"), raw.get("titles_text"))
    if title_mode != "none" and not titles:
        raise MixValidationError(
            "已选择标题呈现方式，但标题表是空的。",
            "请粘贴至少一行标题，或导入 TXT 标题表；不需要标题时请选择「不显示标题」。",
        )

    bgm_volume = _to_float(raw.get("bgm_volume"), 0.25, "配乐音量")
    original_volume = _to_float(raw.get("original_volume"), 1.0, "原声音量")
    if not (0 <= bgm_volume <= 1) or not (0 <= original_volume <= 1):
        raise MixValidationError("音量需在 0% 到 100% 之间。")

    speed_factor = _to_float(raw.get("speed_factor"), 1.08, "变速倍率")
    if not (0.8 <= speed_factor <= 1.25) or abs(speed_factor - 1.0) < 0.01:
        raise MixValidationError("变速倍率需在 0.8 到 1.25 之间，且不能等于 1.0。", "轻微变速即可，过大容易影响观感和音频音调。")

    cfg: dict[str, Any] = {
        "hooks_dir": hooks_dir,
        "bodies_dir": bodies_dir,
        "endings_dir": endings_dir,
        "count": count,
        "aspect": aspect,
        "resolution": resolution,
        "transition": transition,
        "transition_duration": round(td, 2),
        "title_mode": title_mode,
        "titles": titles,
        "bgm_dir": bgm_dir,
        "bgm_volume": round(bgm_volume, 3),
        "original_volume": round(original_volume, 3),
        "variant_mirror": _to_bool(raw.get("variant_mirror", False)),
        "variant_color": _to_bool(raw.get("variant_color", False)),
        "variant_speed": _to_bool(raw.get("variant_speed", False)),
        "speed_factor": round(speed_factor, 3),
        "name_prefix": _safe_prefix(raw.get("name_prefix", "mix")),
    }

    # Validate folders and media presence.
    if hooks_dir:
        list_media_files(hooks_dir, VIDEO_EXTS)
    if not list_media_files(bodies_dir, VIDEO_EXTS):
        raise MixValidationError("「正文」文件夹里没有找到视频文件。", f"支持的格式：{', '.join(sorted(VIDEO_EXTS))}")
    if endings_dir:
        list_media_files(endings_dir, VIDEO_EXTS)
    if bgm_dir:
        if not list_media_files(bgm_dir, AUDIO_EXTS):
            raise MixValidationError("BGM 文件夹里没有找到音频文件。", f"支持的格式：{', '.join(sorted(AUDIO_EXTS))}")
    return cfg


def config_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "count": cfg["count"],
        "aspect": cfg["aspect"],
        "resolution": cfg["resolution"],
        "transition": cfg["transition"],
        "transition_duration": cfg["transition_duration"],
        "title_mode": cfg["title_mode"],
        "titles": len(cfg["titles"]),
        "bgm": bool(cfg["bgm_dir"]),
        "variants": [v for v in VARIANTS if cfg.get(f"variant_{v}")],
    }


def target_size(cfg: dict[str, Any], first_segment_size: tuple[int, int] | None = None) -> tuple[int, int]:
    if cfg["aspect"] == "source":
        if not first_segment_size:
            return (1080, 1920)
        w, h = first_segment_size
        return (max(2, int(w) - int(w) % 2), max(2, int(h) - int(h) % 2))
    return RESOLUTIONS[cfg["resolution"]][cfg["aspect"]]


def build_plan(cfg: dict[str, Any]) -> dict[str, Any]:
    """Expand normalized config into concrete per-output items (deterministic)."""
    hooks = list_media_files(cfg["hooks_dir"], VIDEO_EXTS) if cfg["hooks_dir"] else []
    bodies = list_media_files(cfg["bodies_dir"], VIDEO_EXTS)
    endings = list_media_files(cfg["endings_dir"], VIDEO_EXTS) if cfg["endings_dir"] else []
    bgms = list_media_files(cfg["bgm_dir"], AUDIO_EXTS) if cfg["bgm_dir"] else []

    hook_choices: list[Path | None] = list(hooks) if hooks else [None]
    ending_choices: list[Path | None] = list(endings) if endings else [None]

    combos: list[tuple[Path | None, Path, Path | None]] = []
    for h in hook_choices:
        for b in bodies:
            for e in ending_choices:
                combos.append((h, b, e))

    options = [v for v in VARIANTS if cfg.get(f"variant_{v}")]
    k = len(options)
    pattern_count = (1 << k) if k else 1
    total_combos = len(combos)
    distinct_total = total_combos * pattern_count

    warnings: list[str] = []
    if cfg["hooks_dir"] and not hooks:
        warnings.append("「钩子」文件夹里没有视频文件，已忽略该文件夹。")
    if cfg["endings_dir"] and not endings:
        warnings.append("「结尾」文件夹里没有视频文件，已忽略该文件夹。")
    if cfg["count"] > distinct_total:
        warnings.append(
            f"素材组合与变体合计只能产生 {distinct_total} 条不同成片，当前 {cfg['count']} 条中会有重复。"
            "建议增加素材，或开启更多变体开关。"
        )
    titles = cfg["titles"]
    if titles and cfg["count"] > len(titles):
        warnings.append(f"标题表只有 {len(titles)} 条，超出的成片会循环使用前面的标题。")
    if cfg["transition"] != "none" and cfg["transition_duration"] > 1.5:
        warnings.append("转场时长较长，单条成片节奏会明显变慢。")
    if bgms and cfg["original_volume"] <= 0:
        warnings.append("原声音量为 0，成片只保留配乐。")

    items: list[dict[str, Any]] = []
    for i in range(cfg["count"]):
        combo_index = i % total_combos
        cycle = i // total_combos
        h, b, e = combos[combo_index]
        if k == 0 or cycle == 0:
            mask = 0
        else:
            mask = ((cycle - 1) % (pattern_count - 1)) + 1
        variant: dict[str, Any] = {}
        for bit, name in enumerate(options):
            on = bool(mask & (1 << bit))
            if name == "speed":
                variant["speed"] = cfg["speed_factor"] if on else 1.0
            else:
                variant[name] = on
        segments: list[dict[str, str]] = []
        if h is not None:
            segments.append({"role": "hook", "file": str(h)})
        segments.append({"role": "body", "file": str(b)})
        if e is not None:
            segments.append({"role": "ending", "file": str(e)})
        items.append(
            {
                "index": i + 1,
                "filename": f"{cfg['name_prefix']}_{i + 1:03d}.mp4",
                "title": titles[i % len(titles)] if titles else "",
                "segments": segments,
                "variant": {
                    "mirror": bool(variant.get("mirror", False)),
                    "color": bool(variant.get("color", False)),
                    "speed": float(variant.get("speed", 1.0)),
                },
                "bgm": str(bgms[i % len(bgms)]) if bgms else None,
                "combo_index": combo_index,
                "cycle": cycle,
            }
        )

    summary = {
        "count": len(items),
        "distinct_max": distinct_total,
        "combinations_total": total_combos,
        "variant_patterns": pattern_count,
        "variants_enabled": options,
        "hook_count": len(hooks),
        "body_count": len(bodies),
        "ending_count": len(endings),
        "bgm_count": len(bgms),
        "title_count": len(titles),
        "aspect": cfg["aspect"],
        "resolution": cfg["resolution"],
        "transition": cfg["transition"],
        "transition_duration": cfg["transition_duration"],
        "title_mode": cfg["title_mode"],
        "warnings": warnings,
    }
    return {"items": items, "summary": summary}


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

