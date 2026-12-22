"""App paths, brand (ad slots) config, user settings, and FFmpeg/font tool resolution."""
from __future__ import annotations

import copy
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from .util import atomic_write_json, read_json

APP_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_BRAND: dict[str, Any] = {
    "project_name": "MixFleet",
    "author_id": "<AUTHOR_ID>",
    "contact": "<CONTACT_PLACEHOLDER>",
    "contact_label": "定制 / 二次开发联系（闲鱼 / 微信 / GitHub）",
    "tagline": "批量混剪 × 多平台多账号发布",
    "footer_note": "本地运行 · 素材与登录态不离开本机 · MIT 开源",
    "about": "MixFleet 是一个本地运行的批量混剪与多平台发布工具。",
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "ffmpeg_path": "",
    "ffprobe_path": "",
    "font_path": "",
    "sau_command": "",
    "sau_dir": "",
    "sau_cookies_dir": "",
    "login_timeout_seconds": 180,
    "min_interval_minutes": 10,
    "max_per_account_per_day": 5,
}

SETTINGS_LIMITS: dict[str, tuple[int, int]] = {
    "login_timeout_seconds": (30, 1800),
    "min_interval_minutes": (0, 1440),
    "max_per_account_per_day": (1, 100),
}

FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/PingFang-types/STHeiti Medium.ttc",
]


def get_brand(root: Path) -> dict[str, Any]:
    brand = copy.deepcopy(DEFAULT_BRAND)
    data = read_json(root / "brand.json", default=None)
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and value.strip():
                brand[key] = value
    return brand


class Settings:
    """User-editable settings persisted to <data_dir>/settings.json."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
        loaded = read_json(self.path, default=None)
        if isinstance(loaded, dict):
            for key in DEFAULT_SETTINGS:
                if key in loaded:
                    self._data[key] = loaded[key]
        self._data = self._coerce(self._data)

    @staticmethod
    def _coerce(raw: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(DEFAULT_SETTINGS)
        for key, default in DEFAULT_SETTINGS.items():
            value = raw.get(key, default)
            if isinstance(default, int):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    value = default
                lo, hi = SETTINGS_LIMITS.get(key, (-10**9, 10**9))
                value = max(lo, min(hi, value))
            elif key == "sau_command":
                # May be a command line string, or an argv token list.
                if isinstance(value, (list, tuple)):
                    value = [str(v).strip() for v in value if str(v).strip()]
                else:
                    value = "" if value is None else str(value).strip()
            else:
                value = "" if value is None else str(value).strip()
            out[key] = value
        return out

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def as_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        merged = dict(self._data)
        for key in DEFAULT_SETTINGS:
            if key in patch:
                merged[key] = patch[key]
        self._data = self._coerce(merged)
        atomic_write_json(self.path, self._data)
        return self.as_dict()


def _first_existing(paths: list[Path]) -> Path | None:
    for p in paths:
        try:
            if p and p.is_file():
                return p
        except OSError:
            continue
    return None


def resolve_ffmpeg(settings: Settings, root: Path, which=shutil.which) -> Path | None:
    env = os.environ.get("MIXFLEET_FFMPEG", "").strip().strip('"')
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    setting = str(settings.get("ffmpeg_path") or "").strip().strip('"')
    if setting:
        candidates.append(Path(setting))
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    candidates.append(root / "runtime" / "ffmpeg" / "bin" / exe_name)
    found = _first_existing(candidates)
    if found:
        return found
    w = which("ffmpeg")
    return Path(w) if w else None


def resolve_ffprobe(settings: Settings, root: Path, ffmpeg_path: Path | None = None, which=shutil.which) -> Path | None:
    env = os.environ.get("MIXFLEET_FFPROBE", "").strip().strip('"')
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    setting = str(settings.get("ffprobe_path") or "").strip().strip('"')
    if setting:
        candidates.append(Path(setting))
    exe_name = "ffprobe.exe" if sys.platform == "win32" else "ffprobe"
    if ffmpeg_path:
        candidates.append(Path(ffmpeg_path).with_name(exe_name))
    candidates.append(root / "runtime" / "ffmpeg" / "bin" / exe_name)
    found = _first_existing(candidates)
    if found:
        return found
    w = which("ffprobe")
    return Path(w) if w else None


def resolve_font(settings: Settings, root: Path) -> Path | None:
    env = os.environ.get("MIXFLEET_FONT", "").strip().strip('"')
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    setting = str(settings.get("font_path") or "").strip().strip('"')
    if setting:
        candidates.append(Path(setting))
    candidates.extend(Path(p) for p in FONT_CANDIDATES)
    return _first_existing(candidates)


def tools_status(settings: Settings, root: Path) -> dict[str, Any]:
    ffmpeg = resolve_ffmpeg(settings, root)
    ffprobe = resolve_ffprobe(settings, root, ffmpeg)
    font = resolve_font(settings, root)
    return {
        "ffmpeg": {"ok": bool(ffmpeg), "path": str(ffmpeg) if ffmpeg else ""},
        "ffprobe": {"ok": bool(ffprobe), "path": str(ffprobe) if ffprobe else ""},
        "font": {"ok": bool(font), "path": str(font) if font else ""},
    }


MISSING_FFMPEG_HINT = (
    "未找到 FFmpeg。请下载绿色包（已内嵌 FFmpeg），或在「设置」里填写 ffmpeg.exe 路径；"
    "也可以把 FFmpeg 的 bin 目录加入系统 PATH 后重启本工具。"
)

MISSING_FFPROBE_HINT = "未找到 FFprobe。它通常与 FFmpeg 在同一目录，请在「设置」里检查路径。"

MISSING_FONT_HINT = "未找到可用的中文字体。请安装微软雅黑，或在「设置」里指定字体文件（ttf/ttc）。"
