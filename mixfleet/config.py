"""App paths, brand (ad slots) config, user settings, and FFmpeg/font tool resolution."""
from __future__ import annotations

import copy
import os
import shutil
from pathlib import Path
from typing import Any

from .adapters import desktop as desktop_platform
from .adapters.core_ffi import CoreCallError, call_core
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
    "login_timeout_seconds": 180,
    "min_interval_minutes": 10,
    "max_per_account_per_day": 5,
}

# Pre-issue-07 desktop-only settings that are no longer user-configurable: the
# publish engine is vendored and delivered by the installer (publish-runtime.lock).
# Values found in an existing settings.json are captured in Settings.legacy as a
# read-only fallback so an upgrade keeps working, then dropped from the file.
LEGACY_SAU_KEYS: tuple[str, ...] = ("sau_command", "sau_dir", "sau_cookies_dir")
LEGACY_SETTINGS_BACKUP = "settings.v0.backup.json"

SETTINGS_LIMITS: dict[str, tuple[int, int]] = {
    "login_timeout_seconds": (30, 1800),
    "min_interval_minutes": (0, 1440),
    "max_per_account_per_day": (1, 100),
}

FONT_CANDIDATES = desktop_platform.FONT_CANDIDATES


def get_brand(root: Path) -> dict[str, Any]:
    brand = copy.deepcopy(DEFAULT_BRAND)
    data = read_json(root / "brand.json", default=None)
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and value.strip():
                brand[key] = value
    return brand


class Settings:
    """User-editable settings persisted to <data_dir>/settings.json.

    Issue #14: coercion, clamping and the pre-issue-07 ``sau_*`` legacy
    projection come from the shared core (``settings.coerce`` /
    ``settings.update`` / ``migration.upgrade_settings_document``).
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
        self.legacy: dict[str, Any] = {}
        loaded = read_json(self.path, default=None)
        if isinstance(loaded, dict):
            self._apply_document(loaded)
        if not self.legacy:
            # A migrated settings.json no longer carries the legacy sau_* keys;
            # the upgrade backup keeps them so the fallback stays lossless.
            backup = read_json(self.path.with_name(LEGACY_SETTINGS_BACKUP), default=None)
            if isinstance(backup, dict):
                self._capture_legacy(backup)
        if not isinstance(loaded, dict):
            self._data = self._coerce(self._data)

    def reload(self) -> dict[str, Any]:
        """Re-read settings.json in place (after a migration package import wrote it)."""
        self.__init__(self.path)  # noqa: PLC2801 - explicit re-initialisation
        return self.as_dict()

    def _apply_document(self, loaded: dict[str, Any]) -> None:
        try:
            upgraded = call_core("migration.upgrade_settings_document", {"settings": loaded})
        except CoreCallError:
            upgraded = None
        if isinstance(upgraded, dict) and isinstance(upgraded.get("settings"), dict):
            self._data = self._coerce(upgraded["settings"])
            legacy = upgraded.get("legacy")
            if isinstance(legacy, dict):
                self.legacy = self._normalize_legacy(legacy)
        else:
            self._data = self._coerce(loaded)

    def _capture_legacy(self, raw: dict[str, Any]) -> None:
        try:
            upgraded = call_core("migration.upgrade_settings_document", {"settings": raw})
        except CoreCallError:
            return
        legacy = upgraded.get("legacy") if isinstance(upgraded, dict) else None
        if isinstance(legacy, dict):
            self.legacy = self._normalize_legacy(legacy)

    @staticmethod
    def _normalize_legacy(legacy: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in LEGACY_SAU_KEYS:
            if key not in legacy:
                continue
            value = legacy[key]
            if isinstance(value, (list, tuple)):
                value = [str(v).strip() for v in value if str(v).strip()]
            elif value is not None:
                value = str(value).strip()
            if value:
                out[key] = value
        return out

    @staticmethod
    def _coerce(raw: dict[str, Any]) -> dict[str, Any]:
        try:
            coerced = call_core("settings.coerce", {"raw": raw})
            if isinstance(coerced, dict):
                projected = call_core("settings.contract", {"settings": coerced})
                if isinstance(projected, dict):
                    return projected
        except CoreCallError:
            pass
        return copy.deepcopy(DEFAULT_SETTINGS)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def as_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        try:
            merged = call_core("settings.update", {"current": self._data, "patch": patch if isinstance(patch, dict) else {}})
        except CoreCallError:
            merged = dict(self._data)
        if not isinstance(merged, dict):
            merged = dict(self._data)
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
    exe_name = desktop_platform.media_tool_filename("ffmpeg")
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
    exe_name = desktop_platform.media_tool_filename("ffprobe")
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
    candidates.extend(Path(p) for p in desktop_platform.DesktopFontLocator.candidates())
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
