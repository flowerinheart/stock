#!/usr/bin/env python3
"""Generate a daily electric-power sector report from configured catalysts and buy zones."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "power_sector_watchlist.json"
REPORTS_DIR = ROOT / "reports" / "daily"
DATA_DIR = ROOT / "reports" / "data"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"


def safe_float(value: Any) -> float | None:
    if value in (None, "", "--", "-"):
        return None
    try:
        number = float(str(value).replace(",", "").replace("%", ""))
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "NA"
    return f"{value:.{digits}f}%"


def num(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "NA"
    return f"{value:.{digits}f}"


def positive_num(value: float | None, digits: int = 1) -> str:
    if value is None or value <= 0:
        return "NA"
    return f"{value:.{digits}f}"


def cny_100m(value: float | None) -> str:
    if value is None:
        return "NA"
    return f"{value:.1f}亿"


def request_text(url: str, encoding: str = "utf-8") -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Referer": "https://gu.qq.com/"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode(encoding, errors="ignore")


def fetch_quotes(assets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    query = ",".join(asset["symbol"] for asset in assets)
    text = request_text(f"https://qt.gtimg.cn/q={query}", encoding="gbk")
    out: dict[str, dict[str, Any]] = {}
    for raw_item in text.strip().split(";"):
        if not raw_item.strip() or "=\"" not in raw_item:
            continue
        fields = raw_item.split("=\"", 1)[1].rstrip("\"").split("~")
        if len(fields) < 47:
            continue
        code = fields[2]
        out[code] = {
            "name": fields[1],
            "code": code,
            "price": safe_float(fields[3]),
            "prev_close": safe_float(fields[4]),
            "open": safe_float(fields[5]),
            "time": fields[30],
            "pct": safe_float(fields[31]),
            "high": safe_float(fields[33]),
            "low": safe_float(fields[34]),
            "amount_10k": safe_float(fields[37]),
            "turnover_pct": safe_float(fields[38]),
            "pe": safe_float(fields[39]),
            "pb": safe_float(fields[46]),
            "market_cap_100m": safe_float(fields[45]),
        }
    return out


def fetch_kline(symbol: str, days: int = 260) -> list[list[Any]]:
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{days},qfq"
    payload = json.loads(request_text(url))
    node = payload.get("data", {}).get(symbol, {})
    rows = node.get("qfqday") or node.get("day") or []
    cleaned: list[list[Any]] = []
    for row in rows:
        if len(row) >= 6:
            cleaned.append(row[:6])
    return cleaned


def technical_metrics(rows: list[list[Any]]) -> dict[str, Any]:
    if not rows:
        return {}
    closes = [safe_float(row[2]) for row in rows]
    volumes = [safe_float(row[5]) for row in rows]
    closes = [x for x in closes if x is not None]
    volumes = [x for x in volumes if x is not None]
    if not closes:
        return {}
    latest = closes[-1]
    lookback = min(250, len(closes))
    window = closes[-lookback:]
    low = min(window)
    high = max(window)
    metrics: dict[str, Any] = {
        "kline_date": rows[-1][0],
        "price_percentile": (latest - low) / (high - low) * 100 if high > low else None,
        "drawdown_from_high_pct": (latest / high - 1) * 100 if high else None,
    }
    for days in [5, 20, 60, 120, 250]:
        if len(closes) > days and closes[-1 - days]:
            metrics[f"ret_{days}d_pct"] = (latest / closes[-1 - days] - 1) * 100
        if len(closes) >= days:
            ma = statistics.mean(closes[-days:])
            metrics[f"dist_ma{days}_pct"] = (latest / ma - 1) * 100 if ma else None
    for days in [5, 20, 60]:
        if len(volumes) > days:
            avg = statistics.mean(volumes[-1 - days : -1])
            metrics[f"volume_ratio_{days}d"] = volumes[-1] / avg if avg else None
    return metrics


def zone_text(zone: list[float] | None) -> str:
    if not zone or len(zone) != 2:
        return "NA"
    return f"{zone[0]:.2f}-{zone[1]:.2f}"


def action_for(asset: dict[str, Any], quote: dict[str, Any], metrics: dict[str, Any]) -> tuple[str, str]:
    price = quote.get("price")
    buy_zone = asset.get("buy_zone") or []
    deep_zone = asset.get("deep_buy_zone") or []
    avoid_above = asset.get("avoid_chase_above")
    invalid_below = asset.get("invalid_below")
    percentile = metrics.get("price_percentile")
    ret20 = metrics.get("ret_20d_pct")

    if price is None:
        return "数据不足", "未抓取到可靠价格，不能给买入触发。"
    if invalid_below is not None and price < invalid_below:
        return "先复核基本面", f"价格低于失效线 {invalid_below:.2f}，不能机械抄底。"
    if len(deep_zone) == 2 and deep_zone[0] <= price <= deep_zone[1]:
        return "深度回调可分批", f"进入深度回调区 {zone_text(deep_zone)}，需确认趋势未破坏。"
    if len(buy_zone) == 2 and buy_zone[0] <= price <= buy_zone[1]:
        return "第一买点", f"进入第一买入区 {zone_text(buy_zone)}，适合小仓/分批。"
    if avoid_above is not None and price >= avoid_above:
        return "等待回调", f"高于追高警戒 {avoid_above:.2f}，等待回到 {zone_text(buy_zone)}。"
    if percentile is not None and percentile >= 85:
        return "等待回调", f"价格分位 {percentile:.1f}% 偏高，等待回踩。"
    if ret20 is not None and ret20 >= 20:
        return "等待降温", f"20日涨幅 {ret20:.1f}% 偏大，等待缩量回踩。"
    if len(buy_zone) == 2 and price > buy_zone[1]:
        return "观察", f"尚未回到第一买入区 {zone_text(buy_zone)}。"
    return "观察", "未触发明确买点，等待趋势/价格确认。"


def score_total(asset: dict[str, Any]) -> int:
    scores = asset.get("catalyst_scores", {})
    return int(sum(value for value in scores.values() if isinstance(value, int | float)))


def build_asset_rows(config: dict[str, Any]) -> list[dict[str, Any]]:
    assets = config["assets"]
    quotes = fetch_quotes(assets)
    rows: list[dict[str, Any]] = []
    for asset in assets:
        quote = quotes.get(asset["code"], {})
        try:
            metrics = technical_metrics(fetch_kline(asset["symbol"]))
        except Exception as exc:
            metrics = {"kline_error": repr(exc)}
        action, reason = action_for(asset, quote, metrics)
        rows.append(
            {
                "asset": asset,
                "quote": quote,
                "metrics": metrics,
                "action": action,
                "action_reason": reason,
                "score": score_total(asset),
            }
        )
    return rows


def markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    align = ["---"] * len(headers)
    return "\n".join(
        [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join(align) + " |",
            *["| " + " | ".join(row) + " |" for row in rows],
        ]
    )


def build_report(config: dict[str, Any], rows: list[dict[str, Any]], today: str) -> str:
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sorted_rows = sorted(rows, key=lambda item: item["asset"].get("priority", 999))
    buy_rows = [row for row in sorted_rows if row["action"] in {"第一买点", "深度回调可分批"}]
    wait_rows = [row for row in sorted_rows if row["action"].startswith("等待") or row["action"] == "观察"]

    catalyst_rows = [
        [
            item["name"],
            item["description"],
            "、".join(item["preferred_assets"]),
            item["risk"],
        ]
        for item in config["catalysts"]
    ]

    asset_table_rows = []
    for item in sorted_rows:
        asset = item["asset"]
        quote = item["quote"]
        metrics = item["metrics"]
        asset_table_rows.append(
            [
                f"{asset['name']}({asset['code']})",
                asset["theme"],
                asset["outperform_vs_etf"],
                num(quote.get("price")),
                f"{pct(metrics.get('ret_5d_pct'))}/{pct(metrics.get('ret_20d_pct'))}/{pct(metrics.get('ret_60d_pct'))}",
                pct(metrics.get("price_percentile")),
                f"{positive_num(quote.get('pe'))}/{positive_num(quote.get('pb'))}",
                zone_text(asset.get("buy_zone")),
                item["action"],
                item["action_reason"],
            ]
        )

    trigger_rows = []
    for item in buy_rows + wait_rows:
        asset = item["asset"]
        quote = item["quote"]
        trigger_rows.append(
            [
                f"{asset['name']}({asset['code']})",
                item["action"],
                num(quote.get("price")),
                zone_text(asset.get("buy_zone")),
                zone_text(asset.get("deep_buy_zone")),
                num(asset.get("invalid_below")),
                asset["notes"],
            ]
        )

    allocation_rows = [
        [item["asset"], f"{item['weight_pct']}%", item["role"]]
        for item in config["allocation"]["base_case"]
    ]

    lines = [
        f"# 电力板块每日催化剂与买点监控 - {today}",
        "",
        "## 数据状态",
        f"- 抓取时间：{fetch_time}",
        "- 数据源：腾讯实时行情和前复权日K；Q1财报与催化剂来自配置文件中的人工研究摘要。",
        "- 估值历史分位暂未接入可靠序列，使用价格分位、PE/PB和买入区间替代；资金流未在本脚本中高频抓取。",
        "- 本报告只做投研和信号监控，不构成无条件买卖指令。",
        "",
        "## 电力板块催化剂地图",
        markdown_table(["方向", "催化剂", "核心受益", "主要风险"], catalyst_rows),
        "",
        "## ETF与核心个股买点监控",
        markdown_table(
            ["标的", "主线", "相对ETF", "价格", "5/20/60日涨幅", "价格分位", "PE/PB", "第一买区", "动作", "理由"],
            asset_table_rows,
        ),
        "",
        "## 今日触发清单",
    ]
    if trigger_rows:
        lines.append(
            markdown_table(
                ["标的", "动作", "当前价", "第一买区", "深度买区", "失效线", "备注"],
                trigger_rows,
            )
        )
    else:
        lines.append("今日没有进入买入区或观察区的核心电力标的。")

    lines.extend(
        [
            "",
            "## 建议配置模板",
            markdown_table(["资产", "比例", "作用"], allocation_rows),
            "",
            f"- {config['allocation']['conservative_note']}",
            f"- {config['allocation']['aggressive_note']}",
            "",
            "## 结论规则",
            "- 明显优于电力ETF：南网储能、长江电力、国投电力、南网数字；其中南网数字只能小仓。",
            "- 有条件优于ETF：南网科技、中国广核、华能国际；需要回调或基本面修复。",
            "- 不如ETF或不建议单独重配：南网能源、三峡能源、永泰能源、追高后的上海电力。",
            "- 如果ETF和核心个股同时处于高位，优先保留现金，等待第一买入区或深度买入区。",
            "",
            "## 风险提示",
            "投资者需独立决策并自行承担风险。电力板块受电价、煤价、来水、政策落地、容量电价细则、核电检修、储能项目收益和市场风格影响，结论需每日复核。",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args()

    config = json.loads(args.config.read_text(encoding="utf-8"))
    rows = build_asset_rows(config)
    report = build_report(config, rows, args.date)

    month_dir = args.output_dir / args.date[:7]
    month_dir.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    report_path = month_dir / f"{args.date}_power_sector.md"
    latest_report_path = args.output_dir / "latest_power_sector.md"
    data_path = DATA_DIR / "latest_power_sector_rows.json"
    report_path.write_text(report, encoding="utf-8")
    latest_report_path.write_text(report, encoding="utf-8")
    data_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {report_path}")
    print(f"Wrote {latest_report_path}")
    print(f"Wrote {data_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
