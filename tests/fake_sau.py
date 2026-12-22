"""Recording fake `sau` CLI for tests and offline demos (never touches the network).

Behaviour is driven by a JSON rules file (env FAKE_SAU_RULES) and every invocation
is appended as a JSON line to env FAKE_SAU_LOG.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

QR_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _arg(args: list[str], name: str, default: str = "") -> str:
    if name in args:
        idx = args.index(name)
        if idx + 1 < len(args):
            return args[idx + 1]
    return default


def main() -> int:
    args = sys.argv[1:]
    log_path = os.environ.get("FAKE_SAU_LOG", "")
    if log_path:
        entry = {"argv": args, "time": time.time(), "pid": os.getpid()}
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    rules_path = os.environ.get("FAKE_SAU_RULES", "")
    rules: list[dict] = []
    if rules_path and Path(rules_path).is_file():
        try:
            rules = json.loads(Path(rules_path).read_text(encoding="utf-8")) or []
        except ValueError:
            rules = []
    rule = None
    for item in rules:
        tokens = item.get("match") or []
        if all(any(tok in a for a in args) for tok in tokens):
            rule = item
            break
    if rule is None:
        rule = {}

    cookies = Path(os.environ.get("FAKE_SAU_COOKIES_DIR", "."))
    platform = args[0] if args else ""
    action = args[1] if len(args) > 1 else ""
    account = _arg(args, "--account", "account")

    if rule.get("write_qr"):
        cookies.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        (cookies / f"{platform}_{account}_login_qrcode_{stamp}.png").write_bytes(QR_PNG)
    if rule.get("sleep"):
        time.sleep(float(rule["sleep"]))
    rc = int(rule.get("returncode", 0))
    if action == "login" and rc == 0:
        cookies.mkdir(parents=True, exist_ok=True)
        (cookies / f"{platform}_{account}.json").write_text('{"fake": true}', encoding="utf-8")
    output = rule.get("stdout")
    if output is None:
        output = {"check": "valid", "login": "login ok", "upload-video": "upload submitted"}.get(action, "")
    if output:
        print(output)
    if rule.get("stderr"):
        print(rule["stderr"], file=sys.stderr)
    if rule.get("touch"):
        Path(rule["touch"]).write_text("1", encoding="utf-8")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
