#!/usr/bin/env python3
"""看氛围6项复刻(2026-12-18 主人定: 能默认关就复刻, 按群开启)。

计数接龙 / 表情宾果 / 跨群联谊房 / Mini App(TG WebApp降级明说) /
游戏卡高分榜 / 雇佣战队自愿版。QQ/TG/DC 共用 dispatch; Discord 日文。
全部默认关、按群开, 开/关限 owner/管理员/信任名单(rule_break, 不点名)。
CLI: python3 batch5_atmosphere.py <sub> --ctx '<json>' --arg '<参数>'
内部 sub(桥 ambient): msg_check(arg=消息文本) 计数数字/宾果表情/#联谊 前缀。
状态 data/batch5_state.json 0600, env BATCH5_STATE_PATH 覆盖自测。
联谊房中继走 data/relay_queue.jsonl(env RELAY_QUEUE_PATH), 三桥定时消费
各自平台条目; 只中继「#联谊 …」或 /联谊房 说, 普通聊天不中继, 标来源。
"""
import argparse, fcntl, json, os, random, re, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH5_STATE_PATH") or os.path.join(
    BASE, "data", "batch5_state.json")
RELAY_QUEUE = os.environ.get("RELAY_QUEUE_PATH") or os.path.join(
    BASE, "data", "relay_queue.jsonl")
TZ = ZoneInfo("Asia/Shanghai")
BINGO_EMOJIS = ["🍎", "🍌", "🍇", "🍓", "🍑", "🍒", "🥝", "🍍", "🥭", "🍋",
                "🍊", "🍐", "🫐", "🍉", "🥥", "🌸", "🌻", "🌹", "🌷", "🍀",
                "⭐", "🌙", "☀️", "❄️", "🔥"]
PLATFORM_ZH = {"qq": "QQ", "tg": "Telegram", "dc": "Discord"}
PLATFORM_JA = {"qq": "QQ", "tg": "Telegram", "dc": "Discord"}

class Fail(Exception):
    pass

def emit(o):
    print(json.dumps(o, ensure_ascii=False)); sys.exit(0)

def ok(text, **kw):
    return {"ok": True, "text": text, **kw}

def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            st = json.load(open(STATE_PATH, encoding="utf-8"))
        except FileNotFoundError:
            st = {}
        except Exception:
            raise Fail("状态文件损坏，已停下没敢覆盖，找主人处理。")
        if not isinstance(st, dict):
            raise Fail("状态文件格式异常，已停下没敢覆盖。")
        st.setdefault("groups", {})
        r = fn(st)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.chmod(tmp, 0o600); os.replace(tmp, STATE_PATH)
        return r
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)

def norm_ctx(ctx):
    ctx = dict(ctx or {})
    ctx["platform"] = {"telegram": "tg", "discord": "dc",
                       "weixin": "wechat"}.get(
        str(ctx.get("platform", "")).lower(),
        str(ctx.get("platform", "")).lower())
    ctx["uid"] = str(ctx.get("uid") or "")
    ctx["name"] = str(ctx.get("name") or "群友")[:64]
    gk = str(ctx.get("group_key") or "")
    for p in ("tg:", "dc:", "qq:"):
        if gk.startswith(p):
            gk = gk[len(p):]; break
    ctx["group_key"] = gk
    ctx.setdefault("group_kind", "unknown")
    return ctx

def gkey(ctx):
    return f"{ctx['platform']}:{ctx['group_key']}"

def group(st, ctx):
    g = st["groups"].setdefault(gkey(ctx), {
        "platform": ctx["platform"], "group_key": ctx["group_key"]})
    g.setdefault("count", {"on": False, "current": 0, "last_uid": "",
                           "last_name": "", "best": 0, "goal": 100,
                           "saves": {}, "warn_at": {}})
    g.setdefault("bingo", {"on": False, "board": [], "marked": [],
                           "started_at": 0, "lines_done": [],
                           "combo_emoji": "", "combo_n": 0, "combo_uid": ""})
    g.setdefault("relay", {"on": False, "room": "", "expires": 0,
                           "last_send": {}})
    g.setdefault("miniapp", {"on": False})
    g.setdefault("score", {"on": False, "scores": {}})
    g.setdefault("merc", {"on": False, "listings": {}, "hires": []})
    return g

def ja(ctx):
    return (ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
            and (ctx.get("trigger_lang") == "ja" or ctx.get("platform") == "dc")))

def L(ctx, zh, jp):
    return jp if ja(ctx) else zh

def is_admin(ctx):
    return bool(ctx.get("is_owner") or ctx.get("from_owner")
                or ctx.get("is_admin") or ctx.get("rule_break"))

def need_group(ctx):
    if ctx.get("group_kind") == "c2c" or not ctx["group_key"]:
        raise Fail(L(ctx, "这是群里玩的，私聊用不了。",
                     "これはグループ用です。DMでは使えません。"))

def need_admin(ctx, what_zh, what_ja):
    if not is_admin(ctx):
        raise Fail(L(ctx, f"{what_zh}只有主人/管理员能操作。",
                     f"{what_ja}はオーナー/管理者のみ操作できます。"))

ON_WORDS = ("开", "开启", "打开", "オン", "on", "開始", "开始")
OFF_WORDS = ("关", "关闭", "オフ", "off", "終了", "结束")
STATUS_WORDS = ("", "状态", "状態", "status", "查看", "看看")

def head_arg(arg):
    parts = (arg or "").strip().split(None, 1)
    return (parts[0] if parts else ""), (parts[1] if len(parts) > 1 else "")

