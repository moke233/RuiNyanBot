#!/usr/bin/env python3
"""寒霜启示录 (Whiteout Survival) 活动日历查询。

用法:
  python3 wos_events.py today
  python3 wos_events.py week
  python3 wos_events.py next bear
  python3 wos_events.py list
可选: --date YYYY-MM-DD（按北京时间该日查） --anchor 2026-12-15T14:00:00Z（临时熊坑锚点）
数据: data/wos_events.json（熊坑锚点填 bear_anchor_utc）
口径: 游戏日 00:00 UTC 重置 = 北京时间 08:00。双周/四周类各区相位不同，只标可能/需确认。
"""
import argparse, json, os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
UTC = timezone.utc
DATA = Path(__file__).resolve().parent / "data" / "wos_events.json"
WD_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def load():
    with open(DATA, encoding="utf-8") as f:
        return json.load(f)


def parse_iso(s):
    s = s.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def fmt_bj(dt_utc):
    b = dt_utc.astimezone(BJ)
    return f"{b:%Y-%m-%d} {WD_ZH[b.weekday()]} {b:%H:%M} 北京时间"


def discord_ts(dt_utc):
    return f"<t:{int(dt_utc.timestamp())}:F>"


def bear_anchors(data, cli_anchor=None):
    if cli_anchor:
        return [parse_iso(cli_anchor)]
    env = os.environ.get("WOS_BEAR_ANCHOR_UTC")
    if env:
        return [parse_iso(env)]
    anchors = []
    if data.get("bear_anchor_utc"):
        anchors.append(parse_iso(data["bear_anchor_utc"]))
    for a in data.get("bear_anchors_utc") or []:
        if a:
            anchors.append(parse_iso(a))
    return anchors


def next_bear_times(data, now_utc, cli_anchor=None, count=1):
    anchors = bear_anchors(data, cli_anchor)
    if not anchors:
        return None
    period = timedelta(hours=float(data.get("bear_period_hours") or 47.5))
    out = []
    for anchor in anchors:
        k = 0
        if now_utc > anchor:
            k = int((now_utc - timedelta(minutes=30) - anchor) / period)
            if anchor + k * period <= now_utc - timedelta(minutes=30):
                k += 1
        out.append([anchor + (k + i) * period for i in range(count)])
    return out


