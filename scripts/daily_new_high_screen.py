#!/usr/bin/env python3
"""Screen A-share stocks making new highs using Xueqiu quote and kline data."""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests


ROOT = Path(__file__).resolve().parents[1]
REPORT_ROOT = ROOT / "reports"
CACHE_ROOT = REPORT_ROOT / "cache" / "daily_new_high"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"


@dataclass(frozen=True)
class Thresholds:
    max_market_cap_billion: float = 5000.0
    min_market_cap_billion: float = 100.0
    min_amount_billion: float = 0.3
    max_rsi14: float = 75.0
    max_dist_ma20_pct: float = 15.0
    max_turnover_rate: float = 10.0
    max_avg_turnover_20d: float = 6.0
    max_volume_ratio20: float = 2.2
    min_ret_60d_pct: float = 10.0
    min_ret_120d_pct: float = 15.0


def safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def none_round(value: float | None, digits: int = 2) -> float | None:
    if value is None or math.isnan(value) or math.isinf(value):
        return None
    return round(value, digits)


def beijing_datetime_from_ms(values: Any) -> pd.Series:
    return pd.to_datetime(values, unit="ms", utc=True, errors="coerce").dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)


def ensure_session(warmup: bool = True) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Referer": "https://xueqiu.com/hq"})
    if warmup:
        try:
            session.get("https://xueqiu.com", timeout=15)
        except requests.RequestException:
            # Kline and quote endpoints often still work with headers only, and cached runs
            # should not fail because the homepage cookie warmup is temporarily slow.
            pass
    return session


def cache_json_path(key: str) -> Path:
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    return CACHE_ROOT / f"{key}.json"


def read_cached_json(key: str, ttl_seconds: int) -> dict[str, Any] | None:
    path = cache_json_path(key)
    if path.exists() and time.time() - path.stat().st_mtime <= ttl_seconds:
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def write_cached_json(key: str, payload: dict[str, Any]) -> None:
    cache_json_path(key).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def request_json(
    session: requests.Session,
    url: str,
    params: dict[str, Any],
    retries: int = 3,
    backoff: float = 0.8,
) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            response = session.get(url, params=params, timeout=20)
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and payload.get("error_code"):
                raise RuntimeError(f"xueqiu error {payload.get('error_code')}: {payload.get('error_description')}")
            return payload
        except Exception as exc:  # noqa: BLE001 - record vendor/network errors with enough context.
            last_error = exc
            time.sleep(backoff * (attempt + 1) + random.uniform(0.05, 0.3))
    raise RuntimeError(str(last_error))


def fetch_xueqiu_quotes(session: requests.Session, cache_ttl: int) -> pd.DataFrame:
    cached = read_cached_json("quotes_all", cache_ttl)
    if cached is not None:
        return pd.DataFrame(cached["list"])

    url = "https://xueqiu.com/service/v5/stock/screener/quote/list"
    first = request_json(
        session,
        url,
        {
            "page": 1,
            "size": 90,
            "order": "desc",
            "order_by": "percent",
            "market": "CN",
            "type": "sh_sz",
        },
    )
    data = first["data"]
    total = int(data["count"])
    rows = list(data["list"])
    pages = math.ceil(total / 90)
    for page in range(2, pages + 1):
        time.sleep(random.uniform(0.08, 0.2))
        payload = request_json(
            session,
            url,
            {
                "page": page,
                "size": 90,
                "order": "desc",
                "order_by": "percent",
                "market": "CN",
                "type": "sh_sz",
            },
        )
        rows.extend(payload["data"]["list"])
    write_cached_json("quotes_all", {"fetched_at": datetime.now().isoformat(timespec="seconds"), "list": rows})
    return pd.DataFrame(rows)


def normalize_quotes(quotes: pd.DataFrame) -> pd.DataFrame:
    out = quotes.copy()
    out["code"] = out["symbol"].astype(str).str[-6:]
    out["exchange"] = out["symbol"].astype(str).str[:2]
    for col in [
        "current",
        "percent",
        "current_year_percent",
        "market_capital",
        "float_market_capital",
        "amount",
        "turnover_rate",
        "volume_ratio",
        "pe_ttm",
        "pb",
        "roe_ttm",
        "followers",
    ]:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out["market_cap_billion"] = out["market_capital"] / 1e8
    out["float_market_cap_billion"] = out["float_market_capital"] / 1e8
    out["amount_billion"] = out["amount"] / 1e9
    out["issue_date"] = beijing_datetime_from_ms(out.get("issue_date_ts"))
    return out


