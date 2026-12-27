#!/usr/bin/env python3
"""股票盯盘本地守护进程（零 token 空转，触发才唤醒智能体）。

本地脚本只在工作日交易时段（默认 9:30-11:30、13:00-15:00，
Asia/Shanghai，可配）按间隔查新浪行情，比对配置里的涨跌幅/价格
阈值与网格买卖价；时段外休眠不查价。触发时只往唤醒队列
（jsonl）写一条，由智能体被唤醒后判断是否提醒、怎么提醒——
脚本不自动发提醒、不替任何人下单。同一触发同一天只写一次
（状态文件 fired 记录去重）。

真实持仓代码/阈值/网格只放私有配置（如 data/stock_watch_config.json，
权限 0600），不要写进公开仓；仓内只有
tools/stock_watch_config.example.json 示例模板。状态文件只记
enabled/心跳/最近查价/最近触发/去重记录，不含持仓与成本。

用法：
  python3 tools/stock_watch_daemon.py --selftest          # 离线自测
  python3 tools/stock_watch_daemon.py --once --dry-run    # 真查一次、只判定不写队列
  python3 tools/stock_watch_daemon.py --once              # 真查一次（时段外只查不触发）
  python3 tools/stock_watch_daemon.py --live              # 常驻：时段内查价、触发写队列
  python3 tools/stock_watch_daemon.py --live --config /path/to/stock_watch_config.json
"""
import argparse
import json
import os
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# 仓内在 tools/ 下则根目录为上一级；本机实装在桥接根目录则就是所在目录。
BASE = os.path.dirname(SCRIPT_DIR) if os.path.basename(SCRIPT_DIR) == "tools" else SCRIPT_DIR
SINA_URL = "https://hq.sinajs.cn/list="
DEFAULT_SESSIONS = [["09:30", "11:30"], ["13:00", "15:00"]]


def log(msg):
    print(f"{datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()} {msg}", flush=True)


def resolve_path(path, default_rel):
    """配置里的相对路径按 BASE 解析；绝对路径原样用。"""
    p = path or default_rel
    return p if os.path.isabs(p) else os.path.join(BASE, p)


def default_config_path():
    for cand in (os.path.join(BASE, "data", "stock_watch_config.json"),
                 os.path.join(BASE, "tools", "stock_watch_config.example.json"),
                 os.path.join(SCRIPT_DIR, "stock_watch_config.example.json")):
        if os.path.exists(cand):
            return cand
    return os.path.join(BASE, "data", "stock_watch_config.json")


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.setdefault("enabled", True)
    cfg.setdefault("interval_seconds", 300)
    cfg.setdefault("timezone", "Asia/Shanghai")
    cfg.setdefault("weekdays", [0, 1, 2, 3, 4])  # 周一=0
    cfg.setdefault("trading_sessions", DEFAULT_SESSIONS)
    cfg.setdefault("symbols", [])
    return cfg


def parse_hm(s):
    h, m = str(s).split(":")
    return dtime(int(h), int(m))


def in_trading_time(cfg, now):
    """now 为带时区的 datetime；工作日且落在任一交易时段内（含端点）。"""
    if now.weekday() not in cfg["weekdays"]:
        return False
    t = now.time()
    return any(parse_hm(a) <= t <= parse_hm(b) for a, b in cfg["trading_sessions"])


def parse_sina(text):
    """解析新浪行情文本 -> {code: quote}。

    行格式：var hq_str_sz000001="名称,今开,昨收,现价,最高,最低,...,日期,时间,00";
    字段下标：0 名称 1 今开 2 昨收 3 现价 4 最高 5 最低 30 日期 31 时间。
    停牌/无数据时现价为 0，change_pct 记 None，判定层跳过。
    """
    quotes = {}
    for line in text.strip().splitlines():
        line = line.strip()
        if '="' not in line:
            continue
        head, _, rest = line.partition('="')
        code = head.rsplit("_", 1)[-1].strip()
        fields = rest.rstrip('";').split(",")
        if len(fields) < 6 or not fields[0]:
            continue
        try:
            prev_close = float(fields[2])
            price = float(fields[3])
        except ValueError:
            continue
        change_pct = ((price - prev_close) / prev_close * 100
                      if prev_close > 0 and price > 0 else None)
        quotes[code] = {
            "code": code, "name": fields[0], "price": price,
            "prev_close": prev_close, "change_pct": change_pct,
            "quote_date": fields[30] if len(fields) > 30 else "",
            "quote_time": fields[31] if len(fields) > 31 else "",
        }
    return quotes


