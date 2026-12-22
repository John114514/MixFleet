"""MixFleet launcher: python app.py [--port 8765] [--no-browser] [--data-dir PATH]."""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOST = "127.0.0.1"


def ensure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def find_free_port(preferred: int, host: str = HOST) -> int:
    for port in range(int(preferred), int(preferred) + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError("没有可用端口，请用 --port 指定其他端口。")


def bundled_chromium(root: Path) -> Path | None:
    """Locate the Chromium shipped with the portable package, if present."""
    override = os.environ.get("MIXFLEET_BROWSER", "").strip()
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    candidates.extend(
        [
            root / "runtime" / "chromium" / "chrome-win64" / "chrome.exe",
            root / "runtime" / "chromium" / "chrome-win" / "chrome.exe",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def open_ui(url: str, root: Path, data_dir: Path) -> None:
    """Open the local UI: bundled Chromium in app mode for the portable package, else the default browser."""
    exe = bundled_chromium(root)
    if exe is not None:
        profile = data_dir / "chromium-profile"
        try:
            profile.mkdir(parents=True, exist_ok=True)
            kwargs: dict = {}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                [
                    str(exe),
                    "--app=" + url,
                    "--user-data-dir=" + str(profile),
                    "--window-size=1360,920",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-features=Translate",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **kwargs,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8()
    parser = argparse.ArgumentParser(prog="mixfleet", description="MixFleet — 批量混剪 × 多平台多账号发布")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MIXFLEET_PORT", "8765")))
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--data-dir", default="", help="自定义数据目录（默认：程序目录下的 data）")
    parser.add_argument("--version", action="version", version="MixFleet 1.0.0")
    args = parser.parse_args(argv)

    from mixfleet import __version__
    from mixfleet.core import AppCore
    from mixfleet.server import create_server

    core = AppCore(root=ROOT, data_dir=args.data_dir or None)
    port = find_free_port(args.port)
    server = create_server(core, host=HOST, port=port)
    url = f"http://{HOST}:{port}/"
    ov = core.overview()
    ffmpeg_ok = "就绪" if ov["tools"]["ffmpeg"]["ok"] else "未找到"
    sau_ok = "就绪" if ov["tools"]["sau"]["ok"] else "未检测到"
    print("=" * 60)
    print(f"  {ov['brand']['project_name']} {__version__} · {ov['brand']['tagline']}")
    print(f"  本地界面：{url}")
    print(f"  FFmpeg：{ffmpeg_ok}    发布底座 sau：{sau_ok}")
    print(f"  数据目录：{core.data_dir}")
    print("  关闭工具：在本窗口按 Ctrl+C，或直接关闭窗口。")
    print("  素材与登录态只保存在本机，不会上传到任何作者服务器。")
    print("=" * 60)

    thread = threading.Thread(target=server.serve_forever, name="mixfleet-http", daemon=True)
    thread.start()
    if not args.no_browser and not os.environ.get("MIXFLEET_NO_BROWSER"):
        threading.Timer(0.5, lambda: open_ui(url, ROOT, core.data_dir)).start()
    try:
        while thread.is_alive():
            time.sleep(0.4)
    except KeyboardInterrupt:
        print("\n正在关闭……")
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        server.server_close()
        core.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