def cmd_next_bear(data, now_utc, cli_anchor=None):
    res = next_bear_times(data, now_utc, cli_anchor, count=3)
    if res is None:
        print("熊坑：还没校准锚点，算不了——熊坑没有全球统一时刻，是联盟 R4/R5 定的。")
        print(f"把联盟任意一次实际开坑时刻填进 {DATA} 的 bear_anchor_utc，")
        print('格式如 "2026-12-15T14:00:00Z"（UTC；北京时间减 8 小时）。')
        print("若联盟固定钟点隔天开，再把 bear_period_hours 改成 48（默认 47.5）。")
        return 2
    period = data.get("bear_period_hours") or 47.5
    for i, times in enumerate(res, 1):
        label = f"熊坑{i}" if len(res) > 1 else "熊坑"
        t = times[0]
        if t <= now_utc < t + timedelta(minutes=30):
            print(f"{label}：正在进行！{fmt_bj(t)} 开的 {discord_ts(t)}，30 分钟窗口")
        else:
            delta = t - now_utc
            h = int(delta.total_seconds() // 3600)
            m = int(delta.total_seconds() % 3600 // 60)
            print(f"{label}下次：{fmt_bj(t)}（{t:%Y-%m-%d %H:%M} UTC）{discord_ts(t)}，还有约 {h} 小时 {m} 分")
        for t2 in times[1:]:
            print(f"  再下次：{fmt_bj(t2)} {discord_ts(t2)}")
    print(f"（按每 {period} 小时一期从锚点推算；联盟改时间后需重新校准锚点）")
    return 0


def events_on_utc_day(data, utc_date):
    wd = utc_date.isoweekday()
    sure, maybe = [], []
    for ev in data["events"]:
        if ev["id"] == "bear_trap":
            continue
        if wd not in (ev.get("weekdays_utc") or []):
            continue
        line = f"{ev['name_zh']}（{ev['name_en']}）— {ev['utc_time']}"
        if ev["schedule_type"] == "weekly":
            sure.append(line)
        elif ev["schedule_type"] == "conditional_weekday":
            maybe.append(line + f"【条件：{ev.get('condition', '')}】")
        else:
            maybe.append(line + "【双周/四周轮换，各区相位不同，需游戏内确认是不是这周】")
    if wd in (4, 6):
        maybe.append("峡谷会战（Canyon Clash）— 每月一次；星期来源冲突（官方帮助中心记周四战斗，Wiki 记周六战斗），未核实，看游戏内")
    return sure, maybe


def bear_line(data, now_utc, cli_anchor=None):
    res = next_bear_times(data, now_utc, cli_anchor, count=1)
    if res is None:
        return "熊坑：未校准锚点，时刻未知（联盟自定；填 data/wos_events.json 的 bear_anchor_utc 后可查）"
    parts = []
    for i, times in enumerate(res, 1):
        t = times[0]
        tag = f"熊坑{i}" if len(res) > 1 else "熊坑"
        if t <= now_utc < t + timedelta(minutes=30):
            parts.append(f"{tag}正在进行（{fmt_bj(t)} 开）{discord_ts(t)}")
        else:
            parts.append(f"{tag}下次 {fmt_bj(t)} {discord_ts(t)}")
    return "；".join(parts)


def cmd_today(data, now_utc, cli_anchor=None):
    print(f"现在：{fmt_bj(now_utc)}（{now_utc:%Y-%m-%d %H:%M} UTC，游戏日{WD_ZH[now_utc.weekday()]}；游戏日每天北京时间 08:00 重置）")
    sure, maybe = events_on_utc_day(data, now_utc.date())
    print(f"\n【当前游戏日（UTC {WD_ZH[now_utc.weekday()]}）确定有的】")
    print("\n".join(f"- {s}" for s in sure) or "- （无每周固定项）")
    print("\n【可能有 / 需确认】")
    print("\n".join(f"- {s}" for s in maybe) or "- （无）")
    print(f"\n{bear_line(data, now_utc, cli_anchor)}")
    print("注：北京时间今天跨两个游戏日（08:00 前属昨天 UTC）；双周/四周活动以游戏内活动日历为准。")


def cmd_week(data, now_utc, cli_anchor=None):
    print("未来 7 天（按游戏日 UTC 列，括号内为该游戏日开始的北京时间）：")
    for i in range(7):
        day_start_utc = (now_utc + timedelta(days=i)).replace(hour=0, minute=0, second=0, microsecond=0)
        bj_start = day_start_utc.astimezone(BJ)
        sure, maybe = events_on_utc_day(data, day_start_utc.date())
        print(f"\n{day_start_utc:%Y-%m-%d} UTC {WD_ZH[day_start_utc.weekday()]}（北京时间 {bj_start:%m-%d %H:%M} 起）")
        for s in sure:
            print(f"  ● {s}")
        for s in maybe:
            print(f"  ○ {s}")
        if not sure and not maybe:
            print("  （无固定项）")
    print(f"\n{bear_line(data, now_utc, cli_anchor)}")
    print("●=每周固定 ○=条件/轮换，需游戏内确认。熊坑/乔伊开场时刻联盟自定。")


def cmd_list(data):
    for ev in data["events"]:
        mark = "已核实" if ev.get("verified") else "未核实"
        print(f"\n{ev['name_zh']} / {ev['name_en']} [{mark}] 可信度：{ev.get('confidence', '')}")
        print(f"  周期：{ev['cycle']}")
        print(f"  时间：{ev['utc_time']}")
        print(f"  说明：{ev['description']}")
        print(f"  来源：{' ; '.join(ev['sources'])}")
    cn = data.get("wujin_dongri_cn") or {}
    print(f"\n{cn.get('name_zh', '')} [未核实] {cn.get('status', '')}")
    for n in cn.get("notes", []):
        print(f"  - {n}")


def main(argv=None):
    p = argparse.ArgumentParser(description="寒霜启示录活动日历查询")
    p.add_argument("cmd", nargs="?", default="today", choices=["today", "week", "next", "list"])
    p.add_argument("what", nargs="?", default=None, help="next 后面跟 bear")
    p.add_argument("--date", default=None, help="按北京时间 YYYY-MM-DD 查（取该日 12:00 北京时间）")
    p.add_argument("--anchor", default=None, help="临时熊坑锚点 ISO UTC，如 2026-12-15T14:00:00Z")
    args = p.parse_args(argv)
    data = load()
    if args.date:
        now_utc = datetime.strptime(args.date, "%Y-%m-%d").replace(hour=12, tzinfo=BJ).astimezone(UTC)
    else:
        now_utc = datetime.now(UTC)
    if args.cmd == "today":
        cmd_today(data, now_utc, args.anchor)
    elif args.cmd == "week":
        cmd_week(data, now_utc, args.anchor)
    elif args.cmd == "list":
        cmd_list(data)
    elif args.cmd == "next":
        if args.what in (None, "bear", "熊坑", "熊"):
            return cmd_next_bear(data, now_utc, args.anchor)
        print(f"next 目前只支持 bear（熊坑），不支持：{args.what}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
