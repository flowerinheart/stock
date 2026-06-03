#!/usr/bin/env python3
"""Run the daily report prompt with Cursor SDK and save the final report.

If cursor-sdk or CURSOR_API_KEY is unavailable, this script keeps the generated
prompt on disk and exits with a clear message so the workflow can still run.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROMPT_PATH = ROOT / "reports" / "data" / "latest_cursor_prompt.md"
REPORTS_DIR = ROOT / "reports" / "daily"


def ensure_prompt() -> None:
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_cursor_prompt.py")],
        cwd=ROOT,
        check=True,
    )


def run_cursor_sdk(prompt: str, cwd: Path) -> str:
    try:
        from cursor_sdk import Agent, AgentOptions, LocalAgentOptions
    except Exception as exc:  # pragma: no cover - depends on local installation
        raise RuntimeError("cursor-sdk is not installed. Install with: pip install cursor-sdk") from exc

    api_key = os.environ.get("CURSOR_API_KEY")
    if not api_key:
        raise RuntimeError("CURSOR_API_KEY is not set.")

    model = os.environ.get("CURSOR_MODEL", "composer-2.5")
    result = Agent.prompt(
        prompt,
        AgentOptions(
            api_key=api_key,
            model=model,
            local=LocalAgentOptions(cwd=str(cwd)),
        ),
    )
    if result.status == "error":
        raise RuntimeError(f"Cursor run failed: {getattr(result, 'id', 'unknown')}")
    return str(result.result)


def split_report_documents(report: str, today: str) -> dict[str, str]:
    pattern = re.compile(r"^<!--\s*report_file:\s*([^>]+?)\s*-->\s*$", re.MULTILINE)
    matches = list(pattern.finditer(report))
    if not matches:
        return {f"{today}.md": report.rstrip()}

    docs: dict[str, str] = {}
    for idx, match in enumerate(matches):
        raw_name = match.group(1).strip().format(date=today)
        filename = Path(raw_name).name
        if not filename.endswith(".md"):
            filename = f"{filename}.md"
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(report)
        content = report[start:end].strip()
        if content:
            docs[filename] = content
    return docs or {f"{today}.md": report.rstrip()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", type=Path, default=PROMPT_PATH)
    parser.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--build-prompt", action="store_true", help="Build prompt before sending it to Cursor.")
    parser.add_argument("--dry-run", action="store_true", help="Only build/print prompt path; do not call Cursor SDK.")
    args = parser.parse_args()

    if args.build_prompt or not args.prompt.exists():
        ensure_prompt()
    prompt = args.prompt.read_text(encoding="utf-8")
    today = date.today().isoformat()
    month_dir = args.output_dir / today[:7]
    month_dir.mkdir(parents=True, exist_ok=True)
    report_path = month_dir / f"{today}.md"
    latest_path = args.output_dir / "latest.md"

    if args.dry_run:
        print(f"Prompt ready: {args.prompt}")
        print("Dry run: Cursor SDK was not called.")
        return 0

    try:
        report = run_cursor_sdk(prompt, ROOT)
    except Exception as exc:
        print(f"Cursor report was not generated automatically: {exc}", file=sys.stderr)
        print(f"Use this prompt manually in Cursor: {args.prompt}", file=sys.stderr)
        return 2

    docs = split_report_documents(report, today)
    for filename, content in docs.items():
        path = month_dir / filename
        path.write_text(content.rstrip() + "\n", encoding="utf-8")
        print(f"Wrote {path}")

    report_path.write_text(report.rstrip() + "\n", encoding="utf-8")
    latest_path.write_text(report.rstrip() + "\n", encoding="utf-8")
    print(f"Wrote {report_path}")
    print(f"Wrote {latest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