def today():
    return (datetime.now(TZ) - timedelta(hours=4)).strftime("%Y-%m-%d")

def econ_adjust(name, uid, delta, allow_negative=False):
    args = ["python3", os.path.join(BASE, "core", "economy.py"), "adjust",
            "--name", name or "群友", "--uid", uid or "",
            "--delta", str(int(delta))]
    if allow_negative:
        args.append("--allow-negative")
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=30)
        return json.loads(out.stdout.strip().split("\n")[-1])
    except Exception as e:
        return {"ok": False, "error": f"金币系统没响应（{type(e).__name__}）"}

# ------------------------------------------------------------ 计数接龙
def count_status(ctx, c):
    if not c["on"]:
        return L(ctx, "🔢 计数接龙：关（默认关）。主人/管理员发 /计数接龙 开 开启；"
                      "开后全群轮流发数字接龙，不能连数，数错清零。",
                 "🔢 数つなぎ：オフ（既定オフ）。管理者が /数つなぎ オン で開始。"
                 "順番に数字を送り、連続送信不可、間違えるとリセット。")
    return L(ctx,
             f"🔢 计数接龙进行中：现在数到 {c['current']}，下一个发 {c['current'] + 1}"
             f"（不能和上一个人连数）。最高纪录 {c['best']}，目标 {c['goal']}。"
             f"你有救场道具 ×{c['saves'].get(ctx['uid'], 0)}"
             f"（/计数接龙 救场 50金币买一个，数错自动抵一次不清零）。",
             f"🔢 数つなぎ進行中：現在 {c['current']}、次は {c['current'] + 1}"
             f"（同じ人の連続送信不可）。最高記録 {c['best']}、目標 {c['goal']}。"
             f"救済アイテム ×{c['saves'].get(ctx['uid'], 0)}"
             f"（/数つなぎ 救済 で50コイン、間違えても1回だけリセット回避）。")

def count_step(ctx, c, num):
    """处理一个接龙数字, 返回回复文本或 None(不回复防刷屏)。"""
    name, uid = ctx["name"], ctx["uid"]
    expected = c["current"] + 1
    if num == expected:
        if uid and uid == c["last_uid"] and not ctx.get("rule_break"):
            now = time.time()
            if now - c["warn_at"].get(uid, 0) < 60:
                return None
            c["warn_at"][uid] = now
            return L(ctx, f"🔢 {name} 不能连数，等别人接 {expected} 再轮到你。",
                     f"🔢 {name} は連続で数えられません。誰かが {expected} を送るのを待って。")
        c["current"] = num; c["last_uid"] = uid; c["last_name"] = name
        c["best"] = max(c["best"], num)
        if num >= c["goal"]:
            c["current"] = 0; c["last_uid"] = ""; c["last_name"] = ""
            return L(ctx, f"🎉 计数接龙达成目标 {c['goal']}！最后一棒 {name}。"
                          f"纪录保留 {c['best']}，从 1 重新开始。",
                     f"🎉 数つなぎ目標 {c['goal']} 達成！最後は {name}。"
                     f"記録 {c['best']}、1から再スタート。")
        if num % 10 == 0:
            return L(ctx, f"🔢 数到 {num} 了，下一个 {num + 1}，别断。",
                     f"🔢 {num} まで来た。次は {num + 1}、途切れさせないで。")
        return None  # 正常接上不逐条回复, 防刷屏
    # 数错
    if c["saves"].get(uid, 0) > 0:
        c["saves"][uid] -= 1
        return L(ctx, f"🛟 {name} 数错了（该发 {expected}），救场道具抵了一次，"
                      f"不清零，现在还是 {c['current']}，下一个 {expected}。",
                 f"🛟 {name} は間違えた（正解 {expected}）けど救済アイテムで回避。"
                 f"現在 {c['current']}、次は {expected}。")
    prev = c["current"]
    c["current"] = 0; c["last_uid"] = ""; c["last_name"] = ""
    return L(ctx, f"💥 {name} 数错了（发了 {num}，该发 {expected}），"
                  f"接龙清零（断在 {prev}，最高纪录 {c['best']}）。从 1 重新开始。",
             f"💥 {name} が間違えた（{num}、正解は {expected}）。"
             f"リセット（{prev} で途切れた、最高記録 {c['best']}）。1から再スタート。")

