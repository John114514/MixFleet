"""Platform-neutral ports (interfaces) of the MixFleet shared core (contract v1).

Only ``typing`` / ``datetime`` are imported. No Windows / Android APIs, no
subprocess, no filesystem. Desktop and Android composition roots provide their
own adapters (see ``mixfleet.adapters.desktop`` and ``mixfleet.adapters.fake``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Protocol, runtime_checkable


@runtime_checkable
class ClockPort(Protocol):
    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


@runtime_checkable
class FolderOpenerPort(Protocol):
    """Open a folder / output location for the user (desktop-specific implementation)."""

    def open_folder(self, folder: str) -> None: ...


@runtime_checkable
class MediaProbePort(Protocol):
    def probe(self, media_ref: str, *, require_video: bool = True) -> dict[str, Any]:
        """Return duration / width / height / has_audio / has_video / fps."""
        ...


@runtime_checkable
class RenderPort(Protocol):
    def render(
        self,
        *,
        tools: dict[str, Any],
        cfg: dict[str, Any],
        item: dict[str, Any],
        output_path: str,
        workdir: str,
        control: Any,
        probe_cache: dict[str, dict[str, Any]] | None = None,
        on_progress: Callable[[float], None] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Render one planned item and return duration/width/height/has_audio/size."""
        ...


@runtime_checkable
class FontLocatorPort(Protocol):
    def resolve(self) -> str | None: ...


@runtime_checkable
class PublishEnginePort(Protocol):
    """Low-level publish engine (desktop: sau CLI; Android: local platform adapter)."""

    def available(self) -> bool: ...

    def login(
        self,
        *,
        platform: str,
        account: str,
        timeout: float,
        control: Any = None,
        on_log: Callable[[str], None] | None = None,
        on_qr: Callable[[str], None] | None = None,
    ) -> dict[str, Any]: ...

    def check(
        self,
        *,
        platform: str,
        account: str,
        timeout: float = 120.0,
        control: Any = None,
    ) -> dict[str, Any]: ...

    def publish(
        self,
        *,
        platform: str,
        account: str,
        video_ref: str,
        title: str,
        desc: str = "",
        tags: list[str] | None = None,
        schedule: str = "",
        timeout: float | None = None,
        control: Any = None,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]: ...


@runtime_checkable
class StoragePort(Protocol):
    def load_state(self) -> dict[str, Any]: ...

    def save_state(self, state: dict[str, Any]) -> None: ...

    def append_task_log(self, event: dict[str, Any]) -> None: ...

    def read_task_log(self) -> list[dict[str, Any]]: ...


@runtime_checkable
class SettingsStorePort(Protocol):
    def load(self) -> dict[str, Any]: ...

    def save(self, patch: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class NotifierPort(Protocol):
    def notify(self, event: dict[str, Any]) -> None: ...
