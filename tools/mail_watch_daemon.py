#!/usr/bin/env python3
"""通用邮箱巡检本地守护进程（零 token 空转）。

本地脚本按配置的间隔调用使用者自备的查信命令，按关键词
（发件人/主题/正文由查信命令匹配）找新邮件；没新信只写日志、
更新状态文件，不唤醒智能体；有新信才往唤醒队列 jsonl 写一条
（只写主题/发件人/时间/摘要，正文绝不进队列），智能体被唤醒
后再自行读信处理。

框架不存邮箱账号密码、不直连 IMAP：查信靠配置里的命令模板，
凭证由使用者自己的查信脚本/IMAP 配置保管（占位说明见
tools/mail-watch.md）。查信命令应输出 JSON 列表，每项至少含
uid（或 id/message_id）、from、subject、date；输出里即使带
body 字段也会被丢弃，不进唤醒队列、不进状态文件。

首次运行只把现有匹配邮件记为已见基线、不唤醒（避免旧信
误报）；之后出现的新邮件 ID 才算新信。--dry-run 真查一轮
但不写唤醒队列、不更新已见集合。

用法：
  python3 tools/mail_watch_daemon.py --config tools/mail_watch_config.json --once
  python3 tools/mail_watch_daemon.py --config tools/mail_watch_config.json --once --dry-run
  python3 tools/mail_watch_daemon.py --config tools/mail_watch_config.json --live
  python3 tools/mail_watch_daemon.py --selftest   # 离线 mock 自测，不联网
"""
import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

DEFAULT_TIMEOUT = 120
SEEN_CAP = 2000


def cfg_tz(cfg=None):
    """schedule.timezone（如 Asia/Shanghai）；没配就用机器本地时区。
    机器常是 UTC，用户说的「每日上午」要按用户时区算，别直接拿本地时间。"""
    name = ((cfg or {}).get("schedule") or {}).get("timezone") or (cfg or {}).get("timezone")
    if name and ZoneInfo is not None:
        try:
            return ZoneInfo(str(name))
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def now_iso(cfg=None):
    return datetime.now(cfg_tz(cfg)).isoformat(timespec="seconds")


def log(msg, log_file=None, cfg=None):
    line = f"{now_iso(cfg)} {msg}"
    print(line, flush=True)
    if log_file:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def resolve_path(p, base_dir):
    p = os.path.expandvars(os.path.expanduser(str(p)))
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(base_dir, p))


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    cfg["_base_dir"] = base
    cfg["state_file"] = resolve_path(
        cfg.get("state_file") or cfg.get("status_file") or "mail_watch_status.json", base)
    cfg["wake_queue"] = resolve_path(cfg.get("wake_queue") or "mail_wake_queue.jsonl", base)
    if cfg.get("log_file"):
        cfg["log_file"] = resolve_path(cfg["log_file"], base)
    if not cfg.get("check_command_template"):
        raise ValueError("配置缺 check_command_template（查信命令模板）")
    if not cfg.get("keywords"):
        raise ValueError("配置缺 keywords（关键词列表）")
    return cfg


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("seen_ids", [])
            return d
    except (OSError, ValueError):
        pass
    return {"seen_ids": [], "baseline_done": False, "checks": 0,
            "last_check": None, "last_error": None, "last_new_count": 0}


def save_state(path, state):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def build_command(template, keyword):
    """模板可以是参数列表（推荐）或字符串；{keyword}/{python} 占位替换。"""
    if isinstance(template, str):
        parts = shlex.split(template)
    else:
        parts = [str(x) for x in template]
    out = []
    for part in parts:
        part = part.replace("{keyword}", keyword).replace("{python}", sys.executable)
        out.append(os.path.expandvars(os.path.expanduser(part)))
    return out