def cmd_count(ctx, arg):
    need_group(ctx)
    head, rest = head_arg(arg)
    def work(st):
        c = group(st, ctx)["count"]
        if head in ON_WORDS:
            need_admin(ctx, "计数接龙开关", "数つなぎのオン/オフ")
            c["on"] = True
            return ok(L(ctx, "🔢 计数接龙开了。直接发纯数字接龙（现在 "
                             f"{c['current']}，下一个 {c['current'] + 1}），"
                             "不能连数，数错清零。注意：开着时群里纯数字消息都算接龙。",
                        "🔢 数つなぎ開始。数字だけ送ってつなげて"
                        f"（現在 {c['current']}、次は {c['current'] + 1}）。"
                        "連続送信不可、間違えるとリセット。数字だけのメッセージは全部対象です。"))
        if head in OFF_WORDS:
            need_admin(ctx, "计数接龙开关", "数つなぎのオン/オフ")
            c["on"] = False
            return ok(L(ctx, f"🔢 计数接龙关了，停在 {c['current']}，最高纪录 {c['best']} 保留。",
                        f"🔢 数つなぎ終了。{c['current']} で停止、最高記録 {c['best']} は保持。"))
        if head in ("目标", "目標", "goal"):
            need_admin(ctx, "计数接龙目标", "数つなぎの目標")
            m = re.search(r"\d+", rest or arg)
            if not m or not (10 <= int(m.group(0)) <= 10000):
                return ok(L(ctx, "目标要 10~10000，比如 /计数接龙 目标 200。",
                            "目標は10〜10000。例：/数つなぎ 目標 200。"))
            c["goal"] = int(m.group(0))
            return ok(L(ctx, f"🔢 目标改成 {c['goal']}，现在 {c['current']}。",
                        f"🔢 目標を {c['goal']} に変更、現在 {c['current']}。"))
        if head in ("重置", "リセット", "reset"):
            need_admin(ctx, "计数接龙重置", "数つなぎのリセット")
            c["current"] = 0; c["last_uid"] = ""; c["last_name"] = ""
            return ok(L(ctx, "🔢 已重置，从 1 开始。", "🔢 リセット完了、1から。"))
        if head in ("救场", "救済", "save"):
            if not c["on"]:
                return ok(count_status(ctx, c))
            r = econ_adjust(ctx["name"], ctx["uid"], -50,
                            allow_negative=bool(ctx.get("rule_break")))
            if not r.get("ok"):
                return ok(str(r.get("error") or "金币不够，救场道具要50金币。"))
            c["saves"][ctx["uid"]] = c["saves"].get(ctx["uid"], 0) + 1
            return ok(L(ctx, f"🛟 买到救场道具 ×1，你现在有 {c['saves'][ctx['uid']]} 个，"
                             "数错自动抵一次不清零。",
                        f"🛟 救済アイテム購入。所持 {c['saves'][ctx['uid']]} 個、"
                        "間違えても1回リセット回避。"))
        if re.fullmatch(r"\d{1,6}", head or ""):
            if not c["on"]:
                return ok(count_status(ctx, c))
            text = count_step(ctx, c, int(head))
            return ok(text or L(ctx, f"🔢 接上了，现在 {c['current']}，下一个 {c['current'] + 1}。",
                                f"🔢 つながった。現在 {c['current']}、次は {c['current'] + 1}。"))
        return ok(count_status(ctx, c))
    return with_state(work)

# ------------------------------------------------------------ 表情宾果
def bingo_board_text(ctx, b):
    rows = []
    for r in range(5):
        cells = []
        for col in range(5):
            i = r * 5 + col
            cells.append("✅" if i in b["marked"] else b["board"][i])
        rows.append(" ".join(cells))
    return "\n".join(rows)

def bingo_lines(marked):
    lines = []
    for r in range(5):
        lines.append([r * 5 + c for c in range(5)])
    for c in range(5):
        lines.append([r * 5 + c for r in range(5)])
    lines.append([0, 6, 12, 18, 24]); lines.append([4, 8, 12, 16, 20])
    return [i for i, ln in enumerate(lines) if all(x in marked for x in ln)]

def bingo_new_board(b):
    board = BINGO_EMOJIS[:]
    random.shuffle(board)
    b.update({"on": True, "board": board, "marked": [],
              "started_at": time.time(), "lines_done": [],
              "combo_emoji": "", "combo_n": 0, "combo_uid": ""})

def bingo_expired(b):
    return b["on"] and b["started_at"] and time.time() - b["started_at"] > 7200

def bingo_status(ctx, b):
    if not b["on"]:
        return L(ctx, "🎯 表情宾果：关（默认关）。主人/管理员发 /表情宾果 开 开一局"
                      "（5×5 表情板，群友发板上的表情点亮，先连成线胜，2小时自动结束）。",
                 "🎯 絵文字ビンゴ：オフ（既定オフ）。管理者が /絵文字ビンゴ オン で開始"
                 "（5×5、盤上の絵文字を送って点灯、先にライン完成で勝ち、2時間で自動終了）。")
    left = max(0, int(7200 - (time.time() - b["started_at"])))
    return (L(ctx, f"🎯 表情宾果进行中（已点亮 {len(b['marked'])}/25，"
                   f"还剩约{left // 60}分钟）：发板上的表情点亮它。\n",
              f"🎯 絵文字ビンゴ進行中（点灯 {len(b['marked'])}/25、"
              f"残り約{left // 60}分）：盤上の絵文字を送って点灯。\n")
            + bingo_board_text(ctx, b))

def bingo_mark(ctx, b, emoji):
    """点亮一个表情, 返回回复或 None。"""
    if emoji not in b["board"]:
        return None
    # Combo: 不同人连发同一表情接力
    if emoji == b["combo_emoji"] and ctx["uid"] != b["combo_uid"]:
        b["combo_n"] += 1
    else:
        b["combo_emoji"] = emoji; b["combo_n"] = 1
    b["combo_uid"] = ctx["uid"]
    idx = b["board"].index(emoji)
    if idx in b["marked"]:
        if b["combo_n"] >= 3:
            n = b["combo_n"]; b["combo_n"] = 0
            return L(ctx, f"🔥 {emoji} Combo ×{n} 接力！（这格已经点亮了）",
                     f"🔥 {emoji} コンボ ×{n}！（このマスは点灯済み）")
        return None
    b["marked"].append(idx)
    done = [i for i in bingo_lines(b["marked"]) if i not in b["lines_done"]]
    if done:
        b["lines_done"] += done
        return (L(ctx, f"🎉 BINGO！{ctx['name']} 点亮 {emoji} 连成线了"
                       f"（已点亮 {len(b['marked'])}/25）。\n",
                  f"🎉 BINGO！{ctx['name']} が {emoji} を点灯してライン完成"
                  f"（点灯 {len(b['marked'])}/25）。\n")
                + bingo_board_text(ctx, b)
                + L(ctx, "\n继续点亮凑更多线，或管理员 /表情宾果 重开。",
                    "\n続けて点灯するか、管理者が /絵文字ビンゴ 再開。"))
    return L(ctx, f"✅ {emoji} 点亮（{len(b['marked'])}/25）",
             f"✅ {emoji} 点灯（{len(b['marked'])}/25）")

