#!/usr/bin/env python3
"""Build a multi-source A-share priority report for a fixed watchlist."""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import akshare as ak
import efinance as ef
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "reports" / "cache" / "a_share_deep_priority"
REPORT_ROOT = ROOT / "reports"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"

WATCHLIST = [
    {"code": "688002", "name": "睿创微纳", "track": "红外探测/军工电子/商业航天", "sector_score": 0.45},
    {"code": "300308", "name": "中际旭创", "track": "AI光模块/CPO", "sector_score": 1.20},
    {"code": "300502", "name": "新易盛", "track": "AI光模块", "sector_score": 1.12},
    {"code": "300476", "name": "胜宏科技", "track": "AI服务器PCB", "sector_score": 0.92},
    {"code": "688668", "name": "鼎通科技", "track": "高速连接器/通信连接器", "sector_score": 0.55},
    {"code": "002138", "name": "顺络电子", "track": "被动元件/电感/AI电源链", "sector_score": 0.30},
    {"code": "300394", "name": "天孚通信", "track": "光器件/光模块上游", "sector_score": 0.98},
    {"code": "600183", "name": "生益科技", "track": "覆铜板/电子材料", "sector_score": 0.82},
    {"code": "002463", "name": "沪电股份", "track": "AI服务器/通信PCB", "sector_score": 0.88},
    {"code": "605117", "name": "德业股份", "track": "逆变器/储能", "sector_score": -0.15},
    {"code": "002028", "name": "思源电气", "track": "电力设备/智能电网", "sector_score": 0.35},
]


def ensure_dirs(day: str) -> tuple[Path, Path, Path]:
    out_dir = REPORT_ROOT / f"a_share_priority_{day.replace('-', '')}"
    chart_dir = out_dir / "charts"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    chart_dir.mkdir(parents=True, exist_ok=True)
    return out_dir, chart_dir, CACHE_DIR


def exchange_prefix(code: str) -> str:
    return "sh" if code.startswith(("6", "9")) else "sz"


def yahoo_symbol(code: str) -> str:
    return f"{code}.SS" if code.startswith("6") else f"{code}.SZ"


