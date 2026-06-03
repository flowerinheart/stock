#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-/home/haojiema/miniconda3/bin/python}"

cd "${ROOT_DIR}"

if ! "${PYTHON_BIN}" scripts/is_a_share_trading_day.py; then
  echo "Skip daily stock pipeline because today is not an A-share trading day."
  exit 0
fi

"${PYTHON_BIN}" scripts/stock_daily_signals.py --days 430
"${PYTHON_BIN}" scripts/power_sector_daily_report.py
"${PYTHON_BIN}" scripts/build_cursor_prompt.py

if [[ "${RUN_CURSOR_REPORT:-0}" == "1" ]]; then
  "${PYTHON_BIN}" scripts/run_cursor_daily_report.py --build-prompt
fi