def cmd_bingo(ctx, arg):
    need_group(ctx)
    head, rest = head_arg(arg)
    def work(st):
        b = group(st, ctx)["bingo"]
        if bingo_expired(b):
            b["on"] = False
        if head in ON_WORDS or head in ("重开", "再開", "restart"):
            need_admin(ctx, "表情宾果开关", "絵文字ビンゴのオン/オフ")
            bingo_new_board(b)
            return ok(L(ctx, "🎯 表情宾果开局！发板上的表情点亮它，先连成线胜，2小时自动结束。\n",
                        "🎯 絵文字ビンゴ開始！盤上の絵文字を送って点灯、先にライン完成で勝ち、2時間で自動終了。\n")
                      + bingo_board_text(ctx, b))
        if head in OFF_WORDS:
            need_admin(ctx, "表情宾果开关", "絵文字ビンゴのオン/オフ")
            b["on"] = False
            return ok(L(ctx, f"🎯 表情宾果关了，本局点亮 {len(b['marked'])}/25。",
                        f"🎯 絵文字ビンゴ終了。点灯 {len(b['marked'])}/25。"))
        for e in BINGO_EMOJIS:
            if e in (arg or "") and b["on"]:
                return ok(bingo_mark(ctx, b, e) or bingo_status(ctx, b))
        return ok(bingo_status(ctx, b))
    return with_state(work)

# ------------------------------------------------------------ 跨群联谊房
def relay_members(st, room):
    now = time.time()
    out = []
    for key, g in st["groups"].items():
        r = g.get("relay") or {}
        if r.get("on") and r.get("room") == room and r.get("expires", 0) > now:
            out.append((key, g))
    return out

def relay_send(ctx, st, text):
    """把一条联谊消息写入中继队列, 返回目标群数。"""
    g = group(st, ctx)
    r = g["relay"]
    room = r["room"]
    targets = [(k, gg) for k, gg in relay_members(st, room) if k != gkey(ctx)]
    if not targets:
        return 0
    plat = (PLATFORM_JA if ja(ctx) else PLATFORM_ZH).get(ctx["platform"], ctx["platform"])
    body = (f"🔗 联谊房「{room}」·来自{plat}群 {ctx['name']}：{text[:500]}"
            if not ja(ctx) else
            f"🔗 交流ルーム「{room}」·{plat}グループ {ctx['name']}：{text[:500]}")
    os.makedirs(os.path.dirname(RELAY_QUEUE), exist_ok=True)
    fd = os.open(RELAY_QUEUE + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with open(RELAY_QUEUE, "a", encoding="utf-8") as f:
            for key, gg in targets:
                f.write(json.dumps({
                    "id": f"relay-{int(time.time() * 1000)}-{key}",
                    "platform": gg["platform"], "group_key": gg["group_key"],
                    "status": "pending", "text": body,
                }, ensure_ascii=False) + "\n")
        os.chmod(RELAY_QUEUE, 0o600)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)
    return len(targets)

