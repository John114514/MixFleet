"""Migration package manifest + login-state / cookie exclusion policy (contract v1).

Pure functions. A migration package never contains cookies, browser profiles,
QR login images, session state or account credentials. Both desktop and Android
must build manifests with :func:`build_manifest` and validate them with
:func:`validate_manifest`; importers must reject any forbidden entry.
"""
from __future__ import annotations

import copy
import re
from typing import Any

CONTRACT = "mixfleet.migration-manifest"
VERSION = 1
SCHEMA_VERSION = 1

# Categories that must be declared excluded in every manifest, in this order.
REQUIRED_EXCLUDED = ("cookies", "login_state", "browser_profiles", "qr_codes", "credentials")

# Shared SettingsV1 (desktop-only legacy keys such as sau_* are never exported).
SETTINGS_V1_KEYS = (
    "ffmpeg_path",
    "ffprobe_path",
    "font_path",
    "login_timeout_seconds",
    "min_interval_minutes",
    "max_per_account_per_day",
)

# Non-sensitive account profile fields allowed in exports.
ACCOUNT_EXPORT_FIELDS = (
    "id",
    "platform",
    "alias",
    "status",
    "status_message",
    "last_checked",
    "created_at",
)

ENTRY_KINDS = ("state", "settings", "task_log", "media", "other")

_FORBIDDEN_SEGMENTS = frozenset({"cookies", "cookie", "sau_cookies", "login_state", "secrets", "credentials"})
_FORBIDDEN_FILENAMES = frozenset({"credentials.json", "auth.json", "token.json", "tokens.json"})

# Keys stripped recursively from exported state / task logs.
_EXCLUDED_STATE_KEYS = frozenset(
    {
        "login",
        "cookie",
        "cookies",
        "cookie_file",
        "cookie_present",
        "qr_path",
        "qr_found",
        "sau_account",
        "sau_cookies_dir",
        "storage_state",
        "log_tail",
        "password",
        "token",
        "tokens",
        "access_token",
        "refresh_token",
    }
)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def forbidden_path_reason(path: str) -> str | None:
    """Return a stable reason code if ``path`` must never appear in a package."""
    if not isinstance(path, str) or not path.strip():
        return "empty_path"
    normalized = path.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_RE.match(normalized):
        return "absolute_path"
    segments = [seg for seg in normalized.split("/") if seg not in ("", ".")]
    if not segments or any(seg == ".." for seg in segments):
        return "unsafe_path"
    lowered = [seg.lower() for seg in segments]
    for seg in lowered[:-1]:
        if "cookie" in seg:
            return "cookie_store"
        if "login_state" in seg or "login-state" in seg:
            return "login_state"
        if "login_qr" in seg or "login-qr" in seg:
            return "login_qr"
        if seg in _FORBIDDEN_SEGMENTS or "credential" in seg or seg == "secrets":
            return "credential_store"
        if seg == "profile" or seg.endswith("-profile") or seg.endswith("_profile"):
            return "browser_profile"
        if "profile" in seg and any(tag in seg for tag in ("chromium", "chrome", "edge", "webview", "browser")):
            return "browser_profile"
    filename = lowered[-1]
    if "cookie" in filename:
        return "cookie_store"
    if "qrcode" in filename or "login_qr" in filename or "login-qr" in filename:
        return "login_qr"
    if "storage_state" in filename or "storagestate" in filename or filename.startswith("session.") or filename.startswith("session_"):
        return "login_state"
    if filename in _FORBIDDEN_FILENAMES or "credential" in filename or filename.startswith("token"):
        return "credential_file"
    return None


def find_forbidden_entries(paths: list[str]) -> list[dict[str, str]]:
    """Return ``[{"path": ..., "reason": ...}]`` for every forbidden path (in order)."""
    hits: list[dict[str, str]] = []
    for path in paths:
        reason = forbidden_path_reason(path)
        if reason is not None:
            hits.append({"path": str(path), "reason": reason})
    return hits


def sanitize_account(account: dict[str, Any]) -> dict[str, Any]:
    """Keep only non-sensitive account profile fields."""
    if not isinstance(account, dict):
        return {}
    return {key: copy.deepcopy(account[key]) for key in ACCOUNT_EXPORT_FIELDS if key in account}


