"""Desktop composition root (issue #14).

The desktop app is assembled here from two building blocks:

- the **shared core** — the Rust ``mixfleet_core.dll`` reached through the JSON
  C ABI (:mod:`mixfleet.adapters.core_ffi`): planning, render spec, settings
  rules, publish/state contracts, migration and the migration package;
- the **desktop port adapters** (:mod:`mixfleet.adapters.desktop`) behind the
  protocols in :mod:`mixfleet.ports`: FFmpeg/FFprobe CLI subprocesses, the
  vendored ``sau`` publish engine, JSON state storage, settings persistence,
  notifications, font/ffmpeg resolution, folder opening and the clock.

``AppCore`` receives a :class:`DesktopComposition`; the bundled Web UI and the
native WebView2 shell stay untouched.

This module also owns the one-shot legacy data upgrade
(:func:`upgrade_legacy_data_dir`): pre-v1 desktop data directories are brought
onto the shared schema through the core's ``migration.upgrade_*`` ops while the
desktop-private adapter fields (login map, ``sau_account`` cookie names, per-item
log tails) are overlaid back so nothing is lost and no manual reconfiguration is
needed.
"""
from __future__ import annotations

import copy
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .adapters.core_ffi import CoreCallError, SharedCore, call_core, get_core
from .adapters.desktop import (
    DesktopClock,
    DesktopFfmpegRenderer,
    DesktopFolderOpener,
    DesktopFontLocator,
    DesktopJsonStorage,
    DesktopNotifier,
    DesktopSauPublishEngine,
    DesktopSettingsStore,
)
from .contracts.migration import SETTINGS_V1_KEYS
from .util import atomic_write_json, read_json

STATE_BACKUP_FILE = "state.v0.backup.json"
SETTINGS_BACKUP_FILE = "settings.v0.backup.json"
LEGACY_SAU_KEYS: tuple[str, ...] = ("sau_command", "sau_dir", "sau_cookies_dir")


@dataclass
class DesktopComposition:
    """Everything the desktop app is wired to: shared core + port adapters."""

    root: Path
    data_dir: Path
    core: SharedCore
    clock: DesktopClock
    storage: DesktopJsonStorage
    settings_store: DesktopSettingsStore
    folder_opener: DesktopFolderOpener
    notifier: DesktopNotifier
    font_locator: DesktopFontLocator
    renderer: DesktopFfmpegRenderer
    adapters_registry: dict[str, Any] = field(default_factory=dict)

    def core_info(self) -> dict[str, Any]:
        return self.core.info()

    def publish_engine(self, runtime: Any) -> DesktopSauPublishEngine:
        return DesktopSauPublishEngine(runtime)


def build_desktop_composition(
    *,
    root: Path | str,
    data_dir: Path | str,
    settings: Any | None = None,
    render_fn: Callable[[], Callable[..., dict[str, Any]]] | None = None,
) -> DesktopComposition:
    """Assemble the desktop ports around the shared core."""
    root_path = Path(root)
    data_path = Path(data_dir)
    core = get_core(root_path)
    storage = DesktopJsonStorage(data_path)
    settings_store = DesktopSettingsStore(data_path, store=settings)
    font_locator = DesktopFontLocator(settings, root_path) if settings is not None else DesktopFontLocator(root=root_path)
    renderer = DesktopFfmpegRenderer(render_fn=render_fn)
    return DesktopComposition(
        root=root_path,
        data_dir=data_path,
        core=core,
        clock=DesktopClock(),
        storage=storage,
        settings_store=settings_store,
        folder_opener=DesktopFolderOpener(),
        notifier=DesktopNotifier(),
        font_locator=font_locator,
        renderer=renderer,
        adapters_registry={
            "ffmpeg_cli": renderer,
            "storage": storage,
            "publish_engine": "sau (vendored, resolved lazily via mixfleet.publish.sau)",
            "notifier": "DesktopNotifier",
            "font_locator": font_locator,
            "folder_opener": "DesktopFolderOpener",
        },
    )


# --------------------------------------------------------------------------- legacy upgrade


def _identity(value: Any) -> tuple[str, Any] | None:
    if isinstance(value, dict):
        for key in ("id", "index"):
            if key in value and isinstance(value[key], (str, int)):
                return (key, value[key])
    return None