def cmd_relay(ctx, arg):
    need_group(ctx)
    head, rest = head_arg(arg)
    def work(st):
        g = group(st, ctx)
        r = g["relay"]
        if r["on"] and r["expires"] <= time.time():
            r["on"] = False
        if head in ON_WORDS:
            need_admin(ctx, "联谊房开关", "交流ルームのオン/オフ")
            room = "联谊"
            minutes = 120
            for tok in (rest or "").split():
                m = re.fullmatch(r"(\d+)\s*(分钟|分|小时|時間|分間)?", tok)
                if m and (m.group(2) or tok.isdigit()):
                    n = int(m.group(1))
                    minutes = n * 60 if m.group(2) in ("小时", "時間") else n
                elif tok:
                    room = tok[:20]
            minutes = max(10, min(minutes, 1440))
            r.update({"on": True, "room": room,
                      "expires": time.time() + minutes * 60})
            n = len(relay_members(st, room))
            return ok(L(ctx, f"🔗 联谊房「{room}」开了（{minutes}分钟后自动断开，"
                             f"现在房里 {n} 个群）。只中继「#联谊 内容」或 /联谊房 说 内容，"
                             "普通聊天不中继，消息会标来源群。其他群管理员发 "
                             f"/联谊房 开 {room} 加入同一间。",
                        f"🔗 交流ルーム「{room}」開始（{minutes}分後に自動切断、"
                        f"現在 {n} グループ）。「#联谊 内容」か /交流ルーム 送信 内容 だけ中継、"
                        "普通の雑談は中継しません。送信元グループを表示します。"
                        f"他グループは管理者が /交流ルーム オン {room} で参加。"))
        if head in OFF_WORDS:
            need_admin(ctx, "联谊房开关", "交流ルームのオン/オフ")
            room = r["room"]
            r["on"] = False
            return ok(L(ctx, f"🔗 联谊房「{room}」关了，本群不再收发中继。",
                        f"🔗 交流ルーム「{room}」終了、このグループは中継しません。"))
        if head in ("列表", "リスト", "list"):
            rooms = {}
            for key, gg in st["groups"].items():
                rr = gg.get("relay") or {}
                if rr.get("on") and rr.get("expires", 0) > time.time():
                    rooms.setdefault(rr["room"], []).append(gg["platform"])
            if not rooms:
                return ok(L(ctx, "🔗 现在没有开着的联谊房。管理员 /联谊房 开 房间名 开一间。",
                            "🔗 開いている交流ルームはありません。管理者が /交流ルーム オン 部屋名 で開始。"))
            lines = [L(ctx, "🔗 开着的联谊房：", "🔗 開いている交流ルーム：")]
            for room, plats in sorted(rooms.items()):
                names = "、".join((PLATFORM_JA if ja(ctx) else PLATFORM_ZH).get(p, p)
                                  for p in plats)
                lines.append(f"・「{room}」{len(plats)}个群（{names}）" if not ja(ctx)
                             else f"・「{room}」{len(plats)}グループ（{names}）")
            return ok("\n".join(lines))
        if head in ("说", "发", "送信", "say", "send"):
            if not r["on"]:
                return ok(L(ctx, "🔗 联谊房没开（默认关）。管理员先 /联谊房 开 房间名。",
                            "🔗 交流ルームはオフ（既定オフ）。管理者が先に /交流ルーム オン 部屋名。"))
            if not rest:
                return ok(L(ctx, "发什么？比如 /联谊房 说 晚上八点开黑，或者直接发 #联谊 晚上八点开黑。",
                            "何を送りますか？例：/交流ルーム 送信 今夜8時に集合、または #联谊 今夜8時に集合。"))
            now = time.time()
            if now - r["last_send"].get(ctx["uid"], 0) < 5 and not ctx.get("rule_break"):
                return ok(L(ctx, "🔗 发太快了，5秒后再发。", "🔗 送信が速すぎます、5秒待って。"))
            r["last_send"][ctx["uid"]] = now
            n = relay_send(ctx, st, rest)
            if not n:
                return ok(L(ctx, f"🔗 房里暂时只有本群，没发出去。等其他群加入「{r['room']}」再发。",
                            f"🔗 部屋にはこのグループだけなので送れませんでした。他グループが「{r['room']}」に参加したらどうぞ。"))
            return ok(L(ctx, f"🔗 已中继到联谊房「{r['room']}」其他 {n} 个群。",
                        f"🔗 交流ルーム「{r['room']}」の他 {n} グループへ中継しました。"))
        if not r["on"]:
            return ok(L(ctx, "🔗 跨群联谊房：关（默认关）。管理员 /联谊房 开 房间名 开启，"
                             "同名房间的群互通活动消息（只中继 #联谊 前缀，标来源，到期自动断）。",
                        "🔗 交流ルーム：オフ（既定オフ）。管理者が /交流ルーム オン 部屋名 で開始、"
                        "同名部屋のグループ同士で中継（#联谊 付きのみ、送信元表示、期限で自動切断）。"))
        left = max(0, int(r["expires"] - time.time()))
        n = len(relay_members(st, r["room"]))
        return ok(L(ctx, f"🔗 联谊房「{r['room']}」开着，房里 {n} 个群，还剩约{left // 60}分钟。"
                         "发 #联谊 内容 或 /联谊房 说 内容 中继到其他群。",
                    f"🔗 交流ルーム「{r['room']}」開始中、{n} グループ、残り約{left // 60}分。"
                    "#联谊 内容 か /交流ルーム 送信 内容 で中継。"))
    return with_state(work)

# ------------------------------------------------------------ Mini App
def cmd_miniapp(ctx, arg):
    need_group(ctx)
    head, rest = head_arg(arg)
    def work(st):
        m = group(st, ctx)["miniapp"]
        if head in ON_WORDS:
            need_admin(ctx, "Mini App开关", "Mini Appのオン/オフ")
            m["on"] = True
            return ok(L(ctx, "📱 Mini App 入口开了。先说清：真 TG WebApp 要公网 HTTPS 页面"
                             "+ BotFather 配置，还没配，所以现在是降级文字版入口，不假装是真 Mini App。",
                        "📱 Mini App入口オン。正直に言うと、本物のTG WebAppには公開HTTPSページ"
                        "＋BotFather設定が必要で未設定のため、今はテキスト版に降格しています。"))
        if head in OFF_WORDS:
            need_admin(ctx, "Mini App开关", "Mini Appのオン/オフ")
            m["on"] = False
            return ok(L(ctx, "📱 Mini App 入口关了。", "📱 Mini App入口オフ。"))
        if ctx["platform"] != "tg":
            return ok(L(ctx, "📱 Mini App 是 Telegram 独占的，这个平台没有。"
                             "去 TG 群里用 /miniapp（默认关，管理员开）。",
                        "📱 Mini AppはTelegram専用です。TGグループで /miniapp をどうぞ"
                        "（既定オフ、管理者がオン）。"))
        if not m["on"]:
            return ok(L(ctx, "📱 Mini App：关（默认关）。管理员发 /miniapp 开 开启文字版入口；"
                             "真 WebApp 还没配公网页面，降级明说。",
                        "📱 Mini App：オフ（既定オフ）。管理者が /miniapp オン でテキスト版入口を開始。"
                        "本物のWebAppは未設定です。"))
        if head in ("画布", "キャンバス", "canvas"):
            return ok(L(ctx, "📱 画布降级版：用 /你画我猜 出题猜画，TG 里能私聊发牌。"
                             "真 WebApp 画布还没配。",
                        "📱 キャンバス降格版：/描いて当てて で遊べます。本物のWebAppキャンバスは未設定。"))
        if head in ("背包", "バッグ", "inventory"):
            return ok(L(ctx, "📱 背包降级版：发 /库存 看道具称号收集卡。真 WebApp 背包界面还没配。",
                        "📱 バッグ降格版：/所持品 でアイテム確認。本物のWebApp画面は未設定。"))
        if head in ("地图", "マップ", "map"):
            return ok(L(ctx, "📱 地图降级版还没做，真 WebApp 地图要公网页面，没配就不假装有。",
                        "📱 マップ降格版は未実装。本物のWebAppマップは公開ページが必要で未設定です。"))
        return ok(L(ctx, "📱 Mini App（降级文字版，真 WebApp 未配公网页面）：\n"
                         "・/miniapp 画布 → 你画我猜\n・/miniapp 背包 → 库存\n"
                         "・/miniapp 地图 → 还没做\n直接发对应指令也一样。",
                    "📱 Mini App（テキスト降格版、本物のWebApp未設定）：\n"
                    "・/miniapp キャンバス → 描いて当てて\n・/miniapp バッグ → 所持品\n"
                    "・/miniapp マップ → 未実装\n直接コマンドでも同じです。"))
    return with_state(work)

