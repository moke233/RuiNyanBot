#!/usr/bin/env python3
"""巡检项 (2026-12-22; 2026-12-24挪进专属菜单):
/兑换码巡检 /股票巡检 /邮箱巡检 直达, /巡检 列三项。

三项全专属: 订阅页/群菜单/搜索不露, 私聊指定的人专属菜单列状态与开关。
指令本身保留、权限不变(兑换码状态群里直达可查); 开关只有指定的人能改。

状态来源(只读, 缺失如实显示未配置/未运行, 不报错):
  兑换码 data/codes_daemon.log(最后一轮时间) + data/codes_state.json(last_poll)
  股票   data/stock_watch_status.json
  邮箱   data/mail_watch_status.json
  股票/邮箱状态文件约定字段(只展示这些, 不回显自由文本防带出私人内容):
    {"enabled": bool, "running": bool,
     "status": "running|idle|off|error|...",
     "last_run"/"last_check"/"updated_at": epoch 或 ISO 时间,
     "next_run": epoch 或 ISO 时间}

开关位写 data/watch_switches.json(0600, 原子写):
    {"codes": {"enabled": true, "updated_at": epoch, "by": "owner|trusted"},
     "stock": {...}, "mail": {...}}
  缺文件/缺项 = 默认开。守护进程读取方式: 每轮开跑前读本文件对应项
  enabled, false 就跳过本轮(不查不推)。本模块只写开关位, 不停进程、
  不改 cron/hook; 进程没读开关位前, 回复里如实说「下一轮读到后生效」。

数据目录: 本文件在 qq-bridge/ 下读 ./data; 在公开仓 core/ 下读 ../data;
WATCH_DATA_DIR 环境变量可覆盖(测试用)。
调用: python3 watch_status.py cmd --ctx '<json>' --arg '<参数>'
输出一行 JSON {ok, text, prompt_cmd?}。
"""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE) if os.path.basename(_HERE) == "core" else _HERE
DATA_DIR = os.environ.get("WATCH_DATA_DIR") or os.path.join(_ROOT, "data")
SWITCH_PATH = os.path.join(DATA_DIR, "watch_switches.json")
TZ = ZoneInfo("Asia/Shanghai")

ITEMS = ("codes", "stock", "mail")
ITEM_NAMES = {
    "codes": {"zh": "兑换码", "zh-tw": "兌換碼", "ja": "ギフトコード", "en": "codes"},
    "stock": {"zh": "股票", "zh-tw": "股票", "ja": "株式", "en": "stock"},
    "mail": {"zh": "邮箱", "zh-tw": "信箱", "ja": "メール", "en": "mail"},
}
ITEM_ALIASES = {
    "兑换码": "codes", "兌換碼": "codes", "礼包码": "codes", "禮包碼": "codes",
    "ギフトコード": "codes", "codes": "codes", "code": "codes", "redeem": "codes",
    "股票": "stock", "株式": "stock", "stock": "stock", "stocks": "stock",
    "邮箱": "mail", "郵箱": "mail", "信箱": "mail", "邮件": "mail",
    "メール": "mail", "mail": "mail", "email": "mail", "inbox": "mail",
}
ON_WORDS = {"开", "開啟", "开启", "開", "オン", "on", "enable", "enabled"}
OFF_WORDS = {"关", "關閉", "关闭", "關", "オフ", "off", "disable", "disabled"}
STATUS_WORDS = {"", "状态", "狀態", "状態", "status", "查看", "查", "看看", "確認"}

