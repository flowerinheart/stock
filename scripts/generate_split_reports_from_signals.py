#!/usr/bin/env python3
"""Generate split daily Markdown reports from cached signal JSON.

This is the local fallback when Cursor SDK is unavailable. It does not fetch
external data; it only formats already-collected, timestamped signal data.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SIGNALS_PATH = ROOT / "reports" / "data" / "latest_signals.json"
REPORTS_DIR = ROOT / "reports" / "daily"


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def fmt_num(value: Any, digits: int = 2) -> str:
    if value is None:
        return "NA"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "NA"


def fmt_pct(value: Any) -> str:
    if value is None:
        return "NA"
    try:
        return f"{float(value):.2%}"
    except (TypeError, ValueError):
        return "NA"


def fmt_money(value: Any) -> str:
    if value is None:
        return "NA"
    try:
        value_f = float(value)
    except (TypeError, ValueError):
        return "NA"
    if abs(value_f) >= 1e8:
        return f"{value_f / 1e8:.2f}亿"
    if abs(value_f) >= 1e4:
        return f"{value_f / 1e4:.2f}万"
    return f"{value_f:.2f}"


def fmt_range(zone: dict[str, Any]) -> str:
    low = zone.get("low")
    high = zone.get("high")
    if low is None or high is None:
        return "NA"
    return f"{fmt_num(low)}-{fmt_num(high)}"


def stock_bucket(stock: dict[str, Any]) -> str:
    action = str(stock.get("technical", {}).get("signals", {}).get("action", ""))
    if action in {"买入观察", "加仓观察"}:
        return "buy"
    if "减仓" in action or "风控" in action or "清仓" in action:
        return "sell"
    return "watch"


def stock_table_row(stock: dict[str, Any]) -> str:
    tech = stock.get("technical", {})
    daily = tech.get("daily", {})
    signals = tech.get("signals", {})
    returns = tech.get("returns", {})
    valuation = stock.get("valuation", {})
    buy_zone = stock.get("buy_zone", {})
    pe_pct = valuation.get("pe_ttm_percentile", {}).get("5y")
    pb_pct = valuation.get("pb_percentile", {}).get("5y")
    return (
        f"| {stock.get('name', '')}({stock.get('code', '')}) | {stock.get('sector', '')} | "
        f"{signals.get('action', '')} | {fmt_num(tech.get('close'))} | "
        f"{fmt_pct(returns.get('1d'))}/{fmt_pct(returns.get('3d'))}/{fmt_pct(returns.get('20d'))} | "
        f"{fmt_num(daily.get('rsi14'))} | {fmt_num(daily.get('macd_hist'))} | {fmt_num(daily.get('kdj_j'))} | "
        f"{fmt_num(daily.get('ma20'))}/{fmt_num(daily.get('ma60'))} | "
        f"{fmt_num(valuation.get('pe_ttm'))}/{fmt_num(valuation.get('pb'))} | "
        f"{fmt_pct(pe_pct)}/{fmt_pct(pb_pct)} | {fmt_range(buy_zone)} | "
        f"{buy_zone.get('basis', '')} | {signals.get('reason', '')} |"
    )


def build_macro_sector(payload: dict[str, Any]) -> str:
    lines = [
        f"# A股宏观与板块分析 - {payload['date']}",
        "",
        f"生成时间：{payload.get('generated_at', 'NA')}",
        "",
        "## 重要操作建议",
        "- 资金流和行业估值分位缺失时，不把缺失字段当作买入依据。",
        "- 价格分位高、RSI/KDJ过热、放量滞涨的方向以减仓或等待回踩为主。",
        "- 低位板块只有同时出现基本面改善和技术止跌，才进入加仓观察。",
        "",
        "## 宏观新闻与全球风险状态",
        "| 类别 | 事件 | 来源/时间 | 影响方向 | 可信度 | 组合含义 |",
        "|---|---|---|---|---|---|",
    ]
    news_items = payload.get("macro_news", {}).get("items", [])
    if news_items:
        for item in news_items[:20]:
            title = str(item.get("title") or "")
            summary = str(item.get("summary") or "")
            lines.append(
                f"| {item.get('category', '')} | {title[:80]} | "
                f"{item.get('source', '')}/{item.get('time', '')} | "
                f"{summary[:80]} | 中 | 需结合指数和资金流复核 |"
            )
    else:
        lines.append("| NA | 未抓取到可验证宏观快讯 | NA | NA | NA | 不据此调整仓位 |")

    lines.extend(
        [
            "",
            "## 全球与区域股市表",
            "| 市场 | 指数 | 点位 | 1日 | 3日 | 1周 | 振幅 | 价格分位 | 估值分位 | 资金流 | 领涨板块 | 风险判断 |",
            "|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|",
        ]
    )
    for item in payload.get("global_indices", []):
        snap = item.get("market_snapshot", {})
        signals = item.get("technical", {}).get("signals", {})
        price_pct = snap.get("price_percentile", {})
        lines.append(
            f"| 海外/区域 | {item.get('name', '')} | {fmt_num(snap.get('close'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('1d'))} | {fmt_pct(snap.get('returns', {}).get('3d'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('1w'))} | {fmt_pct(snap.get('amplitude', {}).get('1d'))} | "
            f"{fmt_pct(price_pct.get('1y'))}/{fmt_pct(price_pct.get('3y'))}/{fmt_pct(price_pct.get('5y'))} | "
            f"未接入可靠估值序列 | 未接入 | 未接入 | {signals.get('action', '')}: {signals.get('reason', '')} |"
        )

    lines.extend(
        [
            "",
            "## A股主板/创业板/科创板估值表",
            "| 市场 | PE | PE分位3年 | PE分位5年 | PE分位10年 | 趋势 | 操作含义 |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
    )
    for item in payload.get("market_valuations", {}).get("items", []):
        pct = item.get("pe_percentile", {})
        trend = "高分位" if (pct.get("5y") or 0) > 0.8 else "中低分位"
        meaning = "降低追高，等待回撤" if trend == "高分位" else "可结合趋势筛选机会"
        lines.append(
            f"| {item.get('name', '')} | {fmt_num(item.get('pe'))} | "
            f"{fmt_pct(pct.get('3y'))} | {fmt_pct(pct.get('5y'))} | {fmt_pct(pct.get('10y'))} | "
            f"{trend} | {meaning} |"
        )

    lines.extend(
        [
            "",
            "## A股行业板块表",
            "| 板块 | 代表指数 | 1日 | 3日 | 1周 | 价格分位 | 当前PE | 估值分位3/5/10年 | 资金净流入 | 领涨股 | 分化状态 | 操作建议 |",
            "|---|---|---:|---:|---:|---|---:|---|---:|---|---|---|",
        ]
    )
    for item in payload.get("sector_analysis", {}).get("items", []):
        snap = item.get("market_snapshot", {})
        pct = snap.get("price_percentile", {})
        leaders = "；".join(
            f"{row.get('name')}:{row.get('leading_stock')}({fmt_num(row.get('leading_stock_pct'))}%)"
            for row in item.get("sub_boards", [])[:3]
        )
        lines.append(
            f"| {item.get('name', '')} | {item.get('primary_symbol') or 'NA'} | "
            f"{fmt_pct(snap.get('returns', {}).get('1d'))} | {fmt_pct(snap.get('returns', {}).get('3d'))} | "
            f"{fmt_pct(snap.get('returns', {}).get('1w'))} | {fmt_pct(pct.get('3y'))}/{fmt_pct(pct.get('5y'))}/{fmt_pct(pct.get('10y'))} | "
            f"{fmt_num(item.get('current_pe'))} | NA/NA/NA | {fmt_money(item.get('net_flow'))} | "
            f"{leaders or 'NA'} | 需看成分股扩散度 | {item.get('action', '观望')} |"
        )

    lines.extend(
        [
            "",
            "## 宏观与板块结论",
            "当前报告只使用已缓存数据生成。行业细分估值历史分位和部分资金流字段仍未稳定接入，不能据此做确定性判断。",
            "",
            "## 风险提示",
            "本报告仅用于个人投研和信号监控，不构成收益承诺或无条件买卖指令。",
        ]
    )
    return "\n".join(lines) + "\n"


def build_stocks(payload: dict[str, Any]) -> str:
    lines = [
        f"# A股个股技术面与基本面分析 - {payload['date']}",
        "",
        f"生成时间：{payload.get('generated_at', 'NA')}",
    ]
    header = [
        "| 股票 | 板块 | 动作 | 收盘 | 1日/3日/20日 | RSI | MACD柱 | KDJ-J | MA20/MA60 | PE/PB | PE/PB五年分位 | 推荐买入区间 | 触发条件 | 风险/失效 |",
        "|---|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|---|",
    ]
    buckets: dict[str, list[dict[str, Any]]] = {"buy": [], "watch": [], "sell": []}
    for stock in payload.get("stocks", []):
        buckets[stock_bucket(stock)].append(stock)

    for title, key in [
        ("## 买入/加仓观察股票表", "buy"),
        ("## 观望股票表", "watch"),
        ("## 减仓/卖出风险股票表", "sell"),
    ]:
        lines.extend(["", title, *header])
        if buckets[key]:
            lines.extend(stock_table_row(stock) for stock in buckets[key])
        else:
            lines.append("| NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | 今日无此类信号 |")

    lines.extend(
        [
            "",
            "## 板块与个股重点解释",
            "- 买入观察只代表进入观察池，仍需等触发条件成立，不能把下跌直接视为可买。",
            "- PE/PB分位高且价格处于高分位的股票，优先等待回踩或业绩继续兑现。",
            "- 资金流字段若为 NA，应降低信号置信度，并在下一交易日复核。",
            "",
            "## 明日触发清单",
            "- 价格：观察是否站回MA20，或是否跌破MA60和BOLL下轨。",
            "- 均线：右侧票需维持MA20>MA60；破位票需先收复MA20。",
            "- 动量：RSI>70或KDJ-J>90时避免追高；RSI<35且MACD改善才考虑左侧观察。",
            "- 成交额：放量上涨优于缩量反弹；放量滞涨或放量下跌降低仓位。",
            "- 资金流：资金接口恢复后复核主力净流入、5日净流入和行业资金扩散度。",
            "",
            "## 与前次报告相比的变化",
            "本文件由最新 `latest_signals.json` 生成；若前次观点不同，以本次技术信号和估值分位为准。",
            "",
            "## 风险提示",
            "本报告仅用于个人投研和信号监控，不构成收益承诺或无条件买卖指令。",
        ]
    )
    return "\n".join(lines) + "\n"


def build_new_highs(payload: dict[str, Any]) -> str:
    day = payload["date"]
    candidates: list[dict[str, Any]] = []
    for stock in payload.get("stocks", []):
        tech = stock.get("technical", {})
        daily = tech.get("daily", {})
        signals = tech.get("signals", {})
        returns = tech.get("returns", {})
        close = tech.get("close")
        ma20 = daily.get("ma20")
        ma60 = daily.get("ma60")
        rsi14 = daily.get("rsi14")
        kdj_j = daily.get("kdj_j")
        volume_ratio = daily.get("volume_ratio20")
        ret20 = returns.get("20d") or 0
        ret60 = returns.get("60d") or 0
        ret120 = returns.get("120d") or 0
        right_side = bool(signals.get("right_side")) or (
            close is not None
            and ma20 is not None
            and ma60 is not None
            and float(close) >= float(ma20) >= float(ma60)
        )
        not_extreme = (rsi14 is None or float(rsi14) <= 85) and (kdj_j is None or float(kdj_j) <= 115)
        active = float(ret20) >= 0.15 or float(ret60) >= 0.35 or float(ret120) >= 0.60
        volume_ok = volume_ratio is None or float(volume_ratio) <= 2.0
        if right_side and not_extreme and active and volume_ok:
            candidates.append(stock)

    candidates.sort(
        key=lambda item: (
            item.get("technical", {}).get("returns", {}).get("60d") or 0,
            item.get("technical", {}).get("returns", {}).get("20d") or 0,
        ),
        reverse=True,
    )

    lines = [
        f"# A股每日历史新高股票分析 - {day}",
        "",
        f"生成时间：{payload.get('generated_at', 'NA')}",
        "",
        "## 数据状态",
        "本次未使用雪球全市场历史新高池：未检测到已配置 Cookie 的雪球扫描结果。当前报告按你的新要求放开市值限制，并使用 `latest_signals.json` 中的缓存股票池筛选“强趋势/接近新高候选”。因此下表不是全市场历史新高结论，只是缓存股票池内的趋势候选。",
        "",
        "## 新高筛选规则",
        "| 条件 | 要求 | 说明 |",
        "|---|---|---|",
        "| 市值 | 不设硬上限 | 只作为流动性、拥挤度和风格暴露参考；当前缓存未含市值字段 |",
        "| 趋势 | 右侧多头 | 站上MA20/MA60或信号标记为右侧结构 |",
        "| 超买 | 放宽但不过极端 | 允许强趋势偏热，排除RSI>85或KDJ-J>115的极端状态 |",
        "| 活跃度 | 20日>15%或60日>35%或120日>60% | 用缓存收益率替代新高池字段 |",
        "| 成交 | 量比<=2.0或缺失 | 排除明显放量冲顶，缺失时降低置信度 |",
        "",
        "## 候选股票表",
        "| 股票 | 市值 | 板块 | 新高日期 | 20/60/120日涨幅 | RSI/KDJ | 量比 | 筹码结构 | 机构线索 | 基本面 | 观察区间 | 失效条件 |",
        "|---|---:|---|---|---:|---:|---:|---|---|---|---|---|",
    ]

    if candidates:
        for stock in candidates[:20]:
            tech = stock.get("technical", {})
            daily = tech.get("daily", {})
            returns = tech.get("returns", {})
            valuation = stock.get("valuation", {})
            zone = stock.get("buy_zone", {})
            pe = valuation.get("pe_ttm")
            pe_pct = valuation.get("pe_ttm_percentile", {}).get("5y")
            basis = zone.get("basis", "")
            invalidation = f"跌破MA20 {fmt_num(daily.get('ma20'))} 后需减仓观察；跌破MA60 {fmt_num(daily.get('ma60'))} 趋势失效"
            lines.append(
                f"| {stock.get('name', '')}({stock.get('code', '')}) | NA | {stock.get('sector', '')} | "
                f"{tech.get('date', day)} | "
                f"{fmt_pct(returns.get('20d'))}/{fmt_pct(returns.get('60d'))}/{fmt_pct(returns.get('120d'))} | "
                f"{fmt_num(daily.get('rsi14'))}/{fmt_num(daily.get('kdj_j'))} | {fmt_num(daily.get('volume_ratio20'))} | "
                f"未接入股东户数/筹码数据 | 未接入机构研报库 | PE {fmt_num(pe)}，PE五年分位 {fmt_pct(pe_pct)} | "
                f"{fmt_range(zone)}；{basis} | {invalidation} |"
            )
    else:
        lines.append("| NA | NA | NA | NA | NA | NA | NA | 缓存股票池无合格趋势候选 | NA | NA | NA | NA |")

    lines.extend(
        [
            "",
            "## 结论",
            (
                "放开市值限制后，以上候选只代表缓存股票池内的强趋势/接近新高观察名单；真正的全市场历史新高筛选仍需要雪球 Cookie 或其他稳定全市场新高数据源。"
                if candidates
                else "今日缓存股票池内没有值得买入的新高/强趋势候选；全市场新高池仍未验证。"
            ),
            "",
            "## 风险提示",
            "本报告仅用于个人投研和信号监控，不构成收益承诺或无条件买卖指令。",
        ]
    )
    return "\n".join(lines) + "\n"


def build_new_lows(payload: dict[str, Any]) -> str:
    day = payload["date"]
    return f"""# A股每日历史新低股票分析 - {day}