# ------------------------------------------------------------ 游戏卡高分榜
def cmd_score(ctx, arg):
    need_group(ctx)
    head, rest = head_arg(arg)
    def board_text(ctx, s):
        rows = []
        for uid, rec in s["scores"].items():
            for game, best in (rec.get("games") or {}).items():
                rows.append((best, rec.get("name", "群友"), game))
        rows.sort(reverse=True)
        if not rows:
            return L(ctx, "🏆 高分榜还空着。/高分榜 记录 12345 游戏名 记自己的分。",
                     "🏆 ランキングは空です。/ハイスコア 記録 12345 ゲーム名 で自分のスコアを記録。")
        lines = [L(ctx, "🏆 游戏卡高分榜（每人每游戏取最高）：",
                   "🏆 ハイスコアランキング（各自ゲームごとの最高）：")]
        for i, (best, name, game) in enumerate(rows[:10], 1):
            lines.append(f"{i}. {name} · {game} {best}")
        return "\n".join(lines)
    def work(st):
        s = group(st, ctx)["score"]
        if head in ON_WORDS:
            need_admin(ctx, "高分榜开关", "ハイスコアのオン/オフ")
            s["on"] = True
            return ok(L(ctx, "🏆 游戏卡高分榜开了。先说清：TG 游戏卡分数要游戏 short_name"
                             "+回调配置，还没配，现在是手动记录版，只记自己的分。",
                        "🏆 ハイスコア開始。正直に言うと、TGゲームカードのスコア連携は未設定のため、"
                        "今は手動記録版で自分のスコアだけ記録できます。"))
        if head in OFF_WORDS:
            need_admin(ctx, "高分榜开关", "ハイスコアのオン/オフ")
            s["on"] = False
            return ok(L(ctx, "🏆 高分榜关了，分数保留。", "🏆 ハイスコア終了、スコアは保持。"))
        if head in ("记录", "記録", "record"):
            if not s["on"]:
                return ok(L(ctx, "🏆 高分榜没开（默认关）。管理员先 /高分榜 开。",
                            "🏆 ハイスコアはオフ（既定オフ）。管理者が先に /ハイスコア オン。"))
            m = re.match(r"(\d{1,9})\s*(.*)$", rest or "")
            if not m:
                return ok(L(ctx, "记多少？比如 /高分榜 记录 12345 扫雷。只记自己的分。",
                            "いくつ？例：/ハイスコア 記録 12345 マインスイーパー。自分の分だけ。"))
            score = int(m.group(1))
            game = (m.group(2) or "小游戏").strip()[:20]
            rec = s["scores"].setdefault(ctx["uid"], {"name": ctx["name"], "games": {}})
            rec["name"] = ctx["name"]
            if rec.get("day") != today():
                rec["day"] = today(); rec["records"] = 0
            if rec.get("records", 0) >= 20 and not ctx.get("rule_break"):
                return ok(L(ctx, "🏆 今天记满20次了，明天再记。", "🏆 今日は20回記録済み、明日どうぞ。"))
            rec["records"] = rec.get("records", 0) + 1
            old = rec["games"].get(game, 0)
            if score > old:
                rec["games"][game] = score
                return ok(L(ctx, f"🏆 新纪录！{ctx['name']} 的「{game}」{score} 分"
                                 f"（原最高 {old}）。\n", f"🏆 新記録！{ctx['name']}「{game}」{score}点"
                                 f"（前最高 {old}）。\n") + board_text(ctx, s))
            return ok(L(ctx, f"🏆 记下了，{score} 分没超过你的最高 {old}，榜上还是 {old}。",
                        f"🏆 記録しました。{score}点は最高 {old} を超えていないので榜はそのまま。"))
        if head in ("删我的", "清除我的", "削除", "clear"):
            s["scores"].pop(ctx["uid"], None)
            return ok(L(ctx, "🏆 你在高分榜上的记录删了。", "🏆 あなたの記録を削除しました。"))
        if not s["on"]:
            return ok(L(ctx, "🏆 游戏卡高分榜：关（默认关）。管理员 /高分榜 开 开启"
                             "（TG 游戏卡自动分数未配，手动记录版）。",
                        "🏆 ハイスコア：オフ（既定オフ）。管理者が /ハイスコア オン で開始"
                        "（TG自動連携未設定、手動記録版）。"))
        return ok(board_text(ctx, s))
    return with_state(work)