def strip_excluded(value: Any) -> Any:
    """Recursively drop cookies / login-state / log-tail keys from JSON-like data."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, child in value.items():
            lower = str(key).lower()
            if lower in _EXCLUDED_STATE_KEYS or "cookie" in lower:
                continue
            if lower.startswith("login_") and lower != "login_timeout_seconds":
                continue
            out[key] = strip_excluded(child)
        return out
    if isinstance(value, list):
        return [strip_excluded(item) for item in value]
    return copy.deepcopy(value)


def sanitize_settings_for_export(settings: dict[str, Any]) -> dict[str, Any]:
    """Project settings onto SettingsV1 keys (drops sau_* and any unknown keys)."""
    if not isinstance(settings, dict):
        return {}
    return {key: copy.deepcopy(settings[key]) for key in SETTINGS_V1_KEYS if key in settings}


def sanitize_state_for_export(state: dict[str, Any]) -> dict[str, Any]:
    """Build the export-safe state document: no login map, no cookies, no log tails."""
    if not isinstance(state, dict):
        raise ValueError("state must be an object")
    return {
        "schema_version": SCHEMA_VERSION,
        "mix_tasks": strip_excluded(state.get("mix_tasks", [])),
        "publish_tasks": strip_excluded(state.get("publish_tasks", [])),
        "accounts": [sanitize_account(acc) for acc in state.get("accounts", []) if isinstance(acc, dict)],
        "templates": strip_excluded(state.get("templates", [])),
        "previews": strip_excluded(state.get("previews", [])),
    }


def make_entry(path: str, kind: str, size: int, sha256: str) -> dict[str, Any]:
    return {"path": path, "kind": kind, "size": int(size), "sha256": sha256}


def build_manifest(
    *,
    package_id: str,
    created_at: str,
    source: str,
    entries: list[dict[str, Any]],
    schema_version: int = SCHEMA_VERSION,
) -> dict[str, Any]:
    """Build a manifest; raises ValueError if any entry is forbidden."""
    if source not in ("desktop", "android"):
        raise ValueError("source must be 'desktop' or 'android'")
    hits = find_forbidden_entries([str(e.get("path", "")) for e in entries])
    if hits:
        raise ValueError(f"forbidden entries in migration package: {hits}")
    clean_entries = [copy.deepcopy(e) for e in entries]
    return {
        "contract": CONTRACT,
        "version": VERSION,
        "package_id": package_id,
        "created_at": created_at,
        "source": source,
        "schema_version": int(schema_version),
        "excluded": list(REQUIRED_EXCLUDED),
        "entries": clean_entries,
        "totals": {
            "entries": len(clean_entries),
            "bytes": sum(int(e.get("size", 0)) for e in clean_entries),
        },
    }


def validate_manifest(manifest: Any, schema: dict[str, Any] | None = None) -> list[str]:
    """Validate structure (optional JSON Schema) + exclusion policy + totals."""
    errors: list[str] = []
    if schema is not None:
        from .schema_lite import validate as validate_schema

        errors.extend(validate_schema(manifest, schema))
    if not isinstance(manifest, dict):
        return errors or ["manifest must be an object"]
    if manifest.get("contract") != CONTRACT:
        errors.append(f"contract must be {CONTRACT!r}")
    if manifest.get("version") != VERSION:
        errors.append(f"version must be {VERSION}")
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    excluded = manifest.get("excluded")
    if not isinstance(excluded, list) or sorted(map(str, excluded)) != sorted(REQUIRED_EXCLUDED):
        errors.append(f"excluded must declare exactly {list(REQUIRED_EXCLUDED)}")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        errors.append("entries must be an array")
        return errors
    seen: set[str] = set()
    total_bytes = 0
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"entries[{i}] must be an object")
            continue
        path = entry.get("path")
        reason = forbidden_path_reason(str(path or ""))
        if reason is not None:
            errors.append(f"entries[{i}].path {path!r} is forbidden ({reason})")
            continue
        if path in seen:
            errors.append(f"entries[{i}].path {path!r} is duplicated")
        seen.add(str(path))
        if entry.get("kind") not in ENTRY_KINDS:
            errors.append(f"entries[{i}].kind {entry.get('kind')!r} is not supported")
        size = entry.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            errors.append(f"entries[{i}].size must be a non-negative integer")
        else:
            total_bytes += size
        sha = entry.get("sha256")
        if not isinstance(sha, str) or not _HEX64_RE.match(sha):
            errors.append(f"entries[{i}].sha256 must be 64 lowercase hex characters")
    totals = manifest.get("totals")
    if isinstance(totals, dict):
        if totals.get("entries") != len(entries):
            errors.append("totals.entries does not match entries length")
        if totals.get("bytes") != total_bytes:
            errors.append("totals.bytes does not match sum of entry sizes")
    return errors
