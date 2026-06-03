#!/usr/bin/env python3
"""Build the daily Cursor prompt from latest signal data and previous reports."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROMPT_TEMPLATE = ROOT / "prompts" / "daily_report_prompt.md"
SIGNALS_PATH = ROOT / "reports" / "data" / "latest_signals.json"
REPORTS_DIR = ROOT / "reports" / "daily"
OUTPUT_DIR = ROOT / "reports" / "data"
POWER_REPORT_PATH = REPORTS_DIR / "latest_power_sector.md"


def read_text(path: Path, default: str = "") -> str:
    if not path.exists():
        return default
    return path.read_text(encoding="utf-8")


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def previous_reports(limit: int) -> list[tuple[str, str]]:
    reports = sorted(REPORTS_DIR.glob("**/*.md"), reverse=True)
    selected: list[tuple[str, str]] = []
    for path in reports:
        if path.name == "latest.md":
            continue
        selected.append((str(path.relative_to(REPORTS_DIR)), read_text(path)))
        if len(selected) >= limit:
            break
    return selected


def build_prompt(template: str, signals: dict, prev: list[tuple[str, str]], power_report: str) -> str:
    prev_blocks = []
    for name, content in prev:
        prev_blocks.append(f"## {name}\n\n{content.strip()}")
    previous_text = "\n\n---\n\n".join(prev_blocks) if prev_blocks else "无历史报告。"
    power_text = power_report.strip() if power_report.strip() else "今日未生成电力板块专题报告。"
    return f"""{template.strip()}

---

# 本次任务输入

## previous_reports

{previous_text}

## today_signal_json

```json
{json.dumps(signals, ensure_ascii=False, indent=2)}
```

## power_sector_daily_report

{power_text}
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, default=PROMPT_TEMPLATE)
    parser.add_argument("--signals", type=Path, default=SIGNALS_PATH)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--previous", type=int, default=3)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    template = read_text(args.template)
    signals = load_json(args.signals)
    prompt = build_prompt(template, signals, previous_reports(args.previous), read_text(POWER_REPORT_PATH))
    today = signals.get("date") or date.today().isoformat()
    month_dir = args.output_dir / today[:7]
    month_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = month_dir / f"{today}_cursor_prompt.md"
    latest_path = args.output_dir / "latest_cursor_prompt.md"
    prompt_path.write_text(prompt + "\n", encoding="utf-8")
    latest_path.write_text(prompt + "\n", encoding="utf-8")
    print(f"Wrote {prompt_path}")
    print(f"Wrote {latest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
