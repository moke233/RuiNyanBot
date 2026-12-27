# stock_watch_daemon.py —— 股票盯盘本地守护（触发才唤醒智能体）

本地脚本交易时段查价比对阈值/网格，触发才写唤醒队列唤醒智能体判断提醒；脚本**不自动发提醒、不替任何人下单**。没触发只写日志和状态文件，零 token 空转，替代「定时唤醒智能体查价」那类空转 cron。

## 怎么跑

```bash
python3 tools/stock_watch_daemon.py --selftest        # 离线自测（mock 行情解析+阈值/网格判定+去重）
python3 tools/stock_watch_daemon.py --once --dry-run  # 真查一次新浪行情，只判定不写队列
python3 tools/stock_watch_daemon.py --once            # 真查一次（时段外也查、但不触发）
python3 tools/stock_watch_daemon.py --live            # 常驻：时段内查价、触发写唤醒队列
python3 tools/stock_watch_daemon.py --live --config /path/to/stock_watch_config.json
```

常驻建议 nohup 或并入看门狗拉起（挂了自动重启），日志重定向到 `data/stock_watch_daemon.log`：

```bash
nohup python3 tools/stock_watch_daemon.py --live >> data/stock_watch_daemon.log 2>&1 &
```

## 配置

复制 `tools/stock_watch_config.example.json` 到 `data/stock_watch_config.json`（权限 0600）再改真实值。**真实持仓代码/阈值/网格只放私有配置，不要写进公开仓**；仓内模板只有示例代码。

- `enabled`：总开关，`false` 时写状态后退出、不查价。
- `interval_seconds`：交易时段内查价间隔（默认 300 秒）；查价失败指数退避、封顶 30 分钟。
- `timezone` / `weekdays`（周一=0）/ `trading_sessions`：只在工作日交易时段查价（默认 9:30-11:30、13:00-15:00 Asia/Shanghai），时段外每分钟醒来更新心跳、**不查价**。
- `wake_queue` / `status_path`：唤醒队列与状态文件路径，相对路径按仓库/桥接根目录解析。
- `symbols[]`：`code` 带市场前缀（`sz002xxx`/`sh601xxx`/`sh518xxx` 形式），`name` 仅展示（以行情返回名为准核对代码没填错）。
  - `thresholds`：`change_pct_up`/`change_pct_down` 单日涨跌幅阈值（%），`price_above`/`price_below` 价格上下限；不需要的填 `null`。
  - `grid`：`base` 基准价、`buy_price`/`sell_price` 网格买卖价、`range_low`/`range_high` 区间（超出触发 `grid_out_of_range`），`near_pct` 接近买卖价多少 % 内提前触发 `grid_buy_near`/`grid_sell_near`（可选）。
  - `note`：随触发条目带给智能体的判断提示（如「先核对网格是否已自动成交」），私有口径写私有配置。

## 行情源

新浪行情 `hq.sinajs.cn/list=<代码,...>`，一次请求查全部标的，必须带 `Referer: https://finance.sina.com.cn/` 否则 403；返回 GBK 编码，字段为名称/今开/昨收/现价/最高/最低/…/日期/时间，涨跌幅按昨收算。停牌（现价 0）跳过判定。

## 触发与去重

触发类型：`change_pct_up`、`change_pct_down`、`price_above`、`price_below`、`grid_buy`、`grid_buy_near`、`grid_sell`、`grid_sell_near`、`grid_out_of_range`。

- 只有 `--live` 且交易时段内才写唤醒队列（jsonl，每行一条：`kind=stock_trigger`、代码/名称/触发类型/现价/涨跌幅/说明/note/summary）；`--dry-run` 只打印 `dry_run_would_wake`，时段外 `--once` 打印 `suppressed_outside_trading`。
- 同一触发（日期+代码+触发类型）同一天只写一次，状态文件 `fired` 记录去重（保留 7 天）；dry-run 和时段外判定不占去重名额。
- 状态文件 `stock_watch_status.json`：`enabled`、进程心跳 `heartbeat`、最近查价 `last_check` 与 `last_quotes`、最近触发 `last_trigger`、去重记录 `fired`；不含持仓数量与成本。
- 智能体被唤醒后读队列条目判断是否提醒、给什么建议；提醒口径（先核对条件单是否已成交、优先级、股数建议等）是智能体/私有配置的事，脚本不参与。
