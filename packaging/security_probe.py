"""Local-API exposure probe (cross-origin fetch + DNS-rebinding) for MixFleet.

Starts app.py from a given root, then sends raw HTTP requests with attacker-controlled
Host / Origin / Content-Type headers. Optionally renders a "rebound" hostname in a real
headless Chrome via --host-resolver-rules to show what a malicious page could read.

Usage:
    python packaging/security_probe.py --root <app root> --python <python exe> --out result.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def raw_request(port: int, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> tuple[int, dict[str, str], str]:
    lines = [f"{method} {path} HTTP/1.1"]
    for k, v in headers.items():
        lines.append(f"{k}: {v}")
    lines += ["Connection: close", f"Content-Length: {len(body)}"]
    data = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(data)
        chunks = []
        while True:
            part = sock.recv(65536)
            if not part:
                break
            chunks.append(part)
    raw = b"".join(chunks)
    head, _, rest = raw.partition(b"\r\n\r\n")
    hl = head.decode("iso-8859-1", "replace").split("\r\n")
    status = int(hl[0].split(" ", 2)[1]) if len(hl[0].split(" ", 2)) > 1 else 0
    rh = {}
    for line in hl[1:]:
        k, _, v = line.partition(":")
        rh[k.strip().lower()] = v.strip()
    return status, rh, rest.decode("utf-8", "replace")


def start_server(py: str, root: Path, port: int, data_dir: Path):
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "MIXFLEET_NO_BROWSER": "1"})
    proc = subprocess.Popen(
        [py, str(root / "app.py"), "--no-browser", "--port", str(port), "--data-dir", str(data_dir)],
        cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    box: dict[str, int] = {}

    def reader():
        assert proc.stdout is not None
        for line in proc.stdout:
            m = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            if m and "port" not in box:
                box["port"] = int(m.group(1))

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline and "port" not in box:
        if proc.poll() is not None:
            break
        time.sleep(0.02)
    if "port" not in box:
        proc.kill()
        raise RuntimeError("server did not start")
    port = box["port"]
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            status, _, _ = raw_request(port, "GET", "/api/health", {"Host": f"127.0.0.1:{port}"})
            if status == 200:
                return proc, port
        except OSError:
            pass
        time.sleep(0.05)
    proc.kill()
    raise RuntimeError("server did not become healthy")


def find_chrome() -> str:
    for p in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(p).is_file():
            return p
    return ""


def browser_rebinding_probe(chrome: str, port: int) -> dict:
    """Real Chromium resolves rebind.evil.example to 127.0.0.1 and fetches the API same-origin."""
    if not chrome:
        return {"available": False}
    profile = Path(tempfile.mkdtemp(prefix="mixfleet_probe_chrome_"))
    cmd = [
        chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run", "--no-proxy-server",
        "--disable-extensions", "--disable-background-networking",
        "--host-resolver-rules=MAP rebind.evil.example 127.0.0.1",
        "--user-data-dir=" + str(profile),
        "--virtual-time-budget=3000", "--dump-dom",
        f"http://rebind.evil.example:{port}/api/settings",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=40).stdout.decode("utf-8", "replace")
        text = re.sub(r"<[^>]+>", "", out)
        text = re.sub(r"\s+", " ", text).strip()
        return {"available": True, "excerpt": text[:260], "leaked_settings": "ffmpeg_path" in text or "login_timeout_seconds" in text}
    except Exception as exc:  # pragma: no cover
        return {"available": True, "error": str(exc)}
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    data_dir = Path(tempfile.mkdtemp(prefix="mixfleet_probe_data_"))
    proc, port = start_server(args.python, root, free_port(), data_dir)
    H = f"127.0.0.1:{port}"
    cases = []

    def run(name: str, method: str, path: str, headers: dict[str, str], body: bytes = b"", expect_blocked: bool = True):
        status, rh, text = raw_request(port, method, path, headers, body)
        blocked = status in (403, 415)
        record = {
            "name": name,
            "method": method,
            "path": path,
            "host": headers.get("Host", ""),
            "origin": headers.get("Origin", ""),
            "status": status,
            "blocked": blocked,
            "body_excerpt": text[:180].replace("\n", " "),
            "access_control_allow_origin": rh.get("access-control-allow-origin", ""),
        }
        cases.append(record)
        return record

    json_headers = {"Content-Type": "application/json"}
    try:
        # 1. control: honest local request
        run("control_health_local_host", "GET", "/api/health", {"Host": H}, expect_blocked=False)
        # 2. DNS rebinding: browser believes it is talking to rebind.evil.example (same-origin GET, no Origin)
        run("dns_rebinding_read_settings", "GET", "/api/settings", {"Host": f"rebind.evil.example:{port}"})
        run("dns_rebinding_read_dirs", "GET", "/api/fs/dirs?path=C:%5C", {"Host": f"rebind.evil.example:{port}"})
        run("dns_rebinding_health", "GET", "/api/health", {"Host": f"rebind.evil.example:{port}"})
        # 3. DNS rebinding + same-origin JSON write (browser sends Origin: http://rebind.evil.example:port)
        run(
            "dns_rebinding_write_settings",
            "PUT",
            "/api/settings",
            {"Host": f"rebind.evil.example:{port}", "Origin": f"http://rebind.evil.example:{port}", **json_headers},
            b'{"min_interval_minutes": 10}',
        )
        # 4. classic cross-origin fetch from http://evil.example to 127.0.0.1
        run("cross_origin_get_with_origin", "GET", "/api/settings", {"Host": H, "Origin": "http://evil.example"})
        run("cross_origin_json_put", "PUT", "/api/settings", {"Host": H, "Origin": "http://evil.example", **json_headers}, b'{"min_interval_minutes": 10}')
        run(
            "simple_form_post_no_preflight",
            "POST",
            "/api/settings",
            {"Host": H, "Origin": "http://evil.example", "Content-Type": "text/plain;charset=UTF-8"},
            b'{"min_interval_minutes": 10}',
        )
        # 5. cross-origin GET that passes Origin check by spoofing loopback (non-browser client only)
        run("spoofed_loopback_origin_with_evil_host", "GET", "/api/settings", {"Host": f"rebind.evil.example:{port}", "Origin": f"http://127.0.0.1:{port}"})
        # 6. control: same-origin JSON PUT from the local UI
        run(
            "control_same_origin_put",
            "PUT",
            "/api/settings",
            {"Host": H, "Origin": f"http://127.0.0.1:{port}", **json_headers},
            b"{}",
            expect_blocked=False,
        )
        browser = browser_rebinding_probe(find_chrome(), port)
    finally:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        shutil.rmtree(data_dir, ignore_errors=True)

    summary = {
        "root": str(root),
        "port": port,
        "cases": cases,
        "browser_dns_rebinding": browser,
        "exposed_cases": [c["name"] for c in cases if not c["blocked"] and not c["name"].startswith("control")],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
