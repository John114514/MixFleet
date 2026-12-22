"""HTTP boundary tests: the local API must only answer loopback browser pages (DNS-rebinding / CSRF)."""
from __future__ import annotations

import json
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from mixfleet.core import AppCore
from mixfleet.server import create_server

TOKEN = "test-session-token"


def raw_request(port: int, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
    """Send an HTTP/1.1 request with full control over Host/Origin (http.client would rewrite Host)."""
    lines = [f"{method} {path} HTTP/1.1"]
    for key, value in headers.items():
        lines.append(f"{key}: {value}")
    lines.append("Connection: close")
    lines.append(f"Content-Length: {len(body)}")
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(payload)
        chunks = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head, _, rest = raw.partition(b"\r\n\r\n")
    head_lines = head.decode("iso-8859-1").split("\r\n")
    status = int(head_lines[0].split(" ", 2)[1])
    response_headers: dict[str, str] = {}
    for line in head_lines[1:]:
        key, _, value = line.partition(":")
        response_headers[key.strip().lower()] = value.strip()
    return status, response_headers, rest


class ServerSecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_sec_"))
        cls.core = AppCore(data_dir=cls.tmp / "data", start_worker=False)
        cls.stop_event = threading.Event()
        cls.server = create_server(cls.core, host="127.0.0.1", port=0, shutdown_token=TOKEN, stop_event=cls.stop_event)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.core.shutdown()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def headers(self, **over):
        base = {"Host": f"127.0.0.1:{self.port}"}
        base.update(over)
        return base

    def body(self, payload: dict | None = None) -> bytes:
        return json.dumps(payload if payload is not None else {}).encode("utf-8")

    # ------------------------------------------------------------------ allowed

    def test_loopback_hosts_can_read_health(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            status, headers, raw = raw_request(self.port, "GET", "/api/health", {"Host": host})
            self.assertEqual(status, 200, host)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(headers.get("x-content-type-options"), "nosniff")

    def test_same_origin_json_put_is_allowed(self):
        status, _, raw = raw_request(
            self.port,
            "PUT",
            "/api/settings",
            self.headers(
                Origin=f"http://127.0.0.1:{self.port}",
                **{"Content-Type": "application/json"},
            ),
            self.body(),
        )
        self.assertEqual(status, 200, raw[:200])
        self.assertIn("settings", json.loads(raw.decode("utf-8")))

    # ------------------------------------------------------------------ DNS rebinding

    def test_dns_rebinding_host_is_rejected(self):
        """A rebinding page reaches 127.0.0.1 but sends its own hostname in Host."""
        for path in ("/api/health", "/api/settings", "/api/fs/dirs?path=C:%5C"):
            status, _, raw = raw_request(self.port, "GET", path, {"Host": f"rebind.evil.example:{self.port}"})
            self.assertEqual(status, 403, path)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "forbidden_host")

    def test_lookalike_and_wrong_port_hosts_are_rejected(self):
        for host in (
            f"127.0.0.1.evil.example:{self.port}",
            f"evil.example@{self.port}",
            "127.0.0.1:1",
            "",
        ):
            status, _, _ = raw_request(self.port, "GET", "/api/health", {"Host": host})
            self.assertEqual(status, 403, host)

    # ------------------------------------------------------------------ cross-origin / CSRF

    def test_cross_origin_json_post_is_rejected(self):
        status, _, raw = raw_request(
            self.port,
            "POST",
            "/api/settings",
            self.headers(Origin="http://evil.example", **{"Content-Type": "application/json"}),
            self.body({"min_interval_minutes": 0}),
        )
        self.assertEqual(status, 403, raw[:200])
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "forbidden")

    def test_cross_origin_origin_on_get_is_rejected(self):
        status, _, raw = raw_request(self.port, "GET", "/api/health", self.headers(Origin="http://evil.example"))
        self.assertEqual(status, 403, raw[:200])

    def test_cross_site_fetch_metadata_is_rejected(self):
        status, _, raw = raw_request(self.port, "GET", "/api/health", self.headers(**{"Sec-Fetch-Site": "cross-site"}))
        self.assertEqual(status, 403, raw[:200])
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "forbidden")

    def test_non_json_post_is_rejected_with_415(self):
        status, _, raw = raw_request(
            self.port,
            "POST",
            "/api/settings",
            self.headers(**{"Content-Type": "application/x-www-form-urlencoded"}),
            b"min_interval_minutes=0",
        )
        self.assertEqual(status, 415, raw[:200])

    # ------------------------------------------------------------------ shutdown endpoint

    def test_shutdown_requires_local_request_and_session_token(self):
        path = "/api/shutdown"
        # Missing / wrong token looks like a missing route.
        for extra in ({}, {"X-MixFleet-Token": "wrong"}):
            status, _, _ = raw_request(
                self.port, "POST", path, self.headers(**{"Content-Type": "application/json"}, **extra), self.body()
            )
            self.assertEqual(status, 404, extra)
        # Valid token but cross-origin is still rejected before the token is checked.
        status, _, _ = raw_request(
            self.port,
            "POST",
            path,
            self.headers(
                Origin="http://evil.example",
                **{"Content-Type": "application/json", "X-MixFleet-Token": TOKEN},
            ),
            self.body(),
        )
        self.assertEqual(status, 403)
        self.assertFalse(self.stop_event.is_set())
        # Valid local request with the per-session token triggers the stop event.
        status, _, raw = raw_request(
            self.port,
            "POST",
            path,
            self.headers(
                Origin=f"http://127.0.0.1:{self.port}",
                **{"Content-Type": "application/json", "X-MixFleet-Token": TOKEN},
            ),
            self.body(),
        )
        self.assertEqual(status, 200, raw[:200])
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        self.assertTrue(self.stop_event.is_set())


class ShutdownDisabledTest(unittest.TestCase):
    def test_shutdown_endpoint_is_disabled_without_token(self):
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_sec2_"))
        core = AppCore(data_dir=tmp / "data", start_worker=False)
        server = create_server(core, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, _, _ = raw_request(
                port,
                "POST",
                "/api/shutdown",
                {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
                b"{}",
            )
            self.assertEqual(status, 404)
        finally:
            server.shutdown()
            server.server_close()
            core.shutdown()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
