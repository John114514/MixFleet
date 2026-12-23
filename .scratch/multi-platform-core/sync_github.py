# -*- coding: utf-8 -*-
"""Publish .scratch/multi-platform-core/issues.json to GitHub Issues.

Usage:
    set GITHUB_TOKEN=...        (or pass --token-file path)
    python sync_github.py [--owner John114514 --repo MixFleet] [--token-file token.txt] [--dry-run]

Creates issues in dependency order, applies labels, and rewrites "Blocked by"
with real issue numbers. State is saved in github-sync-state.json so a rerun
continues from where it stopped. Never commits the token.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "issues.json"
STATE = HERE / "github-sync-state.json"


def load_state() -> dict[str, int]:
    if STATE.is_file():
        return {k: int(v) for k, v in json.loads(STATE.read_text(encoding="utf-8")).items()}
    return {}


def save_state(state: dict[str, int]) -> None:
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def render_body(issue: dict, blocked_by: list[dict], state: dict[str, int]) -> str:
    if blocked_by:
        blockers = "\n".join(
            f"- #{state[b['key']]} {b['title']}" if b["key"] in state else f"- {b['key']} {b['title']}（待创建）"
            for b in blocked_by
        )
    else:
        blockers = "- None (can start immediately)"
    ac = "\n".join(f"- [ ] {a}" for a in issue["acceptance_criteria"])
    return (
        "## What to build\n\n"
        f"{issue['what_to_build']}\n\n"
        "## Acceptance criteria\n\n"
        f"{ac}\n\n"
        "## Blocked by\n\n"
        f"{blockers}\n"
    )


def api(method: str, url: str, token: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "mixfleet-ticket-sync")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"GitHub API {exc.code} on {method} {url}: {body}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", default="John114514")
    ap.add_argument("--repo", default="MixFleet")
    ap.add_argument("--token-file", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    issues = json.loads(DATA.read_text(encoding="utf-8"))
    by_key = {i["key"]: i for i in issues}
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token and args.token_file:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    if not args.dry_run and not token:
        print("ERROR: set GITHUB_TOKEN or pass --token-file", file=sys.stderr)
        return 2

    state = load_state()
    base = f"https://api.github.com/repos/{args.owner}/{args.repo}/issues"
    for issue in issues:
        key = issue["key"]
        blocked = [by_key[b] for b in issue["blocked_by"]]
        body = render_body(issue, blocked, state)
        if key in state:
            print(f"skip {key}: already #{state[key]}")
            continue
        title = f"{key} {issue['title']}"
        if args.dry_run:
            print(f"--- DRY RUN {title} ---\n{body}")
            continue
        created = api("POST", base, token, {"title": title, "body": body, "labels": issue.get("labels", [])})
        state[key] = int(created["number"])
        save_state(state)
        print(f"created {key}: #{state[key]} {created.get('html_url', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
