"""Legacy seams for publish validation, receipt views, failure hints and flow."""
from __future__ import annotations

import copy
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ..contracts import states
from ..publish import platforms
from ..publish.sau import SauRuntime  # noqa: F401  (type hint / re-export for callers)
from ..publishing import publish_failure_hint


class LegacyPublishSeam:
    """Stable facade over legacy publish rules (platforms / publishing)."""

    def validate_fields(self, *, platform: str, title: Any, desc: Any = "", tags: Any = None) -> tuple[str, str, list[str]]:
        spec = platforms.get_platform(platform)
        return platforms.validate_publish_fields(spec, title, desc, tags if tags is not None else "")

    def validate_schedule(self, *, platform: str, value: Any, now: datetime) -> str:
        spec = platforms.get_platform(platform)
        return platforms.validate_schedule(spec, value, now)

    def validate_alias(self, *, platform: str, alias: str) -> str:
        return platforms.validate_alias(platform, alias)

    def parse_tags(self, raw: Any) -> list[str]:
        return platforms.parse_tags(raw)

    def platform(self, key: str) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(platforms.get_platform(key))

    def failure_hint(self, output: str, schedule: str = "") -> tuple[str, str]:
        return publish_failure_hint(output or "", schedule or "")

    def receipt_view(self, receipt: dict[str, Any]) -> dict[str, Any]:
        """Map a legacy receipt dict to the ``publish-receipt.v1`` contract view."""
        status = receipt.get("status", "pending")
        attempts: list[dict[str, Any]] = []
        for raw in receipt.get("attempts") or []:
            attempts.append(
                {
                    "started_at": str(raw.get("started_at") or ""),
                    "finished_at": raw.get("finished_at"),
                    "status": raw.get("status") if raw.get("status") in ("running", "success", "failed", "blocked", "cancelled") else "failed",
                    "returncode": raw.get("returncode"),
                    "message": str(raw.get("message") or ""),
                }
            )
        if "outcome_unknown" in receipt:
            outcome_unknown = bool(receipt["outcome_unknown"])
        else:
            outcome_unknown = states.receipt_outcome_unknown(
                status, message=str(receipt.get("message") or ""), hint=str(receipt.get("hint") or "")
            )
        return {
            "id": receipt["id"],
            "platform": receipt["platform"],
            "platform_name": receipt.get("platform_name") or platforms.get_platform(receipt["platform"]).name,
            "account_id": receipt["account_id"],
            "alias": receipt["alias"],
            "status": status,
            "message": str(receipt.get("message") or ""),
            "hint": str(receipt.get("hint") or ""),
            "schedule": str(receipt.get("schedule") or ""),
            "returncode": receipt.get("returncode"),
            "outcome_unknown": outcome_unknown,
            "attempts": attempts,
            "started_at": receipt.get("started_at"),
            "finished_at": receipt.get("finished_at"),
        }


class LegacyPublishFlowSeam:
    """Drive real legacy AppCore publish/account flow (with a fake or real engine)."""

    def __init__(self, data_dir: str | Path, settings: dict[str, Any] | None = None, now: Any = None):
        from ..core import AppCore

        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.core = AppCore(data_dir=self.data_dir, now=now, start_worker=True)
        if settings:
            self.core.update_settings(settings)
        self.view = LegacyPublishSeam()

    def close(self) -> None:
        self.core.shutdown()

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self.core.update_settings(patch)

    def add_account(self, platform: str, alias: str) -> dict[str, Any]:
        return self.core.add_account({"platform": platform, "alias": alias})

    def start_login(self, account_id: str) -> dict[str, Any]:
        return self.core.start_login(account_id)

    def account(self, account_id: str) -> dict[str, Any]:
        for row in self.core.list_accounts():
            if row["id"] == account_id:
                return row
        raise KeyError(account_id)

    def wait_account(self, account_id: str, *, status: str | None = None, login_status: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = self.account(account_id)
            ok_status = status is None or row["status"] == status
            ok_login = login_status is None or (row.get("login") or {}).get("status") == login_status
            if ok_status and ok_login:
                return row
            time.sleep(0.03)
        raise AssertionError(f"account {account_id} did not reach status={status} login={login_status} within {timeout}s")

    def publish(self, item: dict[str, Any]) -> str:
        created = self.core.create_publish_tasks({"items": [item]})
        return created[0]["id"]

    def wait_publish_task(self, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = self.core.get_publish_task(task_id)
            if task["status"] not in ("queued", "running"):
                return task
            time.sleep(0.03)
        raise AssertionError(f"publish task {task_id} did not settle within {timeout}s")

    def retry_publish_task(self, task_id: str) -> dict[str, Any]:
        return self.core.retry_publish_task(task_id)

    def receipt_views(self, task_id: str) -> list[dict[str, Any]]:
        task = self.core.get_publish_task(task_id)
        return [self.view.receipt_view(copy.deepcopy(rc)) for rc in task["items"]]

    def state_snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self.core.state)
