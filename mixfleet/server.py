"""Local HTTP server: JSON API + static frontend, bound to 127.0.0.1 only."""
from __future__ import annotations

import hmac
import json
import os
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .config import APP_ROOT, get_brand
from .core import AppCore
from .errors import ApiError

STATIC_FILES = {"index.html", "app.js", "styles.css", "favicon.svg"}

# The HTTP API is only for the local UI. Anything else (a remote page, or a
# DNS-rebinding page whose hostname resolves to 127.0.0.1) is rejected.
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

ROUTES: list[tuple[str, re.Pattern[str], str]] = [
    ("GET", re.compile(r"^/api/health$"), "get_health"),
    ("GET", re.compile(r"^/api/overview$"), "get_overview"),
    ("GET", re.compile(r"^/api/about$"), "get_about"),
    ("GET", re.compile(r"^/api/library$"), "get_library"),
    ("GET", re.compile(r"^/api/templates$"), "get_templates"),
    ("POST", re.compile(r"^/api/templates$"), "post_template"),
    ("DELETE", re.compile(r"^/api/templates/(?P<id>[\w-]+)$"), "delete_template"),
    ("GET", re.compile(r"^/api/accounts$"), "get_accounts"),
    ("POST", re.compile(r"^/api/accounts$"), "post_account"),
    ("POST", re.compile(r"^/api/accounts/check$"), "post_check_accounts"),
    ("GET", re.compile(r"^/api/accounts/(?P<id>[\w-]+)/login-qr$"), "get_login_qr"),
    ("POST", re.compile(r"^/api/accounts/(?P<id>[\w-]+)/login$"), "post_login"),
    ("POST", re.compile(r"^/api/accounts/(?P<id>[\w-]+)/login/cancel$"), "post_login_cancel"),
    ("POST", re.compile(r"^/api/accounts/(?P<id>[\w-]+)/check$"), "post_check_account"),
    ("PATCH", re.compile(r"^/api/accounts/(?P<id>[\w-]+)$"), "patch_account"),
    ("DELETE", re.compile(r"^/api/accounts/(?P<id>[\w-]+)$"), "delete_account"),
    ("POST", re.compile(r"^/api/mix/plan$"), "post_mix_plan"),
    ("POST", re.compile(r"^/api/mix/preview$"), "post_mix_preview"),
    ("POST", re.compile(r"^/api/mix/tasks$"), "post_mix_task"),
    ("GET", re.compile(r"^/api/mix/tasks$"), "get_mix_tasks"),
    ("GET", re.compile(r"^/api/mix/tasks/(?P<id>[\w-]+)$"), "get_mix_task"),
    ("POST", re.compile(r"^/api/mix/tasks/(?P<id>[\w-]+)/(?P<action>pause|resume|cancel|retry)$"), "post_mix_action"),
    ("POST", re.compile(r"^/api/mix/tasks/(?P<id>[\w-]+)/open-folder$"), "post_mix_open_folder"),
    ("GET", re.compile(r"^/api/mix/tasks/(?P<id>[\w-]+)/items/(?P<index>\d+)/video$"), "get_mix_video"),
    ("GET", re.compile(r"^/api/previews/(?P<id>[\w-]+)$"), "get_preview"),
    ("GET", re.compile(r"^/api/previews/(?P<id>[\w-]+)/video$"), "get_preview_video"),
    ("POST", re.compile(r"^/api/publish/preflight$"), "post_publish_preflight"),
    ("GET", re.compile(r"^/api/publish/bookings$"), "get_publish_bookings"),
    ("POST", re.compile(r"^/api/publish/tasks$"), "post_publish_tasks"),
    ("GET", re.compile(r"^/api/publish/tasks$"), "get_publish_tasks"),
    ("GET", re.compile(r"^/api/publish/tasks/(?P<id>[\w-]+)$"), "get_publish_task"),
    ("POST", re.compile(r"^/api/publish/tasks/(?P<id>[\w-]+)/decision$"), "post_publish_decision"),
    ("POST", re.compile(r"^/api/publish/tasks/(?P<id>[\w-]+)/(?P<action>pause|resume|cancel|retry)$"), "post_publish_action"),
    ("GET", re.compile(r"^/api/settings$"), "get_settings"),
    ("PUT", re.compile(r"^/api/settings$"), "put_settings"),
    ("POST", re.compile(r"^/api/migration/export$"), "post_migration_export"),
    ("POST", re.compile(r"^/api/migration/import$"), "post_migration_import"),
    ("POST", re.compile(r"^/api/migration/inspect$"), "post_migration_inspect"),
    ("GET", re.compile(r"^/api/fs/dirs$"), "get_fs_dirs"),
    ("POST", re.compile(r"^/api/tools/recheck$"), "post_tools_recheck"),
    ("POST", re.compile(r"^/api/tools/canary$"), "post_tools_canary"),
    ("POST", re.compile(r"^/api/tools/compat-matrix$"), "post_tools_compat_matrix"),
    ("POST", re.compile(r"^/api/shutdown$"), "post_shutdown"),
]


class MixFleetHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        addr: tuple[str, int],
        core: AppCore,
        web_dir: Path,
        shutdown_token: str = "",
        stop_event: threading.Event | None = None,
    ):
        self.core = core
        self.web_dir = Path(web_dir)
        self.shutdown_token = shutdown_token or ""
        self.stop_event = stop_event or threading.Event()
        super().__init__(addr, AppHandler)


class AppHandler(BaseHTTPRequestHandler):
    server_version = "MixFleet/" + __version__
    protocol_version = "HTTP/1.1"

    @property
    def core(self) -> AppCore:
        return self.server.core  # type: ignore[attr-defined]

    @property
    def web_dir(self) -> Path:
        return self.server.web_dir  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    # ------------------------------------------------------------------ response helpers

    def _send_bytes(
        self,
        data: bytes,
        content_type: str,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8", status=status)

    def _read_raw_body(self) -> None:
        """Always consume the request body so keep-alive connections stay in sync."""
        self._raw_body = b""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            self.close_connection = True
            raise ApiError("请求长度无效。") from exc
        if length <= 0:
            return
        if length > 2 * 1024 * 1024:
            self.close_connection = True
            raise ApiError("请求内容过大。", status=413, code="too_large")
        self._raw_body = self.rfile.read(length)

    def _json_body(self) -> Any:
        raw = getattr(self, "_raw_body", b"")
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ApiError("请求内容不是合法的 JSON。") from exc

    def _host_header_ok(self) -> bool:
        """Accept only loopback Host headers with the port this server listens on."""
        raw = (self.headers.get("Host") or "").strip()
        if not raw:
            return False
        if raw.startswith("["):
            end = raw.find("]")
            if end < 0:
                return False
            host, rest = raw[1:end].lower(), raw[end + 1 :]
            if rest and not rest.startswith(":"):
                return False
            port_text = rest[1:]
        else:
            if raw.count(":") > 1:
                return False
            host, _, port_text = raw.partition(":")
            host = host.lower()
        if host not in LOCAL_HOSTS:
            return False
        if port_text:
            if not port_text.isdigit():
                return False
            if int(port_text) != int(self.server.server_address[1]):  # type: ignore[attr-defined]
                return False
        return True

    def _check_local(self) -> None:
        if not self._host_header_ok():
            raise ApiError("仅允许通过本机地址访问该服务。", status=403, code="forbidden_host")
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            try:
                parts = urlsplit(origin)
                host = (parts.hostname or "").lower()
                port = parts.port
            except ValueError:
                parts, host, port = None, "", None
            scheme = parts.scheme.lower() if parts is not None else ""
            if scheme not in ("http", "https") or host not in LOCAL_HOSTS:
                raise ApiError("仅允许本机页面访问该服务。", status=403, code="forbidden")
            default_port = 443 if scheme == "https" else 80
            if (port or default_port) != int(self.server.server_address[1]):  # type: ignore[attr-defined]
                raise ApiError("仅允许本机页面访问该服务。", status=403, code="forbidden")
        if (self.headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
            raise ApiError("仅允许本机页面访问该服务。", status=403, code="forbidden")
        if self.command in ("POST", "PUT", "PATCH"):
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise ApiError("请求格式不正确：需要 application/json。", status=415, code="unsupported_media_type")

    # ------------------------------------------------------------------ dispatch

    def _handle(self, method: str) -> None:
        self._raw_body = None
        try:
            self._check_local()
            if method in ("POST", "PUT", "PATCH"):
                self._read_raw_body()
            path = urlsplit(self.path).path
            if method == "GET" and not path.startswith("/api/"):
                self._serve_static(path)
                return
            for route_method, pattern, handler_name in ROUTES:
                if route_method != method:
                    continue
                match = pattern.match(path)
                if match:
                    getattr(self, handler_name)(match)
                    return
            raise ApiError("接口不存在。", status=404, code="not_found")
        except ApiError as exc:
            if method in ("POST", "PUT", "PATCH") and self._raw_body is None:
                # Rejected before the body was consumed: don't reuse this connection.
                self.close_connection = True
            try:
                self._send_json(exc.to_dict(), status=exc.status)
            except OSError:
                pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            traceback.print_exc()
            try:
                self._send_json(
                    {
                        "error": {
                            "code": "internal_error",
                            "message": "服务端内部错误。",
                            "hint": "请查看运行窗口的报错信息后重试；若持续出现请重启工具。",
                        }
                    },
                    status=500,
                )
            except OSError:
                pass

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    # ------------------------------------------------------------------ static / media

    def _serve_static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            name = "index.html"
        elif path.startswith("/static/"):
            name = path[len("/static/") :]
        elif path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        else:
            raise ApiError("页面不存在。", status=404, code="not_found")
        if name not in STATIC_FILES:
            raise ApiError("页面资源不存在。", status=404, code="not_found")
        file_path = self.web_dir / name
        if not file_path.is_file():
            raise ApiError("前端资源缺失，请确认安装完整。", status=500, code="missing_asset")
        content_type = {
            "index.html": "text/html; charset=utf-8",
            "app.js": "application/javascript; charset=utf-8",
            "styles.css": "text/css; charset=utf-8",
            "favicon.svg": "image/svg+xml",
        }[name]
        self._send_bytes(file_path.read_bytes(), content_type)

    def _serve_media(self, path: Path, content_type: str = "video/mp4") -> None:
        try:
            size = path.stat().st_size
        except OSError:
            raise ApiError("文件已不在磁盘上。", status=404, code="not_found")
        start, end, status = 0, max(0, size - 1), 200
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            match = re.match(r"^bytes=(\d*)-(\d*)$", range_header.strip())
            if match:
                first, second = match.group(1), match.group(2)
                if first:
                    start = int(first)
                    end = int(second) if second else size - 1
                elif second:
                    length = int(second)
                    start = max(0, size - length)
                    end = size - 1
                if start >= size or start > end or size == 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ------------------------------------------------------------------ basic API

    def get_health(self, match: re.Match[str]) -> None:
        self._send_json({"ok": True, "version": __version__, "core": self.core.core_info()})

    def get_overview(self, match: re.Match[str]) -> None:
        self._send_json(self.core.overview())

    def get_about(self, match: re.Match[str]) -> None:
        self._send_json(
            {
                "version": __version__,
                "brand": get_brand(self.core.root),
                "risk_tips": self.core._risk_tips(),
                "licenses": [
                    {"name": "MixFleet", "license": "MIT", "note": "本项目"},
                    {"name": "social-auto-upload", "license": "MIT", "note": "发布底座（sau CLI）"},
                    {"name": "kk-mix", "license": "MIT", "note": "混剪模板思路参考"},
                    {"name": "FFmpeg", "license": "LGPL / GPL", "note": "媒体处理，随包附带时保留其许可声明"},
                ],
                "local_only": True,
            }
        )

    def get_library(self, match: re.Match[str]) -> None:
        self._send_json({"items": self.core.library()})

    # ------------------------------------------------------------------ templates / settings / folders

    def get_templates(self, match: re.Match[str]) -> None:
        self._send_json({"templates": self.core.list_templates()})

    def post_template(self, match: re.Match[str]) -> None:
        self._send_json({"template": self.core.create_template(self._json_body())})

    def delete_template(self, match: re.Match[str]) -> None:
        self.core.delete_template(match.group("id"))
        self._send_json({"deleted": True})

    def get_settings(self, match: re.Match[str]) -> None:
        self._send_json({"settings": self.core.settings.as_dict()})

    def put_settings(self, match: re.Match[str]) -> None:
        self._send_json(self.core.update_settings(self._json_body()))

    # ------------------------------------------------------------------ migration package

    def post_migration_export(self, match: re.Match[str]) -> None:
        body = self._json_body()
        body = body if isinstance(body, dict) else {}
        package_path = body.get("package_path")
        include_media = body.get("include_media", True)
        self._send_json(
            {
                "package": self.core.export_migration_package(
                    package_path if isinstance(package_path, str) and package_path.strip() else None,
                    include_media=bool(include_media) if isinstance(include_media, bool) else True,
                )
            }
        )

    def post_migration_import(self, match: re.Match[str]) -> None:
        body = self._json_body()
        package_path = body.get("package_path") if isinstance(body, dict) else None
        if not isinstance(package_path, str) or not package_path.strip():
            raise ApiError("请提供要导入的迁移包路径（package_path）。")
        dry_run = bool(body.get("dry_run")) if isinstance(body.get("dry_run"), bool) else False
        self._send_json({"import": self.core.import_migration_package(package_path, dry_run=dry_run)})

    def post_migration_inspect(self, match: re.Match[str]) -> None:
        body = self._json_body()
        package_path = body.get("package_path") if isinstance(body, dict) else None
        if not isinstance(package_path, str) or not package_path.strip():
            raise ApiError("请提供要检查的迁移包路径（package_path）。")
        self._send_json({"inspect": self.core.inspect_migration_package(package_path)})

    def _fs_shortcuts(self) -> list[dict[str, str]]:
        shortcuts: list[dict[str, str]] = []

        def add(name: str, path: Any) -> None:
            try:
                p = Path(path)
                if p.exists() and p.is_dir():
                    shortcuts.append({"name": name, "path": str(p)})
            except OSError:
                pass

        add("默认输出目录", self.core.output_root)
        add("数据目录", self.core.data_dir)
        add("程序目录", self.core.root)
        add("用户主目录", Path.home())
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                drive = f"{letter}:\\"
                if os.path.exists(drive):
                    add(f"{letter} 盘", drive)
        return shortcuts

    def get_fs_dirs(self, match: re.Match[str]) -> None:
        query = parse_qs(urlsplit(self.path).query)
        raw = unquote((query.get("path") or [""])[0]).strip().strip('"')
        shortcuts = self._fs_shortcuts()
        if not raw:
            self._send_json({"path": "", "parent": "", "dirs": [], "shortcuts": shortcuts})
            return
        target = Path(raw).expanduser()
        try:
            target = target.resolve()
        except OSError:
            pass
        if not target.exists() or not target.is_dir():
            raise ApiError(f"文件夹不存在：{target}", "请检查路径是否正确，或从快捷入口重新选择。")
        dirs: list[dict[str, str]] = []
        try:
            with os.scandir(target) as entries:
                for entry in entries:
                    try:
                        if entry.name.startswith(".") or entry.name.startswith("$") or not entry.is_dir():
                            continue
                    except OSError:
                        continue
                    dirs.append({"name": entry.name, "path": entry.path})
        except OSError as exc:
            raise ApiError(f"无法读取文件夹：{target}", f"请检查访问权限（{exc}）。") from exc
        dirs.sort(key=lambda d: d["name"].lower())
        parent = str(target.parent) if target.parent != target else ""
        self._send_json({"path": str(target), "parent": parent, "dirs": dirs, "shortcuts": shortcuts})

    # ------------------------------------------------------------------ lifecycle

    def post_shutdown(self, match: re.Match[str]) -> None:
        """Graceful stop for the desktop launcher; disabled unless a per-session token was provided."""
        token = getattr(self.server, "shutdown_token", "") or ""
        supplied = self.headers.get("X-MixFleet-Token") or ""
        if not token or not hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")):
            raise ApiError("接口不存在。", status=404, code="not_found")
        self._send_json({"ok": True, "stopping": True})
        self.server.stop_event.set()  # type: ignore[attr-defined]

    # ------------------------------------------------------------------ accounts

    def get_accounts(self, match: re.Match[str]) -> None:
        self._send_json({"accounts": self.core.list_accounts()})

    def post_account(self, match: re.Match[str]) -> None:
        self._send_json({"account": self.core.add_account(self._json_body())}, status=201)

    def post_check_accounts(self, match: re.Match[str]) -> None:
        body = self._json_body()
        ids = body.get("account_ids") if isinstance(body, dict) else None
        accounts = self.core.start_check(ids if isinstance(ids, list) else None)
        self._send_json({"accounts": accounts})

    def post_check_account(self, match: re.Match[str]) -> None:
        accounts = self.core.start_check([match.group("id")])
        self._send_json({"accounts": accounts})

    def post_tools_recheck(self, match: re.Match[str]) -> None:
        self._send_json(self.core.post_tools_recheck())

    def post_tools_canary(self, match: re.Match[str]) -> None:
        self._send_json(self.core.post_tools_canary())

    def post_tools_compat_matrix(self, match: re.Match[str]) -> None:
        self._send_json(self.core.post_tools_compat_matrix())

    def post_login(self, match: re.Match[str]) -> None:
        self._send_json(self.core.start_login(match.group("id")))

    def post_login_cancel(self, match: re.Match[str]) -> None:
        self._send_json({"account": self.core.cancel_login(match.group("id"))})

    def get_login_qr(self, match: re.Match[str]) -> None:
        path = self.core.login_qr_path(match.group("id"))
        self._send_bytes(path.read_bytes(), "image/png")

    def patch_account(self, match: re.Match[str]) -> None:
        self._send_json({"account": self.core.rename_account(match.group("id"), self._json_body())})

    def delete_account(self, match: re.Match[str]) -> None:
        query = parse_qs(urlsplit(self.path).query)
        flag = (query.get("delete_cookie") or ["0"])[0].lower() in ("1", "true", "yes")
        self._send_json(self.core.delete_account(match.group("id"), delete_cookie=flag))

    # ------------------------------------------------------------------ mix / preview

    def post_mix_plan(self, match: re.Match[str]) -> None:
        self._send_json({"plan": self.core.plan_preview(self._json_body())})

    def post_mix_preview(self, match: re.Match[str]) -> None:
        self._send_json({"preview": self.core.create_preview(self._json_body())}, status=202)

    def post_mix_task(self, match: re.Match[str]) -> None:
        self._send_json({"task": self.core.create_mix_task(self._json_body())}, status=201)

    def get_mix_tasks(self, match: re.Match[str]) -> None:
        self._send_json({"tasks": self.core.list_mix_tasks()})

    def get_mix_task(self, match: re.Match[str]) -> None:
        self._send_json({"task": self.core.get_mix_task(match.group("id"))})

    def post_mix_action(self, match: re.Match[str]) -> None:
        action = match.group("action")
        task_id = match.group("id")
        handlers = {
            "pause": self.core.pause_mix_task,
            "resume": self.core.resume_mix_task,
            "cancel": self.core.cancel_mix_task,
            "retry": self.core.retry_mix_task,
        }
        self._send_json({"task": handlers[action](task_id)})

    def post_mix_open_folder(self, match: re.Match[str]) -> None:
        self._send_json(self.core.open_task_folder(match.group("id")))

    def get_mix_video(self, match: re.Match[str]) -> None:
        path = self.core.mix_item_video_path(match.group("id"), int(match.group("index")))
        self._serve_media(path)

    def get_preview(self, match: re.Match[str]) -> None:
        self._send_json({"preview": self.core.get_preview(match.group("id"))})

    def get_preview_video(self, match: re.Match[str]) -> None:
        path = self.core.preview_video_path(match.group("id"))
        self._serve_media(path)

    # ------------------------------------------------------------------ publish

    def post_publish_preflight(self, match: re.Match[str]) -> None:
        self._send_json(self.core.preflight_publish_targets(self._json_body()))

    def get_publish_bookings(self, match: re.Match[str]) -> None:
        self._send_json({"bookings": self.core.list_publish_bookings()})

    def post_publish_tasks(self, match: re.Match[str]) -> None:
        self._send_json({"tasks": self.core.create_publish_tasks(self._json_body())}, status=201)

    def get_publish_tasks(self, match: re.Match[str]) -> None:
        self._send_json({"tasks": self.core.list_publish_tasks()})

    def get_publish_task(self, match: re.Match[str]) -> None:
        self._send_json({"task": self.core.get_publish_task(match.group("id"))})

    def post_publish_decision(self, match: re.Match[str]) -> None:
        self._send_json({"task": self.core.decide_publish_rate_limit(match.group("id"), self._json_body())})

    def post_publish_action(self, match: re.Match[str]) -> None:
        action = match.group("action")
        task_id = match.group("id")
        handlers = {
            "pause": self.core.pause_publish_task,
            "resume": self.core.resume_publish_task,
            "cancel": self.core.cancel_publish_task,
            "retry": self.core.retry_publish_task,
        }
        self._send_json({"task": handlers[action](task_id)})


def create_server(
    core: AppCore,
    host: str = "127.0.0.1",
    port: int = 8765,
    web_dir: Path | None = None,
    shutdown_token: str = "",
    stop_event: threading.Event | None = None,
) -> MixFleetHTTPServer:
    web = Path(web_dir) if web_dir else (Path(core.root) / "mixfleet" / "web")
    return MixFleetHTTPServer((host, int(port)), core, web, shutdown_token=shutdown_token, stop_event=stop_event)
