"""Platform adapters: thin capability declarations + command/argument mapping for `sau`."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from ..util import unique_preserve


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


PLATFORM_LIST: list[PlatformSpec] = [
    PlatformSpec(
        key="douyin",
        name="抖音",
        sau="douyin",
        role="primary",
        supports_schedule=True,
        description="抖音创作者中心，支持视频定时发布。",
    ),
    PlatformSpec(
        key="xiaohongshu",
        name="小红书",
        sau="xiaohongshu",
        role="primary",
        supports_schedule=True,
        title_max=20,
        tags_max=10,
        description="小红书创作服务平台，标题最多 20 字、话题最多 10 个。",
    ),
    PlatformSpec(
        key="tencent",
        name="视频号",
        sau="tencent",
        role="primary",
        supports_schedule=True,
        description="微信视频号，支持定时发布；若入口异常可改用快手 / 百家号。",
    ),
    PlatformSpec(
        key="kuaishou",
        name="快手",
        sau="kuaishou",
        role="fallback",
        supports_schedule=True,
        description="快手创作者平台（备用平台），支持定时发布。",
    ),
    PlatformSpec(
        key="baijiahao",
        name="百家号",
        sau="baijiahao",
        role="fallback",
        supports_schedule=False,
        description="百家号（备用平台），暂不支持定时发布。",
    ),
]

PLATFORMS: dict[str, PlatformSpec] = {p.key: p for p in PLATFORM_LIST}
_ALIAS_BAD_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def get_platform(key: str) -> PlatformSpec:
    spec = PLATFORMS.get(str(key))
    if spec is None:
        raise PublishValidationError(f"不支持的平台：{key}", "首版支持抖音、小红书、视频号，以及备用的快手、百家号。")
    return spec


def platforms_public() -> list[dict[str, Any]]:
    return [asdict(p) for p in PLATFORM_LIST]


def validate_alias(platform: str, alias: str) -> str:
    platform_name = get_platform(platform).name
    alias = (alias or "").strip()
    if not alias:
        raise PublishValidationError("请填写账号别名。", "别名只保存在本机，用来区分同一平台的不同账号，例如「主号」「小号 A」。")
    if len(alias) > 30:
        raise PublishValidationError("账号别名最多 30 个字符。")
    if _ALIAS_BAD_RE.search(alias) or alias in (".", "..") or alias.startswith("."):
        raise PublishValidationError(
            "账号别名不能包含 \\ / : * ? \" < > | 等特殊字符，也不能以点开头。",
            "建议使用中文、字母、数字和短横线，例如「主号-穿搭」。",
        )
    return alias


def sau_account_name(platform: str, alias: str) -> str:
    """Name passed to `sau --account`. Platform prefix already namespaces cookie files; keep alias readable."""
    return alias


def parse_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = re.split(r"[,，\s]+", str(raw))
    cleaned: list[str] = []
    for item in items:
        tag = item.strip().lstrip("#").strip()
        if tag:
            cleaned.append(tag)
    return unique_preserve(cleaned)


def validate_publish_fields(spec: PlatformSpec, title: Any, desc: Any, tags: Any) -> tuple[str, str, list[str]]:
    title_s = str(title or "").strip()
    desc_s = str(desc or "").strip()
    tag_list = parse_tags(tags)
    if not title_s:
        raise PublishValidationError(f"请填写发布到「{spec.name}」的标题。", "标题必填；可以先在混剪任务里配置标题表，成片会自动带上标题。")
    if spec.title_max and len(title_s) > spec.title_max:
        raise PublishValidationError(
            f"「{spec.name}」标题最多 {spec.title_max} 个字符，当前 {len(title_s)} 个。",
            "请精简标题后重试（平台会截断超长标题，这里直接拦截以免发布后不一致）。",
        )
    if spec.tags_max and len(tag_list) > spec.tags_max:
        raise PublishValidationError(
            f"「{spec.name}」话题标签最多 {spec.tags_max} 个，当前 {len(tag_list)} 个。",
            "请删减部分话题标签后重试。",
        )
    return title_s, desc_s, tag_list


def normalize_schedule_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("T", " ").strip()
    if len(text) >= 16 and re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text):
        text = text[:16]
    return text


def validate_schedule(spec: PlatformSpec, value: Any, now: datetime) -> str:
    """Returns normalized 'YYYY-MM-DD HH:MM' or '' for immediate publish."""
    text = normalize_schedule_text(value)
    if not text:
        return ""
    if not spec.supports_schedule:
        raise PublishValidationError(
            f"「{spec.name}」暂不支持定时发布。",
            "请清空定时时间改为立即发布，或改选抖音 / 小红书 / 视频号 / 快手。",
        )
    try:
        when = datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise PublishValidationError("定时时间格式不正确，应为 2026-12-22 21:30。") from exc
    if now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    if when < now + timedelta(hours=spec.schedule_min_hours):
        earliest = (now + timedelta(hours=spec.schedule_min_hours)).strftime("%Y-%m-%d %H:%M")
        raise PublishValidationError(
            f"「{spec.name}」定时时间太近，至少需晚于当前时间 {spec.schedule_min_hours:g} 小时。",
            f"最早可设为 {earliest}；也可以清空定时时间改为立即发布。",
        )
    if when > now + timedelta(days=spec.schedule_max_days):
        raise PublishValidationError(
            f"「{spec.name}」定时时间太远，最多提前 {spec.schedule_max_days:g} 天。",
            "请把时间调整到两周以内。",
        )
    return when.strftime("%Y-%m-%d %H:%M")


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
