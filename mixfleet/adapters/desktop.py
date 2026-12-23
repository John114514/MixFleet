"""Desktop (Windows / macOS / Linux) adapters behind the shared-core ports.

All platform-specific knowledge required by the legacy desktop app lives here
(or in the explicitly allow-listed legacy adapter modules):

- Windows/Linux/macOS font candidate paths
- FFmpeg/FFprobe executable names and subprocess wrappers
- ``os.startfile`` / ``open`` / ``xdg-open`` folder opening
- ``CREATE_NO_WINDOW`` process flags
- ``sau`` CLI invocation via :class:`mixfleet.publish.sau.SauRuntime`
- local JSON files (state / settings / task log)

Android provides its own adapters (SAF, JNI FFmpeg, native publish engines,
notification manager) implementing the same protocols in :mod:`mixfleet.ports`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

# Font candidates used when no explicit font_path / env override is set.
FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/PingFang-types/STHeiti Medium.ttc",
]


def find_system_browsers() -> list[dict[str, str]]:
    """Locate system Chrome / Edge for the publish browser resolver (issue 08).

    Same discovery rules as the pwshim shim (App Paths registry first, then the
    well-known install locations), returned in resolver order: chrome → msedge.
    Non-Windows platforms simply return an empty list (the desktop resolver then
    relies on bundled candidates only).
    """
    if os.name != "nt":
        return []
    found: list[dict[str, str]] = []
    try:
        import winreg  # noqa: PLC0415 (desktop-only adapter module)
    except ImportError:
        winreg = None

    def from_app_paths(exe: str) -> str:
        if winreg is None:
            return ""
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(
                    root,
                    rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}",
                    0,
                    winreg.KEY_QUERY_VALUE,
                ) as key:
                    value, _ = winreg.QueryValueEx(key, "")
                    value = str(value).strip().strip('"')
                    if value and Path(value).is_file():
                        return value
            except OSError:
                continue
        return ""

    def from_layout(exe: str, relatives: tuple[str, ...]) -> str:
        for base_env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(base_env, "")
            if not base:
                continue
            for relative in relatives:
                candidate = Path(base) / relative / exe
                if candidate.is_file():
                    return str(candidate)
        return ""

    for key, exe, relatives, label in (
        ("chrome", "chrome.exe", (r"Google\Chrome\Application",), "系统 Google Chrome"),
        ("msedge", "msedge.exe", (r"Microsoft\Edge\Application",), "系统 Microsoft Edge"),
    ):
        path = from_app_paths(exe) or from_layout(exe, relatives)
        if path:
            found.append({"key": key, "path": path, "label": label})
    return found


def media_tool_filename(kind: str) -> str:
    """Executable filename for ``ffmpeg`` / ``ffprobe`` on the desktop OS."""
    if kind == "ffmpeg":
        return "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    if kind == "ffprobe":
        return "ffprobe.exe" if sys.platform == "win32" else "ffprobe"
    raise ValueError(f"unknown media tool: {kind}")


def hidden_process_kwargs() -> dict[str, Any]:
    """Keep child processes (ffmpeg, sau) from flashing console windows on Windows."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def open_folder_on_desktop(folder: str | Path) -> None:
    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


class DesktopClock:
    def now(self) -> datetime:
        return datetime.now().astimezone()

    def monotonic(self) -> float:
        return time.monotonic()


class DesktopFolderOpener:
    """FolderOpenerPort on desktop: Explorer / Finder / xdg-open."""

    def open_folder(self, folder: str) -> None:
        open_folder_on_desktop(folder)


class DesktopFontLocator:
    """FontLocatorPort on desktop: settings -> env -> platform font candidates."""

    def __init__(self, settings: Any = None, root: Path | None = None):
        self.settings = settings
        self.root = root

    @staticmethod
    def candidates() -> list[str]:
        return list(FONT_CANDIDATES)

    def resolve(self) -> str | None:
        if self.settings is not None and self.root is not None:
            from ..config import resolve_font

            found = resolve_font(self.settings, self.root)
            return str(found) if found else None
        for candidate in FONT_CANDIDATES:
            if Path(candidate).is_file():
                return candidate
        return None


class DesktopFfprobeProbe:
    """MediaProbePort backed by the FFprobe CLI subprocess."""

    def __init__(self, ffprobe_path: str | Path):
        self.ffprobe_path = str(ffprobe_path)

    def probe(self, media_ref: str, *, require_video: bool = True) -> dict[str, Any]:
        from ..pipeline.probe import probe_media

        return probe_media(self.ffprobe_path, media_ref, require_video=require_video)


