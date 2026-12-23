"""Upgrade / rollback orchestration for the publish runtime (issue 09).

Procedure required by issue 09: a candidate runtime (test branch with bumped
sau / patchright / browser) is staged first, the compatibility matrix runs
against the staged tree, and only when the gate passes is the new runtime
switched in *atomically* (old runtime moved aside, new one renamed into place,
lock file replaced via an atomic rename). Any failure — including a gate
failure or an error mid-switch — rolls back so the previous runtime stays
login/publish capable.

Platform-neutral: only Path/shutil file operations plus injected gate runners.
"""
from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

UPGRADE_SCHEMA_VERSION = 1
DEFAULT_RUNTIME_DIRNAME = "runtime"
DEFAULT_LOCK_FILENAME = "publish-runtime.lock"

GateRunner = Callable[[Path], dict[str, Any]]


@dataclass
class UpgradeResult:
    ok: bool
    promoted: bool = False
    rolled_back: bool = False
    gate_report: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    hint: str = ""
    backup_dir: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": UPGRADE_SCHEMA_VERSION,
            "ok": self.ok,
            "promoted": self.promoted,
            "rolled_back": self.rolled_back,
            "gate_report": self.gate_report,
            "steps": self.steps,
            "hint": self.hint,
            "backup_dir": self.backup_dir,
        }


def _step(result: UpgradeResult, name: str, ok: bool, detail: str = "") -> None:
    result.steps.append({"step": name, "ok": ok, "detail": detail, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})


def stage_candidate(staging_root: Path, source_root: Path) -> Path:
    """Copy a candidate runtime tree into ``staging_root`` (fresh copy each call).

    The staged tree must look like a runnable root: ``<staging>/runtime/...``
    plus ``<staging>/publish-runtime.lock``. Returns the staging root.
    """
    staging_root = Path(staging_root)
    source_root = Path(source_root)
    if staging_root.exists():
        shutil.rmtree(staging_root)
    staging_root.mkdir(parents=True)
    shutil.copytree(source_root / DEFAULT_RUNTIME_DIRNAME, staging_root / DEFAULT_RUNTIME_DIRNAME)
    shutil.copy2(source_root / DEFAULT_LOCK_FILENAME, staging_root / DEFAULT_LOCK_FILENAME)
    return staging_root


def matrix_gate(gate_runner: GateRunner, staging_root: Path) -> dict[str, Any]:
    """Run the compatibility matrix against a staged tree; returns the gate
    report (``{"ok": bool, "report": {...}}``). Gate runners receive the
    staging root so probes can point PLAYWRIGHT at the staged browser layout."""
    staging_root = Path(staging_root)
    try:
        report = gate_runner(staging_root)
    except Exception as exc:
        return {"ok": False, "report": {"ok": False, "reason": f"gate-runner-error: {exc}"}}
    if not isinstance(report, dict):
        return {"ok": False, "report": {"ok": False, "reason": "gate-runner returned nothing"}}
    return {"ok": bool(report.get("ok")), "report": report}


def rollback(root: Path, backup_dir: Path, *, runtime_dirname: str = DEFAULT_RUNTIME_DIRNAME, lock_filename: str = DEFAULT_LOCK_FILENAME) -> bool:
    """Restore ``<root>/runtime`` from a backup directory (used after a failed
    switch, or manually when a promoted upgrade misbehaves)."""
    root = Path(root)
    backup_dir = Path(backup_dir)
    current = root / runtime_dirname
    if current.exists():
        shutil.rmtree(current)
    if backup_dir.is_dir():
        shutil.move(str(backup_dir), str(current))
    elif not current.exists():
        current.mkdir(parents=True)
    lock_backup = backup_dir.parent / (lock_filename + ".backup")
    if lock_backup.is_file():
        shutil.copy2(lock_backup, root / lock_filename)
    return True


def upgrade(
    root: Path,
    staging_root: Path,
    gate_runner: GateRunner,
    *,
    runtime_dirname: str = DEFAULT_RUNTIME_DIRNAME,
    lock_filename: str = DEFAULT_LOCK_FILENAME,
) -> UpgradeResult:
    """Gate a staged runtime and, only on a passing gate, switch it in
    atomically; any failure rolls back to the previous runtime."""
    root = Path(root)
    staging_root = Path(staging_root)
    result = UpgradeResult(ok=False)

    staged_runtime = staging_root / runtime_dirname
    staged_lock = staging_root / lock_filename
    if not staged_runtime.is_dir() or not staged_lock.is_file():
        _step(result, "staged-tree-check", False, "staging 目录缺少 runtime/ 或锁文件")
        result.hint = "staging 目录不完整：需要 runtime/ 与 publish-runtime.lock。"
        return result
    _step(result, "staged-tree-check", True)

    gate = matrix_gate(gate_runner, staging_root)
    result.gate_report = gate["report"]
    _step(result, "compatibility-gate", gate["ok"], "矩阵通过" if gate["ok"] else "矩阵未通过，保持当前运行时")
    if not gate["ok"]:
        result.hint = "候选运行时未通过兼容性矩阵，未做任何切换；当前运行时保持可用。"
        return result

    current = root / runtime_dirname
    backup_dir = root / (runtime_dirname + ".backup-" + time.strftime("%Y%m%d_%H%M%S"))
    lock_path = root / lock_filename
    lock_backup = backup_dir.parent / (lock_filename + ".backup")
    result.backup_dir = str(backup_dir)

    if current.exists():
        try:
            current.rename(backup_dir)
        except OSError as exc:
            _step(result, "backup-current", False, str(exc))
            result.hint = f"无法备份当前运行时（{exc}）；未做任何切换。"
            return result
    else:
        backup_dir.parent.mkdir(parents=True, exist_ok=True)
    _step(result, "backup-current", True, str(backup_dir))
    try:
        lock_backup.write_bytes(lock_path.read_bytes() if lock_path.is_file() else b"{}")
        staged_runtime.rename(current)
    except OSError as exc:
        _step(result, "switch-runtime", False, str(exc))
        rollback(root, backup_dir, runtime_dirname=runtime_dirname, lock_filename=lock_filename)
        result.rolled_back = True
        result.hint = f"切换失败已回滚（{exc}），上一套运行时保持可用。"
        return result
    _step(result, "switch-runtime", True)
    try:
        tmp_lock = lock_path.with_suffix(".staging")
        tmp_lock.write_bytes(staged_lock.read_bytes())
        tmp_lock.replace(lock_path)
    except OSError as exc:
        _step(result, "switch-lock", False, str(exc))
        rollback(root, backup_dir, runtime_dirname=runtime_dirname, lock_filename=lock_filename)
        result.rolled_back = True
        result.hint = f"锁文件切换失败已回滚（{exc}），上一套运行时保持可用。"
        return result
    _step(result, "switch-lock", True)

    result.promoted = True
    result.ok = True
    return result
