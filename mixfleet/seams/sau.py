"""Legacy seam for the sau wrapper conventions (argv mapping, cookie/QR names)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import Settings
from ..publish import platforms
from ..publish.sau import SauRuntime, resolve_sau


class LegacySauSeam:
    """Stable facade over ``mixfleet.publish.platforms`` + ``SauRuntime``."""

    def argv_suffix(
        self,
        action: str,
        *,
        platform: str,
        account: str,
        video_ref: str = "",
        title: str = "",
        desc: str = "",
        tags: list[str] | None = None,
        schedule: str = "",
    ) -> list[str]:
        """Return the ``sau`` argv suffix (without the executable prefix)."""
        spec = platforms.get_platform(platform)
        if action == "login":
            return platforms.login_args(spec, account)
        if action == "check":
            return platforms.check_args(spec, account)
        if action == "upload":
            return platforms.upload_args(
                spec,
                account=account,
                video_path=video_ref,
                title=title,
                desc=desc,
                tags=list(tags or []),
                schedule=schedule,
            )
        raise ValueError(f"unknown sau action: {action}")

    @staticmethod
    def cookie_filename(platform: str, account: str) -> str:
        return f"{platform}_{account}.json"

    @staticmethod
    def matches_qr(platform: str, account: str, filename: str) -> bool:
        """Whether a cookies-dir filename is a QR image for this platform/account."""
        prefix = f"{platform}_{account}_"
        lower = filename.lower()
        return filename.startswith(prefix) and "qrcode" in lower and lower.endswith(".png")

    def resolve(self, settings: Settings, root: Path, data_dir: Path | None = None) -> SauRuntime:
        return resolve_sau(settings, root, data_dir)

    def runtime(self, *, command: list[str], cookies_dirs: list[Path]) -> SauRuntime:
        return SauRuntime(command=list(command), cookies_dirs=list(cookies_dirs), source="seam")