# ------------------------------------------------------------ 雇佣战队自愿版
def cmd_merc(ctx, arg):
    need_group(ctx)
    head, rest = head_arg(arg)
    def work(st):
        mc = group(st, ctx)["merc"]
        if head in ON_WORDS:
            need_admin(ctx, "雇佣战队开关", "傭兵チームのオン/オフ")
            mc["on"] = True
            return ok(L(ctx, "⚔️ 雇佣战队开了。自愿上架：/雇佣战队 上架 价格 介绍，"
                             "本人随时 /雇佣战队 下架。雇佣付金币，伙伴拿80%分成。",
                        "⚔️ 傭兵チーム開始。任意で出品：/傭兵チーム 出品 価格 紹介、"
                        "本人はいつでも /傭兵チーム 取下げ。雇うとコイン支払い、相手が80%受け取ります。"))
        if head in OFF_WORDS:
            need_admin(ctx, "雇佣战队开关", "傭兵チームのオン/オフ")
            mc["on"] = False
            return ok(L(ctx, "⚔️ 雇佣战队关了，上架记录保留。", "⚔️ 傭兵チーム終了、出品記録は保持。"))
        if not mc["on"]:
            return ok(L(ctx, "⚔️ 雇佣战队：关（默认关）。管理员 /雇佣战队 开 开启"
                             "（自愿上架、本人可下架、收益分成）。",
                        "⚔️ 傭兵チーム：オフ（既定オフ）。管理者が /傭兵チーム オン で開始"
                        "（任意出品・本人取下げ可・報酬分配）。"))
        if head in ("上架", "出品", "list-me", "sell"):
            m = re.match(r"(\d{1,6})\s*(.*)$", rest or "")
            if not m or not (10 <= int(m.group(1)) <= 10000):
                return ok(L(ctx, "上架格式：/雇佣战队 上架 价格 介绍（价格10~10000金币），"
                                 "比如 /雇佣战队 上架 200 车头带队打熊。",
                            "出品形式：/傭兵チーム 出品 価格 紹介（10〜10000コイン）。"
                            "例：/傭兵チーム 出品 200 熊罠ドライバー。"))
            price = int(m.group(1))
            desc = (m.group(2) or "").strip()[:60] or L(ctx, "没写介绍", "紹介なし")
            mc["listings"][ctx["uid"]] = {"name": ctx["name"], "price": price,
                                          "desc": desc, "at": time.time()}
            return ok(L(ctx, f"⚔️ {ctx['name']} 自愿上架：{price}金币 · {desc}。"
                             "别人 /雇佣战队 雇佣 @你 就能雇，你拿80%。下架发 /雇佣战队 下架。",
                        f"⚔️ {ctx['name']} が任意出品：{price}コイン · {desc}。"
                        "誰かが /傭兵チーム 雇う @あなた で雇えます、あなたは80%受け取り。"
                        "取下げは /傭兵チーム 取下げ。"))
        if head in ("下架", "取下げ", "取り下げ", "unlist"):
            if mc["listings"].pop(ctx["uid"], None):
                return ok(L(ctx, "⚔️ 已下架，别人雇不到你了。", "⚔️ 取下げ完了、もう雇われません。"))
            return ok(L(ctx, "⚔️ 你本来就没上架。", "⚔️ そもそも出品していません。"))
        if head in ("雇佣", "雇う", "hire") or (not head and ctx.get("mentions")):
            mentions = [m for m in (ctx.get("mentions") or []) if m.get("uid")]
            target = next((m for m in mentions if not m.get("bot")), None)
            if not target:
                return ok(L(ctx, "雇谁？/雇佣战队 雇佣 @群友，先 /雇佣战队 列表 看谁上架了。",
                            "誰を雇いますか？/傭兵チーム 雇う @メンバー、先に /傭兵チーム リスト で確認。"))
            tuid = str(target["uid"])
            if tuid == ctx["uid"]:
                return ok(L(ctx, "⚔️ 不能雇自己。", "⚔️ 自分は雇えません。"))
            listing = mc["listings"].get(tuid)
            if not listing:
                return ok(L(ctx, f"⚔️ {target.get('name', '对方')} 没上架，雇不了。"
                                 "自愿版只雇主动上架的人。",
                            f"⚔️ {target.get('name', '相手')} は出品していないので雇えません。"
                            "任意出品した人だけ雇えます。"))
            day = today()
            if any(h.get("employer_uid") == ctx["uid"] and h.get("worker_uid") == tuid
                   and h.get("day") == day for h in mc["hires"]) \
                    and not ctx.get("rule_break"):
                return ok(L(ctx, "⚔️ 今天已经雇过他了，明天再雇。", "⚔️ 今日すでに雇っています、明日どうぞ。"))
            price = int(listing["price"])
            pay = econ_adjust(ctx["name"], ctx["uid"], -price,
                              allow_negative=bool(ctx.get("rule_break")))
            if not pay.get("ok"):
                return ok(str(pay.get("error") or "金币不够雇佣。"))
            share = int(price * 0.8)
            got = econ_adjust(listing["name"], tuid, share)
            if not got.get("ok"):
                econ_adjust(ctx["name"], ctx["uid"], price)  # 退回雇主
                return ok(L(ctx, "⚔️ 伙伴入账失败，已把金币退回你，没雇成。",
                            "⚔️ 相手への入金に失敗したので返金しました、雇えていません。"))
            mc["hires"].append({"employer_uid": ctx["uid"],
                                "employer_name": ctx["name"],
                                "worker_uid": tuid,
                                "worker_name": listing["name"],
                                "price": price, "share": share,
                                "day": day, "at": time.time()})
            mc["hires"] = mc["hires"][-200:]
            return ok(L(ctx, f"⚔️ {ctx['name']} 花 {price} 金币雇了 {listing['name']}"
                             f"（{listing['desc']}），伙伴到账 {share} 金币（80%分成）。"
                             "具体打什么你们自己约。",
                        f"⚔️ {ctx['name']} が {price} コインで {listing['name']}"
                        f"（{listing['desc']}）を雇いました。相手に {share} コイン入金（80%）。"
                        "内容は二人で相談して。"))
        if head in ("我的", "自分", "mine"):
            mine = mc["listings"].get(ctx["uid"])
            lines = []
            lines.append(L(ctx, f"⚔️ 你的上架：{mine['price']}金币 · {mine['desc']}" if mine
                           else "⚔️ 你没上架。/雇佣战队 上架 价格 介绍 自愿上架。",
                           f"⚔️ あなたの出品：{mine['price']}コイン · {mine['desc']}" if mine
                           else "⚔️ 出品していません。/傭兵チーム 出品 価格 紹介 で任意出品。"))
            hired_me = [h for h in mc["hires"] if h.get("worker_uid") == ctx["uid"]]
            i_hired = [h for h in mc["hires"] if h.get("employer_uid") == ctx["uid"]]
            lines.append(L(ctx, f"被雇 {len(hired_me)} 次，我雇人 {len(i_hired)} 次。",
                           f"雇われた {len(hired_me)} 回、雇った {len(i_hired)} 回。"))
            return ok("\n".join(lines))
        # 列表/默认
        if not mc["listings"]:
            return ok(L(ctx, "⚔️ 还没人上架。/雇佣战队 上架 价格 介绍 自愿上架，"
                             "本人随时可下架，雇佣收益伙伴拿80%。",
                        "⚔️ まだ出品がありません。/傭兵チーム 出品 価格 紹介 で任意出品、"
                        "本人取下げ可、報酬は相手が80%。"))
        lines = [L(ctx, "⚔️ 雇佣战队上架中（自愿上架，/雇佣战队 雇佣 @人）：",
                   "⚔️ 傭兵チーム出品中（任意出品、/傭兵チーム 雇う @メンバー）：")]
        for uid, li in sorted(mc["listings"].items(),
                              key=lambda kv: kv[1]["price"]):
            lines.append(f"・{li['name']} {li['price']}金币 · {li['desc']}" if not ja(ctx)
                         else f"・{li['name']} {li['price']}コイン · {li['desc']}")
        return ok("\n".join(lines))
    return with_state(work)

