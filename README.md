# Stock Daily Signal System

这是一个本地每日投研信号系统：脚本负责拉取行情和计算技术指标，Cursor 负责基于结构化数据生成观点连续的日报。

## 这是不是量化交易

当前不是完整量化交易，更准确是：

```text
自动化投研 + 技术信号监控 + 人工决策
```

只有当系统具备固定策略、回测、风控、自动下单、执行监控和归因复盘时，才接近量化交易。当前阶段不要自动下单。

## 目录

```text
config/watchlist.json          股票池、指数、板块逻辑
config/rules.json              超卖、过热、右侧回踩、动作规则
config/power_sector_watchlist.json 电力板块催化剂、核心标的和买入区间
prompts/daily_report_prompt.md Cursor 日报分析模板
scripts/stock_daily_signals.py 拉取数据并计算技术指标
scripts/power_sector_daily_report.py 生成电力板块专题日报
scripts/build_cursor_prompt.py 组合历史报告和今日信号，生成 prompt
scripts/run_cursor_daily_report.py 可选调用 Cursor SDK 生成日报
reports/data/YYYY-MM/          中间 JSON、prompt 月度归档
reports/daily/YYYY-MM/         每日最终报告月度归档
logs/                          cron 日志
```

## 每日运行

先在项目根目录执行：

```bash
python scripts/stock_daily_signals.py
python scripts/power_sector_daily_report.py
python scripts/build_cursor_prompt.py
```

这会生成：

```text
reports/data/latest_signals.json
reports/data/latest_signal_summary.md
reports/data/latest_cursor_prompt.md
reports/daily/latest_power_sector.md
reports/daily/latest.md
reports/daily/YYYY-MM/YYYY-MM-DD.md
reports/daily/YYYY-MM/YYYY-MM-DD_power_sector.md
```

如果当天不是 A 股交易日，pipeline 会直接跳过，不生成新的报告。

如果已安装 Cursor SDK 并设置 `CURSOR_API_KEY`：

```bash
python scripts/run_cursor_daily_report.py --build-prompt
```

如果没有配置 SDK，就把 `reports/data/latest_cursor_prompt.md` 里的内容发给 Cursor。

## 电力板块专题日报

电力专题由 `config/power_sector_watchlist.json` 驱动，覆盖电力ETF、南网储能、南网数字、南网科技、南网能源、长江电力、国投电力、华能国际、中国广核等标的。脚本每天抓取最新价格和前复权日K，结合固定催化剂框架输出：

- 哪些标的进入第一买入区或深度买入区。
- 哪些标的仍在高位，需要等待回调。
- 哪些个股明显优于电力ETF，哪些不如ETF或只适合观察。
- ETF与个股的保守/基准/激进配置模板。

单独触发：

```bash
python scripts/power_sector_daily_report.py
```

## Cron 定时任务

建议在交易日收盘后执行，不要盘中用噪声信号做结论。

```bash
crontab -e
```

加入：

```bash
0 14 * * 1-5 cd /home/haojiema/code/myself/stock && scripts/run_daily_pipeline.sh >> logs/daily_pipeline.log 2>&1
```

如果没有 `cursor-sdk` 或 `CURSOR_API_KEY`，默认仍会生成规则摘要和 prompt；设置 `RUN_CURSOR_REPORT=1` 后才会调用 Cursor SDK 生成最终 AI 日报：

```bash
0 14 * * 1-5 cd /home/haojiema/code/myself/stock && RUN_CURSOR_REPORT=1 scripts/run_daily_pipeline.sh >> logs/daily_pipeline.log 2>&1
```

## Cursor SDK 配置

安装：

```bash
pip install cursor-sdk
```

设置环境变量：

```bash
export CURSOR_API_KEY="your_api_key"
export CURSOR_MODEL="composer-2.5"
```

更稳的方式是把环境变量放进你自己的 shell 配置或 cron 可读取的安全位置，不要提交到 git。

## 信号含义

- `买入观察`：超卖后动能改善，或进入明确右侧回踩结构。
- `加仓观察`：右侧趋势中回踩不破 MA10/MA20，且未明显过热。
- `持有/观望`：信号混合，没有清晰触发。
- `减仓观察`：RSI/KDJ/BOLL/MA20 乖离显示过热。
- `观望/风控`：跌破关键均线或右侧结构不足。

## 重要限制

- 新闻和财报接口不稳定，脚本只记录可抓取到的最近新闻；没有抓到时不代表没有消息。
- 全球指数默认使用 AKShare/Sina 的美股指数和港股指数接口；SOX 使用 AKShare/EastMoney 宏观接口。Yahoo 只作为最后兜底，可能受网络限制。
- A股行情主要使用 AKShare/EastMoney 来源，接口异常时应复核券商软件。
- 报告只能作为投研辅助，不构成无条件买卖指令。