def mail_id(item):
    for key in ("uid", "id", "message_id", "messageId"):
        v = item.get(key)
        if v not in (None, ""):
            return str(v)
    raw = "|".join(str(item.get(k, "")) for k in ("from", "subject", "date"))
    return "hash:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def parse_output(text):
    """解析查信命令输出：JSON 列表 / {messages|results:[...]} / JSONL /
    纯文本行（兜底，每行一封，主题取整行）。只保留摘要字段。"""
    text = (text or "").strip()
    if not text:
        return []
    items = None
    try:
        data = json.loads(text)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for key in ("messages", "results", "mails", "items"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
            if items is None and (data.get("subject") or data.get("from")):
                items = [data]
    except ValueError:
        items = None
    if items is None:
        items = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
                    continue
            except ValueError:
                pass
            items.append({"subject": line[:200]})
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        # 只留摘要字段：正文（body/text/html 等）一律丢弃
        out.append({
            "mail_id": mail_id(it),
            "from": str(it.get("from") or it.get("sender") or "")[:200],
            "subject": str(it.get("subject") or "(无主题)")[:300],
            "date": str(it.get("date") or it.get("time") or "")[:64],
        })
    return out


def keyword_spec(entry):
    """关键词可以是字符串，或 {query, from_contains, subject_contains}。"""
    if isinstance(entry, dict):
        return (str(entry.get("query") or entry.get("keyword") or ""),
                [str(x).lower() for x in entry.get("from_contains") or []],
                [str(x).lower() for x in entry.get("subject_contains") or []])
    return str(entry), [], []


def matches_filter(mail, from_contains, subject_contains):
    if from_contains and not any(x in mail["from"].lower() for x in from_contains):
        return False
    if subject_contains and not any(x in mail["subject"].lower()
                                     for x in subject_contains):
        return False
    return True


def run_check(cfg, runner=None):
    """对每个关键词跑一遍查信命令，合并去重。返回 (邮件列表, 错误或None)。"""
    runner = runner or subprocess.run
    timeout = int(cfg.get("command_timeout_seconds") or DEFAULT_TIMEOUT)
    found = {}
    for entry in cfg["keywords"]:
        query, from_c, subj_c = keyword_spec(entry)
        if not query:
            continue
        cmd = build_command(cfg["check_command_template"], query)
        try:
            p = runner(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, f"查信命令超时（{timeout}s，关键词 {query!r}）"
        except OSError as e:
            return None, f"查信命令跑不起来（关键词 {query!r}）：{e}"
        if p.returncode != 0:
            tail = ((p.stderr or "") + (p.stdout or "")).strip()[-300:]
            return None, f"查信命令退出码 {p.returncode}（关键词 {query!r}）：{tail}"
        for mail in parse_output(p.stdout):
            if not matches_filter(mail, from_c, subj_c):
                continue
            prev = found.get(mail["mail_id"])
            if prev:
                if query not in prev["matched_keywords"]:
                    prev["matched_keywords"].append(query)
            else:
                mail = dict(mail, matched_keywords=[query])
                found[mail["mail_id"]] = mail
    return list(found.values()), None


def wake(cfg, mails):
    os.makedirs(os.path.dirname(os.path.abspath(cfg["wake_queue"])), exist_ok=True)
    with open(cfg["wake_queue"], "a", encoding="utf-8") as f:
        for m in mails:
            summary = f"新邮件：{m['subject']}（{m['from']}，{m['date']}）"
            f.write(json.dumps({
                "ts": time.time(), "kind": "mail_new",
                "mail_id": m["mail_id"], "from": m["from"],
                "subject": m["subject"], "date": m["date"],
                "matched_keywords": m["matched_keywords"],
                "summary": summary,
            }, ensure_ascii=False) + "\n")


def check_once(cfg, dry_run=False, runner=None):
    """跑一轮。返回 (新信列表, 错误或None)。dry-run 不写队列/不更新已见。"""
    log_file = cfg.get("log_file")
    state = load_state(cfg["state_file"])
    mails, err = run_check(cfg, runner=runner)
    if err:
        log(f"mail_watch 查信失败：{err}", log_file, cfg)
        if not dry_run:
            state["last_check"] = now_iso(cfg)
            state["last_error"] = err
            state["checks"] = int(state.get("checks") or 0) + 1
            save_state(cfg["state_file"], state)
        return [], err
    seen = list(state.get("seen_ids") or [])
    seen_set = set(seen)
    fresh = [m for m in mails if m["mail_id"] not in seen_set]
    baseline = not state.get("baseline_done")
    if baseline:
        # 首次运行：现有匹配邮件只建基线，不唤醒，免旧信误报
        log(f"mail_watch 首次运行建基线：匹配 {len(mails)} 封记为已见，不唤醒",
            log_file, cfg)
        fresh_to_wake = []
    else:
        fresh_to_wake = fresh
        if fresh:
            for m in fresh:
                log(f"mail_watch 新邮件：{m['subject']}（{m['from']}，{m['date']}）",
                    log_file, cfg)
        else:
            log(f"mail_watch 查过，无新信（匹配共 {len(mails)} 封，均已见）",
                log_file, cfg)
    if dry_run:
        log(f"mail_watch dry-run：本应唤醒 {len(fresh_to_wake)} 封，"
            "未写唤醒队列、未更新已见", log_file, cfg)
        return fresh_to_wake, None
    if fresh_to_wake:
        wake(cfg, fresh_to_wake)
    for m in mails:
        if m["mail_id"] not in seen_set:
            seen.append(m["mail_id"])
            seen_set.add(m["mail_id"])
    state.update({
        "seen_ids": seen[-SEEN_CAP:],
        "baseline_done": True,
        "checks": int(state.get("checks") or 0) + 1,
        "last_check": now_iso(cfg),
        "last_error": None,
        "last_match_count": len(mails),
        "last_new_count": len(fresh_to_wake),
    })
    save_state(cfg["state_file"], state)
    return fresh_to_wake, None


def next_run_delay(cfg, state, now=None):
    """常驻模式下距下一次查信的秒数。

    schedule.mode=daily（默认）：每天 daily_time（默认 10:05）查一次；
    启动时若上次成功查信已超过 26 小时（或从没查过）立即补查。
    schedule.mode=interval：每 interval_hours 小时查一次，可配
    active_hours [起, 止] 只在白天查（止点不含）；启动时距上次
    查信已超过间隔就立即查。
    """
    now = now or datetime.now(cfg_tz(cfg))
    sched = cfg.get("schedule") or {}
    mode = sched.get("mode") or ("interval" if sched.get("interval_hours")
                                  else "daily")
    last = state.get("last_check")
    last_dt = None
    if last:
        try:
            last_dt = datetime.fromisoformat(str(last))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=cfg_tz(cfg))
        except ValueError:
            last_dt = None
    if mode == "interval":
        hours = float(sched.get("interval_hours") or cfg.get("interval_hours") or 2)
        if last_dt is None or (now - last_dt) >= timedelta(hours=hours):
            delay = 0.0
        else:
            delay = (last_dt + timedelta(hours=hours) - now).total_seconds()
        active = sched.get("active_hours")
        if active and len(active) == 2:
            start_h, end_h = int(active[0]), int(active[1])
            target = now + timedelta(seconds=max(delay, 0))
            if not (start_h <= target.hour < end_h):
                nxt = target.replace(hour=start_h, minute=0, second=0,
                                     microsecond=0)
                if nxt <= target:
                    nxt += timedelta(days=1)
                delay = (nxt - now).total_seconds()
        return max(delay, 0.0)
    # daily
    hh, mm = (str(sched.get("daily_time") or cfg.get("daily_time")
                  or "10:05").split(":") + ["0"])[:2]
    if last_dt is None or (now - last_dt) > timedelta(hours=26):
        return 0.0
    target = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    if target <= now:
        if last_dt < target:
            return 0.0  # 今天的时点已过但还没查过（守护当时没在跑），立即补查
        target += timedelta(days=1)
    return (target - now).total_seconds()



def watch_switch_enabled(data_dir, key):
    """读菜单开关位 data/watch_switches.json，缺文件/缺项默认开。"""
    try:
        d = json.load(open(os.path.join(data_dir, "watch_switches.json"), encoding="utf-8"))
        return bool((d.get(key) or {}).get("enabled", True))
    except Exception:
        return True

def serve(cfg):
    log_file = cfg.get("log_file")
    retry = int((cfg.get("schedule") or {}).get("retry_delay_seconds") or 1800)
    log("mail_watch 常驻启动（没新信只写日志，有新信才写唤醒队列）", log_file, cfg)
    while True:
        state = load_state(cfg["state_file"])
        delay = next_run_delay(cfg, state)
        if delay > 0:
            log(f"mail_watch 下次查信在 {delay / 3600:.2f} 小时后", log_file, cfg)
            slept = 0.0
            while slept < delay:
                step = min(60.0, delay - slept)
                time.sleep(step)
                slept += step
        if not watch_switch_enabled(os.path.dirname(cfg["state_file"]), "mail"):
            log("mail_watch 开关关，跳过本轮查信", log_file, cfg); time.sleep(3600); continue
        _, err = check_once(cfg)
        if err:
            log(f"mail_watch 查信失败，{retry} 秒后重试", log_file, cfg)
            time.sleep(retry)


def selftest():
    """离线 mock：不联网、不读真实配置，验证解析/去重/唤醒/排程。"""
    with tempfile.TemporaryDirectory() as td:
        cfg = {
            "check_command_template": ["mock-mail", "--json", "search", "{keyword}"],
            "keywords": ["example.com",
                         {"query": "ticket", "subject_contains": ["ticket"]}],
            "state_file": os.path.join(td, "mail_watch_status.json"),
            "wake_queue": os.path.join(td, "mail_wake_queue.jsonl"),
            "schedule": {"mode": "daily", "daily_time": "10:05"},
            "command_timeout_seconds": 5,
        }
        box = {"mails": [
            {"uid": "1", "from": "Support <noreply@example.com>",
             "subject": "Your ticket reply", "date": "2026-01-01 09:00",
             "body": "SECRET-BODY-SHOULD-NOT-LEAK"},
        ]}

        class P:
            returncode = 0
            stderr = ""
            def __init__(self, stdout):
                self.stdout = stdout

        def runner(cmd, capture_output, text, timeout):
            assert cmd[0] == "mock-mail" and cmd[-1] in ("example.com", "ticket")
            return P(json.dumps(box["mails"]))

        # 首轮建基线：不唤醒、不写队列
        fresh, err = check_once(cfg, runner=runner)
        assert err is None and fresh == [], (fresh, err)
        assert not os.path.exists(cfg["wake_queue"])
        # 同一封再查：无新信
        fresh, err = check_once(cfg, runner=runner)
        assert err is None and fresh == []
        assert not os.path.exists(cfg["wake_queue"])
        # 来一封新的：唤醒一条，且正文不进队列
        box["mails"].append(
            {"uid": "2", "from": "Support <noreply@example.com>",
             "subject": "ticket updated", "date": "2026-01-02 09:00",
             "body": "SECRET-BODY-SHOULD-NOT-LEAK"})
        fresh, err = check_once(cfg, runner=runner)
        assert err is None and len(fresh) == 1 and fresh[0]["mail_id"] == "2"
        queue = open(cfg["wake_queue"], encoding="utf-8").read()
        assert "ticket updated" in queue and "SECRET-BODY" not in queue
        assert len(queue.strip().splitlines()) == 1
        # dry-run：查到新信也不写队列、不更新已见
        box["mails"].append(
            {"uid": "3", "from": "Support <noreply@example.com>",
             "subject": "ticket again", "date": "2026-01-03 09:00"})
        fresh, err = check_once(cfg, dry_run=True, runner=runner)
        assert err is None and len(fresh) == 1
        assert len(open(cfg["wake_queue"], encoding="utf-8")
                   .read().strip().splitlines()) == 1
        fresh, err = check_once(cfg, runner=runner)
        assert len(fresh) == 1 and fresh[0]["mail_id"] == "3"
        # 查信命令失败：报错不唤醒
        def bad_runner(cmd, capture_output, text, timeout):
            p = P("")
            p.returncode = 1
            p.stderr = "boom"
            return p
        fresh, err = check_once(cfg, runner=bad_runner)
        assert fresh == [] and err and "退出码 1" in err
        # 排程：daily 刚查过 -> 等到明天 10:05 附近；interval 超期 -> 立即
        state = load_state(cfg["state_file"])
        delay = next_run_delay(cfg, state)
        assert 0 < delay <= 24 * 3600, delay
        cfg2 = dict(cfg, schedule={"mode": "interval", "interval_hours": 2})
        assert next_run_delay(cfg2, {"last_check": None}) == 0
        # 时区：daily_time 按 schedule.timezone 算，不按机器本地时间
        cfg3 = dict(cfg, schedule={"mode": "daily", "daily_time": "10:05",
                                   "timezone": "Asia/Shanghai"})
        assert cfg_tz(cfg3).key == "Asia/Shanghai"
        assert now_iso(cfg3).endswith("+08:00")
        # 纯文本兜底解析
        parsed = parse_output("hello subject line\n")
        assert parsed and parsed[0]["subject"] == "hello subject line"
    print("selftest OK：基线/去重/唤醒/正文不进队列/dry-run/失败/排程/文本兜底 全过")
    return 0


def main():
    ap = argparse.ArgumentParser(description="通用邮箱巡检本地守护进程")
    ap.add_argument("--config", help="配置文件路径（JSON，见 mail_watch_config.example.json）")
    ap.add_argument("--once", action="store_true", help="只查一轮就退出")
    ap.add_argument("--dry-run", action="store_true",
                    help="真查一轮但不写唤醒队列、不更新已见")
    ap.add_argument("--live", action="store_true",
                    help="常驻运行并真写唤醒队列（默认无 --once 即常驻）")
    ap.add_argument("--selftest", action="store_true", help="离线 mock 自测")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not a.config:
        ap.error("需要 --config（或先跑 --selftest）")
    cfg = load_config(a.config)
    if a.once or a.dry_run:
        fresh, err = check_once(cfg, dry_run=a.dry_run)
        if err:
            print(f"查信失败：{err}", file=sys.stderr)
            return 1
        print(f"本轮完成：新信 {len(fresh)} 封"
              + ("（dry-run，未写队列）" if a.dry_run else ""))
        return 0
    serve(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
