# -*- coding: utf-8 -*-
"""Render docs/architecture/capability-matrix.md from the canonical JSON matrix.

Usage (from repo root):
    python contracts/tools/render_capability_matrix.py          # write the markdown
    python contracts/tools/render_capability_matrix.py --check  # fail if out of date
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SOURCE = ROOT / "contracts" / "capability-matrix.v1.json"
TARGET = ROOT / "docs" / "architecture" / "capability-matrix.md"

LABELS = {
    "yes": "有",
    "partial": "部分",
    "no": "无",
    "restricted": "受限",
}


def render(matrix: dict) -> str:
    lines: list[str] = []
    lines.append("# 双端能力矩阵（v1）")
    lines.append("")
    lines.append("> 本文件由 `contracts/capability-matrix.v1.json` 生成，请改 JSON 后重新运行")
    lines.append("> `python contracts/tools/render_capability_matrix.py`，不要手改本文件。")
    lines.append("")
    lines.append("能力矩阵把「双端全功能」拆成可验收条目：每个能力逐项标注桌面 / Android 的**现状**与**目标**，")
    lines.append("并列出受限原因与验收口径。状态取值：")
    lines.append("")
    for key in ("yes", "partial", "no", "restricted"):
        lines.append(f"- **{LABELS[key]}**（`{key}`）：{matrix['status_legend'][key]}")
    lines.append("")
    lines.append(f"更新日期：{matrix['updated_at']}")
    lines.append("")
    lines.append("## 总览")
    lines.append("")
    lines.append("| # | 能力 | 桌面现状 | 桌面目标 | Android 现状 | Android 目标 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for i, cap in enumerate(matrix["capabilities"], 1):
        cells = [
            f"{LABELS[cap['desktop']['current']['status']]}（`{cap['desktop']['current']['status']}`）",
            f"{LABELS[cap['desktop']['target']['status']]}（`{cap['desktop']['target']['status']}`）",
            f"{LABELS[cap['android']['current']['status']]}（`{cap['android']['current']['status']}`）",
            f"{LABELS[cap['android']['target']['status']]}（`{cap['android']['target']['status']}`）",
        ]
        lines.append(f"| {i} | {cap['name']}（`{cap['id']}`） | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("## 逐项说明")
    lines.append("")
    for i, cap in enumerate(matrix["capabilities"], 1):
        lines.append(f"### {i}. {cap['name']}（`{cap['id']}`）")
        lines.append("")
        for platform, label in (("desktop", "桌面"), ("android", "Android")):
            cur = cap[platform]["current"]
            tgt = cap[platform]["target"]
            lines.append(
                f"- **{label}现状**：{LABELS[cur['status']]}（`{cur['status']}`）— {cur['note']}"
            )
            lines.append(
                f"- **{label}目标**：{LABELS[tgt['status']]}（`{tgt['status']}`）— {tgt['note']}"
            )
        if cap["constraints"]:
            lines.append("- **受限原因 / 约束**：")
            for item in cap["constraints"]:
                lines.append(f"  - `{item['platform']}`：{item['reason']}")
        lines.append(f"- **验收口径**：{cap['acceptance']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render capability matrix markdown from JSON")
    parser.add_argument("--check", action="store_true", help="only verify the markdown is up to date")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    matrix = json.loads(SOURCE.read_text(encoding="utf-8"))
    rendered = render(matrix)
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.is_file() else ""
        if current != rendered:
            print("capability-matrix.md is out of date; run contracts/tools/render_capability_matrix.py")
            return 1
        print("capability-matrix.md is up to date")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(rendered, encoding="utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
