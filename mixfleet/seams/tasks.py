"""Legacy seam for crash recovery + legacy state -> state.v1 projection."""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ..contracts import migration, states


def project_state_v1(state: dict[str, Any]) -> dict[str, Any]:
    """Project a legacy runtime state snapshot onto the ``state.v1`` contract document.

    Drops login / cookies / log tails / sau_account via ``migration.strip_excluded``,
    fills nullable fields required by the schema, and derives ``outcome_unknown``.
    """
    if not isinstance(state, dict):
        raise ValueError("state must be an object")

    mix_tasks: list[dict[str, Any]] = []
    for raw_task in migration.strip_excluded(state.get("mix_tasks", [])):
        task = dict(raw_task)
        defaults = {
            "name": "",
            "created_at": "",
            "started_at": None,
            "finished_at": None,
            "status": "queued",
            "progress": 0.0,
            "current_item": None,
            "error": "",
            "hint": "",
            "pause_requested": False,
            "cancel_requested": False,
            "output_dir": "",
        }
        for key, value in defaults.items():
            task.setdefault(key, value)
        task.setdefault("config", {})
        task.setdefault("summary", {})
        items: list[dict[str, Any]] = []
        for raw_item in task.get("items", []):
            item = dict(raw_item)
            item_defaults = {
                "title": "",
                "bgm": None,
                "status": "pending",
                "progress": 0.0,
                "error": "",
                "hint": "",
                "output_path": "",
                "duration": None,
                "width": None,
                "height": None,
                "has_audio": None,
                "size": None,
                "started_at": None,
                "finished_at": None,
                "attempts": 0,
            }
            for key, value in item_defaults.items():
                item.setdefault(key, value)
            items.append(item)
        task["items"] = items
        mix_tasks.append(task)

    publish_tasks: list[dict[str, Any]] = []
    for raw_task in migration.strip_excluded(state.get("publish_tasks", [])):
        task = dict(raw_task)
        task_defaults = {
            "created_at": "",
            "started_at": None,
            "finished_at": None,
            "status": "queued",
            "pause_requested": False,
            "cancel_requested": False,
            "current_item": None,
            "error": "",
            "hint": "",
            "video_task_id": "",
            "video_index": 1,
            "video_path": "",
            "video_name": "",
            "video_url": "",
            "title": "",
            "desc": "",
            "tags": [],
            "schedule": "",
        }
        for key, value in task_defaults.items():
            task.setdefault(key, value)
        receipts: list[dict[str, Any]] = []
        for raw_rc in task.get("items", []):
            rc = dict(raw_rc)
            platform = rc.get("platform", "")
            rc_defaults = {
                "platform_name": platform,
                "alias": "",
                "account_id": "",
                "status": "pending",
                "message": "",
                "hint": "",
                "schedule": "",
                "returncode": None,
                "started_at": None,
                "finished_at": None,
            }
            for key, value in rc_defaults.items():
                rc.setdefault(key, value)
            rc["outcome_unknown"] = bool(
                rc.get("outcome_unknown")
                if "outcome_unknown" in rc
                else states.receipt_outcome_unknown(
                    str(rc.get("status") or ""),
                    message=str(rc.get("message") or ""),
                    hint=str(rc.get("hint") or ""),
                )
            )
            attempts: list[dict[str, Any]] = []
            for raw_att in rc.get("attempts") or []:
                att = dict(raw_att)
                att.setdefault("started_at", "")
                att.setdefault("finished_at", None)
                att.setdefault("status", "failed")
                att.setdefault("returncode", None)
                att.setdefault("message", "")
                attempts.append(att)
            rc["attempts"] = attempts
            receipts.append(rc)
        task["items"] = receipts
        publish_tasks.append(task)

    accounts: list[dict[str, Any]] = []
    for raw_acc in state.get("accounts", []):
        if not isinstance(raw_acc, dict):
            continue
        row = migration.sanitize_account(raw_acc)
        row.setdefault("status", "unknown")
        accounts.append(row)

    return {
        "schema_version": 1,
        "mix_tasks": mix_tasks,
        "publish_tasks": publish_tasks,
        "accounts": accounts,
        "templates": migration.strip_excluded(state.get("templates", [])),
        "previews": migration.strip_excluded(state.get("previews", [])),
    }


class LegacyRecoverySeam:
    """Seed a persisted legacy ``state.json``, run startup recovery, return the result."""

    def recover(self, state: dict[str, Any]) -> dict[str, Any]:
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_recover_"))
        try:
            (tmp / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            from ..core import AppCore

            core = AppCore(data_dir=tmp, start_worker=False)
            try:
                return copy.deepcopy(core.state)
            finally:
                core.shutdown()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def recover_v1(self, state: dict[str, Any]) -> dict[str, Any]:
        return project_state_v1(self.recover(state))