生成时间：{payload.get('generated_at', 'NA')}

## 数据状态
本次本地缓存中没有“全市场今日历史新低股票池”。未完成ST/退市风险、基本面、估值分位和技术止跌的全市场交叉验证，因此不生成候选名单。

## 新低筛选规则
| 条件 | 要求 | 说明 |
|---|---|---|
| 风险过滤 | 排除ST、退市、重大监管风险 | 不能为了低价牺牲确定性 |
| 基本面 | 主营未失速，现金流/负债可控 | 至少最近财报没有明显恶化 |
| 估值 | 处于低分位 | 低估必须有可验证估值数据 |
| 技术 | 有止跌信号 | 放量长下影、底背离、站回短均线等 |
| 资金 | 有改善迹象 | 没有资金数据则降低置信度 |

## 候选股票表
| 股票 | 市值 | 板块 | 新低日期 | 跌幅 | 估值分位 | Q1财报质量 | 现金流 | 负债风险 | 止跌信号 | 抄底价值 | 建议区间 | 失效条件 |
|---|---:|---|---|---:|---|---|---|---|---|---|---|---|
| NA | NA | NA | NA | NA | NA | 全市场新低池未验证 | NA | NA | NA | NA | NA | NA |

## 结论
今日没有值得买入的新低股。原因不是确认“所有新低股都不可买”，而是本次没有完成可验证的新低股票池、退市风险和基本面交叉过滤；不能把“新低”直接当作抄底信号。

