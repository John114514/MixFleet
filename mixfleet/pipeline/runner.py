"""Execute a single mix item through FFmpeg with live progress, logs and stop support."""
from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..util import clean_log_line, hidden_process_kwargs
from .builder import RenderError, RenderSpec, build_render_spec
from .probe import MediaProbeError, probe_media


class CancelledError(RuntimeError):
    """Raised when a running job is stopped by the user."""


class RunControl:
    """Thread-safe pause/stop signals plus a registry of running child processes."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    @property
    def pause_requested(self) -> bool:
        return self._pause.is_set()

    def request_pause(self) -> None:
        self._pause.set()

    def clear_pause(self) -> None:
        self._pause.clear()

    def request_stop(self) -> None:
        self._stop.set()
        self._pause.clear()
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            self._terminate(proc)

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)
            stopped = self._stop.is_set()
        if stopped:
            self._terminate(proc)

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass


_PROGRESS_KEYS = (
    "frame=",
    "fps=",
    "stream_0_0_q=",
    "bitrate=",
    "total_size=",
    "out_time_us=",
    "out_time_ms=",
    "out_time=",
    "dup_frames=",
    "drop_frames=",
    "speed=",
    "progress=",
)
_OUT_TIME_US_RE = re.compile(r"^out_time_us=(\d+)$")


def explain_ffmpeg_error(lines: list[str]) -> tuple[str, str]:
    """Map FFmpeg stderr noise to a readable Chinese message + next-step hint."""
    text = "\n".join(lines[-40:])
    lowered = text.lower()
    tail = ""
    for line in reversed(lines):
        if line.strip():
            tail = line.strip()
            break
    if "no such file or directory" in lowered or "error opening input" in lowered:
        return (
            "无法打开素材或字体文件（文件可能被移动或删除）。",
            "请确认素材仍在原文件夹中；如果开启了标题烧录，请检查「设置」里的字体路径。",
        )
    if "unknown filter" in lowered or "no such filter" in lowered or "filter not found" in lowered:
        return (
            "当前 FFmpeg 缺少本次所需的滤镜（转场 / 字幕等）。",
            "请使用绿色包内嵌的 FFmpeg，或在「设置」中改用完整版 FFmpeg。",
        )
    if "font" in lowered and ("drawtext" in lowered or "could not load" in lowered or "cannot" in lowered):
        return (
            "标题文字渲染失败：字体文件无法加载。",
            "请在「设置」里指定可用的 ttf/ttc 字体文件，或关闭标题呈现后重试。",
        )
    if "no space left" in lowered or "cannot allocate memory" in lowered:
        return ("磁盘空间或内存不足。", "请清理磁盘空间或关闭占用内存的程序后重试。")
    if "invalid data found" in lowered or "moov atom not found" in lowered:
        return ("素材文件损坏或格式不受支持。", "请用播放器确认素材能正常播放，必要时重新导出后再试。")
    if "conversion failed" in lowered or "error while opening encoder" in lowered:
        return ("视频编码失败。", "请确认 FFmpeg 完整可用，或降低清晰度后重试。")
    message = f"FFmpeg 处理失败：{tail[:240]}" if tail else "FFmpeg 处理失败（没有返回详细原因）。"
    return (message, "展开日志查看 FFmpeg 输出；确认素材可正常播放后点击「重试失败」。")


def run_ffmpeg(
    spec: RenderSpec,
    control: RunControl,
    on_progress: Callable[[float], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    timeout: float | None = None,
) -> None:
    """Run the FFmpeg process, parsing `-progress pipe:1` output and collecting logs."""
    stderr_lines: list[str] = []

    def log(line: str) -> None:
        cleaned = clean_log_line(line)
        if not cleaned:
            return
        stderr_lines.append(cleaned)
        if len(stderr_lines) > 120:
            del stderr_lines[: len(stderr_lines) - 120]
        if on_log:
            on_log(cleaned)

    try:
        proc = subprocess.Popen(
            spec.args,
            cwd=str(spec.workdir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **hidden_process_kwargs(),
        )
    except FileNotFoundError as exc:
        raise RenderError(
            "未找到 FFmpeg 可执行文件，无法渲染视频。",
            "请在「设置」里填写 ffmpeg.exe 的完整路径，或使用内嵌 FFmpeg 的绿色包。",
        ) from exc
    except OSError as exc:
        raise RenderError(f"无法启动 FFmpeg：{exc}", "请检查 FFmpeg 路径与文件权限。") from exc

    control.register(proc)
    last_progress_at = 0.0
    started = time.monotonic()
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if control.stop_requested:
                break
            if line.startswith(_PROGRESS_KEYS):
                m = _OUT_TIME_US_RE.match(line)
                if m and on_progress and spec.expected_duration > 0:
                    now = time.monotonic()
                    if now - last_progress_at >= 0.2:
                        last_progress_at = now
                        seconds = int(m.group(1)) / 1_000_000.0
                        on_progress(max(0.0, min(0.99, seconds / spec.expected_duration)))
                elif line == "progress=end" and on_progress:
                    on_progress(1.0)
                continue
            log(line)
            if timeout and time.monotonic() - started > timeout:
                control.request_stop()
                break
        try:
            rc = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            control._terminate(proc)
            rc = proc.wait(timeout=5)
    finally:
        control.unregister(proc)
        if proc.stdout:
            try:
                proc.stdout.close()
            except OSError:
                pass

    if control.stop_requested:
        raise CancelledError("已按用户请求停止。")
    if rc != 0:
        message, hint = explain_ffmpeg_error(stderr_lines)
        raise RenderError(message, hint)


def render_item(
    *,
    tools: dict[str, Any],
    cfg: dict[str, Any],
    item: dict[str, Any],
    output_path: str | Path,
    workdir: str | Path,
    control: RunControl,
    probe_cache: dict[str, dict[str, Any]] | None = None,
    on_progress: Callable[[float], None] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Render one output (probe -> build -> ffmpeg -> verify). Always cleans the work dir."""
    ffmpeg = tools.get("ffmpeg")
    ffprobe = tools.get("ffprobe")
    if not ffmpeg:
        raise RenderError("未找到 FFmpeg，无法渲染视频。", "请使用绿色包，或在「设置」里指定 ffmpeg.exe 路径。")
    if not ffprobe:
        raise RenderError("未找到 FFprobe，无法读取素材信息。", "FFprobe 通常与 FFmpeg 在同一目录，请在「设置」里检查。")

    cache = probe_cache if probe_cache is not None else {}
    output_path = Path(output_path)
    workdir = Path(workdir)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workdir.mkdir(parents=True, exist_ok=True)

    try:
        probes: list[dict[str, Any]] = []
        for seg in item["segments"]:
            file_path = str(seg["file"])
            if file_path not in cache:
                cache[file_path] = probe_media(ffprobe, file_path)
            probes.append(cache[file_path])
        if item.get("bgm"):
            bgm_path = str(item["bgm"])
            if bgm_path not in cache:
                cache[bgm_path] = probe_media(ffprobe, bgm_path, require_video=False)
            if not cache[bgm_path].get("has_audio"):
                raise RenderError(f"BGM 文件没有音频轨道：{Path(bgm_path).name}", "请更换为普通的音乐文件（mp3/wav/m4a 等）。")

        spec = build_render_spec(
            ffmpeg_path=ffmpeg,
            output_path=output_path,
            workdir=workdir,
            cfg=cfg,
            item=item,
            probes=probes,
            font_path=tools.get("font"),
        )
        if on_log:
            on_log(f"开始渲染：{item['filename']}（{len(probes)} 段素材，目标 {spec.width}x{spec.height}，预计 {spec.expected_duration:.2f} 秒）")
        run_ffmpeg(spec, control, on_progress=on_progress, on_log=on_log)
        if not output_path.is_file() or output_path.stat().st_size <= 0:
            raise RenderError("FFmpeg 没有产出成片文件。", "请展开日志查看原因后重试。")
        result = probe_media(ffprobe, output_path)
        if on_log:
            on_log(f"渲染完成：{item['filename']}（{result['duration']:.2f} 秒，{result['width']}x{result['height']}）")
        return {
            "duration": round(float(result["duration"]), 3),
            "width": int(result["width"]),
            "height": int(result["height"]),
            "has_audio": bool(result["has_audio"]),
            "size": output_path.stat().st_size,
        }
    except BaseException:
        try:
            if output_path.exists():
                output_path.unlink()
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