def fetch_quotes(codes, timeout=15):
    """一次请求查全部代码；新浪接口必须带 Referer，否则 403。"""
    url = SINA_URL + ",".join(codes)
    req = urllib.request.Request(url, headers={
        "Referer": "https://finance.sina.com.cn/",
        "User-Agent": "Mozilla/5.0 (stock-watch-daemon)",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return parse_sina(raw.decode("gbk", errors="replace"))


def evaluate(sym, quote):
    """比对单个标的的阈值/网格，返回触发列表 [{trigger, detail}]。"""
    out = []
    price, chg = quote["price"], quote["change_pct"]
    if price <= 0 or chg is None:
        return out
    th = sym.get("thresholds") or {}
    if th.get("change_pct_up") is not None and chg >= th["change_pct_up"]:
        out.append({"trigger": "change_pct_up",
                    "detail": f"涨幅 {chg:+.2f}% >= 阈值 {th['change_pct_up']:+.2f}%"})
    if th.get("change_pct_down") is not None and chg <= th["change_pct_down"]:
        out.append({"trigger": "change_pct_down",
                    "detail": f"跌幅 {chg:+.2f}% <= 阈值 {th['change_pct_down']:+.2f}%"})
    if th.get("price_above") is not None and price >= th["price_above"]:
        out.append({"trigger": "price_above",
                    "detail": f"现价 {price} >= 上限 {th['price_above']}"})
    if th.get("price_below") is not None and price <= th["price_below"]:
        out.append({"trigger": "price_below",
                    "detail": f"现价 {price} <= 下限 {th['price_below']}"})
    grid = sym.get("grid") or {}
    buy, sell = grid.get("buy_price"), grid.get("sell_price")
    near = grid.get("near_pct")  # 接近买卖价（%）提前提醒，可选
    if buy is not None:
        if price <= buy:
            out.append({"trigger": "grid_buy",
                        "detail": f"现价 {price} <= 网格买入价 {buy}（基准 {grid.get('base')}）"})
        elif near and price <= buy * (1 + near / 100):
            out.append({"trigger": "grid_buy_near",
                        "detail": f"现价 {price} 接近网格买入价 {buy}（{near}% 内）"})
    if sell is not None:
        if price >= sell:
            out.append({"trigger": "grid_sell",
                        "detail": f"现价 {price} >= 网格卖出价 {sell}（基准 {grid.get('base')}）"})
        elif near and price >= sell * (1 - near / 100):
            out.append({"trigger": "grid_sell_near",
                        "detail": f"现价 {price} 接近网格卖出价 {sell}（{near}% 内）"})
    lo, hi = grid.get("range_low"), grid.get("range_high")
    if (lo is not None and price < lo) or (hi is not None and price > hi):
        out.append({"trigger": "grid_out_of_range",
                    "detail": f"现价 {price} 超出网格区间 {lo}-{hi}"})
    return out


def load_status(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_status(path, status):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def prune_fired(status, today):
    """去重记录只留最近 7 天，防状态文件无限长。"""
    fired = status.get("fired") or {}
    status["fired"] = {k: v for k, v in fired.items()
                       if k[:10] >= _days_ago(today, 7)}


def _days_ago(today_str, days):
    from datetime import date, timedelta
    y, m, d = (int(x) for x in today_str.split("-"))
    return (date(y, m, d) - timedelta(days=days)).isoformat()


def run_round(cfg, status, status_path, queue_path, live, now):
    """查一次价并判定。live 且交易时段内才写唤醒队列并记去重；
    dry-run / 时段外只判定打印，不写队列、不占去重名额。"""
    codes = [s["code"] for s in cfg["symbols"]]
    quotes = fetch_quotes(codes)
    trading = in_trading_time(cfg, now)
    today = now.strftime("%Y-%m-%d")
    fired = status.setdefault("fired", {})
    results = []
    for sym in cfg["symbols"]:
        q = quotes.get(sym["code"])
        if not q:
            log(f"no quote for {sym['code']} ({sym.get('name', '')})")
            continue
        chg = f"{q['change_pct']:+.2f}%" if q["change_pct"] is not None else "n/a"
        log(f"{q['code']} {q['name']} price={q['price']} change={chg} "
            f"quote={q['quote_date']} {q['quote_time']}")
        for hit in evaluate(sym, q):
            key = f"{today}:{sym['code']}:{hit['trigger']}"
            entry = {"code": sym["code"], "name": q["name"],
                     "trigger": hit["trigger"], "detail": hit["detail"],
                     "price": q["price"], "change_pct": q["change_pct"],
                     "dedup_key": key, "note": sym.get("note", "")}
            if key in fired:
                entry["action"] = "dedup_skip"
            elif not trading:
                entry["action"] = "suppressed_outside_trading"
            elif not live:
                entry["action"] = "dry_run_would_wake"
            else:
                entry["action"] = "wake_written"
                fired[key] = now.isoformat()
                os.makedirs(os.path.dirname(queue_path) or ".", exist_ok=True)
                with open(queue_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(
                        {"ts": time.time(), "date": today,
                         "kind": "stock_trigger", **entry,
                         "summary": (f"{q['name']}({sym['code']}) {hit['detail']}；"
                                     "脚本不自动发提醒、不替下单，"
                                     "请智能体判断是否提醒。")},
                        ensure_ascii=False) + "\n")
                status["last_trigger"] = {"at": now.isoformat(), **entry}
            log(f"trigger {entry['action']}: {key} {hit['detail']}")
            results.append(entry)
    status["last_check"] = now.isoformat()
    status["last_quotes"] = {c: {k: q[k] for k in
                                 ("name", "price", "change_pct",
                                  "quote_date", "quote_time")}
                             for c, q in quotes.items()}
    prune_fired(status, today)
    save_status(status_path, status)
    return quotes, results, trading


def selftest():
    """离线自测：mock 行情解析 + 阈值/网格判定 + 去重 + 时段判定。"""
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print(f"{'PASS' if cond else 'FAIL'} {name}")

    mock = ('var hq_str_sz000001="示例甲,10.00,10.00,9.40,10.10,9.35,'
            '9.40,9.41,1000,9400,100,9.40,0,0,0,0,0,0,0,0,100,9.41,'
            '0,0,0,0,0,0,0,0,2026-01-05,10:00:00,00";\n'
            'var hq_str_sh510300="示例乙,4.00,4.00,4.20,4.25,3.98,'
            '4.20,4.21,1000,4200,100,4.20,0,0,0,0,0,0,0,0,100,4.21,'
            '0,0,0,0,0,0,0,0,2026-01-05,10:00:00,00";\n')
    quotes = parse_sina(mock)
    check("parse two quotes", len(quotes) == 2)
    check("parse price/name", quotes["sz000001"]["price"] == 9.40
          and quotes["sz000001"]["name"] == "示例甲")
    check("parse change_pct -6%", abs(quotes["sz000001"]["change_pct"] + 6.0) < 1e-9)

    sym_a = {"code": "sz000001", "name": "示例甲",
             "thresholds": {"change_pct_down": -3.0, "price_below": 9.5},
             "grid": {"base": 10.0, "buy_price": 9.5, "sell_price": 10.5,
                      "range_low": 9.0, "range_high": 11.0, "near_pct": 1.0}}
    trig = {h["trigger"] for h in evaluate(sym_a, quotes["sz000001"])}
    check("threshold+grid_buy hits",
          trig == {"change_pct_down", "price_below", "grid_buy"})

    sym_b = {"code": "sh510300", "name": "示例乙",
             "thresholds": {"change_pct_up": 3.0},
             "grid": {"base": 4.0, "buy_price": 3.9, "sell_price": 4.24,
                      "range_low": 3.8, "range_high": 4.3, "near_pct": 1.0}}
    trig_b = {h["trigger"] for h in evaluate(sym_b, quotes["sh510300"])}
    check("change_pct_up+grid_sell_near hits",
          trig_b == {"change_pct_up", "grid_sell_near"})

    quiet = dict(quotes["sh510300"], price=4.01, change_pct=0.25)
    check("no trigger when quiet", evaluate(sym_b, quiet) == [])
    halted = dict(quotes["sh510300"], price=0.0, change_pct=None)
    check("halted quote skipped", evaluate(sym_b, halted) == [])

    cfg = {"weekdays": [0, 1, 2, 3, 4], "trading_sessions": DEFAULT_SESSIONS}
    tz = ZoneInfo("Asia/Shanghai")
    check("trading Tue 10:00", in_trading_time(cfg, datetime(2026, 1, 6, 10, 0, tzinfo=tz)))
    check("lunch break excluded", not in_trading_time(cfg, datetime(2026, 1, 6, 12, 0, tzinfo=tz)))
    check("after close excluded", not in_trading_time(cfg, datetime(2026, 1, 6, 15, 30, tzinfo=tz)))
    check("weekend excluded", not in_trading_time(cfg, datetime(2026, 1, 3, 10, 0, tzinfo=tz)))

    # 去重：同一触发同日第二次 live 轮次不再写队列（mock 掉查价）。
    global fetch_quotes
    real_fetch = fetch_quotes
    fetch_quotes = lambda codes, timeout=15: quotes
    try:
        with tempfile.TemporaryDirectory() as td:
            status_path = os.path.join(td, "status.json")
            queue_path = os.path.join(td, "queue.jsonl")
            cfg2 = dict(cfg, symbols=[sym_a])
            now = datetime(2026, 1, 6, 10, 0, tzinfo=tz)
            status = {"enabled": True, "fired": {}}
            _, r1, _ = run_round(cfg2, status, status_path, queue_path, True, now)
            _, r2, _ = run_round(cfg2, status, status_path, queue_path, True, now)
            lines = open(queue_path, encoding="utf-8").read().strip().splitlines()
            check("first round writes wake queue",
                  all(e["action"] == "wake_written" for e in r1) and len(lines) == len(r1))
            check("second round deduped same day",
                  all(e["action"] == "dedup_skip" for e in r2)
                  and len(open(queue_path, encoding="utf-8").read().strip().splitlines()) == len(lines))
            # 时段外：只判定不写队列、不占去重名额
            status2 = {"enabled": True, "fired": {}}
            _, r3, trading3 = run_round(cfg2, status2, status_path, queue_path,
                                        True, datetime(2026, 1, 6, 16, 0, tzinfo=tz))
            check("outside trading suppressed, no dedup mark",
                  not trading3 and r3
                  and all(e["action"] == "suppressed_outside_trading" for e in r3)
                  and status2["fired"] == {})
            # dry-run：时段内也不写队列
            status3 = {"enabled": True, "fired": {}}
            _, r4, _ = run_round(cfg2, status3, status_path, queue_path, False, now)
            check("dry-run would wake only",
                  r4 and all(e["action"] == "dry_run_would_wake" for e in r4)
                  and status3["fired"] == {})
    finally:
        fetch_quotes = real_fetch

    print(f"selftest: {sum(ok)}/{len(ok)} passed")
    return 0 if all(ok) else 1



def watch_switch_enabled(data_dir, key):
    """读菜单开关位 data/watch_switches.json，缺文件/缺项默认开。"""
    try:
        d = json.load(open(os.path.join(data_dir, "watch_switches.json"), encoding="utf-8"))
        return bool((d.get(key) or {}).get("enabled", True))
    except Exception:
        return True

def main():
    ap = argparse.ArgumentParser(description="股票盯盘本地守护进程")
    ap.add_argument("--live", action="store_true",
                    help="常驻真跑：交易时段查价、触发写唤醒队列")
    ap.add_argument("--dry-run", action="store_true",
                    help="干跑：查价判定但不写队列（默认）")
    ap.add_argument("--once", action="store_true",
                    help="只查一轮就退出（时段外也查、但不触发）")
    ap.add_argument("--config", default=None,
                    help="配置文件路径（默认 data/stock_watch_config.json，"
                         "缺失时用仓内示例模板）")
    ap.add_argument("--selftest", action="store_true", help="离线自测后退出")
    a = ap.parse_args()
    if a.selftest:
        return selftest()

    cfg_path = a.config or default_config_path()
    cfg = load_config(cfg_path)
    tz = ZoneInfo(cfg["timezone"])
    status_path = resolve_path(cfg.get("status_path"), "data/stock_watch_status.json")
    queue_path = resolve_path(cfg.get("wake_queue"), "data/stock_wake_queue.jsonl")
    live = a.live and not a.dry_run
    status = load_status(status_path)
    status["enabled"] = bool(cfg["enabled"])
    status.setdefault("fired", {})
    if not cfg["enabled"]:
        status["heartbeat"] = datetime.now(tz).isoformat()
        save_status(status_path, status)
        log("stock_watch disabled（配置 enabled=false，不查价）")
        return 0
    if not cfg["symbols"]:
        log("stock_watch: 配置里没有 symbols，无事可盯")
        return 1
    log(f"stock_watch start config={cfg_path} symbols="
        f"{[s['code'] for s in cfg['symbols']]} live={live} once={a.once}")

    failures = 0
    was_trading = None
    while True:
        now = datetime.now(tz)
        status["heartbeat"] = now.isoformat()
        status["enabled"] = True
        save_status(status_path, status)
        if not a.once and not watch_switch_enabled(os.path.dirname(status_path), "stock"):
            status["enabled"] = False; save_status(status_path, status)
            time.sleep(60); continue
        trading = in_trading_time(cfg, now)
        if trading or a.once:
            try:
                _, results, _ = run_round(cfg, status, status_path,
                                          queue_path, live, now)
                failures = 0
                log(f"round ok trading={trading} triggers={len(results)}")
            except Exception as e:  # 查价失败退避，封顶 30 分钟防限频
                failures += 1
                log(f"round failed failures={failures}: {e}")
            if a.once:
                return 0 if failures == 0 else 1
            interval = cfg["interval_seconds"]
            if failures:
                interval = min(interval * (2 ** min(failures, 4)), 1800)
            time.sleep(interval)
        else:
            if a.once:  # 不会走到：once 上面已查
                return 0
            if was_trading is not False:  # 只在进入时段外时打一条，防日志刷屏
                log("outside trading hours, sleep (no quote fetch)")
            time.sleep(60)  # 时段外每分钟醒来更新心跳、等开盘，不查价
        was_trading = trading


if __name__ == "__main__":
    sys.exit(main())
