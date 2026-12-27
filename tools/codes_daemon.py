#!/usr/bin/env python3
"""兑换码巡检本地守护进程（零 token 空转样板）。

平时每 5 分钟一轮跑 core/codes_watch.py 抓取去重比对，前瞻直播
时段（状态文件 schedule 窗口内）每 1 分钟蹲守；各源错开/缓存/
失败退避在 codes_watch 内部按源间隔处理，本守护只负责节奏与
失败退避。没新码只写日志、不唤醒智能体；有新码才往唤醒队列
（data/codes_wake_queue.jsonl）写一条，智能体被唤醒润色文案
推送，或由 codes_watch 脚本模板直发兜底（--live 时脚本已直发，
队列条目只作通知/复核）。每轮还解析 codes_watch 的
[source-health] 每源状态行（成功/返回空/超时/报错），维护
codes_health.json（每源最后成功时间/连续失败数/状态/最后错误）；
连续失败达阈值（--health-threshold，默认 3）判定源挂了，往唤醒
队列写一条 source_down（带最后成功时间）报主人、只报一次，
恢复写一条 source_recovered；单源挂不影响其他源推送。
看门狗盯本进程，挂了自动拉起
（systemd 单元见 tools/systemd/codes-daemon.service.example，
或并入 tools/watchdog 配置）。

这也是纯本地模式「定期抓取」三类的实装样板：
- 数据同步（如角色数据周更）：低频、失败退避、成功才通知；
- 时效巡检（如兑换码）：中频、前瞻加密、没变化只写日志；
- 实时查询（如面板/天气）：不预抓，指令触发时现查。
三类频率与开关可配（--interval/--preview-interval/--enabled），
全关就只剩本地数据秒回。

用法：
  python3 tools/codes_daemon.py --once --dry-run   # 单轮干跑验证
  python3 tools/codes_daemon.py --live             # 常驻真发
  python3 tools/codes_daemon.py --live --codes-watch /path/to/codes_watch.py
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_WATCH = os.path.join(BASE, "core", "codes_watch.py")
STATE = os.path.join(BASE, "data", "codes_state.json")
WAKE_QUEUE = os.environ.get("CODES_WAKE_QUEUE") or os.path.join(BASE, "data", "codes_wake_queue.jsonl")
LOG = os.environ.get("CODES_DAEMON_LOG") or os.path.join(BASE, "data", "codes_daemon.log")
NEW_MARKERS = ("[dry-run qq send-group", "[dry-run discord send-channel",
               "[deferred pushed]")
HEALTH_THRESHOLD = int(os.environ.get("CODES_HEALTH_THRESHOLD") or 3)


def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def in_preview_window(state_path=STATE, now=None):
    """状态文件 schedule 里有未结束的前瞻排期窗口 -> 加密蹲守。"""
    try:
        d = json.load(open(state_path, encoding="utf-8"))
    except Exception:
        return False
    now = now or time.time()
    for item in d.get("schedule") or []:
        if not isinstance(item, dict):
            continue
        start = item.get("start_ts") or item.get("live_start_ts")
        end = item.get("end_ts") or item.get("live_end_ts")
        try:
            if start and float(start) - 600 <= now <= float(end or float(start) + 5400):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _pushed_count(state_path):
    try:
        return len(json.load(open(state_path, encoding="utf-8")).get("pushed") or {})
    except Exception:
        return None


def run_once(watch, live, timeout=600, state_path=STATE):
    before = _pushed_count(state_path)
    cmd = [sys.executable, watch] + (["--live"] if live else [])
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = (p.stdout or "") + (p.stderr or "")
    after = _pushed_count(state_path)
    # 真新码判定：已推记录增长（live），或 dry-run 真发标记；
    # dedup silent / seen unconfirmed 都不算，不唤醒智能体。
    has_new = (before is not None and after is not None and after > before) \
        or any(m in out for m in NEW_MARKERS)
    return p.returncode, out.strip(), has_new


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def parse_source_health(out):
    """从 codes_watch 输出解析 [source-health] 状态行。"""
    results = []
    for line in (out or "").splitlines():
        line = line.strip()
        if not line.startswith("[source-health] "):
            continue
        try:
            entry = json.loads(line[len("[source-health] "):])
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("source") \
                and entry.get("status") in ("ok", "empty", "timeout", "error"):
            results.append(entry)
    return results


def default_health_path(state_path):
    return os.environ.get("CODES_HEALTH_FILE") or os.path.join(
        os.path.dirname(os.path.abspath(state_path)), "codes_health.json")


def update_health(results, health_path, threshold=3, wake_queue=None,
                  now=None):
    """按本轮每源结果更新 codes_health.json 并处理 down/recovered。

    ok/empty=源活着（empty 只是没码，不算失败）；timeout/error=失败。
    连续失败 >= threshold 且此前未 down -> 状态转 down、写一条
    source_down 唤醒（带最后成功时间），之后继续失败不重复报；
    down 后首次成功 -> 一条 source_recovered。单源 down 只记该源，
    不影响其他源健康记录与推送。返回本轮事件列表。
    """
    now = now or time.time()
    threshold = max(1, int(threshold))
    try:
        health = json.load(open(health_path, encoding="utf-8"))
        if not isinstance(health, dict):
            health = {}
    except Exception:
        health = {}
    sources = health.setdefault("sources", {})
    events = []
    for r in results:
        name = r["source"]
        label = r.get("label") or name
        s = sources.setdefault(name, {
            "label": label, "status": "ok", "consecutive_failures": 0,
            "last_ok_at": None, "last_checked_at": None,
            "last_status": None, "last_error": None,
            "last_error_at": None, "down_since": None})
        s["label"] = label
        s["last_checked_at"] = _iso(now)
        s["last_status"] = r["status"]
        if r["status"] in ("ok", "empty"):
            was_down = s.get("status") == "down"
            s["status"] = "ok"
            s["consecutive_failures"] = 0
            s["last_ok_at"] = _iso(now)
            s["down_since"] = None
            if was_down:
                events.append({
                    "kind": "source_recovered", "source": name,
                    "label": label, "last_ok_at": s["last_ok_at"],
                    "summary": f"兑换码源「{label}」已恢复，"
                               f"本轮抓取成功（{r['status']}），"
                               "私聊跟主人报一声即可，不要刷屏。"})
        else:
            s["consecutive_failures"] = \
                int(s.get("consecutive_failures") or 0) + 1
            s["last_error"] = r.get("detail") or r["status"]
            s["last_error_at"] = _iso(now)
            if s["consecutive_failures"] >= threshold \
                    and s.get("status") != "down":
                s["status"] = "down"
                s["down_since"] = _iso(now)
                events.append({
                    "kind": "source_down", "source": name,
                    "label": label, "last_ok_at": s.get("last_ok_at"),
                    "consecutive_failures": s["consecutive_failures"],
                    "last_error": s["last_error"],
                    "summary": f"兑换码源「{label}」连续失败"
                               f"{s['consecutive_failures']}轮，判定源挂了；"
                               f"最后成功时间：{s.get('last_ok_at') or '从未成功'}；"
                               f"最后错误：{s['last_error']}。"
                               "其他源照常推送不受影响。"
                               "请私聊报主人一声，恢复前不要重复刷屏。"})
    health["threshold"] = threshold
    health["updated_at"] = _iso(now)
    if results or not os.path.exists(health_path):
        os.makedirs(os.path.dirname(os.path.abspath(health_path)),
                    exist_ok=True)
        tmp = health_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(health, f, ensure_ascii=False, indent=1)
        os.replace(tmp, health_path)
    if wake_queue:
        for ev in events:
            os.makedirs(os.path.dirname(os.path.abspath(wake_queue)),
                        exist_ok=True)
            with open(wake_queue, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now, **ev},
                                   ensure_ascii=False) + "\n")
    return events


def wake_agent(summary):
    os.makedirs(os.path.dirname(WAKE_QUEUE), exist_ok=True)
    with open(WAKE_QUEUE, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), "kind": "codes_new",
                            "summary": summary[:2000]},
                           ensure_ascii=False) + "\n")



def watch_switch_enabled(data_dir, key):
    """读菜单开关位 data/watch_switches.json，缺文件/缺项默认开。"""
    try:
        d = json.load(open(os.path.join(data_dir, "watch_switches.json"), encoding="utf-8"))
        return bool((d.get(key) or {}).get("enabled", True))
    except Exception:
        return True

def main():
    ap = argparse.ArgumentParser(description="兑换码巡检本地守护进程")
    ap.add_argument("--live", action="store_true", help="真发（默认 dry-run）")
    ap.add_argument("--dry-run", action="store_true", help="干跑（默认）")
    ap.add_argument("--once", action="store_true", help="只跑一轮就退出")
    ap.add_argument("--interval", type=int, default=300, help="平时轮次间隔秒（默认300）")
    ap.add_argument("--preview-interval", type=int, default=60,
                    help="前瞻时段间隔秒（默认60）")
    ap.add_argument("--codes-watch", default=DEFAULT_WATCH,
                    help="codes_watch.py 路径（默认仓库 core/）")
    ap.add_argument("--state", default=STATE, help="codes_state.json 路径")
    ap.add_argument("--health-file", default=None,
                    help="codes_health.json 路径（默认与 state 同目录，"
                         "或环境变量 CODES_HEALTH_FILE）")
    ap.add_argument("--health-threshold", type=int,
                    default=HEALTH_THRESHOLD,
                    help="连续失败几轮判定源挂了（默认3，"
                         "或环境变量 CODES_HEALTH_THRESHOLD）")
    ap.add_argument("--enabled", type=int, default=1,
                    help="0=全关只剩本地（直接退出并说明）")
    a = ap.parse_args()
    if not a.enabled:
        log("codes_daemon disabled（定期抓取全关，只剩本地数据秒回）")
        return 0
    live = a.live and not a.dry_run
    failures = 0
    while True:
        if not a.once and not watch_switch_enabled(os.path.dirname(a.state), "codes"):
            log("codes switch off, skip round"); time.sleep(a.interval); continue
        try:
            rc, out, has_new = run_once(a.codes_watch, live, state_path=a.state)
        except Exception as e:
            rc, out, has_new = 1, f"run failed: {e}", False
        # 源健康：本轮每源结果落 codes_health.json，down/recovered
        # 写唤醒队列（只报一次）。codes_watch 整体失败时已报出的
        # 源状态照样算数；没报出的源不猜、不计数。
        try:
            events = update_health(
                parse_source_health(out),
                a.health_file or default_health_path(a.state),
                threshold=a.health_threshold, wake_queue=WAKE_QUEUE)
            for ev in events:
                log(f"source health {ev['kind']}: {ev['summary']}")
        except Exception as e:
            log(f"source health update failed: {e}")
        if rc != 0:
            failures += 1
            log(f"round failed rc={rc} failures={failures} tail={out[-300:]}")
        else:
            failures = 0
            if has_new:
                log(f"new codes detected, wake agent: {out[-500:]}")
                wake_agent(out[-2000:])
            else:
                log("round ok, no new codes")
        if a.once:
            return 0 if rc == 0 else 1
        interval = (a.preview_interval if in_preview_window(a.state)
                    else a.interval)
        if failures:  # 失败退避，封顶 30 分钟，防限频
            interval = min(interval * (2 ** min(failures, 4)), 1800)
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