class DesktopFfmpegRenderer:
    """RenderPort backed by the FFmpeg CLI subprocess runner.

    The render spec (filter graph / args / title file) comes from the shared
    core (`render.build`); ``render_fn`` lets the composition root resolve the
    runner callable lazily so tests can patch ``mixfleet.core.render_item``.
    """

    def __init__(self, render_fn: Callable[[], Callable[..., dict[str, Any]]] | None = None):
        self._render_fn = render_fn

    def render(self, **kwargs: Any) -> dict[str, Any]:
        if self._render_fn is not None:
            fn = self._render_fn()
        else:
            from ..pipeline.runner import render_item as fn
        return fn(**kwargs)


class DesktopSauPublishEngine:
    """PublishEnginePort backed by ``sau`` CLI (:class:`SauRuntime`)."""

    def __init__(self, runtime: Any):
        self.runtime = runtime

    def available(self) -> bool:
        return bool(self.runtime.available)

    @staticmethod
    def _result_payload(result: Any, status: str) -> dict[str, Any]:
        return {
            "status": status,
            "returncode": int(result.returncode),
            "output": result.combined_output(),
            "qr_path": result.qr_path,
            "timed_out": bool(result.timed_out),
            "cancelled": bool(result.cancelled),
        }

    def login(
        self,
        *,
        platform: str,
        account: str,
        timeout: float,
        control: Any = None,
        on_log: Callable[[str], None] | None = None,
        on_qr: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        from ..publish import platforms

        spec = platforms.get_platform(platform)
        result = self.runtime.run(
            platforms.login_args(spec, account),
            timeout=timeout,
            control=control,
            on_log=on_log,
            qr_for=(spec.sau, account),
            on_qr=(lambda path: on_qr(str(path))) if on_qr else None,
        )
        if result.cancelled:
            status = "cancelled"
        elif result.ok:
            status = "succeeded"
        else:
            status = "failed"
        return self._result_payload(result, status)

    def check(
        self,
        *,
        platform: str,
        account: str,
        timeout: float = 120.0,
        control: Any = None,
    ) -> dict[str, Any]:
        from ..publish import platforms

        spec = platforms.get_platform(platform)
        result = self.runtime.run(platforms.check_args(spec, account), timeout=timeout, control=control)
        lines = [ln.strip().lower() for ln in result.stdout.splitlines() if ln.strip()]
        last_out = lines[-1] if lines else ""
        if result.cancelled:
            status = "cancelled"
        elif result.timed_out:
            status = "error"
        elif result.ok and last_out != "invalid":
            status = "valid"
        elif last_out == "invalid":
            status = "expired"
        else:
            status = "error"
        payload = self._result_payload(result, status)
        payload["last_line"] = last_out
        return payload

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
    ) -> dict[str, Any]:
        from ..publish import platforms

        spec = platforms.get_platform(platform)
        args = platforms.upload_args(
            spec,
            account=account,
            video_path=video_ref,
            title=title,
            desc=desc,
            tags=list(tags or []),
            schedule=schedule,
        )
        result = self.runtime.run(args, timeout=timeout, control=control, on_log=on_log)
        if result.cancelled:
            status = "cancelled"
        elif result.timed_out:
            status = "timeout"
        elif result.ok:
            status = "success"
        else:
            status = "failed"
        return self._result_payload(result, status)


class DesktopJsonStorage:
    """StoragePort on desktop: atomic JSON state + append-only JSONL task log."""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.state_path = self.data_dir / "state.json"
        self.task_log_path = self.data_dir / "task-log.v1.jsonl"

    def load_state(self) -> dict[str, Any]:
        from ..util import read_json

        data = read_json(self.state_path, default={})
        return data if isinstance(data, dict) else {}

    def save_state(self, state: dict[str, Any]) -> None:
        from ..util import atomic_write_json

        atomic_write_json(self.state_path, state)

    def append_task_log(self, event: dict[str, Any]) -> None:
        self.task_log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with open(self.task_log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def read_task_log(self) -> list[dict[str, Any]]:
        if not self.task_log_path.is_file():
            return []
        events: list[dict[str, Any]] = []
        for raw in self.task_log_path.read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events


class DesktopSettingsStore:
    """SettingsStorePort on desktop: settings.json with coercion and clamping."""

    def __init__(self, data_dir: str | Path, store: Any | None = None):
        if store is None:
            from ..config import Settings

            store = Settings(Path(data_dir) / "settings.json")
        self._store = store

    def load(self) -> dict[str, Any]:
        return self._store.as_dict()

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self._store.update(patch)


class DesktopNotifier:
    """NotifierPort on desktop: records events in memory (UI already shows progress)."""

    def __init__(self, limit: int = 200):
        self.limit = limit
        self.events: list[dict[str, Any]] = []

    def notify(self, event: dict[str, Any]) -> None:
        self.events.append(dict(event))
        if len(self.events) > self.limit:
            del self.events[: len(self.events) - self.limit]