def quote_prefilter(quotes: pd.DataFrame, thresholds: Thresholds, include_recent_ipo: bool) -> pd.DataFrame:
    out = normalize_quotes(quotes)
    mask = (
        out["market_cap_billion"].between(thresholds.min_market_cap_billion, thresholds.max_market_cap_billion)
        & (out["amount_billion"] >= thresholds.min_amount_billion)
        & (out["current_year_percent"] >= 0)
        & ~out["name"].astype(str).str.contains("ST|退|退市|^N|^C", regex=True, na=False)
    )
    if not include_recent_ipo:
        cutoff = pd.Timestamp.now() - pd.Timedelta(days=365)
        mask &= out["issue_date"].isna() | (out["issue_date"] <= cutoff)
    return out[mask].sort_values("current_year_percent", ascending=False).reset_index(drop=True)


def fetch_kline(session: requests.Session, symbol: str, count: int, adjust: str, cache_ttl: int) -> pd.DataFrame:
    key = f"kline_{symbol}_{adjust}_{count}"
    cached = read_cached_json(key, cache_ttl)
    if cached is None:
        payload = request_json(
            session,
            "https://stock.xueqiu.com/v5/stock/chart/kline.json",
            {
                "symbol": symbol,
                "begin": int(time.time() * 1000),
                "period": "day",
                "type": adjust,
                "count": count,
                "indicator": "kline,pe,pb,ps,pcf,market_capital",
            },
        )
        write_cached_json(key, payload)
    else:
        payload = cached
    data = payload.get("data") or {}
    columns = data.get("column") or []
    items = data.get("item") or []
    if not columns or not items:
        return pd.DataFrame()
    df = pd.DataFrame(items, columns=columns)
    df["date"] = beijing_datetime_from_ms(df["timestamp"])
    for col in ["volume", "open", "high", "low", "close", "percent", "turnoverrate", "amount", "pe", "pb", "market_capital"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)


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


def kdj(df: pd.DataFrame, window: int = 9) -> tuple[pd.Series, pd.Series, pd.Series]:
    low_min = df["low"].rolling(window).min()
    high_max = df["high"].rolling(window).max()
    rsv = (df["close"] - low_min) / (high_max - low_min).replace(0, pd.NA) * 100
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d
    return k, d, j


