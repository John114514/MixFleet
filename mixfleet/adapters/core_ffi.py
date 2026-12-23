"""Desktop FFI adapter for the MixFleet shared core (``mixfleet_core.dll``).

Issue #14: the desktop composition root runs on the shared core v1. The core is
compiled as a native library exposing a tiny C ABI (``shared-core/src/lib.rs``):

    mf_call(op, payload) -> envelope JSON string   (caller frees with mf_free_string)
    mf_version()         -> version text string
    mf_free_string(ptr)

Boundary convention: JSON string in / JSON string out. Errors travel as
``{"ok": false, "error": {"code", "message", "hint"}}`` and surface in Python as
:class:`CoreCallError`; callers translate them into their existing domain errors
(``MixValidationError`` / ``PublishValidationError`` / ``RenderError`` /
``ApiError``) so the legacy wire contracts stay unchanged.

This is the only module that knows where the native library lives. It is listed
in ``contracts/desktop-specific-allowlist.v1.json`` because it imports
``ctypes`` / ``sys``.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

__all__ = [
    "CoreCallError",
    "CoreUnavailable",
    "SharedCore",
    "core_dll_candidates",
    "resolve_core_dll",
    "get_core",
    "reset_core",
    "call_core",
]


class CoreCallError(RuntimeError):
    """A structured error returned by the shared core (``code``/``message``/``hint``)."""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message or code)
        self.code = str(code or "core_error")
        self.message = str(message or "")
        self.hint = str(hint or "")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"CoreCallError(code={self.code!r}, message={self.message!r}, hint={self.hint!r})"


class CoreUnavailable(RuntimeError):
    """The shared core library could not be located / loaded."""


def _library_name() -> str:
    if os.name == "nt":
        return "mixfleet_core.dll"
    if sys.platform == "darwin":
        return "libmixfleet_core.dylib"
    return "libmixfleet_core.so"


def _app_root() -> Path:
    # mixfleet/adapters/core_ffi.py -> <app root> (repo root in dev, install root when packaged)
    return Path(__file__).resolve().parents[2]


def core_dll_candidates(root: str | Path | None = None) -> list[Path]:
    """Ordered candidate locations for the shared core library."""
    app_root = Path(root) if root else _app_root()
    name = _library_name()
    candidates: list[Path] = []
    override = os.environ.get("MIXFLEET_CORE_DLL", "").strip()
    if override:
        candidates.append(Path(override))
    candidates.append(app_root / "runtime" / "core" / name)
    candidates.append(app_root / name)
    candidates.append(app_root / "shared-core" / "target" / "release" / name)
    candidates.append(app_root / "shared-core" / "target" / "debug" / name)
    seen: set[str] = set()
    ordered: list[Path] = []
    for path in candidates:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            ordered.append(path)
    return ordered


def resolve_core_dll(root: str | Path | None = None, *, explicit: str | Path | None = None) -> Path:
    if explicit is not None:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate
        raise CoreUnavailable(
            f"找不到共享核心库：{candidate}。请先构建 shared-core（cargo build --release），或重新安装 MixFleet。"
        )
    for candidate in core_dll_candidates(root):
        if candidate.is_file():
            return candidate
    searched = "\n".join(f"  - {path}" for path in core_dll_candidates(root))
    raise CoreUnavailable(
        "找不到共享核心库 mixfleet_core.dll，桌面端无法在共享核心上运行。\n"
        f"已查找：\n{searched}\n"
        "请运行 cargo build --offline --release（shared-core），或重新安装 MixFleet。"
    )


class SharedCore:
    """Thin ``ctypes`` binding around the shared core C ABI (thread-safe)."""

    def __init__(self, dll_path: str | Path):
        self.path = Path(dll_path)
        try:
            lib = ctypes.CDLL(str(self.path))
        except OSError as exc:  # pragma: no cover - depends on host DLL state
            raise CoreUnavailable(f"加载共享核心库失败：{self.path}（{exc}）") from exc
        self._lib = lib
        self._lib.mf_call.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self._lib.mf_call.restype = ctypes.c_void_p
        self._lib.mf_version.argtypes = []
        self._lib.mf_version.restype = ctypes.c_void_p
        self._lib.mf_free_string.argtypes = [ctypes.c_void_p]
        self._lib.mf_free_string.restype = None
        self._lock = threading.Lock()
        self._calls: dict[str, int] = {}

    # -- statistics (diagnostics / tests) ---------------------------------
    @property
    def call_stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._calls)

    @property
    def total_calls(self) -> int:
        with self._lock:
            return sum(self._calls.values())

    # -- raw C ABI ---------------------------------------------------------
    def _read_and_free(self, ptr: int | None, op: str) -> str:
        if not ptr:
            raise CoreCallError("ffi_null", f"共享核心没有返回结果（{op}）。", "请重新构建或重新安装 MixFleet。")
        try:
            raw = ctypes.string_at(ptr)
        finally:
            self._lib.mf_free_string(ptr)
        return raw.decode("utf-8", errors="replace")

    def version_text(self) -> str:
        with self._lock:
            ptr = self._lib.mf_version()
            return self._read_and_free(ptr, "mf_version")

    def call(self, op: str, payload: Any = None) -> Any:
        """Invoke ``op`` with a JSON-serialisable payload; return the decoded result."""
        body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
        op_bytes = str(op).encode("utf-8")
        with self._lock:
            ptr = self._lib.mf_call(op_bytes, body)
            raw = self._read_and_free(ptr, op)
            self._calls[str(op)] = self._calls.get(str(op), 0) + 1
        try:
            envelope = json.loads(raw)
        except ValueError as exc:
            raise CoreCallError("bad_envelope", f"共享核心返回了无法解析的结果（{op}）：{exc}", "") from exc
        if not isinstance(envelope, dict):
            raise CoreCallError("bad_envelope", f"共享核心返回了非对象结果（{op}）。", "")
        if envelope.get("ok"):
            return envelope.get("result")
        error = envelope.get("error") or {}
        raise CoreCallError(
            str(error.get("code") or "core_error"),
            str(error.get("message") or ""),
            str(error.get("hint") or ""),
        )

    def info(self) -> dict[str, Any]:
        """Identity of the loaded core: ``{name, version, contract_version, boundary, text, path}``."""
        result = self.call("version")
        if not isinstance(result, dict):
            result = {}
        return {
            "name": result.get("name", "mixfleet-core"),
            "version": str(result.get("version", "")),
            "contract_version": int(result.get("contract_version", 0) or 0),
            "boundary": result.get("boundary", "json-over-ffi"),
            "text": self.version_text(),
            "path": str(self.path),
        }


_CORE_LOCK = threading.Lock()
_CORE_CACHE: dict[str, SharedCore] = {}


def get_core(root: str | Path | None = None, *, explicit: str | Path | None = None) -> SharedCore:
    """Return the process-wide :class:`SharedCore` for the resolved DLL."""
    dll_path = resolve_core_dll(root, explicit=explicit)
    key = str(dll_path).lower()
    with _CORE_LOCK:
        core = _CORE_CACHE.get(key)
        if core is None:
            core = SharedCore(dll_path)
            _CORE_CACHE[key] = core
        return core


def reset_core() -> None:
    """Drop cached handles (tests / after swapping the DLL on disk)."""
    with _CORE_LOCK:
        _CORE_CACHE.clear()


def call_core(op: str, payload: Any = None, *, root: str | Path | None = None) -> Any:
    """Convenience wrapper: ``get_core(root).call(op, payload)``."""
    return get_core(root).call(op, payload)