## 风险提示
本报告仅用于个人投研和信号监控，不构成收益承诺或无条件买卖指令。
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signals", type=Path, default=SIGNALS_PATH)
    parser.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    args = parser.parse_args()

    payload = load_json(args.signals)
    day = payload["date"]
    month_dir = args.output_dir / day[:7]
    month_dir.mkdir(parents=True, exist_ok=True)

    docs = {
        f"{day}_macro_sector.md": build_macro_sector(payload),
        f"{day}_stocks.md": build_stocks(payload),
        f"{day}_new_highs.md": build_new_highs(payload),
        f"{day}_new_lows.md": build_new_lows(payload),
    }
    for filename, content in docs.items():
        path = month_dir / filename
        path.write_text(content, encoding="utf-8")
        latest_path = args.output_dir / filename.replace(day, "latest")
        latest_path.write_text(content, encoding="utf-8")
        print(f"Wrote {path}")
        print(f"Wrote {latest_path}")

    index = [
        f"# A股多文档日报索引 - {day}",
        "",
        f"- [宏观与板块]({day}_macro_sector.md)",
        f"- [个股技术面与基本面]({day}_stocks.md)",
        f"- [每日新高股票]({day}_new_highs.md)",
        f"- [每日新低股票]({day}_new_lows.md)",
        "",
        "本索引由本地缓存信号生成；不包含未验证的外部数据。",
    ]
    (month_dir / f"{day}_index.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    (args.output_dir / "latest_index.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    print(f"Wrote {month_dir / f'{day}_index.md'}")
    print(f"Wrote {args.output_dir / 'latest_index.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
