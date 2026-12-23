"""Legacy seam for settings read/write (``settings.json`` via ``mixfleet.config.Settings``)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import Settings
from ..contracts.migration import SETTINGS_V1_KEYS


class LegacySettingsSeam:
    """Stable read/write facade over the legacy Settings store."""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "settings.json"

    def _store(self) -> Settings:
        return Settings(self.path)

    def defaults_raw(self) -> dict[str, Any]:
        """Fresh defaults without touching an existing file."""
        return Settings(self.data_dir / "__defaults_probe__.json").as_dict()

    def read_raw(self) -> dict[str, Any]:
        return self._store().as_dict()

    def read_contract(self) -> dict[str, Any]:
        """Project raw settings onto the shared ``SettingsV1`` keys."""
        raw = self.read_raw()
        return {key: raw[key] for key in SETTINGS_V1_KEYS if key in raw}

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self._store().update(patch)

    def update_contract(self, patch: dict[str, Any]) -> dict[str, Any]:
        raw = self.update(patch)
        return {key: raw[key] for key in SETTINGS_V1_KEYS if key in raw}

    def write_raw_text(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text, encoding="utf-8")

    def remove_file(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
