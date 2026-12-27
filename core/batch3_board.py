#!/usr/bin/env python3
"""第三批模块A：长局棋类 + 狼人杀 batch3_board.py

只新建本文件与 data/batch3/catalog_board.json；dispatch/menu 集成由协调者做。
CLI 契约（同 batch1/2）：python3 batch3_board.py <sub> --ctx '<json>' --arg '<参数>'
ctx: platform(qq/tg/dc/wechat), group_key, group_kind(group/c2c), uid, name,
     raw_id, rule_break(指定的人), is_owner, mentions[{uid,name,bot,owner,raw_id}],
     prev_speakers, caps, menu_lang(zh/ja/...)
输出一行 JSON {ok,text,image_path?,action?,dm_actions?} 或 {ok:false,error}。
身份/夜晚秘密只走 action={"type":"dm","targets":[{uid,raw_id,text}]}（同 batch2
卧底格式），并同步给 dm_actions=targets 供桥二选一；群文本绝不含秘密。
QQ/微信不能私聊群友：狼人杀只开大厅凑人，开始时明说去 TG/DC，绝不假装私聊、
绝不靠主人中转。夜晚行动必须在 TG/DC 私聊里发（group_kind=c2c，按 uid 找局）。

状态 data/batch3/board_state.json（0600，flock + 原子写）；图 data/batch3/img/。
自测隔离：BATCH3_BOARD_STATE_PATH / BATCH3_IMG_DIR / BATCH3_DRY_COINS=1。
纯娱乐不耗行动力；金币小额奖励走 economy.py adjust，每人每日封顶递减，
指定的人 rule_break 跳过冷却/局数/奖励上限。

routes（cmd -> sub，协调者接 dispatch）：
  五子棋 gomoku | 黑白棋 reversi | 四子棋 connect4 | 井字棋 tictactoe
  记忆翻牌 memory | 围棋 go | 国际象棋 chess | 飞行棋 ludo | 狼人杀 werewolf
双人棋通用：约局 [@人] / 接受 / 拒绝 / 落子 <坐标>（也可直接写坐标）/ 认输 /
  状态 / 规则 / 结束。坐标：字母=列、数字=行（自上而下），如 H8；也可 8,8。
  国际象棋：走 e2e4（升变 e7e8q）；四子棋：落子 <列号1-7>；围棋：停一手/数目。
  记忆翻牌：开局（单人）或 约局 @人（双人），翻 A1 B2。飞行棋：开局/加入/开始/掷骰子 [棋子号]。
狼人杀：开局 [平衡|混沌]/加入/退出/开始/状态/结束；夜晚私聊：夜 <编号>（女巫 夜 救/夜 毒 <编号>/夜 跳过）；
  白天：投票 <编号>/结算投票/开枪 <编号>（猎人·狼王）/推进（房主强制进入下一阶段）。
步时上限：快棋 180 秒、长局（围棋/国象/飞行棋）600 秒、狼人杀每阶段 300 秒，
  超时在下一次相关指令时结算判负/跳过（无后台定时器，不刷屏）。
"""
import argparse, copy, fcntl, hashlib, json, os, random, re, subprocess, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH3_BOARD_STATE_PATH") or os.path.join(BASE, "data", "batch3", "board_state.json")
IMG_DIR = os.environ.get("BATCH3_IMG_DIR") or os.path.join(BASE, "data", "batch3", "img")
ECONOMY = os.path.join(BASE, "core", "economy.py")
DRY_COINS = os.environ.get("BATCH3_DRY_COINS") == "1" and bool(os.environ.get("BATCH3_BOARD_STATE_PATH"))
TZ = ZoneInfo("Asia/Shanghai")
DM_PLATFORMS = ("tg", "dc")
GROUP_GAME_CAP = 4          # 每群同时进行/待接受局数上限（防刷屏）
DAILY_START_CAP = 30        # 每人每日开局上限（狼人杀 10）
CREATE_COOLDOWN = 5
DAILY_REWARD_CAP = 200
PENDING_TTL = 300

GAMES = {  # kind: (中文名, 日文名, 步时秒, 胜者奖励)
    "gomoku": ("五子棋", "五目並べ", 180, 30), "reversi": ("黑白棋", "オセロ", 180, 30),
    "connect4": ("四子棋", "四目並べ", 180, 25), "tictactoe": ("井字棋", "三目並べ", 120, 15),
    "memory": ("记忆翻牌", "神経衰弱", 180, 20), "go": ("围棋", "囲碁", 600, 40),
    "chess": ("国际象棋", "チェス", 600, 40), "ludo": ("飞行棋", "飛行棋", 600, 30),
    "werewolf": ("狼人杀", "人狼", 300, 40),
}
RULES = {
    "gomoku": "15×15，先连成五子者胜。/五子棋 约局 @人，对方 /五子棋 接受，/五子棋 落子 H8。",
    "reversi": "8×8，落子夹翻对方棋子，无处可落自动跳过，终局子多者胜。/黑白棋 落子 D3。",
    "connect4": "7列×6行，棋子落到列底，先连四者胜。/四子棋 落子 4（列号1-7）。",
    "tictactoe": "3×3，先连三者胜。/井字棋 落子 B2。",
    "memory": "4×4 共8对。/记忆翻牌 开局 单人，或 约局 @人 双人轮流翻两张，配对得分并再翻一次。/记忆翻牌 翻 A1 B2。",
    "go": "9路简化围棋：提子、禁自杀、简单劫争（禁立即回提）。双方连续停一手或双方都发「数目」后数目：活子+单色围空，白贴6.5目；死子不自动清理，数目简化判定——终局前请先把死子提净或认输。/围棋 落子 E5，/围棋 停一手。",
    "chess": "完整走法：含王车易位、吃过路兵、升变（e7e8q，不写默认后）、将军/将死/逼和、50步与三次重复判和。/国际象棋 走 e2e4。",
    "ludo": "简化飞行棋：2-4人、每人2架飞机、赛道56格。掷6起飞，踩中对方飞机打回基地，掷6/吃子/到终点再掷一次，须恰好到终点（超出停在终点前弹回），两架全到者胜。/飞行棋 开局→加入→开始→掷骰子 [1|2]。",
    "werewolf": "6-12人。平衡模式：狼人/预言家/女巫/猎人/守卫/白痴/村民按人数配比，屠城判定（狼全灭好人胜，狼人数≥好人狼胜）。混沌模式：加丘比特（首夜连两名情侣，一人死另一人殉情，情侣活到最后两人第三方胜）与狼王（被投出可开枪）。夜晚顺序：丘比特(首夜)→狼人→女巫→预言家+守卫→天亮；同守同救会死。身份与夜晚行动只走 TG/DC 私聊，QQ 只开大厅。/狼人杀 开局 平衡|混沌。",
}

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False)); sys.exit(0)

def ok(text, **extra):
    return {"ok": True, "text": text, **extra}

def err(msg):
    return {"ok": False, "error": msg}

def ja(ctx):
    return str(ctx.get("menu_lang") or "").lower().startswith("ja")

def L(ctx, zh, jp):
    return jp if ja(ctx) else zh

def gname(ctx, kind):
    return GAMES[kind][1] if ja(ctx) else GAMES[kind][0]

def today_str():
    from datetime import timedelta as _td
    return (datetime.now(TZ) - _td(hours=4)).strftime("%Y-%m-%d")  # 4点日界

def parse_ctx(raw):
    try:
        ctx = json.loads(raw) if raw else {}
    except Exception:
        emit(err("--ctx 不是合法 JSON。"))
    if not isinstance(ctx, dict):
        emit(err("--ctx 必须是 JSON 对象。"))
    ctx.setdefault("platform", "qq"); ctx.setdefault("group_key", "default")
    ctx.setdefault("group_kind", "unknown"); ctx.setdefault("uid", "")
    ctx.setdefault("name", "群友"); ctx.setdefault("rule_break", False)
    ctx.setdefault("mentions", []); ctx.setdefault("prev_speakers", [])
    ctx["platform"] = {"telegram": "tg", "discord": "dc", "weixin": "wechat", "wx": "wechat"}.get(
        str(ctx["platform"]).lower(), str(ctx["platform"]).lower())
    ctx["uid"] = str(ctx["uid"] or ctx["name"])
    ctx["name"] = str(ctx["name"] or "群友")[:64]
    ctx["group_key"] = str(ctx["group_key"])
    ctx["rule_break"] = bool(ctx["rule_break"])
    if not isinstance(ctx["mentions"], list): ctx["mentions"] = []
    return ctx

def gkey(ctx):
    return f"{ctx['platform']}:{ctx['group_key']}"

def load_state():
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
    except Exception:
        emit(err("棋局状态文件损坏，暂时玩不了，请联系主人处理。"))
    return s if isinstance(s, dict) else {}

def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
    os.chmod(tmp, 0o600); os.replace(tmp, STATE_PATH); os.chmod(STATE_PATH, 0o600)

# ------------------------------------------------------------------ 金币/限额
def adjust_coins(state, player, delta):
    if delta == 0:
        return True, ""
    if DRY_COINS:
        m = state.setdefault("dry_balances", {})
        m[player["uid"]] = m.get(player["uid"], 1000) + delta
        return True, ""
    try:
        proc = subprocess.run([sys.executable, ECONOMY, "adjust", "--name", player.get("name", "群友"),
                               "--uid", player["uid"], "--delta", str(delta)],
                              capture_output=True, text=True, timeout=10)
        res = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except Exception:
        return False, "金币系统暂时没响应"
    return (True, "") if res.get("ok") else (False, res.get("error") or "金币系统出错")

def award(state, player, base, rule_break=False):
    """小额奖励每日封顶递减；rule_break 跳过上限。返回 (到账, 说明)。"""
    if base <= 0:
        return 0, ""
    rec = state.setdefault("rewards", {}).setdefault(player["uid"], {"date": today_str(), "got": 0})
    if rec.get("date") != today_str():
        rec.update({"date": today_str(), "got": 0})
    if rule_break:
        amount, note = base, ""
    else:
        got = rec["got"]
        if got >= DAILY_REWARD_CAP:
            return 0, "（今日棋局奖励已达上限，明天再来）"
        mult = 1.0 if got < 100 else 0.5 if got < 160 else 0.25
        amount = min(max(1, int(base * mult)), DAILY_REWARD_CAP - got)
        note = "" if mult == 1.0 else f"（今日奖励递减，实得{amount}）"
    okc, e = adjust_coins(state, player, amount)
    if not okc:
        return 0, f"（金币发放失败：{e}）"
    rec["got"] += amount
    return amount, note

def check_create_limits(state, ctx, kind):
    """返回拦截文案或 None；通过时记冷却与每日计数。rule_break 全跳过。"""
    if ctx["rule_break"]:
        return None
    now = time.time()
    cd = state.setdefault("cooldowns", {})
    key = f"{kind}|{gkey(ctx)}|{ctx['uid']}"
    left = CREATE_COOLDOWN - (now - cd.get(key, 0))
    if left > 0:
        return L(ctx, f"开局太快了，{int(left)+1}秒后再约。", f"少し待ってください（あと{int(left)+1}秒）。")
    cap = 10 if kind == "werewolf" else DAILY_START_CAP
    rec = state.setdefault("daily_starts", {}).setdefault(ctx["uid"], {"date": today_str(), "n": 0, "ww": 0})
    if rec.get("date") != today_str():
        rec.update({"date": today_str(), "n": 0, "ww": 0})
    field = "ww" if kind == "werewolf" else "n"
    if rec[field] >= cap:
        return L(ctx, f"你今天开的{gname(ctx, kind)}局数到上限了（{cap}局），明天再来。",
                 "今日の対局上限に達しました。明日またどうぞ。")
    games = state.setdefault("games", {}).setdefault(gkey(ctx), {})
    alive = [s for s in games.values() if s.get("phase") in ("pending", "lobby", "active")]
    if len(alive) >= GROUP_GAME_CAP:
        return L(ctx, f"这个群同时已经有{len(alive)}局在打/待接受（上限{GROUP_GAME_CAP}局防刷屏），等一局结束再开。",
                 "このグループでは同時対局の上限に達しています。")
    cd[key] = now
    rec[field] += 1
    return None

def dm_result(text, targets, **extra):
    """targets: [(player, text)]。action 同 batch2 卧底格式，dm_actions 同步一份。"""
    tlist = [{"uid": p["uid"], "raw_id": p.get("raw_id"), "text": t} for p, t in targets]
    return ok(text, action={"type": "dm", "targets": tlist}, dm_actions=tlist, **extra)

# ------------------------------------------------------------------ 局管理
def group_games(state, ctx):
    return state.setdefault("games", {}).setdefault(gkey(ctx), {})

def new_sess(state, ctx, kind, phase):
    games = group_games(state, ctx)
    n = state.get("seq", 0) + 1
    state["seq"] = n
    sess = {"id": f"{kind}-{n}", "kind": kind, "gk": gkey(ctx), "platform": ctx["platform"],
            "phase": phase, "host": ctx["uid"],
            "players": [{"uid": ctx["uid"], "name": ctx["name"], "raw_id": ctx.get("raw_id")}],
            "turn": 0, "created": time.time(), "last_at": time.time(),
            "deadline": time.time() + PENDING_TTL, "moves": 0, "extra": {}}
    games[sess["id"]] = sess
    return sess

def find_sess(state, ctx, kind, mine_only=False):
    games = group_games(state, ctx)
    cands = [s for s in games.values() if s["kind"] == kind and s["phase"] in ("pending", "lobby", "active", "night", "day")]
    cands.sort(key=lambda s: s["created"], reverse=True)
    for s in cands:
        if any(p["uid"] == ctx["uid"] for p in s["players"]) or \
           (s.get("extra", {}).get("opponent") or {}).get("uid") == ctx["uid"]:
            return s
    return None if mine_only else (cands[0] if cands else None)

def drop_sess(state, sess):
    state.setdefault("games", {}).setdefault(sess["gk"], {}).pop(sess["id"], None)

