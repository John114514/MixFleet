"""Platform adapters: thin capability declarations + command/argument mapping for `sau`.

Issue #14: platform metadata, alias/field/schedule validation and tag parsing are
owned by the Rust shared core (``publish.platforms`` / ``publish.platform`` /
``publish.validate_alias`` / ``publish.validate_fields`` /
``publish.validate_schedule`` / ``publish.parse_tags``). This module keeps the
desktop-facing ``PlatformSpec`` dataclass, the ``PublishValidationError`` domain
error, and the ``sau`` CLI argument mapping (the desktop publish engine adapter).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from ..adapters.core_ffi import CoreCallError, call_core


class PublishValidationError(ValueError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class PlatformSpec:
    key: str
    name: str
    sau: str
    role: str  # "primary" or "fallback"
    supports_schedule: bool
    title_max: int | None = None
    tags_max: int | None = None
    schedule_min_hours: float = 2.0
    schedule_max_days: float = 14.0
    description: str = ""


def _raise_publish_error(error: CoreCallError) -> None:
    if error.code in ("publish_validation_error", "validation_error"):
        raise PublishValidationError(error.message, error.hint) from error
    raise error


def _spec_from_json(data: dict[str, Any]) -> PlatformSpec:
    return PlatformSpec(
        key=str(data.get("key", "")),
        name=str(data.get("name", "")),
        sau=str(data.get("sau", "")),
        role=str(data.get("role", "")),
        supports_schedule=bool(data.get("supports_schedule", False)),
        title_max=data.get("title_max"),
        tags_max=data.get("tags_max"),
        schedule_min_hours=float(data.get("schedule_min_hours", 2.0)),
        schedule_max_days=float(data.get("schedule_max_days", 14.0)),
        description=str(data.get("description", "")),
    )


# Platform capability table is served by the shared core (`publish.platforms`).
PLATFORM_LIST: list[PlatformSpec] = [_spec_from_json(item) for item in call_core("publish.platforms")]

PLATFORMS: dict[str, PlatformSpec] = {p.key: p for p in PLATFORM_LIST}


def get_platform(key: str) -> PlatformSpec:
    spec = PLATFORMS.get(str(key))
    if spec is None:
        raise PublishValidationError(f"不支持的平台：{key}", "首版支持抖音、小红书、视频号，以及备用的快手、百家号。")
    return spec


def platforms_public() -> list[dict[str, Any]]:
    return [asdict(p) for p in PLATFORM_LIST]


def validate_alias(platform: str, alias: str) -> str:
    try:
        return str(call_core("publish.validate_alias", {"platform": str(platform), "alias": alias or ""}))
    except CoreCallError as error:
        _raise_publish_error(error)
        raise  # pragma: no cover


def sau_account_name(platform: str, alias: str) -> str:
    """Name passed to `sau --account`. Platform prefix already namespaces cookie files; keep alias readable."""
    return alias


def parse_tags(raw: Any) -> list[str]:
    if isinstance(raw, tuple):
        raw = list(raw)
    try:
        result = call_core("publish.parse_tags", {"raw": raw})
    except CoreCallError as error:
        _raise_publish_error(error)
        raise  # pragma: no cover
    return [str(tag) for tag in (result or [])]


def validate_publish_fields(spec: PlatformSpec, title: Any, desc: Any, tags: Any) -> tuple[str, str, list[str]]:
    if isinstance(tags, tuple):
        tags = list(tags)
    try:
        result = call_core(
            "publish.validate_fields",
            {"platform": spec.key, "title": title, "desc": desc, "tags": tags},
        )
    except CoreCallError as error:
        _raise_publish_error(error)
        raise  # pragma: no cover
    return str(result.get("title", "")), str(result.get("desc", "")), [str(t) for t in result.get("tags", [])]


def normalize_schedule_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("T", " ").strip()
    if len(text) >= 16 and re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text):
        text = text[:16]
    return text


def validate_schedule(spec: PlatformSpec, value: Any, now: datetime) -> str:
    """Returns normalized 'YYYY-MM-DD HH:MM' or '' for immediate publish (``publish.validate_schedule``)."""
    wall_now = now.replace(tzinfo=None) if now.tzinfo is not None else now
    try:
        result = call_core(
            "publish.validate_schedule",
            {"platform": spec.key, "value": value, "now": wall_now.strftime("%Y-%m-%d %H:%M:%S")},
        )
    except CoreCallError as error:
        _raise_publish_error(error)
        raise  # pragma: no cover
    return str(result or "")


def login_args(spec: PlatformSpec, account: str) -> list[str]:
    return [spec.sau, "login", "--account", account]


def check_args(spec: PlatformSpec, account: str) -> list[str]:
    return [spec.sau, "check", "--account", account]


def upload_args(
    spec: PlatformSpec,
    *,
    account: str,
    video_path: str,
    title: str,
    desc: str = "",
    tags: list[str] | None = None,
    schedule: str = "",
) -> list[str]:
    args = [
        spec.sau,
        "upload-video",
        "--account",
        account,
        "--file",
        str(video_path),
        "--title",
        title,
        "--desc",
        desc or "",
        "--tags",
        ",".join(tags or []),
    ]
    if schedule:
        if not spec.supports_schedule:
            raise PublishValidationError(f"「{spec.name}」暂不支持定时发布。", "请清空定时时间后重试。")
        args += ["--schedule", schedule]
    return args