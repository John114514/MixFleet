"""Locate and drive the external `social-auto-upload` CLI (`sau`) without touching the network."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..config import Settings
from ..util import hidden_process_kwargs, parse_command_setting
from ..pipeline.runner import RunControl


class SauUnavailableError(RuntimeError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


@dataclass
class SauRunResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    qr_path: str = ""
    duration: float = 0.0

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.cancelled

    def combined_output(self) -> str:
        parts = [p for p in (self.stdout.strip(), self.stderr.strip()) if p]
        return "\n".join(parts)


class SauRuntime:
    def __init__(
        self,
        command: list[str],
        cookies_dirs: list[Path],
        workdir: Path | None = None,
        env: dict[str, str] | None = None,
        source: str = "",
    ):
        self.command = list(command)
        self.cookies_dirs = list(cookies_dirs)
        self.workdir = workdir
        self.env = dict(env or os.environ)
        self.source = source

    @property
    def available(self) -> bool:
        if not self.command:
            return False
        exe = self.command[0]
        return Path(exe).is_file() or bool(shutil.which(exe))

    def missing_message(self) -> tuple[str, str]:
        return (
            "未检测到发布底座 social-auto-upload（sau）。",
            "混剪功能无需 sau 即可使用；要发布请先按 README 的「安装发布底座」完成安装，"
            "再在「设置」里填写 sau 命令或安装目录并重启本工具。",
        )

    def _argv(self, suffix: list[str]) -> list[str]:
        argv = [*self.command, *suffix]
        exe = Path(argv[0]).name.lower()
        if os.name == "nt" and (exe.endswith(".cmd") or exe.endswith(".bat")):
            argv = ["cmd", "/c", *argv]
        return argv

    def find_cookie_file(self, platform: str, account: str) -> Path | None:
        name = f"{platform}_{account}.json"
        for folder in self.cookies_dirs:
            candidate = folder / name
            if candidate.is_file():
                return candidate
        return None

    def find_qr(self, platform: str, account: str) -> Path | None:
        # sau names QR files like `<platform>_<account>_login_qrcode_<ts>.png`
        # (tencent uses a `tencent_login_qrcode` suffix), so match by prefix + "qrcode".
        prefix = f"{platform}_{account}_"
        best: Path | None = None
        best_mtime = -1.0
        for folder in self.cookies_dirs:
            try:
                if not folder.is_dir():
                    continue
                with os.scandir(folder) as entries:
                    for entry in entries:
                        lower = entry.name.lower()
                        if not entry.name.startswith(prefix) or "qrcode" not in lower or not lower.endswith(".png"):
                            continue
                        try:
                            if not entry.is_file():
                                continue
                            mtime = entry.stat().st_mtime
                        except OSError:
                            continue
                        if mtime > best_mtime:
                            best_mtime = mtime
                            best = Path(entry.path)
            except OSError:
                continue
        return best

    def run(
        self,
        suffix: list[str],
        *,
        timeout: float | None = None,
        control: RunControl | None = None,
        on_log: Callable[[str], None] | None = None,
        qr_for: tuple[str, str] | None = None,
        on_qr: Callable[[Path], None] | None = None,
    ) -> SauRunResult:
        if not self.command:
            message, hint = self.missing_message()
            raise SauUnavailableError(message, hint)
        argv = self._argv(suffix)
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(self.workdir) if self.workdir else None,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=self.env,
                **hidden_process_kwargs(),
            )
        except FileNotFoundError as exc:
            raise SauUnavailableError(*self.missing_message()) from exc
        except OSError as exc:
            raise SauUnavailableError(f"无法启动发布底座 sau：{exc}", "请检查「设置」里的 sau 命令与目录是否正确。") from exc

        if control is not None:
            control.register(proc)

        out_lines: list[str] = []
        err_lines: list[str] = []
        log_lock = threading.Lock()

        def pump(stream, bucket: list[str]) -> None:
            try:
                for raw in stream:
                    line = raw.rstrip("\r\n")
                    if not line:
                        continue
                    with log_lock:
                        bucket.append(line)
                    if on_log:
                        on_log(line)
            except (OSError, ValueError):
                pass

        t_out = threading.Thread(target=pump, args=(proc.stdout, out_lines), daemon=True)
        t_err = threading.Thread(target=pump, args=(proc.stderr, err_lines), daemon=True)
        t_out.start()
        t_err.start()

        timed_out = False
        cancelled = False
        qr_path = ""
        try:
            while proc.poll() is None:
                if control is not None and control.stop_requested:
                    cancelled = True
                    self._terminate(proc)
                    break
                if timeout and (time.monotonic() - started) > timeout:
                    timed_out = True
                    self._terminate(proc)
                    break
                if qr_for and not qr_path:
                    found = self.find_qr(qr_for[0], qr_for[1])
                    if found is not None:
                        qr_path = str(found)
                        if on_qr:
                            try:
                                on_qr(found)
                            except Exception:
                                pass
                time.sleep(0.12)
        finally:
            if control is not None:
                control.unregister(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.wait(timeout=3)
            t_out.join(timeout=2)
            t_err.join(timeout=2)
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass

        return SauRunResult(
            returncode=int(proc.returncode if proc.returncode is not None else -1),
            stdout="\n".join(out_lines),
            stderr="\n".join(err_lines),
            timed_out=timed_out,
            cancelled=cancelled,
            qr_path=qr_path,
            duration=round(time.monotonic() - started, 2),
        )

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except OSError:
            pass


def resolve_sau(settings: Settings, root: Path) -> SauRuntime:
    raw_command = settings.get("sau_command") or os.environ.get("MIXFLEET_SAU", "")
    command = parse_command_setting(raw_command)
    source = "settings" if command else ""
    if not command:
        exe_names = ["sau.exe", "sau.cmd", "sau.bat", "sau"] if os.name == "nt" else ["sau"]
        for folder in (root / "runtime" / "python" / "Scripts", root / "runtime" / "python" / "bin", root / "runtime" / "sau"):
            for name in exe_names:
                candidate = folder / name
                if candidate.is_file():
                    command = [str(candidate)]
                    source = "bundled"
                    break
            if command:
                break
        if not command:
            found = shutil.which("sau")
            if found:
                command = [found]
                source = "PATH"

    raw_workdir = settings.get("sau_dir") or os.environ.get("MIXFLEET_SAU_DIR", "")
    workdir = Path(raw_workdir).expanduser() if raw_workdir else None
    if workdir is not None and not workdir.is_dir():
        workdir = None

    candidates: list[Path] = []

    def add(path: Path | None) -> None:
        if path is None:
            return
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            resolved = path
        if resolved not in candidates:
            candidates.append(resolved)

    env_cookie = os.environ.get("MIXFLEET_SAU_COOKIES_DIR", "")
    setting_cookie = str(settings.get("sau_cookies_dir") or "")
    if env_cookie:
        add(Path(env_cookie))
    if setting_cookie:
        add(Path(setting_cookie))
    if workdir is not None:
        add(workdir / "cookies")
    if command:
        exe = Path(command[0])
        add(exe.parent.parent / "cookies")
        add(exe.parent / "cookies")
        if len(command) >= 2 and command[1].lower().endswith(".py"):
            add(Path(command[1]).parent / "cookies")
    add(root / "runtime" / "python" / "Lib" / "site-packages" / "cookies")
    add(root / "runtime" / "python" / "cookies")
    add(root / "runtime" / "sau" / "cookies")
    add(root / "runtime" / "sau_cookies")

    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    chromium = root / "runtime" / "chromium"
    if chromium.is_dir():
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(chromium))

    return SauRuntime(command=command, cookies_dirs=candidates, workdir=workdir, env=env, source=source)
