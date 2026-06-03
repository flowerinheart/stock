#!/usr/bin/env python3
"""Collect market data and compute daily technical signals for the watchlist."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import akshare as ak
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
REPORT_DATA_DIR = ROOT / "reports" / "data"
DAILY_REPORT_DIR = ROOT / "reports" / "daily"


@dataclass(frozen=True)
class FetchMeta:
    source: str
    api: str
    adjust: str


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def month_dir(base: Path, day: str) -> Path:
    return base / day[:7]


def is_a_share_trading_day(day: date) -> bool:
    calendar = ak.tool_trade_date_hist_sina()
    trade_dates = set(pd.to_datetime(calendar["trade_date"]).dt.date)
    return day in trade_dates


def stock_symbol(code: str) -> str:
    return ("sh" if code.startswith("6") else "sz") + code


def safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x


def normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    rename = {
        "日期": "date",
        "开盘": "open",
        "开盘价": "open",
        "今开": "open",
        "最高": "high",
        "最高价": "high",
        "最低": "low",
        "最低价": "low",
        "收盘": "close",
        "收盘价": "close",
        "最新价": "close",
        "成交量": "volume",
        "成交额": "amount",
        "换手率": "turnover",
    }
    df = df.rename(columns=rename).copy()
    required = ["date", "open", "high", "low", "close"]
    missing = [col for col in required if col not in df.columns]
    if missing:
        raise ValueError(f"missing columns: {missing}")
    df["date"] = pd.to_datetime(df["date"])
    if "amount" not in df.columns:
        df["amount"] = float("nan")
    if "volume" not in df.columns:
        df["volume"] = float("nan")
    for col in ["open", "high", "low", "close", "volume", "amount", "turnover"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)


def fetch_a_stock_history(code: str, start_date: str, end_date: str) -> tuple[pd.DataFrame, FetchMeta]:
    symbol = stock_symbol(code)
    df = ak.stock_zh_a_daily(symbol=symbol, start_date=start_date, end_date=end_date, adjust="qfq")
    return normalize_ohlcv(df), FetchMeta("AKShare/EastMoney", "stock_zh_a_daily", "qfq")


def fetch_a_index_history(symbol: str, start_date: str, end_date: str) -> tuple[pd.DataFrame, FetchMeta]:
    try:
        df = ak.stock_zh_index_daily_em(symbol=symbol)
        api = "stock_zh_index_daily_em"
    except Exception:
        # Sina's index endpoint is often more stable when EastMoney disconnects.
        df = ak.stock_zh_index_daily(symbol=symbol)
        api = "stock_zh_index_daily"
    df = normalize_ohlcv(df)
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    df = df[(df["date"] >= start) & (df["date"] <= end)].reset_index(drop=True)
    return df, FetchMeta("AKShare index data", api, "none")


def fetch_yahoo_history(symbol: str, days: int = 420) -> tuple[pd.DataFrame, FetchMeta]:
    end_ts = int(datetime.now().timestamp())
    start_ts = int((datetime.now() - timedelta(days=days)).timestamp())
    query = urllib.parse.urlencode(
        {
            "period1": start_ts,
            "period2": end_ts,
            "interval": "1d",
            "events": "history",
            "includeAdjustedClose": "true",
        }
    )
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    adj_close = result.get("indicators", {}).get("adjclose", [{}])[0].get("adjclose")
    rows: list[dict[str, Any]] = []
    for i, ts in enumerate(timestamps):
        close = adj_close[i] if adj_close else quote["close"][i]
        rows.append(
            {
                "date": datetime.fromtimestamp(ts).date().isoformat(),
                "open": quote["open"][i],
                "high": quote["high"][i],
                "low": quote["low"][i],
                "close": close,
                "volume": quote["volume"][i],
                "amount": None,
            }
        )
    return normalize_ohlcv(pd.DataFrame(rows)), FetchMeta("Yahoo Finance chart API", "query1.finance.yahoo.com", "adjusted")


def fetch_sina_us_index_history(symbol: str) -> tuple[pd.DataFrame, FetchMeta]:
    df = ak.index_us_stock_sina(symbol=symbol)
    return normalize_ohlcv(df), FetchMeta("AKShare/Sina", "index_us_stock_sina", "none")


def fetch_hk_index_sina_history(symbol: str) -> tuple[pd.DataFrame, FetchMeta]:
    df = ak.stock_hk_index_daily_sina(symbol=symbol)
    return normalize_ohlcv(df), FetchMeta("AKShare/Sina", "stock_hk_index_daily_sina", "none")


def fetch_global_eastmoney_history(symbol: str) -> tuple[pd.DataFrame, FetchMeta]:
    df = ak.index_global_hist_em(symbol=symbol)
    return normalize_ohlcv(df), FetchMeta("AKShare/EastMoney", "index_global_hist_em", "none")


def fetch_sina_global_history(symbol: str) -> tuple[pd.DataFrame, FetchMeta]:
    df = ak.index_global_hist_sina(symbol=symbol)
    return normalize_ohlcv(df), FetchMeta("AKShare/Sina", "index_global_hist_sina", "none")


def fetch_sox_history() -> tuple[pd.DataFrame, FetchMeta]:
    df = ak.macro_global_sox_index()
    out = pd.DataFrame(
        {
            "date": df["日期"],
            "open": df["最新值"],
            "high": df["最新值"],
            "low": df["最新值"],
            "close": df["最新值"],
            "volume": None,
            "amount": None,
        }
    )
    return normalize_ohlcv(out), FetchMeta("AKShare/EastMoney", "macro_global_sox_index", "none")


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


def macd(close: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    dif = ema(close, 12) - ema(close, 26)
    dea = ema(dif, 9)
    hist = (dif - dea) * 2
    return dif, dea, hist


def kdj(df: pd.DataFrame, window: int = 9) -> tuple[pd.Series, pd.Series, pd.Series]:
    low_min = df["low"].rolling(window).min()
    high_max = df["high"].rolling(window).max()
    rsv = (df["close"] - low_min) / (high_max - low_min).replace(0, pd.NA) * 100
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d
    return k, d, j


def enrich_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    close = out["close"]
    for window in [5, 10, 20, 60, 120, 250]:
        out[f"ma{window}"] = close.rolling(window).mean()
    out["rsi14"] = rsi(close, 14)
    dif, dea, hist = macd(close)
    out["macd_dif"] = dif
    out["macd_dea"] = dea
    out["macd_hist"] = hist
    k, d, j = kdj(out)
    out["kdj_k"] = k
    out["kdj_d"] = d
    out["kdj_j"] = j
    out["boll_mid"] = close.rolling(20).mean()
    boll_std = close.rolling(20).std()
    out["boll_upper"] = out["boll_mid"] + 2 * boll_std
    out["boll_lower"] = out["boll_mid"] - 2 * boll_std
    out["amount_ma20"] = out["amount"].rolling(20).mean()
    out["volume_ratio20"] = out["amount"] / out["amount_ma20"]
    out["bias_ma20"] = close / out["ma20"] - 1
    out["bias_ma60"] = close / out["ma60"] - 1
    return out


def resample_period(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    work = df.set_index("date")
    agg = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
        "amount": "sum",
    }
    return work.resample(rule).agg(agg).dropna(subset=["close"]).reset_index()


def last_value(row: pd.Series, key: str) -> float | None:
    return safe_float(row.get(key))


def percentile_rank(values: pd.Series, current: float | None) -> float | None:
    if current is None:
        return None
    clean = pd.to_numeric(values, errors="coerce").dropna()
    if clean.empty:
        return None
    return safe_float((clean <= current).mean())


def window_percentile(df: pd.DataFrame, value_col: str, years: int) -> float | None:
    if df.empty or value_col not in df.columns:
        return None
    last_date = pd.to_datetime(df["date"]).max()
    cutoff = last_date - pd.DateOffset(years=years)
    window = df[pd.to_datetime(df["date"]) >= cutoff]
    current = safe_float(window[value_col].iloc[-1]) if not window.empty else None
    return percentile_rank(window[value_col], current)


def period_return(df: pd.DataFrame, days: int) -> float | None:
    if len(df) <= days:
        return None
    close = pd.to_numeric(df["close"], errors="coerce")
    last = safe_float(close.iloc[-1])
    prev = safe_float(close.iloc[-days - 1])
    if last is None or prev in (None, 0):
        return None
    return last / prev - 1


def period_amplitude(df: pd.DataFrame, days: int) -> float | None:
    if df.empty:
        return None
    window = df.tail(days)
    high = safe_float(pd.to_numeric(window["high"], errors="coerce").max())
    low = safe_float(pd.to_numeric(window["low"], errors="coerce").min())
    if high is None or low in (None, 0):
        return None
    return high / low - 1


def market_history_snapshot(df: pd.DataFrame) -> dict[str, Any]:
    if df.empty:
        return {}
    last = df.iloc[-1]
    return {
        "date": str(pd.to_datetime(last["date"]).date()),
        "close": safe_float(last.get("close")),
        "returns": {
            "1d": period_return(df, 1),
            "3d": period_return(df, 3),
            "1w": period_return(df, 5),
            "20d": period_return(df, 20),
        },
        "amplitude": {
            "1d": period_amplitude(df, 1),
            "3d": period_amplitude(df, 3),
            "1w": period_amplitude(df, 5),
        },
        "price_percentile": {
            "1y": window_percentile(df, "close", 1),
            "3y": window_percentile(df, "close", 3),
            "5y": window_percentile(df, "close", 5),
            "10y": window_percentile(df, "close", 10),
        },
        "amount": safe_float(last.get("amount")),
    }


def technical_snapshot(df: pd.DataFrame, rules: dict[str, Any]) -> dict[str, Any]:
    if len(df) < 80:
        raise ValueError("history is too short for technical analysis")
    daily = enrich_indicators(df)
    weekly = enrich_indicators(resample_period(df, "W-FRI"))
    monthly = enrich_indicators(resample_period(df, "ME"))
    last = daily.iloc[-1]
    prev = daily.iloc[-2]
    close = last_value(last, "close")
    ma5 = last_value(last, "ma5")
    ma10 = last_value(last, "ma10")
    ma20 = last_value(last, "ma20")
    ma60 = last_value(last, "ma60")
    rsi14 = last_value(last, "rsi14")
    kdj_j = last_value(last, "kdj_j")
    macd_hist = last_value(last, "macd_hist")
    prev_macd_hist = last_value(prev, "macd_hist")
    boll_lower = last_value(last, "boll_lower")
    boll_upper = last_value(last, "boll_upper")
    bias_ma20 = last_value(last, "bias_ma20")
    volume_ratio20 = last_value(last, "volume_ratio20")
    thresholds = rules["technical_thresholds"]

    above_ma20 = close is not None and ma20 is not None and close >= ma20
    above_ma60 = close is not None and ma60 is not None and close >= ma60
    oversold = (
        rsi14 is not None
        and rsi14 <= thresholds["watch_oversold_rsi"]
        and (kdj_j is None or kdj_j <= thresholds["kdj_j_oversold"])
    )
    near_boll_lower = (
        close is not None
        and boll_lower is not None
        and close <= boll_lower * (1 + thresholds["boll_lower_tolerance"])
    )
    overheated = (
        (rsi14 is not None and rsi14 >= thresholds["overheated_rsi"])
        or (kdj_j is not None and kdj_j >= thresholds["kdj_j_overheated"])
        or (bias_ma20 is not None and bias_ma20 >= thresholds["ma20_positive_bias_overheated"])
    )
    macd_improving = (
        macd_hist is not None
        and prev_macd_hist is not None
        and macd_hist > prev_macd_hist
    )
    right_side = above_ma20 and above_ma60 and ma5 is not None and ma10 is not None and ma5 >= ma10
    pullback_ok = (
        right_side
        and bias_ma20 is not None
        and -0.04 <= bias_ma20 <= 0.08
        and volume_ratio20 is not None
        and volume_ratio20 <= 1.4
    )

    if oversold and macd_improving:
        action = "买入观察"
        reason = "超卖后MACD动能改善"
    elif pullback_ok:
        action = "加仓观察"
        reason = "右侧趋势中回踩未破MA20"
    elif overheated:
        action = "减仓观察"
        reason = "RSI/KDJ/MA20乖离出现过热"
    elif close is not None and ma60 is not None and close < ma60:
        action = "观望/风控"
        reason = "未站稳MA60，右侧结构不足"
    else:
        action = "持有/观望"
        reason = "未触发明确买卖信号"

    return {
        "date": str(last["date"].date()),
        "close": close,
        "returns": {
            "1d": safe_float(daily["close"].pct_change(1).iloc[-1]),
            "3d": safe_float(daily["close"].pct_change(3).iloc[-1]),
            "20d": safe_float(daily["close"].pct_change(20).iloc[-1]),
            "60d": safe_float(daily["close"].pct_change(60).iloc[-1]),
            "120d": safe_float(daily["close"].pct_change(120).iloc[-1]),
        },
        "daily": {
            "ma5": ma5,
            "ma10": ma10,
            "ma20": ma20,
            "ma60": ma60,
            "ma120": last_value(last, "ma120"),
            "rsi14": rsi14,
            "macd_dif": last_value(last, "macd_dif"),
            "macd_dea": last_value(last, "macd_dea"),
            "macd_hist": macd_hist,
            "kdj_k": last_value(last, "kdj_k"),
            "kdj_d": last_value(last, "kdj_d"),
            "kdj_j": kdj_j,
            "boll_upper": boll_upper,
            "boll_mid": last_value(last, "boll_mid"),
            "boll_lower": boll_lower,
            "bias_ma20": bias_ma20,
            "bias_ma60": last_value(last, "bias_ma60"),
            "volume_ratio20": volume_ratio20,
        },
        "weekly": summarize_period(enrich_indicators(weekly)),
        "monthly": summarize_period(enrich_indicators(monthly)),
        "signals": {
            "oversold": oversold,
            "near_boll_lower": near_boll_lower,
            "overheated": overheated,
            "right_side": right_side,
            "pullback_ok": pullback_ok,
            "macd_improving": macd_improving,
            "action": action,
            "reason": reason,
        },
    }


def summarize_period(df: pd.DataFrame) -> dict[str, Any]:
    if df.empty:
        return {}
    row = df.iloc[-1]
    close = last_value(row, "close")
    ma20 = last_value(row, "ma20")
    ma60 = last_value(row, "ma60")
    return {
        "close": close,
        "ma20": ma20,
        "ma60": ma60,
        "rsi14": last_value(row, "rsi14"),
        "macd_hist": last_value(row, "macd_hist"),
        "above_ma20": close is not None and ma20 is not None and close >= ma20,
        "above_ma60": close is not None and ma60 is not None and close >= ma60,
    }


def fetch_recent_news(code: str, days: int = 3, limit: int = 5) -> list[dict[str, Any]]:
    try:
        news = ak.stock_news_em(symbol=code)
    except Exception:
        return []
    if news is None or news.empty:
        return []
    cutoff = datetime.now() - timedelta(days=days)
    rows: list[dict[str, Any]] = []
    for _, item in news.head(30).iterrows():
        title = str(item.get("新闻标题") or item.get("标题") or "")
        url = str(item.get("新闻链接") or item.get("链接") or "")
        raw_time = item.get("发布时间") or item.get("时间")
        parsed = pd.to_datetime(raw_time, errors="coerce")
        if pd.isna(parsed) or parsed.to_pydatetime() < cutoff:
            continue
        rows.append({"time": str(parsed), "title": title, "url": url})
        if len(rows) >= limit:
            break
    return rows


def fetch_macro_news(limit: int = 30) -> dict[str, Any]:
    sources = [
        ("东方财富全球财经快讯", "stock_info_global_em", ak.stock_info_global_em),
        ("富途牛牛快讯", "stock_info_global_futu", ak.stock_info_global_futu),
        ("新浪财经7x24", "stock_info_global_sina", ak.stock_info_global_sina),
    ]
    keywords = {
        "金融": ["美联储", "美债", "利率", "降息", "加息", "美元指数", "汇率", "人民币兑美元", "流动性", "银行", "债务", "通胀", "CPI", "PCE", "失业"],
        "AI": ["AI", "人工智能", "算力", "半导体", "芯片", "英伟达", "台积电", "数据中心"],
        "股市": ["美股", "港股", "A股", "日经", "纳指", "标普", "创业板", "科创板", "指数"],
        "战争/地缘": ["战争", "冲突", "无人机", "导弹", "伊朗", "俄罗斯", "乌克兰", "中东", "制裁"],
    }
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    for source, api_name, getter in sources:
        try:
            df = getter()
        except Exception as exc:
            errors.append(f"{source}: {type(exc).__name__}: {exc}")
            continue
        if df is None or df.empty:
            continue
        for _, row in df.head(limit * 2).iterrows():
            title = str(row.get("标题") or row.get("内容") or "")
            content = str(row.get("摘要") or row.get("内容") or "")
            text = f"{title} {content}"
            matched = [label for label, words in keywords.items() if any(word in text for word in words)]
            if not matched:
                continue
            if title and title not in {item["title"] for item in items}:
                items.append(
                    {
                        "source": source,
                        "api": api_name,
                        "time": str(row.get("发布时间") or row.get("时间") or ""),
                        "category": "、".join(matched),
                        "title": title[:160],
                        "summary": content[:260],
                        "url": str(row.get("链接") or ""),
                    }
                )
            if len([item for item in items if item["source"] == source]) >= max(8, limit // 3):
                break
    items = sorted(items, key=lambda item: item.get("time", ""), reverse=True)
    return {"items": items[:limit], "errors": errors}


def fetch_stock_valuation(code: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source": "AKShare/Baidu 股市通 stock_zh_valuation_baidu",
        "pe_ttm": None,
        "pb": None,
        "pe_ttm_percentile": {"3y": None, "5y": None, "10y": None},
        "pb_percentile": {"3y": None, "5y": None, "10y": None},
        "errors": [],
    }
    for indicator, current_key, pct_key in [
        ("市盈率(TTM)", "pe_ttm", "pe_ttm_percentile"),
        ("市净率", "pb", "pb_percentile"),
    ]:
        try:
            df = ak.stock_zh_valuation_baidu(symbol=code, indicator=indicator, period="近十年")
        except Exception as exc:
            result["errors"].append(f"{indicator}: {type(exc).__name__}: {exc}")
            continue
        if df is None or df.empty or "value" not in df.columns:
            result["errors"].append(f"{indicator}: no data")
            continue
        df = df.rename(columns={"date": "date", "value": "value"}).copy()
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df = df.dropna(subset=["date", "value"]).sort_values("date")
        current = safe_float(df["value"].iloc[-1]) if not df.empty else None
        result[current_key] = current
        for years in [3, 5, 10]:
            result[pct_key][f"{years}y"] = window_percentile(df, "value", years)
    return result


def estimate_buy_zone(technical: dict[str, Any]) -> dict[str, Any]:
    daily = technical.get("daily", {})
    signals = technical.get("signals", {})
    close = safe_float(technical.get("close"))
    ma20 = safe_float(daily.get("ma20"))
    ma60 = safe_float(daily.get("ma60"))
    boll_lower = safe_float(daily.get("boll_lower"))
    action = str(signals.get("action", ""))
    supports = [value for value in [boll_lower, ma20, ma60] if value is not None]
    if close is None or not supports:
        return {"low": None, "high": None, "basis": "技术支撑不足，无法给区间"}
    if action in {"买入观察", "加仓观察"} and ma20 is not None:
        low = min([x for x in [boll_lower, ma20 * 0.97, ma60] if x is not None])
        high = ma20 * 1.02
        basis = "仅限触发信号后分批；参考BOLL下轨、MA20和MA60支撑"
    elif action == "减仓观察":
        anchor = ma60 if ma60 is not None else min(supports)
        low = anchor * 0.98
        high = anchor * 1.03
        basis = "当前偏过热，不建议追高；只在回落到中期支撑并重新转强时观察"
    else:
        anchor = ma20 if ma20 is not None else min(supports)
        low = min([x for x in [boll_lower, anchor * 0.98] if x is not None])
        high = anchor * 1.01
        basis = "观望区间；需放量转强或缩量企稳后才有效"
    return {"low": safe_float(low), "high": safe_float(high), "basis": basis}


def analyze_one_stock(stock: dict[str, Any], rules: dict[str, Any], start_date: str, end_date: str) -> dict[str, Any]:
    history, meta = fetch_a_stock_history(stock["code"], start_date, end_date)
    snapshot = technical_snapshot(history, rules)
    valuation = fetch_stock_valuation(stock["code"])
    return {
        "code": stock["code"],
        "name": stock["name"],
        "sector": stock.get("sector", ""),
        "thesis": stock.get("thesis", ""),
        "fetch_meta": meta.__dict__,
        "technical": snapshot,
        "valuation": valuation,
        "buy_zone": estimate_buy_zone(snapshot),
        "recent_news": fetch_recent_news(stock["code"]),
    }


def analyze_one_index(index: dict[str, Any], rules: dict[str, Any], start_date: str, end_date: str) -> dict[str, Any]:
    history, meta = fetch_a_index_history(index["symbol"], start_date, end_date)
    snapshot = technical_snapshot(history, rules)
    return {
        "code": index["code"],
        "name": index["name"],
        "symbol": index["symbol"],
        "fetch_meta": meta.__dict__,
        "market_snapshot": market_history_snapshot(history),
        "technical": snapshot,
    }


def analyze_global_index(index: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    source_errors: list[str] = []
    if index.get("sina_us_symbol"):
        history, meta = fetch_sina_us_index_history(index["sina_us_symbol"])
        symbol = index["sina_us_symbol"]
    elif index.get("hk_index_symbol"):
        history, meta = fetch_hk_index_sina_history(index["hk_index_symbol"])
        symbol = index["hk_index_symbol"]
    elif index.get("sina_global_symbol"):
        history, meta = fetch_sina_global_history(index["sina_global_symbol"])
        symbol = index["sina_global_symbol"]
    elif index.get("ak_macro") == "macro_global_sox_index":
        history, meta = fetch_sox_history()
        symbol = index.get("yahoo_symbol", index["name"])
    elif index.get("eastmoney_symbol"):
        try:
            history, meta = fetch_global_eastmoney_history(index["eastmoney_symbol"])
            symbol = index["eastmoney_symbol"]
        except Exception as exc:
            if not index.get("yahoo_symbol"):
                raise
            source_errors.append(f"EastMoney {index['eastmoney_symbol']}: {type(exc).__name__}: {exc}")
            history, meta = fetch_yahoo_history(index["yahoo_symbol"])
            symbol = index["yahoo_symbol"]
    else:
        # Last resort only. Yahoo can return 403 in cron/server environments.
        history, meta = fetch_yahoo_history(index["yahoo_symbol"])
        symbol = index["yahoo_symbol"]
    snapshot = technical_snapshot(history, rules)
    return {
        "name": index["name"],
        "symbol": symbol,
        "fetch_meta": meta.__dict__,
        "source_errors": source_errors,
        "market_snapshot": market_history_snapshot(history),
        "valuation": {"price_percentile": "available", "valuation_percentile": "未接入可靠估值历史序列"},
        "technical": snapshot,
    }


def fetch_market_valuations() -> dict[str, Any]:
    result: dict[str, Any] = {"source": "AKShare/乐咕乐股 stock_market_pe_lg", "items": [], "errors": []}
    for name, symbol in [("主板-上证", "上证"), ("主板-深证", "深证"), ("创业板", "创业板"), ("科创板", "科创版")]:
        last_error: Exception | None = None
        if result["items"]:
            time.sleep(1.5)
        try:
            for attempt in range(3):
                try:
                    df = ak.stock_market_pe_lg(symbol=symbol)
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(1)
            else:
                raise last_error or RuntimeError("unknown error")
        except Exception as exc:
            result["errors"].append(f"{name}: {type(exc).__name__}: {exc}")
            continue
        if df is None or df.empty:
            result["errors"].append(f"{name}: no data")
            continue
        df = df.copy()
        pe_col = "市盈率" if "市盈率" in df.columns else "平均市盈率"
        df["date"] = pd.to_datetime(df["日期"], errors="coerce")
        df["pe"] = pd.to_numeric(df[pe_col], errors="coerce")
        df = df.dropna(subset=["date", "pe"]).sort_values("date")
        current_pe = safe_float(df["pe"].iloc[-1]) if not df.empty else None
        result["items"].append(
            {
                "name": name,
                "symbol": symbol,
                "date": str(df["date"].iloc[-1].date()) if not df.empty else None,
                "pe": current_pe,
                "pe_percentile": {
                    "3y": window_percentile(df, "pe", 3),
                    "5y": window_percentile(df, "pe", 5),
                    "10y": window_percentile(df, "pe", 10),
                },
            }
        )
    return result


def load_industry_pe(date_text: str) -> tuple[pd.DataFrame, str, list[str]]:
    errors: list[str] = []
    for offset in range(5):
        query_date = (pd.to_datetime(date_text) - pd.Timedelta(days=offset)).strftime("%Y%m%d")
        try:
            df = ak.stock_industry_pe_ratio_cninfo(date=query_date)
        except Exception as exc:
            errors.append(f"{query_date}: {type(exc).__name__}: {exc}")
            continue
        if df is not None and not df.empty:
            return df, query_date, errors
    return pd.DataFrame(), "", errors


def match_industry_pe(pe_df: pd.DataFrame, names: list[str]) -> dict[str, Any]:
    if pe_df.empty or "行业名称" not in pe_df.columns:
        return {"pe": None, "source_name": None}
    matches = []
    for name in names:
        mask = pe_df["行业名称"].astype(str).str.contains(name[:4], regex=False, na=False)
        matches.extend(pe_df[mask].to_dict("records"))
    if not matches:
        return {"pe": None, "source_name": None}
    row = matches[0]
    return {
        "pe": safe_float(row.get("静态市盈率-加权平均")),
        "source_name": str(row.get("行业名称") or ""),
    }


def sector_action(snapshot: dict[str, Any], net_flow: float | None) -> str:
    ret_1w = safe_float(snapshot.get("returns", {}).get("1w"))
    pct_3y = safe_float(snapshot.get("price_percentile", {}).get("3y"))
    if ret_1w is not None and ret_1w > 0.08 and pct_3y is not None and pct_3y > 0.8:
        return "减仓/不追高"
    if ret_1w is not None and ret_1w < -0.05 and pct_3y is not None and pct_3y < 0.35 and (net_flow is None or net_flow >= 0):
        return "加仓观察"
    if net_flow is not None and net_flow < 0 and ret_1w is not None and ret_1w < 0:
        return "观望/控制仓位"
    return "观望"


def analyze_sector_boards(sector_boards: list[dict[str, Any]], valuation_start_date: str, end_date: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source": "AKShare/同花顺行业指数与资金流",
        "items": [],
        "errors": [],
        "valuation_note": "行业细分估值当前PE来自巨潮行业PE；3/5/10年估值历史分位暂无稳定可验证接口，不能编造。",
    }
    try:
        ths_summary = ak.stock_board_industry_summary_ths()
    except Exception as exc:
        ths_summary = pd.DataFrame()
        result["errors"].append(f"同花顺行业资金概览: {type(exc).__name__}: {exc}")
    pe_df, pe_date, pe_errors = load_industry_pe(end_date)
    result["industry_pe_source"] = {
        "api": "stock_industry_pe_ratio_cninfo",
        "date": pe_date or None,
        "errors": pe_errors,
    }
    for sector in sector_boards:
        name = sector.get("name", "")
        symbols = list(sector.get("ths_symbols", []))
        primary_snapshot: dict[str, Any] = {}
        primary_symbol = None
        symbol_errors: list[str] = []
        sub_rows: list[dict[str, Any]] = []
        for symbol in symbols:
            if not ths_summary.empty and "板块" in ths_summary.columns:
                matched = ths_summary[ths_summary["板块"].astype(str) == symbol]
                if not matched.empty:
                    row = matched.iloc[0]
                    sub_rows.append(
                        {
                            "name": symbol,
                            "pct_change": safe_float(row.get("涨跌幅")),
                            "net_flow": safe_float(row.get("净流入")),
                            "amount": safe_float(row.get("总成交额")),
                            "leading_stock": str(row.get("领涨股") or ""),
                            "leading_stock_pct": safe_float(row.get("领涨股-涨跌幅")),
                            "up_count": safe_float(row.get("上涨家数")),
                            "down_count": safe_float(row.get("下跌家数")),
                        }
                    )
            if primary_snapshot:
                continue
            try:
                hist = ak.stock_board_industry_index_ths(symbol=symbol, start_date=valuation_start_date, end_date=end_date)
                hist = normalize_ohlcv(hist)
            except Exception as exc:
                symbol_errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
                continue
            if len(hist) >= 20:
                primary_snapshot = market_history_snapshot(hist)
                primary_symbol = symbol
        net_flow_values = [safe_float(row.get("net_flow")) for row in sub_rows if safe_float(row.get("net_flow")) is not None]
        net_flow = sum(net_flow_values) if net_flow_values else None
        pe_info = match_industry_pe(pe_df, [name, *symbols])
        result["items"].append(
            {
                "name": name,
                "symbols": symbols,
                "primary_symbol": primary_symbol,
                "market_snapshot": primary_snapshot,
                "sub_boards": sub_rows,
                "net_flow": net_flow,
                "current_pe": pe_info.get("pe"),
                "pe_source_name": pe_info.get("source_name"),
                "valuation_percentile": {"3y": None, "5y": None, "10y": None},
                "valuation_percentile_note": "暂无可靠历史估值序列",
                "action": sector_action(primary_snapshot, net_flow),
                "errors": symbol_errors,
            }
        )
    return result


def write_summary_markdown(payload: dict[str, Any], path: Path) -> None:
    def fmt_num(value: float | None) -> str:
        return "NA" if value is None else f"{value:.2f}"

    def fmt_pct(value: float | None) -> str:
        return "NA" if value is None else f"{value:.2%}"

    def fmt_range(low: float | None, high: float | None) -> str:
        if low is None or high is None:
            return "NA"
        return f"{low:.2f}-{high:.2f}"

    def stock_bucket(item: dict[str, Any]) -> str:
        action = str(item.get("technical", {}).get("signals", {}).get("action", ""))
        if action in {"买入观察", "加仓观察"}:
            return "buy"
        if "减仓" in action or "风控" in action or "清仓" in action:
            return "sell"
        return "watch"

    def stock_row(item: dict[str, Any]) -> str:
        tech = item["technical"]
        daily = tech["daily"]
        signals = tech["signals"]
        valuation = item.get("valuation", {})
        pe_pct = valuation.get("pe_ttm_percentile", {}).get("5y")
        pb_pct = valuation.get("pb_percentile", {}).get("5y")
        zone = item.get("buy_zone", {})
        return (
            f"| {item['name']}({item['code']}) | {item.get('sector', '')} | {signals['action']} | "
            f"{fmt_num(tech.get('close'))} | {fmt_pct(tech['returns'].get('1d'))}/{fmt_pct(tech['returns'].get('3d'))}/{fmt_pct(tech['returns'].get('20d'))} | "
            f"{fmt_num(daily.get('rsi14'))} | {fmt_num(daily.get('macd_hist'))} | {fmt_num(daily.get('kdj_j'))} | "
            f"{fmt_num(daily.get('ma20'))}/{fmt_num(daily.get('ma60'))} | {fmt_num(valuation.get('pe_ttm'))}/{fmt_num(valuation.get('pb'))} | "
            f"{fmt_pct(pe_pct)}/{fmt_pct(pb_pct)} | {fmt_range(zone.get('low'), zone.get('high'))} | "
            f"{zone.get('basis', '')} | {signals['reason']} |"
        )

    lines = [
        f"# A股每日宏观与个股信号表 - {payload['date']}",
        "",
        "该文件由规则脚本生成，用于在没有 Cursor SDK 日报时提供可读表格摘要；最终AI日报仍由 `run_cursor_daily_report.py` 生成。",
        "",
        "数据边界：行业细分估值历史分位缺少稳定可验证接口时会显示 NA；NA 不等于低估或高估。",
        "",
        "## 宏观重要新闻",
        "| 类别 | 时间 | 来源 | 标题 | 摘要 |",
        "|---|---|---|---|---|",
    ]
    news_items = payload.get("macro_news", {}).get("items", [])
    if news_items:
        for item in news_items[:20]:
            lines.append(
                f"| {item.get('category', '')} | {item.get('time', '')} | {item.get('source', '')} | "
                f"{item.get('title', '')} | {item.get('summary', '')} |"
            )
    else:
        lines.append("| NA | NA | NA | 未抓取到可验证宏观快讯 | NA |")

    lines.extend([
        "",
        "## 全球与区域股市状态",
        "| 市场 | 点位 | 1日 | 3日 | 1周 | 1日振幅 | 3日振幅 | 价格分位1/3/5/10年 | 估值分位 | 技术动作 |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|---|",
    ])
    for item in payload["global_indices"]:
        snap = item.get("market_snapshot", {})
        tech = item["technical"]
        signals = tech["signals"]
        lines.append(
            f"| {item['name']} | {fmt_num(snap.get('close'))} | {fmt_pct(snap.get('returns', {}).get('1d'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('3d'))} | {fmt_pct(snap.get('returns', {}).get('1w'))} | "
            f"{fmt_pct(snap.get('amplitude', {}).get('1d'))} | {fmt_pct(snap.get('amplitude', {}).get('3d'))} | "
            f"{fmt_pct(snap.get('price_percentile', {}).get('1y'))}/{fmt_pct(snap.get('price_percentile', {}).get('3y'))}/"
            f"{fmt_pct(snap.get('price_percentile', {}).get('5y'))}/{fmt_pct(snap.get('price_percentile', {}).get('10y'))} | "
            f"未接入可靠估值序列 | {signals['action']}：{signals['reason']} |"
        )
    if not payload["global_indices"]:
        lines.append("| NA | NA | NA | NA | NA | NA | NA | NA | 未获得可用全球指数数据 | NA |")
    lines.extend([
        "",
        "## A股指数与市场估值",
        "| 指数/市场 | 点位/PE | 1日 | 3日 | 1周 | 价格分位1/3/5/10年 | PE分位3/5/10年 | 技术/估值状态 |",
        "|---|---:|---:|---:|---:|---|---|---|",
    ])
    for item in payload["a_share_indices"]:
        snap = item.get("market_snapshot", {})
        tech = item["technical"]
        signals = tech["signals"]
        lines.append(
            f"| {item['name']} | {fmt_num(snap.get('close'))} | {fmt_pct(snap.get('returns', {}).get('1d'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('3d'))} | {fmt_pct(snap.get('returns', {}).get('1w'))} | "
            f"{fmt_pct(snap.get('price_percentile', {}).get('1y'))}/{fmt_pct(snap.get('price_percentile', {}).get('3y'))}/"
            f"{fmt_pct(snap.get('price_percentile', {}).get('5y'))}/{fmt_pct(snap.get('price_percentile', {}).get('10y'))} | "
            f"见下方市场估值 | {signals['action']}：{signals['reason']} |"
        )
    for item in payload.get("market_valuations", {}).get("items", []):
        lines.append(
            f"| {item['name']} | PE {fmt_num(item.get('pe'))} | NA | NA | NA | NA | "
            f"{fmt_pct(item.get('pe_percentile', {}).get('3y'))}/{fmt_pct(item.get('pe_percentile', {}).get('5y'))}/"
            f"{fmt_pct(item.get('pe_percentile', {}).get('10y'))} | 乐咕乐股市场PE |"
        )

    lines.extend([
        "",
        "## A股板块状态与操作建议",
        "| 板块 | 代表THS指数 | 收盘 | 1日 | 3日 | 1周 | 价格分位3/5/10年 | 当前PE | 估值分位3/5/10年 | 资金净流入 | 领涨/分化 | 操作建议 |",
        "|---|---|---:|---:|---:|---:|---|---:|---|---:|---|---|",
    ])
    for item in payload.get("sector_analysis", {}).get("items", []):
        snap = item.get("market_snapshot", {})
        leaders = "；".join(
            [
                f"{row.get('name')}:{row.get('leading_stock')}({fmt_pct((row.get('leading_stock_pct') or 0) / 100)})"
                for row in item.get("sub_boards", [])[:3]
            ]
        )
        lines.append(
            f"| {item.get('name', '')} | {item.get('primary_symbol') or 'NA'} | {fmt_num(snap.get('close'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('1d'))} | {fmt_pct(snap.get('returns', {}).get('3d'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('1w'))} | "
            f"{fmt_pct(snap.get('price_percentile', {}).get('3y'))}/{fmt_pct(snap.get('price_percentile', {}).get('5y'))}/"
            f"{fmt_pct(snap.get('price_percentile', {}).get('10y'))} | {fmt_num(item.get('current_pe'))} | "
            f"NA/NA/NA | {fmt_num(item.get('net_flow'))} | {leaders or 'NA'} | {item.get('action', '观望')} |"
        )

    table_header = [
        "| 股票 | 板块 | 动作 | 收盘 | 1日/3日/20日 | RSI | MACD柱 | KDJ-J | MA20/MA60 | PE/PB | PE/PB五年分位 | 推荐买入区间 | 区间依据 | 信号原因 |",
        "|---|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|---|",
    ]
    buckets = {
        "buy": ("## 买入/加仓观察股票表", []),
        "watch": ("## 观望股票表", []),
        "sell": ("## 减仓/卖出风险股票表", []),
    }
    for stock in payload["stocks"]:
        buckets[stock_bucket(stock)][1].append(stock)
    for _, (title, items) in buckets.items():
        lines.extend(["", title, *table_header])
        if items:
            lines.extend(stock_row(item) for item in items)
        else:
            lines.append("| NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | 今日无此类信号 |")

    lines.extend(["", "## 数据问题"])
    if payload["errors"]:
        for err in payload["errors"]:
            lines.append(f"- {err}")
    else:
        lines.append("- 无关键数据抓取错误。")
    lines.extend(["", "## 板块配置与长期关注逻辑"])
    for sector in payload.get("sectors", []):
        lines.append(f"- {sector.get('name')}: {sector.get('focus')}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watchlist", type=Path, default=CONFIG_DIR / "watchlist.json")
    parser.add_argument("--rules", type=Path, default=CONFIG_DIR / "rules.json")
    parser.add_argument("--output-dir", type=Path, default=REPORT_DATA_DIR)
    parser.add_argument("--daily-dir", type=Path, default=DAILY_REPORT_DIR)
    parser.add_argument("--days", type=int, default=430)
    parser.add_argument("--force", action="store_true", help="Run even when today is not an A-share trading day.")
    args = parser.parse_args()

    watchlist = load_json(args.watchlist)
    rules = load_json(args.rules)
    today = date.today().isoformat()
    if not args.force and not is_a_share_trading_day(date.today()):
        print(f"{today} is not an A-share trading day; skip signal and report generation.")
        return 0

    end_date = date.today().strftime("%Y%m%d")
    start_date = (date.today() - timedelta(days=args.days)).strftime("%Y%m%d")
    valuation_start_date = (date.today() - timedelta(days=3650)).strftime("%Y%m%d")
    data_month_dir = month_dir(args.output_dir, today)
    daily_month_dir = month_dir(args.daily_dir, today)
    data_month_dir.mkdir(parents=True, exist_ok=True)
    daily_month_dir.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "date": today,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "watchlist_path": str(args.watchlist),
        "rules_path": str(args.rules),
        "sectors": watchlist.get("sectors", []),
        "macro_news": {},
        "market_valuations": {},
        "sector_analysis": {},
        "a_share_indices": [],
        "global_indices": [],
        "stocks": [],
        "errors": [],
    }

    macro_news = fetch_macro_news()
    payload["macro_news"] = macro_news
    payload["errors"].extend([f"宏观快讯 {err}" for err in macro_news.get("errors", [])])

    market_valuations = fetch_market_valuations()
    payload["market_valuations"] = market_valuations
    payload["errors"].extend([f"市场估值 {err}" for err in market_valuations.get("errors", [])])

    sector_analysis = analyze_sector_boards(watchlist.get("sector_boards", []), valuation_start_date, end_date)
    payload["sector_analysis"] = sector_analysis
    payload["errors"].extend([f"板块分析 {err}" for err in sector_analysis.get("errors", [])])

    for index in watchlist.get("a_share_indices", []):
        try:
            payload["a_share_indices"].append(analyze_one_index(index, rules, start_date, end_date))
        except Exception as exc:
            payload["errors"].append(f"A股指数 {index.get('name')}: {type(exc).__name__}: {exc}")

    for index in watchlist.get("global_indices", []):
        try:
            payload["global_indices"].append(analyze_global_index(index, rules))
        except Exception as exc:
            payload["errors"].append(f"全球指数 {index.get('name')}: {type(exc).__name__}: {exc}")

    for stock in watchlist.get("stocks", []):
        try:
            payload["stocks"].append(analyze_one_stock(stock, rules, start_date, end_date))
        except Exception as exc:
            payload["errors"].append(f"个股 {stock.get('name')}({stock.get('code')}): {type(exc).__name__}: {exc}")

    json_path = data_month_dir / f"{today}_signals.json"
    latest_json_path = args.output_dir / "latest_signals.json"
    summary_path = daily_month_dir / f"{today}.md"
    latest_summary_path = args.output_dir / "latest_signal_summary.md"
    latest_daily_path = args.daily_dir / "latest.md"
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    json_path.write_text(text + "\n", encoding="utf-8")
    latest_json_path.write_text(text + "\n", encoding="utf-8")
    write_summary_markdown(payload, summary_path)
    latest_summary_path.write_text(summary_path.read_text(encoding="utf-8"), encoding="utf-8")
    latest_daily_path.write_text(summary_path.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"Wrote {json_path}")
    print(f"Wrote {summary_path}")
    if payload["errors"]:
        print("Completed with data warnings:", file=sys.stderr)
        for err in payload["errors"]:
            print(f"- {err}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