def enrich(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    close = out["close"]
    for window in [5, 10, 20, 60, 120, 250]:
        out[f"ma{window}"] = close.rolling(window).mean()
    out["rsi14"] = rsi(close)
    out["macd_dif"] = ema(close, 12) - ema(close, 26)
    out["macd_dea"] = ema(out["macd_dif"], 9)
    out["macd_hist"] = (out["macd_dif"] - out["macd_dea"]) * 2
    _, _, out["kdj_j"] = kdj(out)
    out["amount_ma20"] = out["amount"].rolling(20).mean()
    out["volume_ratio20"] = out["amount"] / out["amount_ma20"]
    out["avg_turnover_20d"] = out["turnoverrate"].rolling(20).mean()
    return out


def classify_candidate(short_df: pd.DataFrame) -> dict[str, Any]:
    if len(short_df) < 120:
        return {"one_year_new_high": False, "reason": "history_lt_120d"}
    work = enrich(short_df)
    last = work.iloc[-1]
    prev_high_260 = safe_float(work["high"].iloc[:-1].max())
    latest_high = safe_float(last.get("high"))
    latest_close = safe_float(last.get("close"))
    if prev_high_260 is None or latest_high is None or latest_close is None:
        return {"one_year_new_high": False, "reason": "missing_price"}
    return {
        "one_year_new_high": latest_high >= prev_high_260,
        "latest_date": str(last["date"].date()),
        "latest_high": none_round(latest_high, 2),
        "close": none_round(latest_close, 2),
        "ret_20d_pct": none_round((latest_close / work["close"].iloc[-21] - 1) * 100 if len(work) > 20 else None, 2),
        "ret_60d_pct": none_round((latest_close / work["close"].iloc[-61] - 1) * 100 if len(work) > 60 else None, 2),
        "ret_120d_pct": none_round((latest_close / work["close"].iloc[-121] - 1) * 100 if len(work) > 120 else None, 2),
        "ma20": none_round(safe_float(last.get("ma20")), 2),
        "ma60": none_round(safe_float(last.get("ma60")), 2),
        "ma120": none_round(safe_float(last.get("ma120")), 2),
        "dist_ma20_pct": none_round((latest_close / last["ma20"] - 1) * 100 if safe_float(last.get("ma20")) else None, 2),
        "dist_ma60_pct": none_round((latest_close / last["ma60"] - 1) * 100 if safe_float(last.get("ma60")) else None, 2),
        "rsi14": none_round(safe_float(last.get("rsi14")), 2),
        "kdj_j": none_round(safe_float(last.get("kdj_j")), 2),
        "macd_hist": none_round(safe_float(last.get("macd_hist")), 3),
        "turnover_rate": none_round(safe_float(last.get("turnoverrate")), 2),
        "avg_turnover_20d": none_round(safe_float(last.get("avg_turnover_20d")), 2),
        "volume_ratio20": none_round(safe_float(last.get("volume_ratio20")), 2),
    }


def confirm_all_time_high(full_df: pd.DataFrame) -> dict[str, Any]:
    if len(full_df) < 120:
        return {"all_time_new_high": False, "ath_reason": "history_lt_120d"}
    latest = full_df.iloc[-1]
    prev_high = safe_float(full_df["high"].iloc[:-1].max())
    latest_high = safe_float(latest.get("high"))
    if prev_high is None or latest_high is None:
        return {"all_time_new_high": False, "ath_reason": "missing_high"}
    return {
        "all_time_new_high": latest_high >= prev_high,
        "prev_all_time_high": none_round(prev_high, 2),
        "new_high_break_pct": none_round((latest_high / prev_high - 1) * 100 if prev_high else None, 3),
        "history_rows": len(full_df),
        "history_start": str(full_df.iloc[0]["date"].date()),
    }


def evaluate(row: dict[str, Any], thresholds: Thresholds) -> dict[str, Any]:
    close = row.get("close")
    ma20 = row.get("ma20")
    ma60 = row.get("ma60")
    ma120 = row.get("ma120")
    rsi14 = row.get("rsi14")
    dist_ma20 = row.get("dist_ma20_pct")
    turnover = row.get("turnover_rate")
    avg_turnover = row.get("avg_turnover_20d")
    volume_ratio = row.get("volume_ratio20")
    ret60 = row.get("ret_60d_pct")
    ret120 = row.get("ret_120d_pct")
    amount = row.get("amount_billion")

    right_side = close is not None and ma20 is not None and ma60 is not None and ma120 is not None and close > ma20 > ma60 > ma120
    not_extreme = (
        rsi14 is not None
        and dist_ma20 is not None
        and volume_ratio is not None
        and rsi14 <= thresholds.max_rsi14
        and dist_ma20 <= thresholds.max_dist_ma20_pct
        and volume_ratio <= thresholds.max_volume_ratio20
    )
    concentrated_proxy = (
        turnover is not None
        and avg_turnover is not None
        and turnover <= thresholds.max_turnover_rate
        and avg_turnover <= thresholds.max_avg_turnover_20d
    )
    institutional_liquidity = amount is not None and amount >= thresholds.min_amount_billion
    trend_strength = ret60 is not None and ret120 is not None and ret60 >= thresholds.min_ret_60d_pct and ret120 >= thresholds.min_ret_120d_pct

    failures = []
    if not right_side:
        failures.append("右侧均线结构不足")
    if not not_extreme:
        failures.append("超买或量能过热")
    if not concentrated_proxy:
        failures.append("换手偏高/筹码代理不集中")
    if not institutional_liquidity:
        failures.append("成交额不足")
    if not trend_strength:
        failures.append("60/120日趋势强度不足")

    score = 0.0
    score += min(max((ret60 or 0) / 60, 0), 1) * 0.24
    score += min(max((ret120 or 0) / 100, 0), 1) * 0.20
    score += 0.18 if right_side else 0
    score += 0.16 if concentrated_proxy else 0
    score += 0.12 if not_extreme else 0
    score += 0.10 if institutional_liquidity else 0
    return {
        "right_side": right_side,
        "not_extreme_overbought": not_extreme,
        "chip_concentration_proxy": concentrated_proxy,
        "institutional_liquidity": institutional_liquidity,
        "trend_strength_ok": trend_strength,
        "selected": not failures,
        "reject_reasons": "；".join(failures),
        "score": round(score, 3),
    }


def screen_one(
    item: dict[str, Any],
    adjust: str,
    cache_ttl: int,
    thresholds: Thresholds,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    base = dict(item)
    symbol = str(base["symbol"])
    try:
        session = ensure_session(warmup=False)
        short_df = fetch_kline(session, symbol, -320, adjust, cache_ttl)
        short_result = classify_candidate(short_df)
        row = {**base, **short_result}
        if not short_result.get("one_year_new_high"):
            return None, row
        time.sleep(random.uniform(0.04, 0.12))
        full_df = fetch_kline(session, symbol, -10000, adjust, cache_ttl)
        row.update(confirm_all_time_high(full_df))
        row.update(evaluate(row, thresholds))
        return row if row.get("all_time_new_high") else None, row
    except Exception as exc:  # noqa: BLE001 - network/vendor failures are part of the output metadata.
        return None, {**base, "error": str(exc)}


def format_pct(value: Any) -> str:
    number = safe_float(value)
    return "NA" if number is None else f"{number:.2f}%"


def format_num(value: Any, digits: int = 2) -> str:
    number = safe_float(value)
    return "NA" if number is None else f"{number:.{digits}f}"


def build_report(
    out_dir: Path,
    run_ts: str,
    market_date: str,
    adjust: str,
    quotes_count: int,
    prefilter_count: int,
    one_year_count: int,
    all_time: pd.DataFrame,
    selected: pd.DataFrame,
    rejected: pd.DataFrame,
    errors: pd.DataFrame,
    thresholds: Thresholds,
) -> None:
    selected_view = selected[
        [
            "code",
            "name",
            "latest_date",
            "close",
            "latest_high",
            "market_cap_billion",
            "amount_billion",
            "ret_60d_pct",
            "ret_120d_pct",
            "rsi14",
            "dist_ma20_pct",
            "turnover_rate",
            "avg_turnover_20d",
            "volume_ratio20",
            "score",
        ]
    ] if not selected.empty else pd.DataFrame()
    watch_view = rejected.head(20)[
        [
            "code",
            "name",
            "latest_date",
            "close",
            "latest_high",
            "market_cap_billion",
            "ret_60d_pct",
            "rsi14",
            "dist_ma20_pct",
            "turnover_rate",
            "reject_reasons",
            "score",
        ]
    ] if not rejected.empty else pd.DataFrame()
    lines = [
        f"# 每日历史新高股票筛选 - {market_date}",
        "",
        "## 结论",
        f"- 入选：{len(selected)} 只；确认创历史新高：{len(all_time)} 只；1 年新高候选：{one_year_count} 只。",
        "- 这不是无条件买入清单。历史新高当天的赔率通常取决于后续缩量回踩能否守住 MA20/前高，而不是突破当天追价。",
        "- 筹码结构没有稳定公开的精确接口，本报告用当日换手、20 日均换手、量比和成交额做代理；需要用股东户数/机构持仓定报复核。",
        "",
        "## 数据获取摘要",
        f"- 抓取时间: {run_ts}",
        f"- 市场日期: {market_date}",
        f"- 数据源: 雪球全 A screener quote list；雪球 chart kline 日线。",
        f"- 复权方式: Xueqiu kline type={adjust}。",
        f"- 全 A 报价数: {quotes_count}",
        f"- 预筛后股票数: {prefilter_count}",
        f"- 市值上限: {thresholds.max_market_cap_billion:.0f} 亿元；机构流动性下限: 成交额 {thresholds.min_amount_billion:.1f} 亿元。",
        f"- 失败调用数: {len(errors)}",
        "",
        "## 入选股票",
        "",
        selected_view.to_markdown(index=False) if not selected_view.empty else "无。",
        "",
        "## 接近条件但被剔除的前 20 只",
        "",
        watch_view.to_markdown(index=False) if not watch_view.empty else "无。",
        "",
        "## 筛选阈值",
        f"- 右侧走势: close > MA20 > MA60 > MA120，且 60/120 日收益分别不低于 {thresholds.min_ret_60d_pct:.0f}%/{thresholds.min_ret_120d_pct:.0f}%。",
        f"- 非极端超买: RSI14 <= {thresholds.max_rsi14:.0f}，距 MA20 <= {thresholds.max_dist_ma20_pct:.0f}%，量比20 <= {thresholds.max_volume_ratio20:.1f}。",
        f"- 筹码集中代理: 当日换手 <= {thresholds.max_turnover_rate:.0f}%，20 日均换手 <= {thresholds.max_avg_turnover_20d:.0f}%。",
        "",
        "## 风险与复核",
        "- 下行风险先看三点：突破失败跌回前高下方、放量长上影且次日不能修复、跌破 MA20 后量能不收缩。",
        "- 科技/主题股还要复核业绩兑现，单纯概念新高容易在流动性退潮时快速杀估值。",
        "- 适合作为观察池，不构成收益承诺或无条件买卖指令；投资者应独立决策并自行承担风险。",
    ]
    (out_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"))
    parser.add_argument("--adjust", default="before", choices=["before", "after", "normal"])
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--cache-ttl", type=int, default=6 * 3600)
    parser.add_argument("--include-recent-ipo", action="store_true")
    args = parser.parse_args()

    run_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    thresholds = Thresholds()
    out_dir = REPORT_ROOT / f"new_high_{args.date.replace('-', '')}"
    out_dir.mkdir(parents=True, exist_ok=True)

    session = ensure_session()
    quotes = fetch_xueqiu_quotes(session, args.cache_ttl)
    normalized = normalize_quotes(quotes)
    normalized.to_csv(out_dir / "xueqiu_quotes_all.csv", index=False)
    prefiltered = quote_prefilter(quotes, thresholds, args.include_recent_ipo)
    prefiltered.to_csv(out_dir / "prefilter.csv", index=False)

    print(f"quotes={len(quotes)} prefilter={len(prefiltered)} workers={args.workers}")
    confirmed: list[dict[str, Any]] = []
    inspected: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(screen_one, row.to_dict(), args.adjust, args.cache_ttl, thresholds) for _, row in prefiltered.iterrows()]
        for idx, future in enumerate(as_completed(futures), start=1):
            row, detail = future.result()
            if detail is not None:
                inspected.append(detail)
            if row is not None:
                confirmed.append(row)
            if idx % 100 == 0:
                print(f"scanned={idx}/{len(futures)} one_year={sum(bool(x.get('one_year_new_high')) for x in inspected)} all_time={len(confirmed)}")

    inspected_df = pd.DataFrame(inspected)
    if not inspected_df.empty:
        inspected_df.to_csv(out_dir / "inspected.csv", index=False)
    all_time = pd.DataFrame(confirmed)
    if all_time.empty:
        all_time.to_csv(out_dir / "all_time_new_high.csv", index=False)
        selected = pd.DataFrame()
        rejected = pd.DataFrame()
    else:
        all_time = all_time.sort_values(["selected", "score", "market_cap_billion"], ascending=[False, False, False]).reset_index(drop=True)
        all_time.to_csv(out_dir / "all_time_new_high.csv", index=False)
        selected = all_time[all_time["selected"]].sort_values("score", ascending=False).reset_index(drop=True)
        rejected = all_time[~all_time["selected"]].sort_values("score", ascending=False).reset_index(drop=True)
        selected.to_csv(out_dir / "selected.csv", index=False)
        rejected.to_csv(out_dir / "rejected.csv", index=False)

    if not inspected_df.empty and "error" in inspected_df.columns:
        errors = inspected_df[inspected_df["error"].notna()]
    else:
        errors = pd.DataFrame()
    if not inspected_df.empty and "one_year_new_high" in inspected_df.columns:
        one_year_count = int(inspected_df["one_year_new_high"].fillna(False).sum())
    else:
        one_year_count = 0
    metadata = {
        "run_ts": run_ts,
        "market_date_arg": args.date,
        "adjust": args.adjust,
        "quotes_count": len(quotes),
        "prefilter_count": len(prefiltered),
        "one_year_count": one_year_count,
        "all_time_count": len(all_time),
        "selected_count": len(selected),
        "errors_count": len(errors),
        "thresholds": thresholds.__dict__,
    }
    (out_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    market_date = str(all_time["latest_date"].dropna().max()) if not all_time.empty and "latest_date" in all_time else args.date
    build_report(
        out_dir,
        run_ts,
        market_date,
        args.adjust,
        len(quotes),
        len(prefiltered),
        one_year_count,
        all_time,
        selected,
        rejected,
        errors,
        thresholds,
    )
    print(f"report: {out_dir / 'report.md'}")
    print(f"selected={len(selected)} all_time={len(all_time)} one_year={one_year_count} errors={len(errors)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