TEXTS = {
    "zh": {
        "title": "🔍 巡检（专属，私聊指定的人）：",
        "row": "· {name}：{switch} · {state}",
        "hint_status": "回「{name}」看状态",
        "hint_toggle": "回「{name}」看状态、「{name} 开/关」改开关",
        "on": "已开启", "off": "已关闭",
        "running": "运行中，上次巡检 {t}",
        "recent": "最近跑过，上次巡检 {t}",
        "stale": "上次巡检 {t}，之后没动静，可能已停",
        "no_source": "未配置/未运行（还没状态记录）",
        "file_ok": "状态文件在，更新于 {t}",
        "status_is": "状态 {s}",
        "last": "上次 {t}", "next": "下次 {t}",
        "detail": "🔍 {name}巡检：{switch} · {state}",
        "toggled": "🔍 {name}巡检{switch}（开关位已写，守护进程下一轮读到后生效，不是我当场停/启的进程）。",
        "private_only": "这个在私聊里看，群里不聊这个。",
        "designated_only": "这个暂时只给指定的人看哦。",
        "toggle_denied": "开关只有指定的人能改，你可以看状态。",
        "usage": "用法：/兑换码巡检 查状态{toggle}，巡检在专属菜单里（私聊 /专属功能）。",
        "usage_toggle": "，指定的人可加 开|关",
    },
    "zh-tw": {
        "title": "🔍 巡檢（專屬，私聊指定的人）：",
        "row": "· {name}：{switch} · {state}",
        "hint_status": "回「{name}」看狀態",
        "hint_toggle": "回「{name}」看狀態、「{name} 開/關」改開關",
        "on": "已開啟", "off": "已關閉",
        "running": "運行中，上次巡檢 {t}",
        "recent": "最近跑過，上次巡檢 {t}",
        "stale": "上次巡檢 {t}，之後沒動靜，可能已停",
        "no_source": "未配置/未運行（還沒狀態記錄）",
        "file_ok": "狀態文件在，更新於 {t}",
        "status_is": "狀態 {s}",
        "last": "上次 {t}", "next": "下次 {t}",
        "detail": "🔍 {name}巡檢：{switch} · {state}",
        "toggled": "🔍 {name}巡檢{switch}（開關位已寫，守護進程下一輪讀到後生效，不是我當場停/啟的進程）。",
        "private_only": "這個在私聊裡看，群裡不聊這個。",
        "designated_only": "這個暫時只給指定的人看哦。",
        "toggle_denied": "開關只有指定的人能改，你可以看狀態。",
        "usage": "用法：/巡檢 看子選單，或 /巡檢 {names} 查狀態{toggle}。",
        "usage_toggle": "，指定的人可 /巡檢 <項> 開|關",
    },
    "ja": {
        "title": "🔍 巡回（専属、指定の人のDM）：",
        "row": "· {name}：{switch} · {state}",
        "hint_status": "「{name}」と返信で状態確認",
        "hint_toggle": "「{name}」で状態、「{name} オン/オフ」で切替",
        "on": "有効", "off": "無効",
        "running": "稼働中、前回巡回 {t}",
        "recent": "最近動いたよ、前回巡回 {t}",
        "stale": "前回巡回 {t}、その後動きなし、止まってるかも",
        "no_source": "未設定/未稼働（状態記録がまだない）",
        "file_ok": "状態ファイルあり、更新 {t}",
        "status_is": "状態 {s}",
        "last": "前回 {t}", "next": "次回 {t}",
        "detail": "🔍 {name}巡回：{switch} · {state}",
        "toggled": "🔍 {name}巡回のスイッチを{switch}にしたよ（スイッチは書き込み済み、デーモンが次回読んだら反映。その場で止めたり起動したりはしてない）。",
        "private_only": "これはDMで見てね、グループでは話さないよ。",
        "designated_only": "これは指定の人だけ見られるよ。",
        "toggle_denied": "スイッチは指定の人だけ変更できるよ。状態は見られるよ。",
        "usage": "使い方：/巡回 でサブメニュー、/巡回 {names} で状態確認{toggle}。",
        "usage_toggle": "、指定の人は /巡回 <項目> オン|オフ",
    },
    "en": {
        "title": "🔍 Watch (exclusive, designated people in DM):",
        "row": "· {name}: {switch} · {state}",
        "hint_status": "reply \"{name}\" for status",
        "hint_toggle": "reply \"{name}\" for status, \"{name} on/off\" to toggle",
        "on": "enabled", "off": "disabled",
        "running": "running, last check {t}",
        "recent": "ran recently, last check {t}",
        "stale": "last check {t}, nothing since — may have stopped",
        "no_source": "not configured / not running (no status record yet)",
        "file_ok": "status file present, updated {t}",
        "status_is": "status {s}",
        "last": "last {t}", "next": "next {t}",
        "detail": "🔍 {name} watch: {switch} · {state}",
        "toggled": "🔍 {name} watch {switch} (switch written; the daemon picks it up next round — I didn't stop/start the process on the spot).",
        "private_only": "Check that in DM — not discussed in the group.",
        "designated_only": "That's only for designated people for now.",
        "toggle_denied": "Only designated people can change the switch; you can view status.",
        "usage": "Usage: /watch for the submenu, or /watch {names} for status{toggle}.",
        "usage_toggle": "; designated people can /watch <item> on|off",
    },
}


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def lang_of(ctx):
    # 与 dispatch _prompt_lang 同口径: owner 在 Discord 回日文; 私聊/DC 跟触发语言
    if ctx.get("is_owner") and str(ctx.get("platform") or "").lower() == "dc":
        return "ja"
    trigger = ctx.get("trigger_lang")
    if trigger in TEXTS and (ctx.get("group_kind") == "c2c"
                              or str(ctx.get("platform") or "").lower() == "dc"):
        return trigger
    if ctx.get("menu_lang") in TEXTS:
        return ctx["menu_lang"]
    return trigger if trigger in TEXTS else "zh"


