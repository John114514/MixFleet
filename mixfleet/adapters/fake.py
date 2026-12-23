"""Deterministic in-memory port adapters for contract tests (no platform APIs)."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_DEFAULT_NOW = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))


class FakeClock:
    def __init__(self, current: datetime | None = None, start_monotonic: float = 0.0):
        self._now = current or _DEFAULT_NOW
        self._mono = float(start_monotonic)

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)
        self._mono += seconds


class FakeFolderOpener:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.opened: list[str] = []

    def open_folder(self, folder: str) -> None:
        if self.error is not None:
            raise self.error
        self.opened.append(str(folder))


class FakeProbe:
    def __init__(self, results: dict[str, dict[str, Any]] | None = None, default: dict[str, Any] | None = None):
        self.results = {k: dict(v) for k, v in (results or {}).items()}
        self.default = dict(
            default
            or {"duration": 1.0, "width": 320, "height": 240, "has_audio": True, "has_video": True, "fps": 25.0}
        )
        self.calls: list[tuple[str, bool]] = []

    def probe(self, media_ref: str, *, require_video: bool = True) -> dict[str, Any]:
        self.calls.append((str(media_ref), bool(require_video)))
        if media_ref in self.results:
            return dict(self.results[media_ref])
        return dict(self.default)


class FakeRenderer:
    def __init__(
        self,
        *,
        write_output: bool = True,
        result: dict[str, Any] | None = None,
        error: Exception | None = None,
    ):
        self.write_output = write_output
        self.result = dict(result or {"duration": 1.0, "width": 480, "height": 854, "has_audio": True, "size": 16})
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def render(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        out = Path(kwargs["output_path"])
        if self.write_output:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"fake-render")
        if kwargs.get("on_progress"):
            kwargs["on_progress"](1.0)
        if kwargs.get("on_log"):
            kwargs["on_log"]("fake render complete")
        result = dict(self.result)
        if self.write_output:
            result["size"] = out.stat().st_size
        return result


class FakeFontLocator:
    def __init__(self, path: str | None = None):
        self.path = path
        self.calls = 0

    def resolve(self) -> str | None:
        self.calls += 1
        return self.path


class FakePublishEngine:
    """Scripted PublishEnginePort fake; set results per action (dict or list of dicts)."""

    def __init__(self, *, available: bool = True):
        self._available = available
        self.calls: list[dict[str, Any]] = []
        self.script: dict[str, Any] = {
            "login": {
                "status": "succeeded",
                "returncode": 0,
                "output": "login ok",
                "qr_path": "",
                "timed_out": False,
                "cancelled": False,
            },
            "check": {
                "status": "valid",
                "returncode": 0,
                "output": "valid",
                "last_line": "valid",
                "qr_path": "",
                "timed_out": False,
                "cancelled": False,
            },
            "publish": {
                "status": "success",
                "returncode": 0,
                "output": "upload submitted",
                "qr_path": "",
                "timed_out": False,
                "cancelled": False,
            },
        }

    def available(self) -> bool:
        return self._available

    def set_available(self, value: bool) -> None:
        self._available = bool(value)

    def set_result(self, action: str, result: dict[str, Any] | list[dict[str, Any]]) -> None:
        self.script[action] = copy.deepcopy(result)

    def _next(self, action: str, platform: str, account: str) -> dict[str, Any]:
        value = self.script.get(action)
        if isinstance(value, list):
            if not value:
                raise AssertionError(f"no scripted fake result left for {action} {platform}/{account}")
            return dict(value.pop(0))
        if value is None:
            return {"status": "failed", "returncode": 1, "output": "", "qr_path": "", "timed_out": False, "cancelled": False}
        return dict(value)

    def login(
        self,
        *,
        platform: str,
        account: str,
        timeout: float,
        control: Any = None,
        on_log: Any = None,
        on_qr: Any = None,
    ) -> dict[str, Any]:
        self.calls.append({"action": "login", "platform": platform, "account": account, "timeout": timeout})
        result = self._next("login", platform, account)
        if on_log:
            on_log("fake login log")
        if on_qr and result.get("qr_path"):
            on_qr(str(result["qr_path"]))
        return result

    def check(self, *, platform: str, account: str, timeout: float = 120.0, control: Any = None) -> dict[str, Any]:
        self.calls.append({"action": "check", "platform": platform, "account": account, "timeout": timeout})
        return self._next("check", platform, account)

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
        on_log: Any = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "action": "publish",
                "platform": platform,
                "account": account,
                "video_ref": str(video_ref),
                "title": title,
                "desc": desc,
                "tags": list(tags or []),
                "schedule": schedule,
                "timeout": timeout,
            }
        )
        result = self._next("publish", platform, account)
        if on_log:
            on_log("fake upload log")
        return result


class MemoryStorage:
    def __init__(self, state: dict[str, Any] | None = None):
        self._state = copy.deepcopy(state or {})
        self._log: list[dict[str, Any]] = []

    def load_state(self) -> dict[str, Any]:
        return copy.deepcopy(self._state)

    def save_state(self, state: dict[str, Any]) -> None:
        self._state = copy.deepcopy(state)

    def append_task_log(self, event: dict[str, Any]) -> None:
        self._log.append(copy.deepcopy(event))

    def read_task_log(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._log)


class MemorySettingsStore:
    DEFAULTS = {
        "ffmpeg_path": "",
        "ffprobe_path": "",
        "font_path": "",
        "login_timeout_seconds": 180,
        "min_interval_minutes": 10,
        "max_per_account_per_day": 5,
    }

    def __init__(self, initial: dict[str, Any] | None = None):
        self._data = dict(self.DEFAULTS)
        if initial:
            self._data.update(initial)

    def load(self) -> dict[str, Any]:
        return dict(self._data)

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        for key in self.DEFAULTS:
            if key in patch:
                self._data[key] = patch[key]
        return dict(self._data)


class RecordingNotifier:
    def __init__(self):
        self.events: list[dict[str, Any]] = []

    def notify(self, event: dict[str, Any]) -> None:
        self.events.append(copy.deepcopy(event))
