#!/usr/bin/env python3
"""Exit 0 when today is an A-share trading day, otherwise exit 1."""

from __future__ import annotations

import argparse
from datetime import date

import akshare as ak
import pandas as pd


def is_trading_day(day: date) -> bool:
    calendar = ak.tool_trade_date_hist_sina()
    trade_dates = set(pd.to_datetime(calendar["trade_date"]).dt.date)
    return day in trade_dates


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=date.today().isoformat(), help="Date in YYYY-MM-DD format.")
    args = parser.parse_args()
    day = date.fromisoformat(args.date)
    if is_trading_day(day):
        print(f"{day.isoformat()} is an A-share trading day.")
        return 0
    print(f"{day.isoformat()} is not an A-share trading day; skip report generation.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