def player_of(sess, uid):
    return next((p for p in sess["players"] if p["uid"] == uid), None)

def target_mention(ctx):
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and not m.get("bot"):
            return {"uid": str(m.get("uid") or m.get("name") or ""),
                    "name": str(m.get("name") or "群友"), "raw_id": m.get("raw_id")}
    return None

def touch(sess, kind):
    sess["last_at"] = time.time()
    sess["deadline"] = time.time() + GAMES[kind][2]

def finish_2p(state, ctx, sess, winner_idx, reason):
    """winner_idx: 0/1，None=和棋。发奖励、删局、返回文案。"""
    kind = sess["kind"]
    lines = [reason]
    if winner_idx is not None:
        w = sess["players"][winner_idx]
        got, note = award(state, w, GAMES[kind][3],
                          rule_break=ctx["rule_break"] and w["uid"] == ctx["uid"])
        lines.append(L(ctx, f"🏆 {w['name']} 获胜！奖励{got}金币{note}",
                       f"🏆 {w['name']} の勝ち！{got}コイン{note}"))
    drop_sess(state, sess)
    return "\n".join(lines)

# ------------------------------------------------------------------ 棋盘渲染
def render_grid(sess, rows, cols, cell_fn, title=""):
    """rows/cols 计数，cell_fn(r,c)->单字/emoji。返回 (文本, image_path|None)。"""
    head = "　" + "".join(chr(0xFF21 + c) if c < 26 else "?" for c in range(cols))
    lines = [head]
    for r in range(rows):
        lines.append(f"{r+1:>2} " + "".join(cell_fn(r, c) for c in range(cols)))
    text = "\n".join(lines)
    img = None
    try:
        from PIL import Image, ImageDraw, ImageFont
        cell, pad = 44, 34
        W, H = pad + cols * cell + 8, pad + rows * cell + (30 if title else 8)
        im = Image.new("RGB", (W, H), (250, 246, 235))
        d = ImageDraw.Draw(im)
        font = None
        for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
            if os.path.exists(p):
                try: font = ImageFont.truetype(p, 20); break
                except Exception: pass
        for c in range(cols):
            d.text((pad + c * cell + cell // 2 - 6, 6), chr(65 + c), fill=(60, 60, 60), font=font)
        for r in range(rows):
            d.text((6, pad + r * cell + cell // 2 - 10), str(r + 1), fill=(60, 60, 60), font=font)
            for c in range(cols):
                x, y = pad + c * cell, pad + r * cell
                d.rectangle([x, y, x + cell - 2, y + cell - 2], fill=(238, 228, 200), outline=(180, 160, 120))
                s = cell_fn(r, c).strip()
                if s and s not in ("・", "·", "⬜", "⬛"):
                    col = (20, 20, 20) if s in ("●", "⚫", "♟", "X", "✕") else (190, 40, 40) if s in ("○", "⚪", "O", "◯") else (40, 40, 90)
                    d.text((x + cell // 2 - 11, y + cell // 2 - 13), s, fill=col, font=font)
        if title:
            d.text((pad, H - 26), title[:40], fill=(60, 60, 60), font=font)
        os.makedirs(IMG_DIR, exist_ok=True)
        h = hashlib.sha256(f"{sess['id']}|{sess['moves']}|{time.time()}".encode()).hexdigest()[:10]
        img = os.path.join(IMG_DIR, f"{sess['kind']}_{h}.png")
        im.save(img)
    except Exception:
        img = None
    return text, img

def board_result(text, img):
    return ok(text, image_path=img) if img else ok(text)

def parse_coord(s, rows, cols):
    """A1 / a1 / 1,1(行,列) -> (r,c) 或 None。"""
    s = (s or "").strip().upper()
    m = re.fullmatch(r"([A-Z])\s*(\d{1,2})", s)
    if m:
        c, r = ord(m.group(1)) - 65, int(m.group(2)) - 1
    else:
        m = re.fullmatch(r"(\d{1,2})\s*[,， ]\s*(\d{1,2})", s)
        if not m:
            return None
        r, c = int(m.group(1)) - 1, int(m.group(2)) - 1
    return (r, c) if 0 <= r < rows and 0 <= c < cols else None

def coord_name(r, c):
    return f"{chr(65+c)}{r+1}"

# 动作词归一（中/日/英）
ACTION_WORDS = {
    "约局": "challenge", "挑战": "challenge", "対局": "challenge", "challenge": "challenge",
    "开局": "open", "开": "open", "開始": "start", "开始": "start", "start": "start",
    "接受": "accept", "受ける": "accept", "accept": "accept",
    "加入": "join", "参加": "join", "join": "join",
    "拒绝": "decline", "退出": "leave", "leave": "leave",
    "认输": "resign", "投降": "resign", "resign": "resign",
    "状态": "status", "棋盘": "status", "状態": "status", "status": "status", "board": "status",
    "规则": "rules", "帮助": "rules", "ルール": "rules", "help": "rules",
    "结束": "end", "散了": "end", "終了": "end", "end": "end",
    "落子": "move", "下": "move", "打つ": "move", "move": "move",
    "走": "move", "移动": "move",
    "翻": "flip", "めくる": "flip", "flip": "flip",
    "掷骰子": "dice", "骰子": "dice", "サイコロ": "dice", "dice": "dice", "roll": "dice",
    "停一手": "pass", "pass": "pass", "パス": "pass",
    "数目": "count", "数子": "count",
    "投票": "vote", "结算投票": "tally", "结算": "tally", "推进": "advance",
    "夜": "night", "开枪": "shoot", "枪": "shoot",
    "平衡": "balanced", "混沌": "chaos",
}

def split_action(arg):
    """-> (action|None, rest)。无动作词时 action=None，rest=原文。"""
    arg = (arg or "").strip()
    if not arg:
        return None, ""
    parts = arg.split(None, 1)
    head = parts[0].lower() if re.fullmatch(r"[A-Za-z]+", parts[0]) else parts[0]
    if head in ACTION_WORDS:
        return ACTION_WORDS[head], (parts[1].strip() if len(parts) > 1 else "")
    # 「落子H8」「投票3」连写
    for w in sorted(ACTION_WORDS, key=len, reverse=True):
        if arg.startswith(w) and len(arg) > len(w) and not arg[len(w)].isspace():
            return ACTION_WORDS[w], arg[len(w):].strip()
    return None, arg

# ------------------------------------------------------------------ 双人棋通用流程
# 每种棋提供 spec: init(sess), view(ctx,sess)->(text,img), move(state,ctx,sess,rest)
#   move 返回 str 文案（已含棋盘）或 (text,img) 或 err dict；终局时自行 finish_2p。
SPECS = {}

def spec(kind):
    def deco(fn):
        SPECS[kind] = fn()
        return fn
    return deco

def turn_name(sess):
    return sess["players"][sess["turn"]]["name"]

def status_text(ctx, sess):
    sp = SPECS[sess["kind"]]
    head = L(ctx, f"♟️ {gname(ctx, sess['kind'])}：{sess['players'][0]['name']} vs "
                  f"{sess['players'][1]['name'] if len(sess['players'])>1 else '？'}，"
                  f"轮到 {turn_name(sess)}（步时{GAMES[sess['kind']][2]}秒）",
             f"♟️ {gname(ctx, sess['kind'])}：{turn_name(sess)} の番です")
    body, img = sp["view"](ctx, sess)
    return head + "\n" + body, img

def check_timeout(state, ctx, sess):
    """超时结算。返回文案或 None。pending 过期直接清。"""
    if time.time() <= sess.get("deadline", 0):
        return None
    kind = sess["kind"]
    if sess["phase"] in ("pending", "lobby"):
        drop_sess(state, sess)
        return L(ctx, f"⌛ {gname(ctx, kind)}的约局/大厅超时没人齐，已取消。再约一次吧。",
                 "⌛ 対局の招待がタイムアウトしました。")
    if kind == "werewolf":
        return None  # 狼人杀阶段超时由其推进逻辑处理
    if kind == "memory" and len(sess["players"]) == 1:
        drop_sess(state, sess)
        return L(ctx, "⌛ 记忆翻牌超时，这局结束了。再来 /记忆翻牌 开局。",
                 "⌛ タイムアウトで終了しました。")
    if kind == "ludo":
        loser = sess["players"][sess["turn"]]
        sess["extra"]["timeouts"] = sess["extra"].get("timeouts", {})
        sess["extra"]["timeouts"][loser["uid"]] = sess["extra"]["timeouts"].get(loser["uid"], 0) + 1
        sess["extra"].pop("dice", None)
        sess["turn"] = (sess["turn"] + 1) % len(sess["players"])
        touch(sess, kind)
        return L(ctx, f"⌛ {loser['name']} 超时没掷骰子，跳过一回合。轮到 {turn_name(sess)}。",
                 f"⌛ {loser['name']} はタイムアウト、次は {turn_name(sess)} です。")
    loser_idx = sess["turn"]
    body, img = SPECS[kind]["view"](ctx, sess)
    text = finish_2p(state, ctx, sess, 1 - loser_idx,
                     L(ctx, f"⌛ {sess['players'][loser_idx]['name']} 超过步时{GAMES[kind][2]}秒没落子，判负。",
                       f"⌛ {sess['players'][loser_idx]['name']} は持ち時間切れで負けです。"))
    return (text + "\n" + body, img)

def cmd_two_player(state, ctx, kind, arg):
    action, rest = split_action(arg)
    name = gname(ctx, kind)
    if action == "rules" or (action is None and rest in ("", "？", "?")):
        sess = find_sess(state, ctx, kind)
        if sess and sess["phase"] == "active" and action is None and not rest:
            t = check_timeout(state, ctx, sess)
            if t:
                return board_result(*t) if isinstance(t, tuple) else ok(t)
            return board_result(*status_text(ctx, sess))
        return ok(f"♟️ {RULES[kind]}\n" + L(ctx, f"现在没局：/{GAMES[kind][0]} 约局 @人 开一局。",
                                            "現在対局はありません。"))
    sess = find_sess(state, ctx, kind)
    if action in ("challenge", "open"):
        if sess and player_of(sess, ctx["uid"]) and sess["phase"] in ("pending", "active"):
            return ok(L(ctx, f"你已经有一局{name}在进行/待接受了，先打完或 /{GAMES[kind][0]} 认输。",
                        "すでに進行中の対局があります。"))
        bad = check_create_limits(state, ctx, kind)
        if bad:
            return ok(bad)
        sess = new_sess(state, ctx, kind, "pending")
        opp = target_mention(ctx)
        if opp and opp["uid"] != ctx["uid"]:
            sess["extra"]["opponent"] = opp
            return ok(L(ctx, f"♟️ {ctx['name']} 约 {opp['name']} 来一局{name}！{opp['name']} 发 /{GAMES[kind][0]} 接受 开打（5分钟内有效）。",
                        f"♟️ {ctx['name']} が {opp['name']} に対局を申し込みました。受ける場合は「/{GAMES[kind][0]} 接受」。"))
        return ok(L(ctx, f"♟️ {ctx['name']} 开了{name}约局，谁来应战？发 /{GAMES[kind][0]} 接受（5分钟内有效）。",
                    f"♟️ {ctx['name']} が{name}の対局を募集しています。"))
    if action in ("accept", "join", "start"):
        if not sess or sess["phase"] != "pending":
            return ok(L(ctx, f"现在没有待接受的{name}约局。/{GAMES[kind][0]} 约局 @人 先约一局。",
                        "受付中の対局はありません。"))
        t = check_timeout(state, ctx, sess)
        if t:
            return ok(t if isinstance(t, str) else t[0])
        if sess["host"] == ctx["uid"]:
            return ok(L(ctx, "自己约的局不能自己接受，等别人来应战。", "自分の募集は受けられません。"))
        opp = sess["extra"].get("opponent")
        if opp and opp["uid"] != ctx["uid"] and not ctx["rule_break"]:
            return ok(L(ctx, f"这局是约 {opp['name']} 的，你先别截胡。", "この対局は指名されています。"))
        sess["players"].append({"uid": ctx["uid"], "name": ctx["name"], "raw_id": ctx.get("raw_id")})
        sess["phase"] = "active"; sess["turn"] = 0; sess["moves"] = 0
        SPECS[kind]["init"](sess)
        touch(sess, kind)
        head = L(ctx, f"♟️ {name}开局！{sess['players'][0]['name']}（先手） vs {ctx['name']}（后手），"
                      f"轮到 {turn_name(sess)}。步时{GAMES[kind][2]}秒，认输发 /{GAMES[kind][0]} 认输。",
                 f"♟️ {name}開始！{turn_name(sess)} の番です。")
        body, img = SPECS[kind]["view"](ctx, sess)
        return board_result(head + "\n" + body, img)
    if not sess:
        return ok(L(ctx, f"现在没有{name}局。/{GAMES[kind][0]} 约局 @人 约一局，或 /{GAMES[kind][0]} 规则 看玩法。",
                    "現在対局はありません。"))
    if action in ("decline", "leave"):
        if sess["phase"] == "pending" and (sess["host"] == ctx["uid"] or
           (sess["extra"].get("opponent") or {}).get("uid") == ctx["uid"] or ctx["rule_break"]):
            drop_sess(state, sess)
            return ok(L(ctx, f"{name}约局已取消。", "対局の募集を取り消しました。"))
        return ok(L(ctx, "进行中的局不能直接退出，想结束发认输。", "進行中の対局は投降で終了してください。"))
    if action == "end":
        if sess["host"] == ctx["uid"] or ctx["rule_break"]:
            drop_sess(state, sess)
            return ok(L(ctx, f"{name}这局已结束（不计胜负）。", "対局を終了しました。"))
        return ok(L(ctx, "只有开局的人能直接结束这局；对局中可以认输。", "主催者だけが終了できます。"))
    t = check_timeout(state, ctx, sess)
    if t:
        return board_result(*t) if isinstance(t, tuple) else ok(t)
    if sess["phase"] != "active":
        return ok(L(ctx, f"{name}还在等接受：/{GAMES[kind][0]} 接受 开打。",
                    "対局はまだ開始していません。"))
    if action == "status":
        return board_result(*status_text(ctx, sess))
    if action == "resign":
        me = player_of(sess, ctx["uid"])
        if not me:
            return ok(L(ctx, "你不在这局里，不能替别人认输。", "この対局の参加者ではありません。"))
        idx = sess["players"].index(me)
        if len(sess["players"]) == 1:
            drop_sess(state, sess)
            return ok(L(ctx, f"{name}这局已放弃。", "対局を終了しました。"))
        body, img = SPECS[kind]["view"](ctx, sess)
        text = finish_2p(state, ctx, sess, 1 - idx,
                         L(ctx, f"🏳️ {ctx['name']} 认输。", f"🏳️ {ctx['name']} が投降しました。"))
        return board_result(text + "\n" + body, img)
    # 落子：action=move/pass/count 或直接坐标
    move_arg = rest if action in ("move", "pass", "count", "flip") else arg.strip()
    if action in ("pass", "count"):
        move_arg = action  # 围棋专用标记
    me = player_of(sess, ctx["uid"])
    if not me:
        return ok(L(ctx, f"你不在这局{name}里，看棋可以发 /{GAMES[kind][0]} 状态。",
                    "この対局の参加者ではありません。"))
    if action != "count" and sess["players"][sess["turn"]]["uid"] != ctx["uid"] and not ctx["rule_break"]:
        return ok(L(ctx, f"还没轮到你，现在轮到 {turn_name(sess)}。",
                    f"まだあなたの番ではありません（{turn_name(sess)} の番）。"))
    return SPECS[kind]["move"](state, ctx, sess, move_arg)

def after_move(state, ctx, sess, note=""):
    sess["moves"] += 1
    touch(sess, sess["kind"])
    head = (note + "\n" if note else "") + L(ctx, f"轮到 {turn_name(sess)}。",
                                             f"{turn_name(sess)} の番です。")
    body, img = SPECS[sess["kind"]]["view"](ctx, sess)
    return board_result(head + "\n" + body, img)

def win_line(board, rows, cols, r, c, val, need):
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        n = 1
        for s in (1, -1):
            rr, cc = r + dr * s, c + dc * s
            while 0 <= rr < rows and 0 <= cc < cols and board[rr][cc] == val:
                n += 1; rr += dr * s; cc += dc * s
        if n >= need:
            return True
    return False

# ------------------------------------------------------------------ 五子棋/井字棋
def make_line_game(kind, size, need, marks):
    def init(sess):
        sess["board"] = [[0] * size for _ in range(size)]
    def view(ctx, sess):
        return render_grid(sess, size, size,
                           lambda r, c: marks[sess["board"][r][c]], title=gname(ctx, kind))
    def move(state, ctx, sess, arg):
        pos = parse_coord(arg, size, size)
        if not pos:
            return err(L(ctx, f"坐标不对，比如 /{GAMES[kind][0]} 落子 {coord_name(size//2, size//2)}（字母列+数字行）。",
                         "座標が正しくありません。例：H8"))
        r, c = pos
        if sess["board"][r][c]:
            return ok(L(ctx, f"{coord_name(r,c)} 已经有子了，换个位置。", "その場所にはすでに石があります。"))
        val = sess["turn"] + 1
        sess["board"][r][c] = val
        sess["moves"] += 1
        if win_line(sess["board"], size, size, r, c, val, need):
            body, img = view(ctx, sess)
            text = finish_2p(state, ctx, sess, sess["turn"],
                             L(ctx, f"🎉 {ctx['name']} 落 {coord_name(r,c)} 连成{need}子！",
                               f"🎉 {ctx['name']} が{need}つ並べました！"))
            return board_result(text + "\n" + body, img)
        if all(v for row in sess["board"] for v in row):
            body, img = view(ctx, sess)
            text = finish_2p(state, ctx, sess, None, L(ctx, "棋盘下满，和棋。", "引き分けです。"))
            return board_result(text + "\n" + body, img)
        sess["turn"] = 1 - sess["turn"]
        return after_move(state, ctx, sess,
                          L(ctx, f"{ctx['name']} 落 {coord_name(r,c)}。", f"{ctx['name']}：{coord_name(r,c)}"))
    return {"init": init, "view": view, "move": move}

SPECS["gomoku"] = make_line_game("gomoku", 15, 5, ["・", "●", "○"])
SPECS["tictactoe"] = make_line_game("tictactoe", 3, 3, ["・", "✕", "◯"])

# ------------------------------------------------------------------ 黑白棋
def reversi_flips(board, r, c, val):
    if board[r][c]:
        return []
    out = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if not dr and not dc:
                continue
            line, rr, cc = [], r + dr, c + dc
            while 0 <= rr < 8 and 0 <= cc < 8 and board[rr][cc] == 3 - val:
                line.append((rr, cc)); rr += dr; cc += dc
            if line and 0 <= rr < 8 and 0 <= cc < 8 and board[rr][cc] == val:
                out += line
    return out

def reversi_moves(board, val):
    return [(r, c) for r in range(8) for c in range(8) if reversi_flips(board, r, c, val)]

@spec("reversi")
def _reversi():
    def init(sess):
        b = [[0] * 8 for _ in range(8)]
        b[3][3] = b[4][4] = 2; b[3][4] = b[4][3] = 1
        sess["board"] = b
    def view(ctx, sess):
        cnt = [sum(row.count(v) for row in sess["board"]) for v in (1, 2)]
        text, img = render_grid(sess, 8, 8, lambda r, c: ["・", "●", "○"][sess["board"][r][c]],
                                title="黑白棋")
        return text + f"\n●{cnt[0]} : ○{cnt[1]}", img
    def move(state, ctx, sess, arg):
        pos = parse_coord(arg, 8, 8)
        if not pos:
            return err("坐标不对，比如 /黑白棋 落子 D3。")
        r, c = pos
        val = sess["turn"] + 1
        flips = reversi_flips(sess["board"], r, c, val)
        if not flips:
            return ok(L(ctx, f"{coord_name(r,c)} 不能落（夹不住对方子或已有子）。可落："
                        + "、".join(coord_name(*p) for p in reversi_moves(sess["board"], val)[:12]),
                        "そこには置けません。"))
        sess["board"][r][c] = val
        for rr, cc in flips:
            sess["board"][rr][cc] = val
        sess["moves"] += 1
        nxt = 1 - sess["turn"]
        if reversi_moves(sess["board"], nxt + 1):
            sess["turn"] = nxt
            return after_move(state, ctx, sess, f"{ctx['name']} 落 {coord_name(r,c)}，翻了{len(flips)}子。")
        if reversi_moves(sess["board"], val):
            return after_move(state, ctx, sess,
                              f"{ctx['name']} 落 {coord_name(r,c)} 翻{len(flips)}子，对方无处可落，跳过一回合，还是你。")
        cnt = [sum(row.count(v) for row in sess["board"]) for v in (1, 2)]
        body, img = view(ctx, sess)
        winner = None if cnt[0] == cnt[1] else (0 if cnt[0] > cnt[1] else 1)
        text = finish_2p(state, ctx, sess, winner,
                         f"🏁 黑白棋终局：●{cnt[0]} : ○{cnt[1]}" + ("，和棋。" if winner is None else "。"))
        return board_result(text + "\n" + body, img)
    return {"init": init, "view": view, "move": move}

# ------------------------------------------------------------------ 四子棋
@spec("connect4")
def _connect4():
    def init(sess):
        sess["board"] = [[0] * 7 for _ in range(6)]
    def view(ctx, sess):
        return render_grid(sess, 6, 7, lambda r, c: ["・", "●", "○"][sess["board"][r][c]],
                           title="四子棋 列1-7")
    def move(state, ctx, sess, arg):
        m = re.search(r"[1-7A-Ga-g]", arg or "")
        if not m:
            return err("写列号，比如 /四子棋 落子 4（1-7）。")
        ch = m.group(0).upper()
        c = int(ch) - 1 if ch.isdigit() else ord(ch) - 65
        r = next((rr for rr in range(5, -1, -1) if not sess["board"][rr][c]), None)
        if r is None:
            return ok(f"第{c+1}列满了，换一列。")
        val = sess["turn"] + 1
        sess["board"][r][c] = val
        sess["moves"] += 1
        if win_line(sess["board"], 6, 7, r, c, val, 4):
            body, img = view(ctx, sess)
            text = finish_2p(state, ctx, sess, sess["turn"], f"🎉 {ctx['name']} 第{c+1}列连成四子！")
            return board_result(text + "\n" + body, img)
        if all(v for row in sess["board"] for v in row):
            body, img = view(ctx, sess)
            return board_result(finish_2p(state, ctx, sess, None, "棋盘满了，和棋。") + "\n" + body, img)
        sess["turn"] = 1 - sess["turn"]
        return after_move(state, ctx, sess, f"{ctx['name']} 落第{c+1}列。")
    return {"init": init, "view": view, "move": move}

# ------------------------------------------------------------------ 围棋（9路简化）
def go_group(board, r, c):
    val, stack, seen, libs = board[r][c], [(r, c)], set(), set()
    while stack:
        x, y = stack.pop()
        if (x, y) in seen:
            continue
        seen.add((x, y))
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            rr, cc = x + dr, y + dc
            if 0 <= rr < 9 and 0 <= cc < 9:
                if board[rr][cc] == 0:
                    libs.add((rr, cc))
                elif board[rr][cc] == val and (rr, cc) not in seen:
                    stack.append((rr, cc))
    return seen, libs

def go_try(board, r, c, val, prev_hash):
    """返回 (新盘, 提子数) 或 (None, 原因)。"""
    if board[r][c]:
        return None, "已有子"
    b = [row[:] for row in board]
    b[r][c] = val
    captured = 0
    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        rr, cc = r + dr, c + dc
        if 0 <= rr < 9 and 0 <= cc < 9 and b[rr][cc] == 3 - val:
            grp, libs = go_group(b, rr, cc)
            if not libs:
                captured += len(grp)
                for x, y in grp:
                    b[x][y] = 0
    _grp, libs = go_group(b, r, c)
    if not libs:
        return None, "禁着点（自杀）"
    h = hashlib.sha256(json.dumps(b).encode()).hexdigest()
    if h == prev_hash:
        return None, "劫争禁着（不能立即回提）"
    return b, captured

def go_score(board):
    """简化数目：活子 + 单色围空。返回 (黑, 白含贴目)。"""
    score = [0, 0]
    seen = set()
    for r in range(9):
        for c in range(9):
            v = board[r][c]
            if v:
                score[v - 1] += 1
            elif (r, c) not in seen:
                stack, region, borders = [(r, c)], set(), set()
                while stack:
                    x, y = stack.pop()
                    if (x, y) in region:
                        continue
                    region.add((x, y))
                    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        rr, cc = x + dr, y + dc
                        if 0 <= rr < 9 and 0 <= cc < 9:
                            if board[rr][cc] == 0:
                                stack.append((rr, cc))
                            else:
                                borders.add(board[rr][cc])
                seen |= region
                if len(borders) == 1:
                    score[borders.pop() - 1] += len(region)
    return score[0], score[1] + 6.5

@spec("go")
def _go():
    def init(sess):
        sess["board"] = [[0] * 9 for _ in range(9)]
        sess["extra"].update({"passes": 0, "prev_hash": "", "captured": [0, 0], "count_offer": None})
    def view(ctx, sess):
        cap = sess["extra"].get("captured", [0, 0])
        text, img = render_grid(sess, 9, 9, lambda r, c: ["・", "●", "○"][sess["board"][r][c]],
                                title="围棋9路")
        return text + f"\n提子 ●{cap[0]} ○{cap[1]}（黑先，白贴6.5目）", img
    def settle(state, ctx, sess, why):
        black, white = go_score(sess["board"])
        body, img = view(ctx, sess)
        winner = 0 if black > white else 1
        text = finish_2p(state, ctx, sess, winner,
                         f"🏁 {why}简化数目（活子+围空，死子未自动清理）：黑{black}目 : 白{white}目（含贴6.5）。")
        return board_result(text + "\n" + body, img)
    def move(state, ctx, sess, arg):
        if arg == "pass":
            sess["extra"]["passes"] = sess["extra"].get("passes", 0) + 1
            sess["moves"] += 1
            if sess["extra"]["passes"] >= 2:
                return settle(state, ctx, sess, "双方连续停一手。")
            sess["turn"] = 1 - sess["turn"]
            return after_move(state, ctx, sess, f"{ctx['name']} 停一手。")
        if arg == "count":
            offer = sess["extra"].get("count_offer")
            if offer and offer != ctx["uid"]:
                return settle(state, ctx, sess, "双方同意数目。")
            sess["extra"]["count_offer"] = ctx["uid"]
            return ok("你提出数目，对方也发 /围棋 数目 就按简化规则结算（死子不自动清理，先提净再数目）；不同意就继续下。")
        pos = parse_coord(arg, 9, 9)
        if not pos:
            return err("坐标不对，比如 /围棋 落子 E5；停一手发 /围棋 停一手。")
        r, c = pos
        val = sess["turn"] + 1
        newb, info = go_try(sess["board"], r, c, val, sess["extra"].get("prev_hash", ""))
        if newb is None:
            return ok(L(ctx, f"{coord_name(r,c)} 不能落：{info}。", f"{coord_name(r,c)} には打てません。"))
        sess["extra"]["prev_hash"] = hashlib.sha256(json.dumps(sess["board"]).encode()).hexdigest()
        sess["board"] = newb
        sess["extra"]["captured"][sess["turn"]] += info
        sess["extra"]["passes"] = 0
        sess["extra"]["count_offer"] = None
        sess["moves"] += 1
        sess["turn"] = 1 - sess["turn"]
        return after_move(state, ctx, sess,
                          f"{ctx['name']} 落 {coord_name(r,c)}" + (f"，提{info}子！" if info else "。"))
    return {"init": init, "view": view, "move": move}

# ------------------------------------------------------------------ 国际象棋
CHESS_GLYPH = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙",
               "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}
def chess_init_board():
    return [list("rnbqkbnr"), list("pppppppp")] + [["."] * 8 for _ in range(4)] + \
           [list("PPPPPPPP"), list("RNBQKBNR")]

def chess_sq(s):
    return (8 - int(s[1]), ord(s[0]) - 97) if re.fullmatch(r"[a-h][1-8]", s or "") else None

def chess_name(r, c):
    return f"{chr(97+c)}{8-r}"

def chess_attacked(b, r, c, by_white):
    pawn = "P" if by_white else "p"
    dr = 1 if by_white else -1  # 攻击方兵在目标的 dr 方向（白兵向上=r减小，故兵在 r+1）
    for dc in (-1, 1):
        rr, cc = r + dr, c + dc
        if 0 <= rr < 8 and 0 <= cc < 8 and b[rr][cc] == pawn:
            return True
    for dr, dc in ((1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)):
        rr, cc = r + dr, c + dc
        if 0 <= rr < 8 and 0 <= cc < 8 and b[rr][cc] == ("N" if by_white else "n"):
            return True
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if not dr and not dc:
                continue
            rr, cc = r + dr, c + dc
            if 0 <= rr < 8 and 0 <= cc < 8 and b[rr][cc] == ("K" if by_white else "k"):
                return True
    dirs = [((0, 1), "RQ"), ((0, -1), "RQ"), ((1, 0), "RQ"), ((-1, 0), "RQ"),
            ((1, 1), "BQ"), ((1, -1), "BQ"), ((-1, 1), "BQ"), ((-1, -1), "BQ")]
    for (dr, dc), kinds in dirs:
        rr, cc = r + dr, c + dc
        while 0 <= rr < 8 and 0 <= cc < 8:
            p = b[rr][cc]
            if p != ".":
                if p.isupper() == by_white and p.upper() in kinds:
                    return True
                break
            rr += dr; cc += dc
    return False

def chess_pseudo(b, r, c, ep):
    """伪合法着法 [(r2,c2,promo|None,flag)] flag: castleK/Q, ep, double。"""
    p = b[r][c]
    white = p.isupper()
    out = []
    def add(r2, c2, promo=None, flag=None):
        if 0 <= r2 < 8 and 0 <= c2 < 8:
            t = b[r2][c2]
            if t == "." or t.isupper() != white:
                out.append((r2, c2, promo, flag))
    k = p.upper()
    if k == "P":
        dr = -1 if white else 1
        start, last = (6, 0) if white else (1, 7)
        if 0 <= r + dr < 8 and b[r + dr][c] == ".":
            if r + dr == last:
                for pr in "QRBN":
                    add(r + dr, c, pr if white else pr.lower())
            else:
                add(r + dr, c)
                if r == start and b[r + 2 * dr][c] == ".":
                    add(r + 2 * dr, c, None, "double")
        for dc in (-1, 1):
            rr, cc = r + dr, c + dc
            if 0 <= rr < 8 and 0 <= cc < 8:
                if b[rr][cc] != "." and b[rr][cc].isupper() != white:
                    if rr == last:
                        for pr in "QRBN":
                            add(rr, cc, pr if white else pr.lower())
                    else:
                        add(rr, cc)
                elif ep and [rr, cc] == list(ep):
                    out.append((rr, cc, None, "ep"))
    elif k == "N":
        for dr, dc in ((1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)):
            add(r + dr, c + dc)
    elif k == "K":
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr or dc:
                    add(r + dr, c + dc)
    else:
        dirs = []
        if k in "RQ": dirs += [(0, 1), (0, -1), (1, 0), (-1, 0)]
        if k in "BQ": dirs += [(1, 1), (1, -1), (-1, 1), (-1, -1)]
        for dr, dc in dirs:
            rr, cc = r + dr, c + dc
            while 0 <= rr < 8 and 0 <= cc < 8:
                if b[rr][cc] == ".":
                    out.append((rr, cc, None, None))
                else:
                    if b[rr][cc].isupper() != white:
                        out.append((rr, cc, None, None))
                    break
                rr += dr; cc += dc
    return out

def chess_apply(b, r, c, mv):
    r2, c2, promo, flag = mv
    nb = [row[:] for row in b]
    p = nb[r][c]
    nb[r][c] = "."
    if flag == "ep":
        nb[r][c2] = "."
    nb[r2][c2] = promo or p
    if flag in ("castleK", "castleQ"):
        rf, rt = (7, 5) if flag == "castleK" else (0, 3)
        nb[r][rt] = nb[r][rf]; nb[r][rf] = "."
    return nb

def chess_legal(sess_like, white):
    b, ep, castling = sess_like["board"], sess_like["extra"].get("ep"), sess_like["extra"].get("castling", "")
    out = []
    for r in range(8):
        for c in range(8):
            p = b[r][c]
            if p == "." or p.isupper() != white:
                continue
            for mv in chess_pseudo(b, r, c, ep):
                nb = chess_apply(b, r, c, mv)
                kr, kc = next((x, y) for x in range(8) for y in range(8)
                              if nb[x][y] == ("K" if white else "k"))
                if not chess_attacked(nb, kr, kc, not white):
                    out.append(((r, c), mv))
    # 王车易位
    home = 7 if white else 0
    king = "K" if white else "k"
    if b[home][4] == king and not chess_attacked(b, home, 4, not white):
        for side, cols, rook_c, dest in (("K", (5, 6), 7, 6), ("Q", (3, 2, 1), 0, 2)):
            right = side if white else side.lower()
            if right in castling and b[home][rook_c] == ("R" if white else "r") and \
               all(b[home][cc] == "." for cc in cols) and \
               not chess_attacked(b, home, 5 if side == "K" else 3, not white) and \
               not chess_attacked(b, home, dest, not white):
                out.append(((home, 4), (home, dest, None, "castle" + side)))
    return out

def chess_in_check(b, white):
    kr, kc = next((x, y) for x in range(8) for y in range(8) if b[x][y] == ("K" if white else "k"))
    return chess_attacked(b, kr, kc, not white)

@spec("chess")
def _chess():
    def init(sess):
        sess["board"] = chess_init_board()
        sess["extra"].update({"castling": "KQkq", "ep": None, "halfmove": 0, "pos": {}})
    def view(ctx, sess):
        lines = ["　ａｂｃｄｅｆｇｈ"]
        for r in range(8):
            lines.append(f"{8-r} " + "".join(CHESS_GLYPH.get(p, "・") for p in sess["board"][r]))
        text, img = render_grid(sess, 8, 8,
                                lambda r, c: CHESS_GLYPH.get(sess["board"][r][c], "・"),
                                title="国际象棋 白先")
        return "\n".join(lines) + "\n（白♔先行，坐标如 e2e4）", img
    def move(state, ctx, sess, arg):
        s = re.sub(r"[\s\-xX:]", "", (arg or "").lower())
        castle_map = {"0-0": None, "oo": "castleK", "ooo": "castleQ", "0-0-0": "castleQ"}
        white = sess["turn"] == 0
        legal = chess_legal(sess, white)
        chosen = None
        if s in ("oo", "ooo"):
            chosen = next((x for x in legal if x[1][3] == castle_map[s]), None)
        else:
            m = re.fullmatch(r"([a-h][1-8])([a-h][1-8])([qrbn])?", s)
            if not m:
                return err("走法写坐标，比如 /国际象棋 走 e2e4；王车易位 oo / ooo；升变 e7e8q。")
            src, dst = chess_sq(m.group(1)), chess_sq(m.group(2))
            promo_want = m.group(3)
            cands = [x for x in legal if x[0] == src and (x[1][0], x[1][1]) == dst]
            if promo_want:
                cands = [x for x in cands if (x[1][2] or "").lower() == promo_want]
            elif len(cands) > 1:  # 升变未指定默认后
                cands = [x for x in cands if (x[1][2] or "").lower() == "q"] or cands[:1]
            chosen = cands[0] if cands else None
        if not chosen:
            return ok(L(ctx, f"「{arg}」不是合法走法（棋子走法/被将军/送王都不行）。",
                        "その手は合法ではありません。"))
        (r, c), mv = chosen
        r2, c2, promo, flag = mv
        captured = sess["board"][r2][c2] != "." or flag == "ep"
        piece = sess["board"][r][c]
        sess["board"] = chess_apply(sess["board"], r, c, mv)
        cast = sess["extra"].get("castling", "")
        if piece == "K": cast = cast.replace("K", "").replace("Q", "")
        if piece == "k": cast = cast.replace("k", "").replace("q", "")
        for sq, right in (((7, 0), "Q"), ((7, 7), "K"), ((0, 0), "q"), ((0, 7), "k")):
            if (r, c) == sq or (r2, c2) == sq:
                cast = cast.replace(right, "")
        sess["extra"]["castling"] = cast
        sess["extra"]["ep"] = [ (r + r2) // 2, c ] if flag == "double" else None
        sess["extra"]["halfmove"] = 0 if captured or piece.upper() == "P" else sess["extra"].get("halfmove", 0) + 1
        sess["moves"] += 1
        sess["turn"] = 1 - sess["turn"]
        nxt_white = sess["turn"] == 0
        nxt_legal = chess_legal(sess, nxt_white)
        check = chess_in_check(sess["board"], nxt_white)
        desc = f"{ctx['name']} 走 {chess_name(r,c)}{chess_name(r2,c2)}" + \
               (f" 升变为{CHESS_GLYPH.get(promo,'')}" if promo else "") + \
               (" 王车易位" if flag and flag.startswith("castle") else "") + \
               (" 吃过路兵" if flag == "ep" else "")
        if not nxt_legal:
            body, img = view(ctx, sess)
            if check:
                text = finish_2p(state, ctx, sess, 1 - sess["turn"],
                                 f"♟️ {desc}，将死！")
            else:
                text = finish_2p(state, ctx, sess, None, f"♟️ {desc}，逼和（无合法步且未被将军），和棋。")
            return board_result(text + "\n" + body, img)
        pos_key = json.dumps(sess["board"]) + str(sess["turn"]) + sess["extra"]["castling"]
        pos = sess["extra"].setdefault("pos", {})
        pos[pos_key] = pos.get(pos_key, 0) + 1
        pieces = [p for row in sess["board"] for p in row if p != "."]
        if sess["extra"]["halfmove"] >= 100 or pos[pos_key] >= 3 or \
           (len(pieces) == 2) or (len(pieces) == 3 and any(p.upper() in "BN" for p in pieces)):
            body, img = view(ctx, sess)
            why = "50步无吃子无进兵" if sess["extra"]["halfmove"] >= 100 else \
                  "三次重复局面" if pos[pos_key] >= 3 else "子力不足将死"
            return board_result(finish_2p(state, ctx, sess, None,
                                          f"♟️ {desc}，{why}，判和。") + "\n" + body, img)
        return after_move(state, ctx, sess, desc + ("，将军！" if check else "。"))
    return {"init": init, "view": view, "move": move}

# ------------------------------------------------------------------ 记忆翻牌
MEMORY_FACES = ["🍎", "🍐", "🍇", "🍓", "🍑", "🍍", "🥝", "🍒"]

def memory_init(sess):
    faces = MEMORY_FACES * 2
    random.shuffle(faces)
    sess["board"] = [faces[i * 4:(i + 1) * 4] for i in range(4)]
    sess["extra"].update({"open": [], "scores": [0, 0]})

def memory_view(ctx, sess):
    open_set = {tuple(x) for x in sess["extra"].get("open", [])}
    def cell(r, c):
        v = sess["board"][r][c]
        return "⬜" if v is None else (v if (r, c) in open_set else "🂠")
    text, img = render_grid(sess, 4, 4, cell, title="记忆翻牌")
    sc = sess["extra"].get("scores", [0, 0])
    if len(sess["players"]) > 1:
        text += f"\n配对 {sess['players'][0]['name']} {sc[0]} : {sc[1]} {sess['players'][1]['name']}"
    return text, img

def cmd_memory(state, ctx, arg):
    action, rest = split_action(arg)
    sess = find_sess(state, ctx, "memory")
    if action == "open" and not target_mention(ctx):
        if sess and player_of(sess, ctx["uid"]) and sess["phase"] == "active":
            return board_result(*status_text(ctx, sess)) if len(sess["players"]) > 1 else \
                board_result("🂠 你有一局记忆翻牌在打。\n" + memory_view(ctx, sess)[0], memory_view(ctx, sess)[1])
        bad = check_create_limits(state, ctx, "memory")
        if bad:
            return ok(bad)
        sess = new_sess(state, ctx, "memory", "active")
        memory_init(sess); touch(sess, "memory")
        body, img = memory_view(ctx, sess)
        return board_result(L(ctx, "🂠 记忆翻牌开局（单人）！翻两张配对：/记忆翻牌 翻 A1 B2。",
                               "🂠 神経衰弱開始！例：/记忆翻牌 翻 A1 B2") + "\n" + body, img)
    if action == "flip" or (action is None and re.search(r"[A-Da-d][1-4]", arg or "")):
        if not sess or sess["phase"] != "active":
            return ok("现在没有记忆翻牌局。/记忆翻牌 开局 单人，或 /记忆翻牌 约局 @人 双人。")
        t = check_timeout(state, ctx, sess)
        if t:
            return board_result(*t) if isinstance(t, tuple) else ok(t)
        if not player_of(sess, ctx["uid"]):
            return ok("你不在这局记忆翻牌里。")
        if sess["players"][sess["turn"]]["uid"] != ctx["uid"] and not ctx["rule_break"]:
            return ok(f"还没轮到你，现在轮到 {turn_name(sess)}。")
        coords = re.findall(r"[A-Da-d][1-4]", rest if action == "flip" else arg)
        coords = [parse_coord(c, 4, 4) for c in coords]
        # 支持分两次翻：已翻一张时再翻一张
        prev_open = [tuple(x) for x in sess["extra"].get("open", [])]
        if len(coords) == 1 and len(prev_open) == 1:
            coords = [prev_open[0], coords[0]]
        if len(coords) != 2 or coords[0] == coords[1]:
            if len(coords) == 1:
                r, c = coords[0]
                if sess["board"][r][c] is None:
                    return ok("那张已经配对拿走了。")
                sess["extra"]["open"] = [[r, c]]
                touch(sess, "memory")
                body, img = memory_view(ctx, sess)
                return board_result(f"翻开 {coord_name(r,c)} 是 {sess['board'][r][c]}，再翻一张。\n" + body, img)
            return err("翻两张，比如 /记忆翻牌 翻 A1 B2。")
        (r1, c1), (r2, c2) = coords
        if sess["board"][r1][c1] is None or sess["board"][r2][c2] is None:
            return ok("有张牌已经配对拿走了，换两张。")
        sess["extra"]["open"] = [[r1, c1], [r2, c2]]
        sess["moves"] += 1
        f1, f2 = sess["board"][r1][c1], sess["board"][r2][c2]
        if f1 == f2:
            sess["board"][r1][c1] = sess["board"][r2][c2] = None
            sess["extra"]["scores"][sess["turn"]] += 1
            sess["extra"]["open"] = []
            left = sum(1 for row in sess["board"] for v in row if v)
            body, img = memory_view(ctx, sess)
            if left == 0:
                if len(sess["players"]) == 1:
                    got, note = award(state, sess["players"][0], GAMES["memory"][3],
                                      rule_break=ctx["rule_break"])
                    drop_sess(state, sess)
                    return board_result(f"🎉 全部配对！用了{sess['moves']}次翻牌，奖励{got}金币{note}\n" + body, img)
                sc = sess["extra"]["scores"]
                winner = None if sc[0] == sc[1] else (0 if sc[0] > sc[1] else 1)
                text = finish_2p(state, ctx, sess, winner, f"🏁 记忆翻牌终局，配对 {sc[0]}:{sc[1]}。")
                return board_result(text + "\n" + body, img)
            touch(sess, "memory")
            return board_result(f"✅ {ctx['name']} 翻到一对 {f1}！再翻一次。\n" + body, img)
        body, img = memory_view(ctx, sess)
        sess["extra"]["open"] = []
        if len(sess["players"]) > 1:
            sess["turn"] = 1 - sess["turn"]
        touch(sess, "memory")
        nxt = f"轮到 {turn_name(sess)}。" if len(sess["players"]) > 1 else "记住位置再试。"
        return board_result(f"❌ {coord_name(r1,c1)} 是{f1}，{coord_name(r2,c2)} 是{f2}，没配上。{nxt}\n" + body, img)
    # 约局/接受/认输/状态等走双人流程（需注册 spec）
    return cmd_two_player(state, ctx, "memory", arg)

SPECS["memory"] = {"init": memory_init, "view": memory_view,
                   "move": lambda s, c, sess, a: cmd_memory(s, c, "翻 " + a)}

# ------------------------------------------------------------------ 飞行棋（简化）
LUDO_TRACK = 56

def ludo_view(ctx, sess):
    lines = [L(ctx, "✈️ 飞行棋进度（0=基地，1-55赛道，56=终点，每人2架）：",
               "✈️ 飛行棋の進行状況：")]
    for i, p in enumerate(sess["players"]):
        planes = sess["extra"]["planes"][i]
        marks = "、".join("基地" if v == 0 else "终点🏁" if v >= LUDO_TRACK else f"{v}格" for v in planes)
        bar_len = max(planes) * 20 // LUDO_TRACK
        lines.append(f"{'👉' if i == sess['turn'] and sess['phase'] == 'active' else '　'}"
                     f"{p['name']}：{marks} [{'█' * bar_len}{'░' * (20 - bar_len)}]")
    return "\n".join(lines)

def cmd_ludo(state, ctx, arg):
    action, rest = split_action(arg)
    sess = find_sess(state, ctx, "ludo")
    if action == "rules" or (action is None and not rest):
        if sess and sess["phase"] == "active":
            t = check_timeout(state, ctx, sess)
            if t:
                return ok(t if isinstance(t, str) else t[0])
            return ok(ludo_view(ctx, sess) + f"\n轮到 {turn_name(sess)} 掷骰子。")
        return ok("✈️ " + RULES["ludo"])
    if action in ("open", "challenge"):
        if sess and player_of(sess, ctx["uid"]):
            return ok("你已经有一局飞行棋了。/飞行棋 状态 看进度。")
        bad = check_create_limits(state, ctx, "ludo")
        if bad:
            return ok(bad)
        sess = new_sess(state, ctx, "ludo", "lobby")
        return ok(L(ctx, f"✈️ {ctx['name']} 开了飞行棋大厅（2-4人），/飞行棋 加入 上机，房主 /飞行棋 开始 起飞。",
                    "✈️ 飛行棋のロビーを開きました。"))
    if action in ("join", "accept"):
        if not sess or sess["phase"] != "lobby":
            return ok("现在没有飞行棋大厅。/飞行棋 开局 先开。")
        t = check_timeout(state, ctx, sess)
        if t:
            return ok(t)
        if player_of(sess, ctx["uid"]):
            return ok("你已经在飞机上了，等房主开始。")
        if len(sess["players"]) >= 4:
            return ok("飞行棋满员了（4人）。")
        sess["players"].append({"uid": ctx["uid"], "name": ctx["name"], "raw_id": ctx.get("raw_id")})
        sess["deadline"] = time.time() + PENDING_TTL
        return ok(f"✈️ {ctx['name']} 加入飞行棋（{len(sess['players'])}/4）："
                  + "、".join(p["name"] for p in sess["players"]))
    if action == "start":
        if not sess or sess["phase"] != "lobby":
            return ok("没有待开始的飞行棋大厅。")
        if sess["host"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("只有房主能开始飞行棋。")
        if len(sess["players"]) < 2:
            return ok("至少2个人才能起飞，先喊人 /飞行棋 加入。")
        sess["phase"] = "active"; sess["turn"] = 0
        sess["extra"]["planes"] = [[0, 0] for _ in sess["players"]]
        touch(sess, "ludo")
        return ok(f"✈️ 飞行棋起飞！{turn_name(sess)} 先掷：/飞行棋 掷骰子（掷6起飞）。\n" + ludo_view(ctx, sess))
    if not sess:
        return ok("现在没有飞行棋局。/飞行棋 开局 开大厅。")
    if action == "end":
        if sess["host"] == ctx["uid"] or ctx["rule_break"]:
            drop_sess(state, sess)
            return ok("✈️ 飞行棋这局已结束。")
        return ok("只有房主能结束飞行棋。")
    if action == "leave" and sess["phase"] == "lobby" and player_of(sess, ctx["uid"]):
        sess["players"] = [p for p in sess["players"] if p["uid"] != ctx["uid"]]
        if not sess["players"]:
            drop_sess(state, sess)
        return ok(f"{ctx['name']} 退出飞行棋大厅。")
    t = check_timeout(state, ctx, sess)
    if t:
        return ok(t if isinstance(t, str) else t[0])
    if action == "status":
        return ok(ludo_view(ctx, sess))
    if action == "resign":
        me = player_of(sess, ctx["uid"])
        if not me or sess["phase"] != "active":
            return ok("你不在进行中的飞行棋局里。")
        idx = sess["players"].index(me)
        sess["extra"]["planes"][idx] = [0, 0]
        sess["players"].pop(idx); sess["extra"]["planes"].pop(idx)
        if len(sess["players"]) == 1:
            w = sess["players"][0]
            got, note = award(state, w, GAMES["ludo"][3], rule_break=ctx["rule_break"] and w["uid"] == ctx["uid"])
            drop_sess(state, sess)
            return ok(f"🏳️ {ctx['name']} 认输，{w['name']} 获胜！奖励{got}金币{note}")
        sess["turn"] %= len(sess["players"])
        touch(sess, "ludo")
        return ok(f"🏳️ {ctx['name']} 认输退出。\n" + ludo_view(ctx, sess))
    if action == "dice":
        if sess["phase"] != "active":
            return ok("飞行棋还没开始，房主发 /飞行棋 开始。")
        if sess["players"][sess["turn"]]["uid"] != ctx["uid"] and not ctx["rule_break"]:
            return ok(f"还没轮到你，轮到 {turn_name(sess)} 掷骰子。")
        me_idx = sess["turn"]
        dice = sess["extra"].pop("force_dice", None) or random.randint(1, 6)
        planes = sess["extra"]["planes"][me_idx]
        movable = [i for i, v in enumerate(planes)
                   if v < LUDO_TRACK and (v > 0 or dice == 6)]
        sess["moves"] += 1
        if not movable:
            sess["turn"] = (me_idx + 1) % len(sess["players"])
            touch(sess, "ludo")
            return ok(f"🎲 {ctx['name']} 掷出{dice}，飞机都在基地（要6起飞），跳过。轮到 {turn_name(sess)}。\n"
                      + ludo_view(ctx, sess))
        pick = None
        m = re.search(r"[12]", rest or "")
        if m and int(m.group(0)) - 1 in movable:
            pick = int(m.group(0)) - 1
        elif len(movable) == 1:
            pick = movable[0]
        else:  # 默认动走得最远的那架
            pick = max(movable, key=lambda i: planes[i])
        old = planes[pick]
        new = 1 if old == 0 else old + dice
        if new > LUDO_TRACK:
            new = LUDO_TRACK - (new - LUDO_TRACK)  # 弹回
        planes[pick] = new
        notes = [f"🎲 {ctx['name']} 掷出{dice}，{pick+1}号机 " +
                 ("起飞！" if old == 0 else f"{old}→{new}格" + (" 到终点🏁" if new == LUDO_TRACK else ""))]
        # 吃子：同赛道绝对位置（每人起点错开14格）
        def abs_pos(idx, v):
            return (idx * 14 + v - 1) % 52 if 1 <= v <= 51 else None
        my_abs = abs_pos(me_idx, new)
        ate = False
        if my_abs is not None:
            for i, op in enumerate(sess["extra"]["planes"]):
                if i == me_idx:
                    continue
                for j, v in enumerate(op):
                    if abs_pos(i, v) == my_abs:
                        op[j] = 0; ate = True
                        notes.append(f"💥 踩中 {sess['players'][i]['name']} 的{j+1}号机，打回基地！")
        if all(v >= LUDO_TRACK for v in planes):
            got, note = award(state, sess["players"][me_idx], GAMES["ludo"][3],
                              rule_break=ctx["rule_break"])
            view = ludo_view(ctx, sess)
            drop_sess(state, sess)
            return ok("\n".join(notes) + f"\n🏆 {ctx['name']} 两架全到终点，获胜！奖励{got}金币{note}\n" + view)
        again = dice == 6 or ate or new == LUDO_TRACK
        if not again:
            sess["turn"] = (me_idx + 1) % len(sess["players"])
        touch(sess, "ludo")
        notes.append("再掷一次！" if again else f"轮到 {turn_name(sess)}。")
        return ok("\n".join(notes) + "\n" + ludo_view(ctx, sess))
    return err("飞行棋用法：/飞行棋 开局/加入/开始/掷骰子 [1|2]/状态/认输。")

# ------------------------------------------------------------------ 狼人杀
WW_ROLES = {  # n: (狼, 神职列表, 村民) 平衡模式
    6: (2, ["预言家", "女巫"], 2), 7: (2, ["预言家", "女巫", "猎人"], 2),
    8: (2, ["预言家", "女巫", "猎人", "守卫"], 2),
    9: (3, ["预言家", "女巫", "猎人", "守卫"], 2),
    10: (3, ["预言家", "女巫", "猎人", "守卫"], 3),
    11: (3, ["预言家", "女巫", "猎人", "守卫", "白痴"], 3),
    12: (4, ["预言家", "女巫", "猎人", "守卫", "白痴"], 3),
}
WW_DESC = {
    "狼人": "每晚和队友私聊选一名玩家刀掉。", "狼王": "狼人阵营，被投票出局时可开枪带走一人。",
    "预言家": "每晚私聊查一名玩家是好人还是狼人。", "女巫": "一瓶解药一瓶毒药，各用一次，每晚最多用一瓶。",
    "猎人": "死亡时（被毒除外）可开枪带走一人。", "守卫": "每晚守一人免于狼刀，不能连守同一人；同守同救会死。",
    "白痴": "被投票出局时翻牌免死，之后失去投票权。", "村民": "白天讨论投票，找出狼人。",
    "丘比特": "第三方。首夜私聊连两名情侣；情侣一人死另一人殉情，情侣活到最后两人则第三方胜。",
}
WW_WOLF = ("狼人", "狼王")

def ww_alive(sess):
    return [p for p in sess["players"] if p.get("alive", True)]

def ww_list(sess, alive_only=False):
    ps = ww_alive(sess) if alive_only else sess["players"]
    return "、".join(f"{p['no']}.{p['name']}" + ("" if p.get("alive", True) else "（已出局）") for p in ps)

def ww_by_no(sess, token, ctx=None):
    if ctx:
        m = target_mention(ctx)
        if m:
            p = player_of(sess, m["uid"])
            if p:
                return p
    mm = re.search(r"\d+", token or "")
    if mm:
        return next((p for p in sess["players"] if p["no"] == int(mm.group(0))), None)
    return next((p for p in sess["players"] if p["name"] == (token or "").strip()), None)

def ww_win(sess):
    """返回 (阵营, 说明) 或 None。阵营: good/wolf/third"""
    alive = ww_alive(sess)
    lovers = sess["extra"].get("lovers") or []
    if lovers and len(alive) == 2 and {p["uid"] for p in alive} == set(lovers):
        return "third", "情侣活到了最后，第三方阵营获胜！"
    wolves = [p for p in alive if p["role"] in WW_WOLF]
    if not wolves:
        return "good", "狼人全灭，好人阵营获胜！"
    if len(wolves) >= len(alive) - len(wolves):
        return "wolf", "狼人人数已不少于好人（屠城），狼人阵营获胜！"
    return None

def ww_finish(state, ctx, sess, win, head):
    camp, why = win
    lines = [head, f"🏁 {why}"]
    for p in sess["players"]:
        lines.append(f"{p['no']}.{p['name']}：{p['role']}" + ("" if p.get("alive", True) else "（已出局）"))
    for p in sess["players"]:
        is_winner = (camp == "wolf" and p["role"] in WW_WOLF) or \
                    (camp == "good" and p["role"] not in WW_WOLF and p["role"] != "丘比特") or \
                    (camp == "third" and (p["uid"] in (sess["extra"].get("lovers") or []) or p["role"] == "丘比特"))
        if is_winner:
            got, note = award(state, p, GAMES["werewolf"][3],
                              rule_break=ctx["rule_break"] and p["uid"] == ctx["uid"])
            lines.append(f"{p['name']} 奖励{got}金币{note}")
    summary = "\n".join(lines)
    state.setdefault("ww_done", {})[sess["gk"]] = summary
    drop_sess(state, sess)
    return ok(summary)

def ww_kill(sess, victim, cause, deaths):
    """杀一人并处理殉情链；猎人/狼王开枪挂 pending_shot。deaths 收集 (player,cause)。"""
    if not victim or not victim.get("alive", True):
        return
    victim["alive"] = False
    deaths.append((victim, cause))
    if victim["role"] == "猎人" and cause != "poison":
        sess["extra"]["pending_shot"] = victim["uid"]
    if victim["role"] == "狼王" and cause == "vote":
        sess["extra"]["pending_shot"] = victim["uid"]
    lovers = sess["extra"].get("lovers") or []
    if victim["uid"] in lovers:
        other = next((p for p in sess["players"] if p["uid"] in lovers and p["uid"] != victim["uid"]), None)
        if other and other.get("alive", True):
            ww_kill(sess, other, "lover", deaths)

def ww_death_text(deaths):
    cause_zh = {"wolf": "昨夜倒下", "poison": "中毒倒下", "vote": "被投票出局",
                "shot": "被开枪带走", "lover": "殉情"}
    if not deaths:
        return "昨夜平安夜，无人死亡。"
    return "💀 " + "；".join(f"{p['no']}.{p['name']}（{p['role']}）{cause_zh.get(c, '出局')}"
                             for p, c in deaths) + "。"

def ww_night_steps(sess):
    steps = []
    if sess["extra"].get("mode") == "chaos" and sess["extra"]["day"] == 1 and \
       any(p["role"] == "丘比特" and p.get("alive", True) for p in sess["players"]):
        steps.append("cupid")
    steps += ["wolves", "witch", "seer_guard"]
    # 跳过无人可行动的步骤
    def has(role):
        return any(p["role"] == role and p.get("alive", True) for p in sess["players"])
    return [s for s in steps if s == "wolves" or
            (s == "cupid" and has("丘比特")) or
            (s == "witch" and has("女巫") and (not sess["extra"].get("witch_save_used") or
                                               not sess["extra"].get("witch_poison_used"))) or
            (s == "seer_guard" and (has("预言家") or has("守卫")))]

def ww_step_actors(sess, step):
    alive = ww_alive(sess)
    if step == "cupid":
        return [p for p in alive if p["role"] == "丘比特"]
    if step == "wolves":
        return [p for p in alive if p["role"] in WW_WOLF]
    if step == "witch":
        return [p for p in alive if p["role"] == "女巫"]
    return [p for p in alive if p["role"] in ("预言家", "守卫")]

def ww_step_prompt(sess, step):
    lst = ww_list(sess, alive_only=True)
    if step == "cupid":
        return f"💘 丘比特：私聊发 /狼人杀 夜 <编号> <编号> 连两名情侣。存活：{lst}"
    if step == "wolves":
        return f"🐺 狼人：私聊发 /狼人杀 夜 <编号> 选今晚刀谁（多数决定，平票取先到）。存活：{lst}"
    if step == "witch":
        victim = sess["extra"].get("wolf_victim")
        v = player_of(sess, victim) if victim else None
        save = "解药已用" if sess["extra"].get("witch_save_used") else "解药可用"
        poison = "毒药已用" if sess["extra"].get("witch_poison_used") else "毒药可用"
        return (f"🧪 女巫：今晚倒下的是 {v['no']}.{v['name'] if v else '无人'}（{save}，{poison}）。"
                f"私聊发 /狼人杀 夜 救、/狼人杀 夜 毒 <编号> 或 /狼人杀 夜 跳过。存活：{lst}")
    return f"🔮 预言家/守卫：私聊发 /狼人杀 夜 <编号>（预言家查验，守卫守护，不能连守同一人）。存活：{lst}"

def ww_enter_step(state, ctx, sess, head=""):
    """进入当前夜晚步骤，发 DM 提示；步骤走完则天亮结算。返回结果 dict。"""
    steps = sess["extra"]["steps"]
    idx = sess["extra"]["step_idx"]
    if idx >= len(steps):
        return ww_dawn(state, ctx, sess, head)
    step = steps[idx]
    sess["extra"]["step_actions"] = {}
    sess["deadline"] = time.time() + GAMES["werewolf"][2]
    actors = ww_step_actors(sess, step)
    if not actors:
        sess["extra"]["step_idx"] += 1
        return ww_enter_step(state, ctx, sess, head)
    prompt = ww_step_prompt(sess, step)
    group_hint = {"cupid": "丘比特行动中", "wolves": "狼人行动中", "witch": "女巫行动中",
                  "seer_guard": "预言家/守卫行动中"}[step]
    text = (head + "\n" if head else "") + \
        L(ctx, f"🌙 第{sess['extra']['day']}夜，{group_hint}（已私聊相关玩家，{GAMES['werewolf'][2]}秒内行动；"
               f"房主可 /狼人杀 推进 强制下一阶段）。",
          f"🌙 {sess['extra']['day']}日目の夜、行動中です（DM済み）。")
    sess["extra"]["last_summary"] = text
    return dm_result(text, [(p, prompt) for p in actors])

def ww_dawn(state, ctx, sess, head=""):
    ex = sess["extra"]
    deaths = []
    victim = player_of(sess, ex.get("wolf_victim") or "")
    if victim:
        saved = ex.get("witch_save") and ex.get("guard_target") != victim["uid"]
        guarded = ex.get("guard_target") == victim["uid"] and not ex.get("witch_save")
        if not (saved or guarded):
            ww_kill(sess, victim, "wolf", deaths)
    poisoned = player_of(sess, ex.get("witch_poison") or "")
    if poisoned and poisoned.get("alive", True):
        ww_kill(sess, poisoned, "poison", deaths)
    for k in ("wolf_victim", "witch_save", "witch_poison"):
        ex.pop(k, None)
    sess["phase"] = "day"
    sess["deadline"] = time.time() + GAMES["werewolf"][2]
    ex["votes"] = {}
    text = (head + "\n" if head else "") + f"☀️ 第{ex['day']}天天亮。{ww_death_text(deaths)}"
    win = ww_win(sess)
    if win and not ex.get("pending_shot"):
        return ww_finish(state, ctx, sess, win, text)
    if ex.get("pending_shot"):
        shooter = player_of(sess, ex["pending_shot"])
        text += f"\n🔫 {shooter['no']}.{shooter['name']}（{shooter['role']}）可以开枪：/狼人杀 开枪 <编号>（或 开枪 跳过）。"
        return ok(text)
    sess["extra"]["last_summary"] = text
    text += f"\n存活：{ww_list(sess, alive_only=True)}\n白天讨论后投票：/狼人杀 投票 <编号>，全投完自动结算，房主可 /狼人杀 结算投票 提前结算。"
    return ok(text)

def ww_after_shot(state, ctx, sess, head):
    win = ww_win(sess)
    if win:
        return ww_finish(state, ctx, sess, win, head)
    if sess["phase"] == "day":
        return ok(head + f"\n存活：{ww_list(sess, alive_only=True)}\n继续白天讨论投票：/狼人杀 投票 <编号>。")
    return ok(head)

def ww_tally(state, ctx, sess):
    votes = sess["extra"].get("votes", {})
    counts = {}
    for uid in votes.values():
        counts[uid] = counts.get(uid, 0) + 1
    sess["extra"]["votes"] = {}
    tally = "、".join(f"{player_of(sess, u)['name']} {c}票"
                      for u, c in sorted(counts.items(), key=lambda kv: -kv[1]))
    top = max(counts.values())
    tied = [u for u, c in counts.items() if c == top]
    if len(tied) > 1:
        sess["deadline"] = time.time() + GAMES["werewolf"][2]
        return ok(f"🗳️ 票型：{tally}。平票，无人出局，重新讨论投票：/狼人杀 投票 <编号>。")
    out = player_of(sess, tied[0])
    if out["role"] == "白痴" and not out.get("idiot_revealed"):
        out["idiot_revealed"] = True
        out["can_vote"] = False
        sess["extra"]["day"] += 1
        return ww_start_night(state, ctx, sess,
                              f"🗳️ 票型：{tally}。{out['no']}.{out['name']} 翻牌是白痴，免死但失去投票权！")
    deaths = []
    ww_kill(sess, out, "vote", deaths)
    head = f"🗳️ 票型：{tally}。{ww_death_text(deaths)}"
    if sess["extra"].get("pending_shot"):
        shooter = player_of(sess, sess["extra"]["pending_shot"])
        return ok(head + f"\n🔫 {shooter['no']}.{shooter['name']}（{shooter['role']}）可以开枪：/狼人杀 开枪 <编号>（或 开枪 跳过）。")
    win = ww_win(sess)
    if win:
        return ww_finish(state, ctx, sess, win, head)
    sess["extra"]["day"] += 1
    return ww_start_night(state, ctx, sess, head)

def ww_start_night(state, ctx, sess, head=""):
    sess["phase"] = "night"
    sess["extra"]["steps"] = ww_night_steps(sess)
    sess["extra"]["step_idx"] = 0
    sess["extra"].pop("guard_target", None)
    return ww_enter_step(state, ctx, sess, head)

def ww_advance_step(state, ctx, sess):
    """当前夜晚步骤结算（全员行动或房主推进/超时）。"""
    ex = sess["extra"]
    step = ex["steps"][ex["step_idx"]]
    actions = ex.get("step_actions", {})
    if step == "cupid":
        vals = list(actions.values())
        if vals and len(vals[0]) == 2:
            ex["lovers"] = vals[0]
            lovers = [player_of(sess, u) for u in vals[0]]
            targets = [(p, "💘 你被丘比特连成了情侣，另一半是 " +
                        next(q["name"] for q in lovers if q["uid"] != p["uid"]) +
                        "。一人出局另一人殉情，活到最后两人第三方胜。") for p in lovers]
            ex["step_idx"] += 1
            r = ww_enter_step(state, ctx, sess)
            # 合并情侣 DM 与下一步 DM
            merged = targets + [(player_of(sess, t["uid"]), t["text"])
                                for t in (r.get("dm_actions") or [])]
            return dm_result(r["text"], merged)
    if step == "wolves":
        picks = [v[0] for v in actions.values() if v]
        if picks:
            counts = {}
            for u in picks:
                counts[u] = counts.get(u, 0) + 1
            ex["wolf_victim"] = max(picks, key=lambda u: counts[u])
    elif step == "witch":
        vals = list(actions.values())
        if vals:
            kind, target = vals[0]
            if kind == "save":
                ex["witch_save"] = True; ex["witch_save_used"] = True
            elif kind == "poison":
                ex["witch_poison"] = target; ex["witch_poison_used"] = True
    elif step == "seer_guard":
        if not any((player_of(sess, u) or {}).get("role") == "守卫" for u in actions):
            ex.pop("guard_last", None)
        for uid, vals in actions.items():
            p = player_of(sess, uid)
            if p and p["role"] == "守卫" and vals:
                ex["guard_target"] = vals[0]
                ex["guard_last"] = vals[0]
    ex["step_idx"] += 1
    return ww_enter_step(state, ctx, sess)

def ww_find_for_dm(state, ctx):
    """私聊找局：跨群按 uid 找进行中的狼人杀。"""
    best = None
    for games in state.setdefault("games", {}).values():
        for s in games.values():
            if s["kind"] == "werewolf" and s["phase"] in ("night", "day") and player_of(s, ctx["uid"]):
                if best is None or s["created"] > best["created"]:
                    best = s
    return best

def cmd_werewolf(state, ctx, arg):
    action, rest = split_action(arg)
    is_dm = ctx.get("group_kind") == "c2c"
    if action == "night":
        if not is_dm:
            return ok(L(ctx, "🐺 夜晚行动要在私聊里发（群里发会暴露身份，我不会记录）。请私聊我：/狼人杀 夜 <编号>。",
                        "🐺 夜の行動はDMで送ってください。"))
        sess = ww_find_for_dm(state, ctx)
        if not sess or sess["phase"] != "night":
            return ok("现在没有轮到你的狼人杀夜晚行动。")
        return ww_night_action(state, ctx, sess, rest)
    sess = find_sess(state, ctx, "werewolf")
    if action == "rules" or (action is None and not rest and not sess):
        return ok("🐺 " + RULES["werewolf"] + "\n/狼人杀 开局 平衡|混沌 凑人（6-12人）。")
    if action in ("open", "challenge"):
        mode = "chaos" if ("混沌" in arg or "chaos" in arg.lower()) else "balanced"
        if sess and sess["phase"] == "lobby":
            action = "join"
        else:
            if sess and player_of(sess, ctx["uid"]):
                return ok("你已经在一局狼人杀里了。/狼人杀 状态 看进度。")
            bad = check_create_limits(state, ctx, "werewolf")
            if bad:
                return ok(bad)
            sess = new_sess(state, ctx, "werewolf", "lobby")
            sess["extra"]["mode"] = mode
            mode_zh = "混沌模式（丘比特+狼王第三方）" if mode == "chaos" else "平衡模式"
            text = L(ctx, f"🐺 狼人杀大厅开了（{mode_zh}，6-12人）：{ctx['name']} 已报名（1/12）。"
                          f"/狼人杀 加入 报名，房主 /狼人杀 开始。",
                     f"🐺 人狼ロビー開始（{mode_zh}、6-12人）。/狼人杀 加入 で参加。")
            if ctx["platform"] not in DM_PLATFORMS:
                text += "\n⚠️ 这边（QQ/微信官方）私聊不了群友，只能开大厅凑人；正式开局发身份请去 Telegram / Discord 群，我不假装能私聊、也不靠主人中转。"
            return ok(text)
    if action in ("join", "accept"):
        if not sess or sess["phase"] != "lobby":
            return ok("现在没有狼人杀大厅。/狼人杀 开局 平衡 先开。")
        t = check_timeout(state, ctx, sess)
        if t:
            return ok(t)
        if player_of(sess, ctx["uid"]):
            return ok(f"你已经报名了（{len(sess['players'])}/12）。")
        if len(sess["players"]) >= 12:
            return ok("狼人杀满员了（12人）。")
        sess["players"].append({"uid": ctx["uid"], "name": ctx["name"], "raw_id": ctx.get("raw_id")})
        sess["deadline"] = time.time() + PENDING_TTL * 2
        return ok(f"🐺 {ctx['name']} 报名狼人杀（{len(sess['players'])}/12）："
                  + "、".join(p["name"] for p in sess["players"])
                  + ("。人齐了房主 /狼人杀 开始。" if len(sess["players"]) >= 6 else "。至少6人开局。"))
    if action == "leave":
        if sess and sess["phase"] == "lobby" and player_of(sess, ctx["uid"]):
            sess["players"] = [p for p in sess["players"] if p["uid"] != ctx["uid"]]
            if not sess["players"]:
                drop_sess(state, sess)
            elif sess["host"] == ctx["uid"]:
                sess["host"] = sess["players"][0]["uid"]
            return ok(f"{ctx['name']} 退出狼人杀大厅（剩{len(sess['players'])}人）。")
        return ok("你不在狼人杀大厅里（开局后不能退出）。")
    if action == "start":
        if not sess or sess["phase"] != "lobby":
            return ok("没有待开始的狼人杀大厅。/狼人杀 开局 平衡 先凑人。")
        if sess["host"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("只有房主能开始狼人杀。")
        if ctx["platform"] not in DM_PLATFORMS:
            return ok(L(ctx, "🐺 狼人杀要私聊发身份，这边（QQ/微信官方）私聊不了群友，我不假装能发、也不靠主人中转。"
                             "大厅先在这儿凑人，正式开局请去 Telegram / Discord 群里玩，那边我能私聊每个人发身份。",
                        "🐺 人狼はDMで役職を配る必要があります。Telegram / Discord でプレイしてください。"))
        n = len(sess["players"])
        if n < 6:
            return ok(f"狼人杀至少6人，现在{n}人，再喊人 /狼人杀 加入。")
        wolves_n, gods, villagers = WW_ROLES[n]
        mode = sess["extra"].get("mode", "balanced")
        roles = ["狼人"] * wolves_n + gods + ["村民"] * villagers
        if mode == "chaos":
            roles[0] = "狼王"
            roles[roles.index("村民")] = "丘比特"
        random.shuffle(roles)
        for i, p in enumerate(sess["players"]):
            p.update({"no": i + 1, "role": roles[i], "alive": True, "can_vote": True})
        sess["extra"].update({"day": 1, "votes": {}, "lovers": []})
        wolf_names = "、".join(f"{p['no']}.{p['name']}" for p in sess["players"] if p["role"] in WW_WOLF)
        targets = []
        for p in sess["players"]:
            txt = f"🐺 狼人杀身份：你是【{p['role']}】。{WW_DESC[p['role']]}"
            if p["role"] in WW_WOLF:
                txt += f"\n你的狼队友：{wolf_names}。"
            txt += f"\n玩家编号：{ww_list(sess)}。夜晚行动私聊我发 /狼人杀 夜 <编号>，别在群里说。"
            targets.append((p, txt))
        head = L(ctx, f"🐺 狼人杀开局！{n}人{'混沌' if mode == 'chaos' else '平衡'}模式，身份已私聊发给每个人"
                      f"（没收到先私聊我一句）。玩家：{ww_list(sess)}",
                 f"🐺 人狼開始！{n}人、役職はDMで配りました。")
        r = ww_start_night(state, ctx, sess, head)
        merged = targets + [(player_of(sess, t["uid"]), t["text"]) for t in (r.get("dm_actions") or [])]
        return dm_result(r["text"], merged)
    if not sess:
        if action in ("status", None):
            done = state.get("ww_done", {}).get(gkey(ctx))
            if done:
                return ok(done + "\n再来一局：/狼人杀 开局 平衡")
        return ok("现在没有狼人杀局。/狼人杀 开局 平衡 凑人（6-12人）。")
    if action == "end":
        if sess["host"] == ctx["uid"] or ctx["rule_break"]:
            drop_sess(state, sess)
            return ok("🐺 这局狼人杀已结束（不计胜负）。")
        return ok("只有房主能结束狼人杀。")
    if action == "status" or (action is None and not rest):
        if sess["phase"] == "lobby":
            return ok(f"🐺 狼人杀大厅（{'混沌' if sess['extra'].get('mode') == 'chaos' else '平衡'}模式，"
                      f"{len(sess['players'])}/12）：{'、'.join(p['name'] for p in sess['players'])}。"
                      f"/狼人杀 加入 报名，房主 /狼人杀 开始。")
        if time.time() > sess.get("deadline", 0) and not sess["extra"].get("pending_shot"):
            if sess["phase"] == "night":
                return ww_advance_step(state, ctx, sess)
            if sess["phase"] == "day" and sess["extra"].get("votes"):
                return ww_tally(state, ctx, sess)
        phase_zh = "夜晚行动中" if sess["phase"] == "night" else "白天讨论/投票"
        summary = sess["extra"].get("last_summary", "")
        return ok((summary + "\n" if summary else "") +
                  f"🐺 狼人杀第{sess['extra'].get('day', 1)}天，{phase_zh}。存活：{ww_list(sess, alive_only=True)}。"
                  + (f"已投票{len(sess['extra'].get('votes', {}))}人。" if sess["phase"] == "day" else ""))
    if action == "advance":
        if sess["host"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("只有房主能推进阶段。")
        if sess["phase"] == "night":
            return ww_advance_step(state, ctx, sess)
        if sess["phase"] == "day" and sess["extra"].get("votes"):
            return ww_tally(state, ctx, sess)
        return ok("现在没什么可推进的（白天还没人投票）。")
    if action == "shoot":
        shooter_uid = sess["extra"].get("pending_shot")
        if not shooter_uid:
            return ok("现在没人能开枪。")
        if shooter_uid != ctx["uid"] and not ctx["rule_break"]:
            return ok("不是你开枪的时候。")
        sess["extra"].pop("pending_shot", None)
        if rest in ("跳过", "不打", ""):
            return ww_after_shot(state, ctx, sess, f"🔫 {ctx['name']} 选择不开枪。")
        target = ww_by_no(sess, rest, ctx)
        if not target or not target.get("alive", True):
            sess["extra"]["pending_shot"] = shooter_uid
            return err(f"打谁？写编号：{ww_list(sess, alive_only=True)}。比如 /狼人杀 开枪 3。")
        deaths = []
        ww_kill(sess, target, "shot", deaths)
        head = f"🔫 {ctx['name']} 开枪！{ww_death_text(deaths)}"
        if sess["extra"].get("pending_shot"):
            shooter = player_of(sess, sess["extra"]["pending_shot"])
            return ok(head + f"\n🔫 {shooter['no']}.{shooter['name']}（{shooter['role']}）也可以开枪：/狼人杀 开枪 <编号>。")
        return ww_after_shot(state, ctx, sess, head)
    if action == "vote":
        if sess["phase"] != "day":
            return ok("现在是夜晚，不能投票。等天亮。")
        if sess["extra"].get("pending_shot"):
            return ok("先等开枪结算再投票。")
        me = player_of(sess, ctx["uid"])
        if not me or not me.get("alive", True):
            return ok("你不在这局里（或已出局），不能投票。")
        if not me.get("can_vote", True):
            return ok("白痴翻牌后失去投票权。")
        target = ww_by_no(sess, rest, ctx)
        if not target or not target.get("alive", True):
            return err(f"投给谁？写编号：{ww_list(sess, alive_only=True)}。比如 /狼人杀 投票 3。")
        sess["extra"].setdefault("votes", {})[ctx["uid"]] = target["uid"]
        voters = [p for p in ww_alive(sess) if p.get("can_vote", True)]
        if len(sess["extra"]["votes"]) < len(voters):
            return ok(f"🗳️ {ctx['name']} 已投票（{len(sess['extra']['votes'])}/{len(voters)}），等其他人。")
        return ww_tally(state, ctx, sess)
    if action == "tally":
        if sess["host"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("只有房主能提前结算投票。")
        if sess["phase"] != "day" or not sess["extra"].get("votes"):
            return ok("还没人投票呢。")
        return ww_tally(state, ctx, sess)
    return err("狼人杀用法：/狼人杀 开局 平衡|混沌、加入、开始、投票 <编号>、结算投票、推进、状态；夜晚私聊 /狼人杀 夜 <编号>。")

def ww_night_action(state, ctx, sess, rest):
    ex = sess["extra"]
    step = ex["steps"][ex["step_idx"]]
    actors = ww_step_actors(sess, step)
    me = next((p for p in actors if p["uid"] == ctx["uid"]), None)
    if not me:
        return ok("现在这个夜晚阶段轮不到你行动，安心等天亮。")
    actions = ex.setdefault("step_actions", {})
    reply = ""
    if step == "cupid":
        nums = re.findall(r"\d+", rest or "")
        targets = [ww_by_no(sess, n) for n in nums[:2]]
        if len(targets) != 2 or targets[0] is targets[1] or not all(t and t.get("alive", True) for t in targets):
            return err(f"连哪两个？/狼人杀 夜 <编号> <编号>。存活：{ww_list(sess, alive_only=True)}")
        actions[ctx["uid"]] = [t["uid"] for t in targets]
        reply = f"💘 已连 {targets[0]['name']} 和 {targets[1]['name']} 为情侣。"
    elif step == "witch":
        if rest.startswith("救"):
            if not ex.get("wolf_victim"):
                return ok("今晚没人倒下，不用救。发 /狼人杀 夜 跳过 或下毒。")
            if ex.get("witch_save_used"):
                return ok("解药已经用过了。")
            actions[ctx["uid"]] = ["save", None]
            reply = "🧪 已用解药救今晚倒下的人。"
        elif rest.startswith("毒"):
            if ex.get("witch_poison_used"):
                return ok("毒药已经用过了。")
            target = ww_by_no(sess, rest[1:])
            if not target or not target.get("alive", True):
                return err(f"毒谁？/狼人杀 夜 毒 <编号>。存活：{ww_list(sess, alive_only=True)}")
            actions[ctx["uid"]] = ["poison", target["uid"]]
            reply = f"🧪 已对 {target['no']}.{target['name']} 下毒。"
        elif rest in ("跳过", "不用", ""):
            actions[ctx["uid"]] = ["skip", None]
            reply = "🧪 今晚不用药。"
        else:
            return err("女巫行动：/狼人杀 夜 救、/狼人杀 夜 毒 <编号> 或 /狼人杀 夜 跳过。")
    else:
        target = ww_by_no(sess, rest)
        if not target or not target.get("alive", True):
            return err(f"选谁？/狼人杀 夜 <编号>。存活：{ww_list(sess, alive_only=True)}")
        if step == "wolves" and target["role"] in WW_WOLF:
            return ok("不能刀自己队友。")
        if me["role"] == "守卫" and ex.get("guard_last") == target["uid"]:
            return ok("守卫不能连守同一人，换一个。")
        actions[ctx["uid"]] = [target["uid"]]
        if me["role"] == "预言家":
            reply = f"🔮 查验结果：{target['no']}.{target['name']} 是{'狼人' if target['role'] in WW_WOLF else '好人'}。"
        elif me["role"] == "守卫":
            reply = f"🛡️ 今晚守 {target['no']}.{target['name']}。"
        else:
            reply = f"🐺 已选刀 {target['no']}.{target['name']}（多数决定）。"
    if len(actions) >= len(actors):
        r = ww_advance_step(state, ctx, sess)
        host = player_of(sess, sess["host"])
        extra_targets = [(player_of(sess, t["uid"]), t["text"]) for t in (r.get("dm_actions") or [])]
        note = ""
        if host and host["uid"] != ctx["uid"]:
            extra_targets.append((host, "🐺 夜晚阶段已推进，请在群里发 /狼人杀 状态 看汇总。"))
            note = "（阶段已推进，群里发 /狼人杀 状态 看汇总）"
        if extra_targets:
            return dm_result(reply + note + "\n" + r["text"], extra_targets)
        return ok(reply + note + "\n" + r["text"])
    return ok(reply + f"（等其他人行动 {len(actions)}/{len(actors)}）")

COMMANDS = {
    "gomoku": lambda s, c, a: cmd_two_player(s, c, "gomoku", a),
    "reversi": lambda s, c, a: cmd_two_player(s, c, "reversi", a),
    "connect4": lambda s, c, a: cmd_two_player(s, c, "connect4", a),
    "tictactoe": lambda s, c, a: cmd_two_player(s, c, "tictactoe", a),
    "go": lambda s, c, a: cmd_two_player(s, c, "go", a),
    "chess": lambda s, c, a: cmd_two_player(s, c, "chess", a),
    "memory": cmd_memory, "ludo": cmd_ludo, "werewolf": cmd_werewolf,
}
ROUTES = {"五子棋": "gomoku", "黑白棋": "reversi", "四子棋": "connect4", "井字棋": "tictactoe",
          "记忆翻牌": "memory", "围棋": "go", "国际象棋": "chess", "飞行棋": "ludo",
          "狼人杀": "werewolf"}

def run_command(state, ctx, sub, arg):
    return COMMANDS[sub](state, ctx, arg or "")

def main():
    p = argparse.ArgumentParser(description="第三批模块A 长局棋类+狼人杀")
    p.add_argument("cmd", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--selftest", action="store_true")
    a, _unknown = p.parse_known_args()
    if a.selftest:
        sys.exit(selftest())
    if a.cmd not in COMMANDS:
        emit(err(f"未知指令「{a.cmd}」，可用：{', '.join(COMMANDS)}。"))
    ctx = parse_ctx(a.ctx)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    lock_fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(lock_fd, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        state = load_state()
        try:
            result = run_command(state, ctx, a.cmd, a.arg or "")
        except Exception as exc:
            result = err(f"棋类模块出错啦（{type(exc).__name__}），稍后再试。")
        save_state(state)
    emit(result)

# ------------------------------------------------------------------ 自测
def selftest():
    global STATE_PATH, IMG_DIR, DRY_COINS
    import tempfile
    tmp = tempfile.mkdtemp(prefix="batch3_board_test_")
    STATE_PATH = os.path.join(tmp, "board_state.json")
    IMG_DIR = os.path.join(tmp, "img")
    DRY_COINS = True
    random.seed(20261218)
    state = {}
    passed = []
    def check(name, cond, extra=""):
        assert cond, f"FAIL {name} {extra}"
        passed.append(name)
    def ctx(uid, name, platform="tg", gk="g1", kind="group", mentions=None, **kw):
        c = {"platform": platform, "group_key": gk, "group_kind": kind, "uid": uid,
             "name": name, "raw_id": f"raw-{uid}", "rule_break": False,
             "mentions": mentions or [], "prev_speakers": [], "caps": {}, "menu_lang": "zh"}
        c.update(kw)
        return c
    A, B = ctx("a", "甲"), ctx("b", "乙")
    def call(sub, c, arg=""):
        r = run_command(state, c, sub, arg)
        assert isinstance(r, dict) and "ok" in r, (sub, arg, r)
        return r
    def duel(sub, gk="g1"):
        a, b = ctx("a", "甲", gk=gk), ctx("b", "乙", gk=gk)
        r = call(sub, a, "约局")
        assert "约局" in r["text"] or "应战" in r["text"], r
        r = call(sub, b, "接受")
        assert "开局" in r["text"], r
        return a, b
    # 五子棋胜负 + 非法落子 + 轮次
    a, b = duel("gomoku")
    r = call("gomoku", b, "落子 H8"); check("gomoku turn block", "还没轮到你" in r["text"])
    for i, col in enumerate("ABCDE"):
        call("gomoku", a, f"落子 {col}1")
        if i < 4:
            r = call("gomoku", b, f"落子 {col}1"); check("gomoku occupied", "已经有子" in r["text"])
            call("gomoku", b, f"落子 {col}2")
    check("gomoku win", not find_sess(state, a, "gomoku"))
    r = call("gomoku", a, "落子 Z99"); check("gomoku no game friendly", r["ok"] and "没有" in r["text"])
    # 井字棋
    a, b = duel("tictactoe", "g2")
    for c, mv in ((a, "A1"), (b, "A2"), (a, "B1"), (b, "B2")):
        call("tictactoe", c, f"落子 {mv}")
    r = call("tictactoe", a, "落子 C1"); check("tictactoe win", "获胜" in r["text"])
    # 四子棋
    a, b = duel("connect4", "g3")
    for i in range(3):
        call("connect4", a, "落子 1"); call("connect4", b, "落子 2")
    r = call("connect4", a, "落子 1"); check("connect4 win", "连成四子" in r["text"])
    r = call("connect4", a, "落子 9"); check("connect4 bad col friendly", r["ok"])
    # 黑白棋非法 + 合法翻子
    a, b = duel("reversi", "g4")
    r = call("reversi", a, "落子 A1"); check("reversi illegal", "不能落" in r["text"])
    r = call("reversi", a, "落子 D3"); check("reversi flip", "翻了1子" in r["text"])
    r = call("reversi", b, "认输"); check("reversi resign", "认输" in r["text"] and "获胜" in r["text"])
    # 超时判负
    a, b = duel("gomoku", "g5")
    sess = find_sess(state, a, "gomoku"); sess["deadline"] = time.time() - 1
    r = call("gomoku", b, "状态"); check("timeout forfeit", "判负" in r["text"])
    # 记忆翻牌单人配对（读状态找一对，模拟真人记住）
    m = ctx("m", "丙", gk="g6")
    r = call("memory", m, "开局"); check("memory solo start", "开局" in r["text"])
    sess = find_sess(state, m, "memory")
    pos = {}
    for rr in range(4):
        for cc in range(4):
            pos.setdefault(sess["board"][rr][cc], []).append((rr, cc))
    pair = next(v for v in pos.values() if len(v) == 2)
    r = call("memory", m, f"翻 {coord_name(*pair[0])} {coord_name(*pair[1])}")
    check("memory pair", "一对" in r["text"])
    # 围棋提子/禁着/数目
    a, b = duel("go", "g7")
    # 黑围白一子：白 B2，黑 A2 C2 B1 B3 提掉
    for c, mv in ((a, "A2"), (b, "B2"), (a, "C2"), (b, "I9"), (a, "B1"), (b, "I8")):
        call("go", c, f"落子 {mv}")
    r = call("go", a, "落子 B3"); check("go capture", "提1子" in r["text"], r["text"])
    r = call("go", b, "落子 B2"); check("go suicide/ko blocked", "不能落" in r["text"], r["text"])
    call("go", b, "停一手")
    r = call("go", a, "停一手"); check("go count settle", "数目" in r["text"] and "获胜" in r["text"])
    # 国际象棋：愚人将杀 + 非法步
    a, b = duel("chess", "g8")
    r = call("chess", a, "走 e2e5"); check("chess illegal", "不是合法走法" in r["text"])
    for c, mv in ((a, "f2f3"), (b, "e7e5"), (a, "g2g4")):
        call("chess", c, f"走 {mv}")
    r = call("chess", b, "走 d8h4"); check("chess checkmate", "将死" in r["text"], r["text"])
    # 王车易位/吃过路兵/升变（构造局面直测走法生成）
    fake = {"board": chess_init_board(), "extra": {"castling": "KQkq", "ep": None}}
    fake["board"][7] = list("R...K..R"); fake["board"][6] = list("........")
    fake["board"][0] = list("r...k..r"); fake["board"][1] = list("........")
    legal = chess_legal(fake, True)
    check("chess castling", any(mv[3] == "castleK" for _s, mv in legal) and
          any(mv[3] == "castleQ" for _s, mv in legal))
    fake["board"] = [["."] * 8 for _ in range(8)]
    fake["board"][0][4] = "k"; fake["board"][7][4] = "K"
    fake["board"][3][4] = "P"; fake["board"][3][5] = "p"; fake["extra"]["ep"] = [2, 5]
    legal = chess_legal(fake, True)
    check("chess en passant", any(mv[3] == "ep" for _s, mv in legal))
    fake["board"][3][4] = "."; fake["board"][1][0] = "P"; fake["extra"]["ep"] = None
    legal = chess_legal(fake, True)
    check("chess promotion", any((mv[2] or "") == "Q" for _s, mv in legal))
    # 飞行棋：起飞/进度/胜负（force_dice 注入）
    p1, p2 = ctx("p1", "飞甲", gk="g9"), ctx("p2", "飞乙", gk="g9")
    call("ludo", p1, "开局"); call("ludo", p2, "加入")
    r = call("ludo", p1, "开始"); check("ludo start", "起飞" in r["text"])
    sess = find_sess(state, p1, "ludo"); sess["extra"]["force_dice"] = 6
    r = call("ludo", p1, "掷骰子"); check("ludo launch on 6", "起飞" in r["text"])
    sess["extra"]["planes"] = [[56, 55], [0, 0]]; sess["turn"] = 0
    sess["extra"]["force_dice"] = 1
    r = call("ludo", p1, "掷骰子"); check("ludo win", "获胜" in r["text"])
    # QQ 狼人杀降级：只开大厅，开始被拦，无 dm action
    q1 = ctx("q1", "Q甲", platform="qq", gk="qq1")
    r = call("werewolf", q1, "开局 平衡")
    check("ww qq lobby", "大厅" in r["text"] and "Telegram" in r["text"] and not r.get("action"))
    for i in range(2, 8):
        call("werewolf", ctx(f"q{i}", f"Q{i}", platform="qq", gk="qq1"), "加入")
    r = call("werewolf", q1, "开始")
    check("ww qq start blocked", "私聊不了" in r["text"] and not r.get("action") and not r.get("dm_actions"))
    r = call("werewolf", q1, "夜 2")
    check("ww group night rejected", "私聊" in r["text"])
    # 狼人杀完整一局（TG，6人平衡）：身份只在 dm，群文本不含角色名
    players = [ctx(f"w{i}", f"玩家{i}", gk="ww1") for i in range(1, 7)]
    call("werewolf", players[0], "开局 平衡")
    for p in players[1:]:
        call("werewolf", p, "加入")
    r = call("werewolf", players[0], "开始")
    check("ww start dm identities", r.get("action", {}).get("type") == "dm" and len(r.get("dm_actions") or []) >= 6, str(r))
    check("ww group text no roles", all(role not in r["text"] for role in
                                        ("预言家", "女巫", "村民")) and "【" not in r["text"], r["text"])
    sess = find_sess(state, players[0], "werewolf")
    by_role = {}
    for p in sess["players"]:
        by_role.setdefault(p["role"], []).append(p)
    wolves, goods = by_role["狼人"], [p for p in sess["players"] if p["role"] not in WW_WOLF]
    def dm(p):
        return ctx(p["uid"], p["name"], gk="dm-" + p["uid"], kind="c2c")
    def pctx(p):
        return ctx(p["uid"], p["name"], gk="ww1")
    # 夜1：狼刀村民，女巫不救，预言家查狼
    victim = next(p for p in goods if p["role"] == "村民")
    for w in wolves:
        call("werewolf", dm(w), f"夜 {victim['no']}")
    witch = by_role["女巫"][0]
    r = call("werewolf", dm(witch), "夜 跳过")
    seer = by_role["预言家"][0]
    r = call("werewolf", dm(seer), f"夜 {wolves[0]['no']}")
    check("ww seer result dm", "是狼人" in r["text"])
    check("ww dawn death", not victim["alive"] and sess["phase"] == "day")
    # 白天投出一狼
    for p in ww_alive(sess):
        r = call("werewolf", pctx(p), f"投票 {wolves[0]['no']}")
    check("ww vote exile wolf", not wolves[0]["alive"] and sess["phase"] == "night")
    # 夜2：剩一狼刀另一村民，女巫救，预言家查
    victim2 = next(p for p in ww_alive(sess) if p["role"] == "村民")
    call("werewolf", dm(wolves[1]), f"夜 {victim2['no']}")
    call("werewolf", dm(witch), "夜 救")
    call("werewolf", dm(seer), f"夜 {wolves[1]['no']}")
    check("ww witch save", victim2["alive"] and sess["phase"] == "day")
    for p in ww_alive(sess):
        r = call("werewolf", pctx(p), f"投票 {wolves[1]['no']}")
    check("ww good wins full game", "好人阵营获胜" in r["text"] and not find_sess(state, players[0], "werewolf"))
    # 混沌模式配角
    cp = [ctx(f"c{i}", f"混{i}", gk="ww2") for i in range(1, 9)]
    call("werewolf", cp[0], "开局 混沌")
    for p in cp[1:]:
        call("werewolf", p, "加入")
    call("werewolf", cp[0], "开始")
    sess = find_sess(state, cp[0], "werewolf")
    roles = [p["role"] for p in sess["players"]]
    check("ww chaos roles", "丘比特" in roles and "狼王" in roles)
    cupid = next(p for p in sess["players"] if p["role"] == "丘比特")
    others = [p for p in sess["players"] if p["uid"] != cupid["uid"]][:2]
    r = call("werewolf", ctx(cupid["uid"], cupid["name"], gk="dm-c", kind="c2c"),
             f"夜 {others[0]['no']} {others[1]['no']}")
    check("ww cupid lovers dm", sess["extra"].get("lovers") and r.get("dm_actions"))
    # 日文关键文案
    jp = ctx("j1", "日本語", platform="dc", gk="jp1", menu_lang="ja")
    r = call("gomoku", jp, "約局" if False else "约局")
    check("ja reply", "対局" in r["text"] or "募集" in r["text"], r["text"])
    # catalog example 原样跑（新群逐条）
    catalog_path = os.path.join(BASE, "data", "batch3", "catalog_board.json")
    if os.path.exists(catalog_path):
        catalog = json.load(open(catalog_path, encoding="utf-8"))
        for i, e in enumerate(catalog):
            ex = e["example"].strip().lstrip("/")
            cmd, _, arg = ex.partition(" ")
            sub = ROUTES[e["cmd"]]
            c = ctx(f"ex{i}", "示例", gk=f"example-{i}")
            r = call(sub, c, arg)
            check(f"catalog example {e['example']}", r["ok"] and bool(r.get("text")), str(r))
    save_state(state)
    check("state file 0600", oct(os.stat(STATE_PATH).st_mode)[-3:] == "600")
    print(f"SELFTEST PASS {len(passed)} checks: " + ", ".join(passed))
    return 0

if __name__ == "__main__":
    main()
