"""Shared helpers: time, ids, JSON persistence, natural sorting, error formatting."""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_DIGITS_RE = re.compile(r"(\d+)")


def now_local() -> datetime:
    """Local timezone-aware current time."""
    return datetime.now().astimezone()


def iso(dt: datetime | None = None) -> str:
    return (dt or now_local()).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def atomic_write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def natural_key(text: str) -> list:
    """Sort key that orders 'clip2' before 'clip10' and is case-insensitive."""
    parts = _DIGITS_RE.split(text.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def clip_text(text: str, limit: int = 400) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def clean_log_line(line: str, limit: int = 500) -> str:
    return clip_text(strip_ansi(line.rstrip("\r\n")), limit)


def parse_command_setting(value: Any) -> list[str]:
    """Turn a settings value into an argv prefix.

    Accepts a list of tokens, or a string. A quoted path containing spaces works:
    `"C:/Program Files/sau/sau.exe"` or a full command line `"C:/py/python.exe" "C:/x/sau.py"`.
    """
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    raw = str(value).strip()
    if not raw:
        return []
    # Plain existing path (possibly quoted) -> single token.
    unquoted = raw.strip('"').strip("'")
    if Path(unquoted).exists():
        return [unquoted]
    tokens: list[str] = []
    current = ""
    quote: str | None = None
    for ch in raw:
        if quote:
            if ch == quote:
                quote = None
            else:
                current += ch
        elif ch in ('"', "'"):
            quote = ch
        elif ch.isspace():
            if current:
                tokens.append(current)
                current = ""
        else:
            current += ch
    if current:
        tokens.append(current)
    return tokens


def is_path_within(child: Path, parent: Path) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (ValueError, OSError):
        return False


def unique_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def hidden_process_kwargs() -> dict:
    """Keep child processes (ffmpeg, sau) from flashing console windows on Windows.

    Implementation lives in the desktop adapter (mixfleet.adapters.desktop);
    kept as a re-export here for legacy call sites.
    """
    from .adapters.desktop import hidden_process_kwargs as _desktop_impl

    return _desktop_impl()