# ------------------------------------------------------------ ambient
def cmd_msg_check(ctx, arg):
    """桥 ambient: 计数数字/宾果表情/#联谊 前缀。关着零动作不回复。"""
    if ctx.get("group_kind") == "c2c" or not ctx["group_key"]:
        return {}
    text = (arg or "").strip()
    if not text or text.startswith("/"):
        return {}
    def work(st):
        g = group(st, ctx)
        # 联谊房前缀
        if text.startswith("#联谊"):
            r = g["relay"]
            if not r["on"] or r["expires"] <= time.time():
                if r["on"]:
                    r["on"] = False
                return {}
            body = text[len("#联谊"):].strip()
            if not body:
                return {}
            now = time.time()
            if now - r["last_send"].get(ctx["uid"], 0) < 5 \
                    and not ctx.get("rule_break"):
                return {}
            r["last_send"][ctx["uid"]] = now
            n = relay_send(ctx, st, body)
            if not n:
                return ok(L(ctx, "🔗 房里暂时只有本群，这条没中继出去。",
                            "🔗 部屋にはこのグループだけなので中継されませんでした。"))
            return ok(L(ctx, f"🔗 已中继到联谊房其他 {n} 个群。",
                        f"🔗 交流ルームの他 {n} グループへ中継しました。"))
        # 计数接龙纯数字
        c = g["count"]
        if c["on"] and re.fullmatch(r"\d{1,6}", text):
            out = count_step(ctx, c, int(text))
            return ok(out) if out else {}
        # 表情宾果
        b = g["bingo"]
        if b["on"]:
            if bingo_expired(b):
                b["on"] = False
                return {}
            for e in BINGO_EMOJIS:
                if e in text and e in b["board"]:
                    out = bingo_mark(ctx, b, e)
                    return ok(out) if out else {}
        return {}
    try:
        return with_state(work)
    except Fail:
        return {}

SUBS = {"count": cmd_count, "bingo": cmd_bingo, "relay": cmd_relay,
        "miniapp": cmd_miniapp, "score": cmd_score, "merc": cmd_merc,
        "msg_check": cmd_msg_check}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    try:
        ctx = norm_ctx(json.loads(a.ctx))
    except Exception:
        emit({"ok": False, "error": "ctx 不是合法 JSON"})
    fn = SUBS.get(a.sub)
    if not fn:
        emit({"ok": False, "error": f"unknown sub {a.sub}"})
    try:
        emit(fn(ctx, a.arg or ""))
    except Fail as e:
        emit(ok(str(e)))

if __name__ == "__main__":
    main()