def _overlay_adapter_fields(primary: Any, original: Any) -> Any:
    """Overlay keys that exist only in ``original`` (v0 desktop doc) onto ``primary`` (core v1 doc).

    The core's schema-v1 projection deliberately drops adapter-private fields
    (the login map, ``sau_account`` cookie names, ``checking`` flags, ``log_tail``
    buffers). The desktop host re-attaches them so the upgraded state keeps every
    piece of local data without changing any shared-schema field.
    """
    if isinstance(primary, dict) and isinstance(original, dict):
        out = {key: _overlay_adapter_fields(value, original[key]) if key in original else value for key, value in primary.items()}
        for key, value in original.items():
            if key not in out:
                out[key] = copy.deepcopy(value)
        if "outcome_unknown" in out and "outcome_unknown" not in original:
            # The v1 upgrade derives `outcome_unknown` from the *current* message/hint.
            # v0 receipts never stored the flag, so drop the snapshot: the desktop
            # keeps deriving it from the message/hint as the receipt evolves.
            out.pop("outcome_unknown", None)
        return out
    if isinstance(primary, list) and isinstance(original, list):
        ids_primary = [_identity(x) for x in primary]
        ids_original = [_identity(x) for x in original]
        if all(i is not None for i in ids_primary) and all(i is not None for i in ids_original):
            pool = {}
            for entity, ident in zip(original, ids_original):
                pool.setdefault(ident, entity)
            merged = [(_overlay_adapter_fields(x, pool[i]) if i in pool else copy.deepcopy(x)) for x, i in zip(primary, ids_primary)]
            seen = set(ids_primary)
            for entity, ident in zip(original, ids_original):
                if ident not in seen:
                    merged.append(copy.deepcopy(entity))  # keep v0-only records verbatim
            return merged
        if len(primary) == len(original):
            return [_overlay_adapter_fields(a, b) for a, b in zip(primary, original)]
        return copy.deepcopy(primary)
    return copy.deepcopy(primary)


def _needs_settings_upgrade(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    if any(key in raw for key in LEGACY_SAU_KEYS):
        return True
    return any(key not in SETTINGS_V1_KEYS for key in raw)


def upgrade_legacy_data_dir(data_dir: str | Path) -> dict[str, Any]:
    """Bring a pre-v1 desktop data directory onto the shared schema (idempotent).

    * ``state.json`` without ``schema_version`` → core ``migration.upgrade_state_document``;
      the v1 document is overlaid with desktop adapter fields and written back
      (the untouched v0 file is backed up once as ``state.v0.backup.json``).
    * ``settings.json`` carrying legacy ``sau_*`` keys / unknown keys → core
      ``migration.upgrade_settings_document``; the 6-key SettingsV1 document
      replaces it (original backed up once as ``settings.v0.backup.json`` so
      ``Settings.legacy`` stays lossless).

    Fresh directories and already-upgraded directories are left untouched.
    """
    data_path = Path(data_dir)
    report: dict[str, Any] = {
        "upgraded": False,
        "schema_version": 1,
        "state": None,
        "settings": None,
        "backups": [],
        "warnings": [],
    }
    if not data_path.is_dir():
        return report

    # ---- state.json ---------------------------------------------------------
    state_path = data_path / "state.json"
    raw_state = read_json(state_path, default=None) if state_path.is_file() else None
    if isinstance(raw_state, dict) and raw_state.get("schema_version") != 1:
        backup = data_path / STATE_BACKUP_FILE
        try:
            if not backup.is_file():
                shutil.copyfile(state_path, backup)
                report["backups"].append(STATE_BACKUP_FILE)
            upgraded = call_core("migration.upgrade_state_document", {"state": raw_state})
        except (OSError, CoreCallError) as exc:
            message = getattr(exc, "message", str(exc))
            report["warnings"].append(f"旧 state.json 升级失败，已保持原文件不动：{message}")
            upgraded = None
        if isinstance(upgraded, dict) and isinstance(upgraded.get("state"), dict):
            merged = _overlay_adapter_fields(upgraded["state"], raw_state)
            if isinstance(merged, dict):
                merged["schema_version"] = 1
            atomic_write_json(state_path, merged)
            report["upgraded"] = True
            report["state"] = {
                "schema_version": 1,
                "report": list(upgraded.get("report") or []),
                "mix_tasks": len(merged.get("mix_tasks") or []),
                "publish_tasks": len(merged.get("publish_tasks") or []),
                "accounts": len(merged.get("accounts") or []),
            }

    # ---- settings.json ------------------------------------------------------
    settings_path = data_path / "settings.json"
    raw_settings = read_json(settings_path, default=None) if settings_path.is_file() else None
    if _needs_settings_upgrade(raw_settings):
        backup = data_path / SETTINGS_BACKUP_FILE
        try:
            if not backup.is_file():
                shutil.copyfile(settings_path, backup)
                report["backups"].append(SETTINGS_BACKUP_FILE)
            upgraded = call_core("migration.upgrade_settings_document", {"settings": raw_settings})
        except (OSError, CoreCallError) as exc:
            message = getattr(exc, "message", str(exc))
            report["warnings"].append(f"旧 settings.json 升级失败，已保持原文件不动：{message}")
            upgraded = None
        if isinstance(upgraded, dict) and isinstance(upgraded.get("settings"), dict):
            atomic_write_json(settings_path, upgraded["settings"])
            report["upgraded"] = True
            report["settings"] = {
                "legacy_keys": sorted((upgraded.get("legacy") or {}).keys()),
                "keys": sorted(upgraded["settings"].keys()),
            }
    return report