def safe_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "").replace("--", "")
        if not value or value.lower() in {"nan", "none", "null", "false"}:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def parse_cn_number(value: Any) -> float | None:
    """Parse Chinese financial strings into CNY units."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return safe_float(value)
    text = str(value).strip().replace(",", "")
    if not text or text in {"--", "False"}:
        return None
    multiplier = 1.0
    if text.endswith("万亿"):
        multiplier = 1e12
        text = text[:-2]
    elif text.endswith("亿"):
        multiplier = 1e8
        text = text[:-1]
    elif text.endswith("万"):
        multiplier = 1e4
        text = text[:-1]
    return safe_float(text) * multiplier if safe_float(text) is not None else None


def parse_pct(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        number = safe_float(value)
        return number * 100 if number is not None and abs(number) <= 5 else number
    text = str(value).strip().replace(",", "")
    if not text or text in {"--", "False"}:
        return None
    if text.endswith("%"):
        return safe_float(text[:-1])
    return safe_float(text)


def sleep_for_limit() -> None:
    time.sleep(random.uniform(2.2, 3.6))


def cache_path(key: str, suffix: str) -> Path:
    safe_key = re.sub(r"[^0-9A-Za-z_.-]+", "_", key)
    return CACHE_DIR / f"{safe_key}.{suffix}"


def cached_dataframe(
    key: str,
    ttl_seconds: int,
    fetch: Callable[[], pd.DataFrame],
    meta: list[dict[str, Any]],
    source: dict[str, Any],
) -> pd.DataFrame:
    path = cache_path(key, "csv")
    if path.exists() and time.time() - path.stat().st_mtime <= ttl_seconds:
        meta.append({**source, "mode": "cache", "path": str(path.relative_to(ROOT))})
        return pd.read_csv(path)
    sleep_for_limit()
    df = fetch()
    df.to_csv(path, index=False)
    meta.append({**source, "mode": "fresh", "path": str(path.relative_to(ROOT))})
    return df


def cached_json(
    key: str,
    ttl_seconds: int,
    fetch: Callable[[], dict[str, Any]],
    meta: list[dict[str, Any]],
    source: dict[str, Any],
) -> dict[str, Any]:
    path = cache_path(key, "json")
    if path.exists() and time.time() - path.stat().st_mtime <= ttl_seconds:
        meta.append({**source, "mode": "cache", "path": str(path.relative_to(ROOT))})
        return json.loads(path.read_text(encoding="utf-8"))
    sleep_for_limit()
    data = fetch()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    meta.append({**source, "mode": "fresh", "path": str(path.relative_to(ROOT))})
    return data


def normalize_hist(df: pd.DataFrame) -> pd.DataFrame:
    rename = {
        "日期": "date",
        "开盘": "open",
        "开盘价": "open",
        "最高": "high",
        "最高价": "high",
        "最低": "low",
        "最低价": "low",
        "收盘": "close",
        "收盘价": "close",
        "成交量": "volume",
        "成交额": "amount",
        "换手率": "turnover_rate",
        "涨跌幅": "pct_chg",
    }
    out = df.rename(columns=rename).copy()
    if "date" not in out.columns and "Date" in out.columns:
        out["date"] = out["Date"]
    for col in ["open", "high", "low", "close", "volume", "amount", "turnover_rate", "pct_chg"]:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    for col in ["volume", "amount", "turnover_rate", "pct_chg"]:
        if col not in out.columns:
            out[col] = math.nan
    return out.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)


def fetch_ak_hist(code: str, start: str, end: str) -> pd.DataFrame:
    return ak.stock_zh_a_hist(symbol=code, period="daily", start_date=start, end_date=end, adjust="qfq")


def fetch_ef_hist(code: str, start: str, end: str) -> pd.DataFrame:
    return ef.stock.get_quote_history(code, beg=start, end=end, klt=101, fqt=1)


def fetch_yahoo_hist(code: str, start: str, end: str) -> pd.DataFrame:
    start_dt = datetime.strptime(start, "%Y%m%d")
    end_dt = datetime.strptime(end, "%Y%m%d") + timedelta(days=1)
    query = urllib.parse.urlencode(
        {
            "period1": int(start_dt.timestamp()),
            "period2": int(end_dt.timestamp()),
            "interval": "1d",
            "events": "history",
            "includeAdjustedClose": "true",
        }
    )
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(code)}?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    adjclose = result.get("indicators", {}).get("adjclose", [{}])[0].get("adjclose")
    rows: list[dict[str, Any]] = []
    for idx, ts in enumerate(timestamps):
        close = adjclose[idx] if adjclose else quote["close"][idx]
        rows.append(
            {
                "date": datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
                "open": quote["open"][idx],
                "high": quote["high"][idx],
                "low": quote["low"][idx],
                "close": close,
                "volume": quote["volume"][idx],
            }
        )
    return pd.DataFrame(rows)


def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def rsi(close: pd.Series, window: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / window, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    return 100 - 100 / (1 + rs)


def enrich_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    close = out["close"]
    for window in [5, 10, 20, 60, 120]:
        out[f"ma{window}"] = close.rolling(window).mean()
    dif = ema(close, 12) - ema(close, 26)
    dea = ema(dif, 9)
    out["macd_dif"] = dif
    out["macd_dea"] = dea
    out["macd_hist"] = (dif - dea) * 2
    out["rsi14"] = rsi(close)
    out["ret_1d_pct"] = close.pct_change(1) * 100
    out["ret_20d_pct"] = close.pct_change(20) * 100
    out["ret_60d_pct"] = close.pct_change(60) * 100
    out["ret_120d_pct"] = close.pct_change(120) * 100
    out["avg_turnover_20d"] = out["turnover_rate"].rolling(20).mean()
    out["volatility_20d_pct"] = close.pct_change().rolling(20).std() * (252**0.5) * 100
    return out


def fetch_finance(code: str, meta: list[dict[str, Any]], failed: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        df = cached_dataframe(
            f"finance_ths_{code}",
            24 * 3600,
            lambda: ak.stock_financial_abstract_ths(symbol=code, indicator="按报告期"),
            meta,
            {"code": code, "api": "ak.stock_financial_abstract_ths", "source": "同花顺财务摘要封装"},
        )
    except Exception as exc:
        failed.append({"code": code, "api": "finance_ths", "error": str(exc)})
        return {}
    if df.empty or "报告期" not in df.columns:
        return {}
    row_df = df[df["报告期"].astype(str).str.startswith("2026-03-31")]
    if row_df.empty:
        row_df = df.sort_values("报告期").tail(1)
    row = row_df.iloc[-1]
    return {
        "financial_report_date": str(row.get("报告期", "")),
        "revenue_billion": none_round(parse_cn_number(row.get("营业总收入")) / 1e9 if parse_cn_number(row.get("营业总收入")) else None, 2),
        "net_profit_billion": none_round(parse_cn_number(row.get("净利润")) / 1e9 if parse_cn_number(row.get("净利润")) else None, 2),
        "revenue_yoy_pct": none_round(parse_pct(row.get("营业总收入同比增长率")), 2),
        "net_profit_yoy_pct": none_round(parse_pct(row.get("净利润同比增长率")), 2),
        "gross_margin_pct": none_round(parse_pct(row.get("销售毛利率")), 2),
        "roe_pct": none_round(parse_pct(row.get("净资产收益率")), 2),
        "debt_ratio_pct": none_round(parse_pct(row.get("资产负债率")), 2),
        "eps": none_round(safe_float(row.get("基本每股收益")), 3),
        "ocf_per_share": none_round(safe_float(row.get("每股经营现金流")), 3),
    }


def fetch_fund_flow(code: str, meta: list[dict[str, Any]], failed: list[dict[str, Any]]) -> dict[str, Any]:
    market = "sh" if code.startswith("6") else "sz"
    try:
        df = cached_dataframe(
            f"fund_flow_{code}",
            15 * 60,
            lambda: ak.stock_individual_fund_flow(stock=code, market=market),
            meta,
            {"code": code, "api": "ak.stock_individual_fund_flow", "source": "东方财富资金流估算"},
        )
    except Exception as exc:
        failed.append({"code": code, "api": "fund_flow", "error": str(exc)})
        return {}
    if df.empty:
        return {}
    rename = {
        "日期": "date",
        "主力净流入-净额": "main_net",
        "主力净流入-净占比": "main_net_pct",
        "超大单净流入-净额": "super_net",
        "大单净流入-净额": "large_net",
        "中单净流入-净额": "medium_net",
        "小单净流入-净额": "small_net",
    }
    work = df.rename(columns=rename)
    for col in ["main_net", "main_net_pct", "super_net", "large_net"]:
        if col in work.columns:
            work[col] = pd.to_numeric(work[col], errors="coerce")
    last = work.iloc[-1]
    return {
        "fund_date": str(last.get("date", "")),
        "main_net_million_1d": none_round(safe_float(last.get("main_net")) / 1e6 if safe_float(last.get("main_net")) is not None else None, 2),
        "main_net_pct_1d": none_round(safe_float(last.get("main_net_pct")), 2),
        "main_net_million_5d": none_round(work["main_net"].tail(5).sum() / 1e6 if "main_net" in work.columns else None, 2),
        "main_net_million_10d": none_round(work["main_net"].tail(10).sum() / 1e6 if "main_net" in work.columns else None, 2),
    }


def none_round(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return round(value, digits)


def pick_history(
    code: str,
    start: str,
    end: str,
    meta: list[dict[str, Any]],
    failed: list[dict[str, Any]],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    frames: dict[str, pd.DataFrame] = {}
    for name, func, ttl, source in [
        ("ak", fetch_ak_hist, 15 * 60, "东方财富/AKShare"),
        ("ef", fetch_ef_hist, 15 * 60, "东方财富/efinance"),
        ("yahoo", fetch_yahoo_hist, 15 * 60, "Yahoo Finance chart API"),
    ]:
        try:
            raw = cached_dataframe(
                f"hist_{name}_{code}_{start}_{end}",
                ttl,
                lambda func=func: func(code, start, end),
                meta,
                {"code": code, "api": f"{name}_history", "source": source, "adjust": "qfq_or_adjusted"},
            )
            norm = normalize_hist(raw)
            if not norm.empty:
                frames[name] = norm
        except Exception as exc:
            failed.append({"code": code, "api": f"{name}_history", "error": str(exc)})
    if "ak" in frames:
        preferred = frames["ak"]
    elif "ef" in frames:
        preferred = frames["ef"]
    elif "yahoo" in frames:
        preferred = frames["yahoo"]
    else:
        preferred = pd.DataFrame()
    check = {"hist_sources_ok": ",".join(frames.keys())}
    if "ak" in frames and "ef" in frames:
        ak_last = safe_float(frames["ak"]["close"].iloc[-1])
        ef_last = safe_float(frames["ef"]["close"].iloc[-1])
        check["ak_ef_close_diff_pct"] = none_round((ak_last / ef_last - 1) * 100 if ak_last and ef_last else None, 3)
    if "yahoo" in frames and not preferred.empty:
        yh_last = safe_float(frames["yahoo"]["close"].iloc[-1])
        pref_last = safe_float(preferred["close"].iloc[-1])
        check["preferred_yahoo_close_diff_pct"] = none_round((pref_last / yh_last - 1) * 100 if yh_last and pref_last else None, 3)
    return preferred, check


def latest_spot(meta: list[dict[str, Any]], failed: list[dict[str, Any]]) -> pd.DataFrame:
    try:
        return cached_dataframe(
            "stock_zh_a_spot_em_all",
            10 * 60,
            ak.stock_zh_a_spot_em,
            meta,
            {"api": "ak.stock_zh_a_spot_em", "source": "东方财富全市场实时行情"},
        )
    except Exception as exc:
        failed.append({"api": "spot", "error": str(exc)})
        return pd.DataFrame()


def technical_summary(df: pd.DataFrame) -> dict[str, Any]:
    if df.empty:
        return {}
    work = enrich_indicators(df)
    last = work.iloc[-1]
    prev = work.iloc[-2] if len(work) >= 2 else last
    close = safe_float(last.get("close"))
    ma20 = safe_float(last.get("ma20"))
    ma60 = safe_float(last.get("ma60"))
    ma120 = safe_float(last.get("ma120"))
    high_6m = safe_float(work["high"].max())
    low_6m = safe_float(work["low"].min())
    macd_hist = safe_float(last.get("macd_hist"))
    macd_dea = safe_float(last.get("macd_dea"))
    macd_dif = safe_float(last.get("macd_dif"))
    macd_state = "多头" if macd_dif is not None and macd_dea is not None and macd_dif > macd_dea else "空头"
    if macd_hist is not None and safe_float(prev.get("macd_hist")) is not None and macd_hist > safe_float(prev.get("macd_hist")):
        macd_state += "/改善"
    return {
        "latest_date": str(pd.to_datetime(last["date"]).date()),
        "close": none_round(close, 2),
        "pct_chg": none_round(safe_float(last.get("pct_chg")), 2),
        "turnover_rate": none_round(safe_float(last.get("turnover_rate")), 2),
        "amount_billion": none_round(safe_float(last.get("amount")) / 1e9 if safe_float(last.get("amount")) is not None else None, 2),
        "ret_20d_pct": none_round(safe_float(last.get("ret_20d_pct")), 2),
        "ret_60d_pct": none_round(safe_float(last.get("ret_60d_pct")), 2),
        "ret_120d_pct": none_round(safe_float(last.get("ret_120d_pct")), 2),
        "ma20": none_round(ma20, 2),
        "ma60": none_round(ma60, 2),
        "ma120": none_round(ma120, 2),
        "dist_ma20_pct": none_round((close / ma20 - 1) * 100 if close and ma20 else None, 2),
        "dist_ma60_pct": none_round((close / ma60 - 1) * 100 if close and ma60 else None, 2),
        "macd_dif": none_round(macd_dif, 3),
        "macd_dea": none_round(macd_dea, 3),
        "macd_hist": none_round(macd_hist, 3),
        "macd_state": macd_state,
        "rsi14": none_round(safe_float(last.get("rsi14")), 2),
        "avg_turnover_20d": none_round(safe_float(last.get("avg_turnover_20d")), 2),
        "volatility_20d_pct": none_round(safe_float(last.get("volatility_20d_pct")), 2),
        "sixm_high": none_round(high_6m, 2),
        "sixm_low": none_round(low_6m, 2),
        "drawdown_from_6m_high_pct": none_round((close / high_6m - 1) * 100 if close and high_6m else None, 2),
        "hist_rows": len(work),
    }


def score_row(row: dict[str, Any]) -> dict[str, Any]:
    ret60 = row.get("ret_60d_pct") or 0
    dist20 = row.get("dist_ma20_pct") or 0
    dist60 = row.get("dist_ma60_pct") or 0
    macd_hist = row.get("macd_hist") or 0
    rsi14 = row.get("rsi14") or 50
    revenue_yoy = row.get("revenue_yoy_pct") or 0
    profit_yoy = row.get("net_profit_yoy_pct") or 0
    roe = row.get("roe_pct") or 0
    debt = row.get("debt_ratio_pct") or 45
    pe = row.get("pe_dynamic")
    flow5 = row.get("main_net_million_5d") or 0
    turnover = row.get("turnover_rate") or 0
    drawdown = abs(row.get("drawdown_from_6m_high_pct") or 0)
    volatility = row.get("volatility_20d_pct") or 50

    trend = 0.0
    trend += min(max(ret60 / 40, -1), 1) * 0.35
    trend += 0.22 if dist60 > 0 else -0.22
    trend += 0.18 if dist20 > -4 else -0.12
    trend += 0.15 if macd_hist > 0 else -0.10
    trend -= 0.20 if dist20 > 18 or rsi14 > 78 else 0.0

    fundamental = 0.0
    fundamental += min(max(revenue_yoy / 80, -1), 1) * 0.28
    fundamental += min(max(profit_yoy / 120, -1), 1) * 0.34
    fundamental += min(max(roe / 12, -1), 1) * 0.20
    fundamental -= 0.12 if debt > 60 else 0.0

    flow = min(max(flow5 / 800, -1), 1) * 0.12
    if turnover > 12:
        flow -= 0.08

    valuation_risk = 0.0
    if pe is not None:
        valuation_risk += 0.10 if pe < 35 else (-0.10 if pe > 80 else 0.0)
    valuation_risk -= min(drawdown / 100, 0.18)
    valuation_risk -= 0.12 if volatility > 90 else 0.0

    sector = row.get("sector_score") or 0
    total = 0.32 * trend + 0.32 * fundamental + 0.13 * flow + 0.13 * valuation_risk + 0.10 * sector
    return {
        "score_trend": none_round(trend, 3),
        "score_fundamental": none_round(fundamental, 3),
        "score_flow": none_round(flow, 3),
        "score_valuation_risk": none_round(valuation_risk, 3),
        "priority_score": none_round(total, 3),
    }


def entry_zone(row: dict[str, Any]) -> str:
    close = row.get("close")
    ma20 = row.get("ma20")
    ma60 = row.get("ma60")
    if close is None or ma20 is None or ma60 is None:
        return "数据不足"
    dist20 = row.get("dist_ma20_pct") or 0
    volatility = row.get("volatility_20d_pct") or 55
    pullback = min(max(volatility / 100, 0.07), 0.18)
    if dist20 > 16:
        low = max(ma60 * 0.98, close * (1 - pullback * 1.25))
        high = min(ma20 * 1.04, close * 0.96)
    elif close >= ma20 >= ma60:
        low = max(ma60 * 0.99, ma20 * 0.98)
        high = min(close * 1.01, ma20 * 1.04)
    elif close >= ma60:
        low = ma60 * 0.98
        high = ma20 * 1.03 if ma20 else close * 0.98
    else:
        low = close * 0.92
        high = ma60 * 0.99
    if high < low:
        low, high = min(low, high), max(low, high)
    return f"{low:.2f}-{high:.2f}"


def svg_escape(text: Any) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def make_svg_chart(df: pd.DataFrame, name: str, code: str, path: Path) -> None:
    if df.empty:
        return
    work = enrich_indicators(df).tail(130).reset_index(drop=True)
    width, height = 960, 520
    ml, mr, mt, mb = 64, 32, 42, 78
    price_h = 310
    vol_h = 80
    chart_w = width - ml - mr
    price_min = float(work["low"].min())
    price_max = float(work["high"].max())
    pad = (price_max - price_min) * 0.08 or 1
    price_min -= pad
    price_max += pad
    amount_max = float(work["amount"].fillna(0).max() or work["volume"].fillna(0).max() or 1)

    def x_pos(i: int) -> float:
        return ml + (i + 0.5) * chart_w / max(len(work), 1)

    def y_price(v: float) -> float:
        return mt + (price_max - v) / (price_max - price_min) * price_h

    def y_vol(v: float) -> float:
        base = mt + price_h + 38 + vol_h
        return base - v / amount_max * vol_h

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{ml}" y="26" font-size="18" font-family="sans-serif">{svg_escape(code)} {svg_escape(name)} 半年日K(qfq)</text>',
        f'<rect x="{ml}" y="{mt}" width="{chart_w}" height="{price_h}" fill="#fbfbfb" stroke="#ddd"/>',
    ]
    for t in range(5):
        price = price_min + (price_max - price_min) * t / 4
        y = y_price(price)
        lines.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml+chart_w}" y2="{y:.1f}" stroke="#eee"/>')
        lines.append(f'<text x="8" y="{y+4:.1f}" font-size="11" fill="#666">{price:.2f}</text>')

    candle_w = max(2.0, chart_w / max(len(work), 1) * 0.56)
    for i, row in work.iterrows():
        x = x_pos(i)
        op, hi, lo, cl = (float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]))
        color = "#d62728" if cl >= op else "#2ca02c"
        y_hi, y_lo = y_price(hi), y_price(lo)
        y_op, y_cl = y_price(op), y_price(cl)
        top = min(y_op, y_cl)
        body_h = max(abs(y_cl - y_op), 1)
        lines.append(f'<line x1="{x:.1f}" y1="{y_hi:.1f}" x2="{x:.1f}" y2="{y_lo:.1f}" stroke="{color}" stroke-width="1"/>')
        lines.append(f'<rect x="{x-candle_w/2:.1f}" y="{top:.1f}" width="{candle_w:.1f}" height="{body_h:.1f}" fill="{color}" opacity="0.78"/>')
        amount = safe_float(row.get("amount")) or safe_float(row.get("volume")) or 0
        vol_top = y_vol(amount)
        lines.append(
            f'<rect x="{x-candle_w/2:.1f}" y="{vol_top:.1f}" width="{candle_w:.1f}" '
            f'height="{mt+price_h+38+vol_h-vol_top:.1f}" fill="{color}" opacity="0.28"/>'
        )

    for ma_name, color in [("ma20", "#1f77b4"), ("ma60", "#ff7f0e"), ("ma120", "#9467bd")]:
        pts = []
        for i, row in work.iterrows():
            val = safe_float(row.get(ma_name))
            if val is not None:
                pts.append(f"{x_pos(i):.1f},{y_price(val):.1f}")
        if pts:
            lines.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" stroke-width="1.6"/>')
            lines.append(f'<text x="{ml+chart_w-92}" y="{mt+16+18*len(lines)%54}" font-size="11" fill="{color}">{ma_name.upper()}</text>')

    latest = work.iloc[-1]
    caption = (
        f"close {latest['close']:.2f} | MA20 {safe_float(latest.get('ma20')) or 0:.2f} | "
        f"MACD hist {safe_float(latest.get('macd_hist')) or 0:.2f} | RSI {safe_float(latest.get('rsi14')) or 0:.1f}"
    )
    lines.append(f'<text x="{ml}" y="{height-24}" font-size="12" fill="#444">{svg_escape(caption)}</text>')
    lines.append("</svg>")
    path.write_text("\n".join(lines), encoding="utf-8")


def market_notes(track: str) -> str:
    if "光模块" in track or "光器件" in track:
        return "800G/1.6T、CPO 与海外 AI CAPEX 仍是高景气，但拥挤度和估值压缩是主要风险。"
    if "PCB" in track or "覆铜板" in track:
        return "AI服务器、交换机和高多层板升级拉动需求，材料/良率/客户认证决定利润弹性。"
    if "电力" in track or "智能电网" in track:
        return "电网投资、特高压和新能源消纳提供较稳定景气，弹性弱于AI链但确定性更好。"
    if "逆变器" in track or "储能" in track:
        return "储能与海外逆变器需求有修复可能，但价格、库存、贸易政策和现金流仍需复核。"
    if "红外" in track:
        return "军工电子、商业航天、低空与红外感知提供中期弹性，订单节奏和费用投入影响利润兑现。"
    if "连接器" in track:
        return "高速连接器受益通信和AI互连升级，小市值弹性伴随客户集中与流动性风险。"
    return "电子周期复苏与AI终端/电源链扩散是主要假设，需用订单和利润率验证。"


def build_report(summary: pd.DataFrame, out_dir: Path, meta: list[dict[str, Any]], failed: list[dict[str, Any]], start: str, end: str) -> str:
    display_cols = [
        "priority_rank",
        "code",
        "name",
        "track",
        "latest_date",
        "close",
        "suggested_entry_zone",
        "priority_score",
        "macd_state",
        "ret_20d_pct",
        "ret_60d_pct",
        "turnover_rate",
        "avg_turnover_20d",
        "main_net_million_5d",
        "revenue_yoy_pct",
        "net_profit_yoy_pct",
        "gross_margin_pct",
        "roe_pct",
        "pe_dynamic",
        "drawdown_from_6m_high_pct",
        "chart_path",
    ]
    lines = [
        "# A股科技/电力设备观察池优先级报告",
        "",
        f"- 抓取时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 区间: {start}-{end}",
        "- 复权: A股历史行情优先前复权(qfq)；Yahoo 为 adjusted close，仅用于价格交叉验证。",
        "- 数据源: AKShare、efinance、Yahoo Finance；财务为 AKShare 同花顺财务摘要封装；资金流为东方财富估算口径。",
        "- 投资假设: 1-3 个月技术交易 + 6-12 个月基本面跟踪，风险偏好按均衡偏积极处理。",
        "",
        "## 核心排序",
        "",
        summary[display_cols].to_markdown(index=False),
        "",
        "## 逐只结论",
        "",
    ]
    for _, row in summary.sort_values("priority_rank").iterrows():
        rank = int(row["priority_rank"])
        lines.extend(
            [
                f"### {rank}. {row['name']}({row['code']})",
                f"- 赛道: {row['track']}。{market_notes(str(row['track']))}",
                (
                    f"- 技术面: 收盘 {row.get('close')}，20/60日涨跌 {row.get('ret_20d_pct')}%/"
                    f"{row.get('ret_60d_pct')}%，MACD {row.get('macd_state')}，距MA20 {row.get('dist_ma20_pct')}%，"
                    f"距6个月高点 {row.get('drawdown_from_6m_high_pct')}%。"
                ),
                (
                    f"- 基本面: 2026Q1 收入同比 {row.get('revenue_yoy_pct')}%，净利同比 {row.get('net_profit_yoy_pct')}%，"
                    f"毛利率 {row.get('gross_margin_pct')}%，ROE {row.get('roe_pct')}%，资产负债率 {row.get('debt_ratio_pct')}%。"
                ),
                (
                    f"- 资金/交易: 当日换手 {row.get('turnover_rate')}%，20日均换手 {row.get('avg_turnover_20d')}%，"
                    f"5日主力净流入 {row.get('main_net_million_5d')} 百万元。"
                ),
                f"- 配置区间: {row.get('suggested_entry_zone')}；失效条件: 有效跌破MA60且MACD柱连续走弱，或下季收入/利润增速显著低于本赛道逻辑。",
                "",
            ]
        )
    lines.extend(
        [
            "## 数据可靠性与失败项",
            "",
            "- 高可信: 日K价格、成交额、技术指标、2026Q1 已披露财务摘要。",
            "- 需交叉验证: 东方财富资金流、实时估值字段、Yahoo 与前复权口径之间的价格差。",
            "- 不用于强结论: 单日主力资金流和概念标签。",
            "",
            f"- 成功数据源记录数: {len(meta)}",
            f"- 失败调用数: {len(failed)}",
            "",
            "```json",
            json.dumps(failed, ensure_ascii=False, indent=2)[:8000],
            "```",
            "",
            "风险揭示: 本报告是研究和风控框架，不构成收益承诺或无条件买卖指令。A股科技股结论高度依赖披露、流动性和风险偏好，需在每次财报和大幅波动后复核。",
        ]
    )
    report = "\n".join(lines)
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--end", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--days", type=int, default=185)
    args = parser.parse_args()
    end_dt = datetime.strptime(args.end, "%Y%m%d")
    start = (end_dt - timedelta(days=args.days)).strftime("%Y%m%d")
    end = args.end
    day = datetime.now().strftime("%Y-%m-%d")
    out_dir, chart_dir, _ = ensure_dirs(day)
    meta: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    spot = latest_spot(meta, failed)
    rows: list[dict[str, Any]] = []
    klines: list[pd.DataFrame] = []

    for item in WATCHLIST:
        code = item["code"]
        name = item["name"]
        hist, check = pick_history(code, start, end, meta, failed)
        tech = technical_summary(hist)
        finance = fetch_finance(code, meta, failed)
        flow = fetch_fund_flow(code, meta, failed)
        if not hist.empty:
            hist_out = hist.copy()
            hist_out["stock_code"] = code
            hist_out["stock_name"] = name
            klines.append(enrich_indicators(hist_out))
            chart_path = chart_dir / f"{code}_{name}.svg"
            make_svg_chart(hist, name, code, chart_path)
            tech["chart_path"] = str(chart_path.relative_to(ROOT))
        spot_row = spot[spot.get("代码", pd.Series(dtype=str)).astype(str) == code] if not spot.empty and "代码" in spot.columns else pd.DataFrame()
        valuation = {}
        if not spot_row.empty:
            sr = spot_row.iloc[0]
            valuation = {
                "spot_latest": safe_float(sr.get("最新价")),
                "pe_dynamic": none_round(safe_float(sr.get("市盈率-动态")), 2),
                "pb": none_round(safe_float(sr.get("市净率")), 2),
                "total_mv_billion": none_round(safe_float(sr.get("总市值")) / 1e9 if safe_float(sr.get("总市值")) is not None else None, 2),
            }
        row = {**item, **tech, **finance, **flow, **valuation, **check}
        row.update(score_row(row))
        row["suggested_entry_zone"] = entry_zone(row)
        rows.append(row)
        print(f"done {code} {name}: sources={check.get('hist_sources_ok', '')} close={row.get('close')}")

    summary = pd.DataFrame(rows).sort_values("priority_score", ascending=False).reset_index(drop=True)
    summary["priority_rank"] = range(1, len(summary) + 1)
    summary.to_csv(out_dir / "summary.csv", index=False)
    if klines:
        pd.concat(klines, ignore_index=True).to_csv(out_dir / "klines_qfq_6m.csv", index=False)
    metadata = {
        "run_ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "start": start,
        "end": end,
        "meta": meta,
        "failed": failed,
    }
    (out_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    build_report(summary, out_dir, meta, failed, start, end)
    print(f"report: {out_dir / 'report.md'}")


if __name__ == "__main__":
    main()