def is_private(ctx):
    return (ctx.get("group_kind") or "") == "c2c"


def is_designated(ctx):
    return bool(ctx.get("is_owner") or ctx.get("rule_break")
                or ctx.get("from_owner"))


def visible_items(ctx):
    """三项全专属: 只私聊+指定的人列; 群里/普通人不露(直达指令权限不变)。"""
    if is_private(ctx) and is_designated(ctx):
        return list(ITEMS)
    return []


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def switch_enabled(item):
    data = read_json(SWITCH_PATH) or {}
    rec = data.get(item)
    if isinstance(rec, dict) and isinstance(rec.get("enabled"), bool):
        return rec["enabled"]
    return True  # 缺文件/缺项默认开


def set_switch(item, enabled, ctx):
    os.makedirs(DATA_DIR, exist_ok=True)
    handle = open(SWITCH_PATH + ".lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        data = read_json(SWITCH_PATH) or {}
        data[item] = {"enabled": bool(enabled), "updated_at": int(time.time()),
                      "by": "owner" if ctx.get("is_owner") else "trusted"}
        tmp = f"{SWITCH_PATH}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SWITCH_PATH)
        os.chmod(SWITCH_PATH, 0o600)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def fmt_time(ts):
    try:
        return datetime.fromtimestamp(float(ts), TZ).strftime("%m-%d %H:%M")
    except Exception:
        return str(ts)


def parse_time(value):
    """epoch / ISO 字符串 -> epoch 秒, 解析不了回 None。"""
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    if isinstance(value, str) and value.strip():
        s = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def codes_last_round():
    """兑换码最后一轮时间: 先 codes_daemon.log 尾部时间戳, 再 codes_state last_poll。"""
    log_path = os.path.join(DATA_DIR, "codes_daemon.log")
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", "ignore")
        for line in reversed(tail.splitlines()):
            m = re.match(r"(\d{4}-\d{2}-\d{2}T[\d:.]+(?:[+-]\d{2}:?\d{2}|Z)?)", line)
            if m:
                ts = parse_time(m.group(1))
                if ts:
                    return ts
    except OSError:
        pass
    state = read_json(os.path.join(DATA_DIR, "codes_state.json")) or {}
    polls = [v for v in (state.get("last_poll") or {}).values()
             if isinstance(v, (int, float))]
    return max(polls) if polls else None


def state_text(item, lang):
    t = TEXTS[lang]
    if item == "codes":
        ts = codes_last_round()
        if not ts:
            return t["no_source"]
        age = time.time() - ts
        key = "running" if age <= 25 * 60 else "recent" if age <= 2 * 3600 else "stale"
        return t[key].format(t=fmt_time(ts))
    path = os.path.join(DATA_DIR, f"{item}_watch_status.json")
    data = read_json(path)
    if data is None:
        return t["no_source"]
    parts = []
    status = data.get("status")
    if isinstance(status, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", status):
        parts.append(t["status_is"].format(s=status))
    elif isinstance(data.get("running"), bool):
        parts.append(t["status_is"].format(s="running" if data["running"] else "idle"))
    last = None
    for k in ("last_run", "last_check", "updated_at"):
        last = parse_time(data.get(k))
        if last:
            break
    if last:
        parts.append(t["last"].format(t=fmt_time(last)))
    nxt = parse_time(data.get("next_run"))
    if nxt:
        parts.append(t["next"].format(t=fmt_time(nxt)))
    if not parts:
        try:
            parts.append(t["file_ok"].format(t=fmt_time(os.path.getmtime(path))))
        except OSError:
            parts.append(t["no_source"])
    return " · ".join(parts)


def row_text(item, ctx, lang, with_hint=True):
    t = TEXTS[lang]
    name = ITEM_NAMES[item][lang]
    line = t["row"].format(
        name=name, switch=t["on"] if switch_enabled(item) else t["off"],
        state=state_text(item, lang))
    if with_hint:
        hint = t["hint_toggle"] if is_designated(ctx) else t["hint_status"]
        line += " — " + hint.format(name=name)
    return line


def submenu(ctx, lang):
    # 2026-12-24巡检挪专属: 非私聊指定的人不列, 不追问不占prompt
    if not visible_items(ctx):
        return {"ok": True, "text": TEXTS[lang]["private_only"]
                if not is_private(ctx) else TEXTS[lang]["designated_only"]}
    lines = [TEXTS[lang]["title"]]
    lines += [row_text(item, ctx, lang, with_hint=False)
              for item in visible_items(ctx)]
    return {"ok": True, "text": "\n".join(lines)}


def parse_arg(arg):
    """-> (item|None, action) action: status|on|off|bad。认四语项名与开关词,
    也认粘连写法「兑换码关」「codes off」。"""
    text = (arg or "").strip()
    if not text or text.lower() in ("帮助", "說明", "说明", "help", "ヘルプ",
                                     "菜单", "選單", "子菜单", "子選單"):
        return None, "menu"
    parts = text.split()
    head = parts[0].lower()
    rest = " ".join(parts[1:]).strip().lower()
    item = ITEM_ALIASES.get(head)
    if item is None:  # 粘连: 兑换码关 / 股票开
        for alias in sorted(ITEM_ALIASES, key=len, reverse=True):
            if head.startswith(alias) and len(head) > len(alias):
                tail = head[len(alias):]
                if tail in ON_WORDS or tail in OFF_WORDS:
                    item, rest = ITEM_ALIASES[alias], tail
                    break
    if item is None:
        return None, "bad"
    if rest in STATUS_WORDS:
        return item, "status"
    if rest in ON_WORDS:
        return item, "on"
    if rest in OFF_WORDS:
        return item, "off"
    return item, "bad"


def cmd_watch(ctx, arg):
    lang = lang_of(ctx)
    t = TEXTS[lang]
    item, action = parse_arg(arg)
    if action == "menu":
        emit(submenu(ctx, lang))
    if item is None or action == "bad":
        names = "|".join(ITEM_NAMES[i][lang] for i in visible_items(ctx))
        emit({"ok": True, "text": t["usage"].format(
            names=names,
            toggle=t["usage_toggle"] if is_designated(ctx) else "")})
    name = ITEM_NAMES[item][lang]
    if item != "codes":
        if not is_private(ctx):
            emit({"ok": True, "text": t["private_only"]})
        if not is_designated(ctx):
            emit({"ok": True, "text": t["designated_only"]})
    if action in ("on", "off"):
        if not is_designated(ctx):
            emit({"ok": True, "text": t["toggle_denied"]})
        enabled = action == "on"
        set_switch(item, enabled, ctx)
        emit({"ok": True, "text": t["toggled"].format(
            name=name, switch=t["on"] if enabled else t["off"])})
    emit({"ok": True, "text": t["detail"].format(
        name=name, switch=t["on"] if switch_enabled(item) else t["off"],
        state=state_text(item, lang))})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", nargs="?", default="cmd")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    try:
        ctx = json.loads(a.ctx)
    except Exception:
        ctx = {}
    if a.cmd == "cmd":
        cmd_watch(ctx, a.arg)
    emit({"ok": False, "error": f"unknown cmd {a.cmd}"})


if __name__ == "__main__":
    main()
