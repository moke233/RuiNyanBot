#!/usr/bin/env python3
"""QQ 锐喵第二批 游戏+TG/DC私密桌游 batch2_games.py

纯本地、无网络（猜剪影只读本地图库 data/gallery）。状态与 batch2_fun.py 共用
data/batch2/games_state.json（0600，flock + 原子写）。生成图 data/batch2/img/。
纯娱乐不耗行动力；产金币的走每日奖励上限递减（见 award()），指定的人 rule_break
跳过上限。金币一律 subprocess 调同目录 economy.py adjust，不直接改其状态；
环境变量 BATCH2_DRY_COINS=1 时跳过真实金币（本地假余额，仅供自测）。
自测隔离：BATCH2_STATE_PATH / BATCH2_IMG_DIR / BATCH2_GALLERY_DIR 可覆盖路径。

CLI 契约（同 batch1）：python3 batch2_games.py <sub> --ctx '<json>' --arg '<参数>'
ctx: platform(qq/tg/dc), group_key, group_kind, uid, name, raw_id, rule_break,
     mentions[{uid,name,bot,owner,raw_id}], prev_speakers[{uid,name,raw_id}],
     image_path, menu_lang, trigger_lang
输出一行 JSON {ok:true,text,image_path?,action?} 或 {ok:false,error}。
参数错误 -> ok:false,error；冷却/上限/状态提示 -> ok:true,text 大白话。

私密桌游（谁是卧底/阿瓦隆/UNO）：身份与手牌只走 action 私聊，群里文本绝不含
秘密。action 形如 {"type":"dm","targets":[{"uid","raw_id","text"},...]}，由桥执行
（TG/DC 私聊群友）。QQ/微信官方私聊群友受限：只开大厅、开始时明说明去 TG/DC，
不假装能发牌。阿瓦隆出任务牌要在私聊里发指令（ctx.group_kind=c2c 时按 uid
找到所在对局），群里发会被拒绝且不记录，防泄密。

sub 与中文指令映射（协调者接 dispatch）：
  minesweeper 扫雷      开局[简单|普通|困难]|翻 A1|A1|旗 A1|状态|结束
  idiom_chain 成语接龙  开局|<成语>|提示|状态|结束
  spot_diff   找茬      开局|<坐标如B2>|提示|状态|结束
  truth_dare  真心话大冒险 [真心话|大冒险|随机]（可 @人 抽给他）
  silhouette  猜剪影    开局[剪影|局部]|猜 <角色名>|提示|状态|结束
  twenty_q    20问      开局|<是非问题>|猜 <东西>|状态|结束
  life_restart 人生重开 开局|选 1|推进[年数]|状态|结束
  wavelength  波长      开局|猜 <0-100>|揭晓|状态
  court       荒诞法庭  开局|查证 [1-3]|投票 有罪/无罪|宣判|状态|结束
  evidence    微型搜证  开局|搜 <地点>|盘问 <嫌疑人>|指认 <嫌疑人>|状态|结束
  mahjong     麻将      <番>番<符>符[庄家|闲家][自摸|荣和]|满贯等|开桌[时间]|加入|退出|列表
  undercover  谁是卧底  开局|加入|退出|开始|投票 <编号/@人>|结算投票|状态|结束
  avalon      阿瓦隆    开局|加入|退出|开始|组队 <编号...>|投票 同意/反对|
                        出任务 成功/失败(私聊)|刺杀 <编号>|状态|结束
  uno         UNO       开局|加入|退出|开始|出牌 <序号/牌面>[颜色]|摸牌|手牌|状态|结束
"""
import argparse, fcntl, hashlib, json, os, random, re, subprocess, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH2_STATE_PATH") or os.path.join(BASE, "data", "batch2", "games_state.json")
LOCK_PATH = STATE_PATH + ".lock"
IMG_DIR = os.environ.get("BATCH2_IMG_DIR") or os.path.join(BASE, "data", "batch2", "img")
GALLERY = os.environ.get("BATCH2_GALLERY_DIR") or os.path.join(BASE, "data", "gallery")
ALIASES_F = os.path.join(BASE, "data", "plugin", "aliases.json")
ECONOMY = os.path.join(BASE, "core", "economy.py")
DRY_COINS = os.environ.get("BATCH2_DRY_COINS") == "1" and bool(os.environ.get("BATCH2_STATE_PATH"))
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False)); sys.exit(0)

def ok(text, **extra):
    return {"ok": True, "text": text, **extra}

def err(msg):
    return {"ok": False, "error": msg}

def _is_ja(ctx):
    """日文判定: menu_lang(回复语言)=ja; 无显式语言时才看 trigger/Discord 默认。"""
    return (ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
            and (ctx.get("trigger_lang") == "ja" or ctx.get("platform") == "dc")))

def _ja_coin_err(msg):
    """金币系统中文错误 -> 日文(只给已全译指令用,不改其他指令的错误文案)。"""
    msg = str(msg or "")
    m = re.search(r"余额不足：你有 (\d+) 金币，需要 (\d+)", msg)
    if m:
        return f"残高不足：所持{m.group(1)}コイン、必要{m.group(2)}コイン。サインインやバイトで貯めてください。"
    if "暂时没响应" in msg or "暂时无法" in msg or "没响应" in msg:
        return "コインシステムが一時的に応答していません。後で再試行してください。"
    if "金币" in msg or "经济系统" in msg:
        return "コインシステムでエラーが発生しました。後で再試行してください。"
    return msg

def today_str():
    from datetime import timedelta as _td
    return (datetime.now(ZoneInfo("Asia/Shanghai")) - _td(hours=4)).strftime("%Y-%m-%d")  # 4点日界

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
    ctx["platform"] = {"telegram": "tg", "discord": "dc", "weixin": "wechat"}.get(
        str(ctx["platform"]).lower(), str(ctx["platform"]).lower())
    ctx["uid"] = str(ctx["uid"] or ctx["name"])
    ctx["name"] = str(ctx["name"] or "群友")[:64]
    ctx["group_key"] = str(ctx["group_key"])
    ctx["rule_break"] = bool(ctx["rule_break"])
    if not isinstance(ctx["mentions"], list): ctx["mentions"] = []
    if not isinstance(ctx["prev_speakers"], list): ctx["prev_speakers"] = []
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
        emit(err("游戏状态文件损坏，暂时玩不了，请联系主人处理。"))
    return s if isinstance(s, dict) else {}

def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
    os.chmod(tmp, 0o600); os.replace(tmp, STATE_PATH); os.chmod(STATE_PATH, 0o600)

def get_font(size):
    try:
        from PIL import ImageFont
    except Exception:
        return None
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return None

def img_path(prefix, ext="png"):
    os.makedirs(IMG_DIR, exist_ok=True)
    h = hashlib.sha256(f"{prefix}|{time.time()}|{random.random()}".encode()).hexdigest()[:10]
    return os.path.join(IMG_DIR, f"{prefix}_{h}.{ext}")

# ------------------------------------------------------------------ 金币/奖励
def adjust_coins(state, ctx_like, delta):
    """调 economy.py adjust。ctx_like 需 uid/name。返回 (ok, balance, err)。"""
    if delta == 0:
        return True, None, ""
    if DRY_COINS:
        bal_map = state.setdefault("dry_balances", {})
        bal = bal_map.get(ctx_like["uid"], 1000) + delta
        bal_map[ctx_like["uid"]] = bal
        return True, bal, ""
    cmd = [sys.executable, ECONOMY, "adjust", "--name", ctx_like.get("name", "群友"),
           "--uid", ctx_like["uid"], "--delta", str(delta)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        res = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except Exception:
        return False, None, "金币系统暂时没响应"
    if res.get("ok"):
        return True, res.get("balance"), ""
    return False, res.get("balance"), res.get("error") or "金币系统出错"

DAILY_REWARD_CAP = 300  # 每人每日 batch2 游戏奖励上限（递减后实际到账封顶）

def award(state, player, base, rule_break=False, ja=False):
    """每日奖励上限递减：今日已得 <150 全额，<250 半额，<300 四分之一，满 300 不再发。
    rule_break（指定的人）跳过上限全额。返回 (实际到账, 说明文案)。player: {uid,name}。"""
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
            return 0, ("（本日のゲーム報酬は上限に達しました。明日またどうぞ）" if ja
                       else "（今日游戏奖励已达上限，明天再来）")
        mult = 1.0 if got < 150 else 0.5 if got < 250 else 0.25
        amount = max(1, int(base * mult))
        amount = min(amount, DAILY_REWARD_CAP - got)
        note = "" if mult == 1.0 else (f"（本日の報酬は減額され、実際の受取は{amount}です）" if ja
                                       else f"（今日奖励递减，实得 {amount}）")
    okc, _bal, e = adjust_coins(state, player, amount)
    if not okc:
        return 0, (f"（コイン付与失敗：{_ja_coin_err(e)}）" if ja else f"（金币发放失败：{e}）")
    rec["got"] += amount
    return amount, note

def cooldown_left(state, ctx, kind, seconds):
    if ctx["rule_break"]:
        return 0
    last = state.setdefault("cooldowns", {}).get(f"{kind}|{gkey(ctx)}|{ctx['uid']}", 0)
    remain = seconds - (time.time() - last)
    return int(remain) + 1 if remain > 0 else 0

def stamp_cooldown(state, ctx, kind):
    state.setdefault("cooldowns", {})[f"{kind}|{gkey(ctx)}|{ctx['uid']}"] = time.time()

def session(state, kind, ctx):
    return state.setdefault("games", {}).setdefault(kind, {}).get(gkey(ctx))

def set_session(state, kind, ctx, sess):
    state.setdefault("games", {}).setdefault(kind, {})[gkey(ctx)] = sess

def del_session(state, kind, ctx):
    state.setdefault("games", {}).setdefault(kind, {}).pop(gkey(ctx), None)

def expired(sess, ttl):
    return sess and time.time() - sess.get("started", 0) > ttl

def target_of(ctx):
    """@ 的第一个非机器人对象；没有则 None。"""
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and not m.get("bot"):
            return {"uid": str(m.get("uid") or m.get("name") or ""),
                    "name": str(m.get("name") or "群友"),
                    "raw_id": m.get("raw_id")}
    return None

def dm_action(targets):
    """targets: [(player_dict, text)] -> action dict（桥负责私聊发送）。"""
    return {"type": "dm", "targets": [
        {"uid": p["uid"], "raw_id": p.get("raw_id"), "text": t} for p, t in targets]}

DM_PLATFORMS = ("tg", "dc")

def dm_blocked(ctx, game_name):
    """QQ/微信等不能私聊群友的平台：明说，不假装。返回文案或 None。"""
    if ctx["platform"] in DM_PLATFORMS:
        return None
    return (f"🃏 {game_name}要私聊发身份/手牌，这边（QQ/微信官方）私聊不了群友，"
            f"我不假装能发。大厅可以先在这儿凑人，正式开局请去 Telegram / Discord 群里玩，"
            f"那边我能私聊每个人发牌。")

# ------------------------------------------------------------------ 扫雷
MINE_LEVELS = {"简单": (8, 8), "普通": (9, 12), "困难": (12, 28)}  # (边长, 雷数)
MINE_TTL = 15 * 60

def _mine_neighbors(r, c, n):
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                rr, cc = r + dr, c + dc
                if 0 <= rr < n and 0 <= cc < n:
                    yield rr, cc

def _mine_count(sess, r, c):
    mines = {tuple(m) for m in sess["mines"]}
    return sum(1 for x in _mine_neighbors(r, c, sess["n"]) if x in mines)

def _mine_text_board(sess, reveal=False):
    n = sess["n"]; mines = {tuple(m) for m in sess["mines"]}
    opened = {tuple(x) for x in sess["opened"]}; flags = {tuple(x) for x in sess["flags"]}
    nums = "０１２３４５６７８"
    lines = ["　" + "".join(chr(0xFF21 + c) for c in range(n))]
    for r in range(n):
        row = f"{r + 1:>2} "
        for c in range(n):
            if (r, c) in opened:
                k = _mine_count(sess, r, c)
                row += nums[k] if k else "・"
            elif reveal and (r, c) in mines:
                row += "💣"
            elif (r, c) in flags:
                row += "🚩"
            else:
                row += "⬛"
        lines.append(row)
    return "\n".join(lines)

def _mine_image(sess, reveal=False):
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    n = sess["n"]; cell = 52; pad = 44
    W = pad + n * cell + 12; H = pad + n * cell + 12
    img = Image.new("RGB", (W, H), (250, 246, 238))
    d = ImageDraw.Draw(img)
    f = get_font(26); f_small = get_font(22)
    mines = {tuple(m) for m in sess["mines"]}
    opened = {tuple(x) for x in sess["opened"]}; flags = {tuple(x) for x in sess["flags"]}
    colors = {1: (40, 90, 200), 2: (30, 140, 60), 3: (210, 50, 50), 4: (90, 40, 160),
              5: (180, 110, 20), 6: (20, 150, 150), 7: (60, 60, 60), 8: (120, 120, 120)}
    for c in range(n):
        d.text((pad + c * cell + cell // 2 - 8, 8), chr(65 + c), font=f_small, fill=(90, 70, 50))
    for r in range(n):
        d.text((10, pad + r * cell + cell // 2 - 12), str(r + 1), font=f_small, fill=(90, 70, 50))
        for c in range(n):
            x, y = pad + c * cell, pad + r * cell
            if (r, c) in opened:
                d.rectangle([x + 2, y + 2, x + cell - 2, y + cell - 2], fill=(238, 230, 214))
                k = _mine_count(sess, r, c)
                if k:
                    d.text((x + cell // 2 - 8, y + cell // 2 - 15), str(k), font=f, fill=colors[k])
            elif reveal and (r, c) in mines:
                d.rectangle([x + 2, y + 2, x + cell - 2, y + cell - 2], fill=(245, 200, 200))
                d.ellipse([x + 13, y + 13, x + cell - 13, y + cell - 13], fill=(40, 40, 40))
            else:
                d.rectangle([x + 2, y + 2, x + cell - 2, y + cell - 2], fill=(150, 190, 150))
                if (r, c) in flags:
                    d.polygon([(x + 16, y + 12), (x + 16, y + 38), (x + 36, y + 25)], fill=(220, 50, 50))
                    d.line([x + 16, y + 12, x + 16, y + 42], fill=(90, 60, 30), width=3)
    path = img_path("minesweeper")
    img.save(path, "PNG")
    return path

def _mine_status(sess, head, reveal=False):
    left = sess["mine_total"] - len(sess["flags"])
    scores = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
    score_txt = "、".join(f"{v['name']} {v['pts']}分" for _u, v in scores[:5]) or "还没人翻格"
    remain = max(0, int(MINE_TTL - (time.time() - sess["started"])))
    text = (f"{head}\n💣 扫雷（{sess['level']} {sess['n']}×{sess['n']}，共{sess['mine_total']}雷，"
            f"旗子还剩{left}面，剩{remain // 60}分{remain % 60}秒）\n"
            f"{_mine_text_board(sess, reveal)}\n贡献：{score_txt}\n"
            f"翻格 /扫雷 A1，标旗 /扫雷 旗 A1")
    r = ok(text)
    p = _mine_image(sess, reveal)
    if p:
        r["image_path"] = p
    return r

def cmd_minesweeper(state, ctx, arg):
    arg = (arg or "").strip()
    sess = session(state, "minesweeper", ctx)
    if sess and expired(sess, MINE_TTL):
        del_session(state, "minesweeper", ctx); sess = None
        if arg not in ("开局", "") and not arg.startswith("开局"):
            return ok("💣 上一局扫雷超时结束了。/扫雷 开局 再来一局。")
    if arg.startswith("开局") or (not arg and not sess):
        if sess:
            return _mine_status(sess, "💣 已经有一局在打了（一群一局），先打完这局。")
        level = next((k for k in MINE_LEVELS if k in arg), "普通")
        n, mine_total = MINE_LEVELS[level]
        sess = {"level": level, "n": n, "mine_total": mine_total, "mines": [],
                "opened": [], "flags": [], "scores": {}, "started": time.time(),
                "host": ctx["uid"]}
        set_session(state, "minesweeper", ctx, sess)
        return _mine_status(sess, f"💣 {ctx['name']} 开了一局扫雷！第一下保证不踩雷，15分钟内扫完。")
    if not sess:
        return ok("💣 还没开局。/扫雷 开局（可加 简单/普通/困难）。")
    if arg in ("状态", ""):
        return _mine_status(sess, "💣 当前棋盘：")
    if arg in ("结束", "认输"):
        del_session(state, "minesweeper", ctx)
        return _mine_status(sess, "💣 这局扫雷结束了，雷的位置揭晓：", reveal=True)
    m = re.fullmatch(r"(旗|标旗|flag)?\s*([A-Za-z])\s*(\d{1,2})", arg)
    if not m:
        return err("扫雷用法：/扫雷 开局 [简单|普通|困难]，翻格 /扫雷 A1，标旗 /扫雷 旗 A1，/扫雷 状态，/扫雷 结束。")
    c = ord(m.group(2).upper()) - 65; r = int(m.group(3)) - 1; n = sess["n"]
    if not (0 <= r < n and 0 <= c < n):
        return err(f"坐标超出棋盘（A-{chr(64 + n)}，1-{n}），你写的是 {m.group(2).upper()}{r + 1}。")
    opened = {tuple(x) for x in sess["opened"]}; flags = {tuple(x) for x in sess["flags"]}
    if m.group(1):  # 标旗
        if (r, c) in opened:
            return ok("🚩 这格已经翻开了，不用标旗。")
        if (r, c) in flags:
            flags.discard((r, c)); verb = "拔掉了旗子"
        else:
            if len(flags) >= sess["mine_total"]:
                return ok("🚩 旗子用完了，先拔一面再标。")
            flags.add((r, c)); verb = "插上了旗子"
        sess["flags"] = [list(x) for x in flags]
        return _mine_status(sess, f"🚩 {ctx['name']} 在 {chr(65 + c)}{r + 1} {verb}。")
    if (r, c) in flags:
        return ok("🚩 这格插着旗，先 /扫雷 旗 " + f"{chr(65 + c)}{r + 1} 拔掉再翻。")
    if (r, c) in opened:
        return ok("⬜ 这格已经翻开啦，换一格。")
    if not sess["mines"]:  # 首翻布雷，避开首格及邻居
        safe = {(r, c)} | set(_mine_neighbors(r, c, n))
        cells = [(rr, cc) for rr in range(n) for cc in range(n) if (rr, cc) not in safe]
        sess["mines"] = [list(x) for x in random.sample(cells, sess["mine_total"])]
    mines = {tuple(x) for x in sess["mines"]}
    if (r, c) in mines:
        del_session(state, "minesweeper", ctx)
        return _mine_status(sess, f"💥 轰！{ctx['name']} 在 {chr(65 + c)}{r + 1} 踩到雷了，这局结束。雷的位置：", reveal=True)
    # flood fill
    newly = 0; stack = [(r, c)]
    while stack:
        cell = stack.pop()
        if cell in opened or cell in flags or cell in mines:
            continue
        opened.add(cell); newly += 1
        if _mine_count(sess, *cell) == 0:
            stack.extend(_mine_neighbors(cell[0], cell[1], n))
    sess["opened"] = [list(x) for x in opened]
    rec = sess["scores"].setdefault(ctx["uid"], {"name": ctx["name"], "pts": 0})
    rec["name"] = ctx["name"]; rec["pts"] += newly
    if len(opened) >= n * n - sess["mine_total"]:
        del_session(state, "minesweeper", ctx)
        ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
        base = {"简单": 60, "普通": 100, "困难": 160}[sess["level"]]
        lines = []
        for i, (uid, v) in enumerate(ranked[:3]):
            got, note = award(state, {"uid": uid, "name": v["name"]}, int(base * (1, 0.6, 0.4)[i]),
                              rule_break=ctx["rule_break"] and uid == ctx["uid"])
            lines.append(f"{i + 1}. {v['name']} {v['pts']}分，奖励{got}金币{note}")
        return _mine_status(sess, "🎉 扫雷成功！全部安全格都翻开了。\n" + "\n".join(lines), reveal=True)
    return _mine_status(sess, f"⬜ {ctx['name']} 翻开 {chr(65 + c)}{r + 1}，连开{newly}格（+{newly}分）。")

# ------------------------------------------------------------------ 成语接龙
# 本地成语库：复用汉兜词库（batch1_games.HANDOU_WORDS）+ 本文件扩充。
try:
    from batch1_games import HANDOU_WORDS as _HANDOU
    _HANDOU_IDIOMS = [w for w, _p in _HANDOU]
except Exception:
    _HANDOU_IDIOMS = []
IDIOM_EXTRA = """一目十行 行云流水 水到渠成 成千上万 万无一失 失而复得 得心应手 手忙脚乱 乱七八糟 糟糠之妻
妻离子散 散兵游勇 勇往直前 前功尽弃 弃暗投明 明察秋毫 毫发无损 损人利己 己所不欲 欲罢不能
能工巧匠 匠心独运 运筹帷幄 幄中之谋 谋事在人 人山人海 海阔天空 空前绝后 后来居上 上下同心
心想事成 成人之美 美不胜收 收放自如 如鱼得水 水落石出 出类拔萃 萃取精华 华而不实 实事求是
是是非非 非同小可 可歌可泣 泣不成声 声东击西 西装革履 履险如夷 夷为平地 地大物博 博大精深
深谋远虑 虑事周详 详察细审 审时度势 势如破竹 竹篮打水 水深火热 热火朝天 天长地久 久而久之
之乎者也 了如指掌 掌上明珠 珠光宝气 气吞山河 河清海晏 晏然自若 若无其事 事半功倍
倍道兼程 程门立雪 雪中送炭 炭火通红 红光满面 面面俱到 到此为止 止步不前 前仆后继 继往开来
来日方长 长驱直入 入木三分 分秒必争 争分夺秒 观者如堵 堵不如疏 疏而不漏
漏网之鱼 鱼目混珠 珠联璧合 合情合理 理直气壮 壮志凌云 云开雾散 散发披肩 肩负重任 任重道远
远走高飞 飞黄腾达 达官贵人 人才辈出 出人头地 地久天长 长话短说 说三道四 四通八达 达地知根
根深蒂固 固若金汤 汤汤荡荡 荡气回肠 肠肥脑满 满载而归 归心似箭 箭在弦上 上行下效 效犬马力
力争上游 游刃有余 余音绕梁 梁上君子 子子孙孙 孙康映雪 雪兆丰年 年年有余 余生可贵 贵人多忘
忘乎所以 以身作则 则天大圣 圣贤之道 道听途说 说一不二 二话不说 说来话长 长治久安 安居乐业
业精于勤 勤能补拙 拙嘴笨舌 舌战群儒 儒雅风流 流连忘返 返老还童 童叟无欺 欺上瞒下 下不为例
例行公事 事在人为 为所欲为 为非作歹 歹徒横行 行之有效 效颦学步 步步高升 升官发财 财源广进
进退两难 难能可贵 贵耳贱目 目不转睛 睛光闪烁 烁石流金 金玉满堂 堂堂正正 正大光明 明目张胆
胆大包天 天衣无缝 缝缝补补 补天浴日 日积月累 累牍连篇 篇章华丽 丽句清词 词不达意 意气风发
发愤图强 强词夺理 理所当然 然荻读书 书声琅琅 琅嬛福地 地动山摇 摇摇欲坠 坠入深渊 渊源有自
自力更生 生龙活虎 虎头蛇尾 尾大不掉 掉以轻心 心平气和 和风细雨 雨过天晴 晴空万里 里应外合
合二为一 一举两得 得过且过 过目不忘 忘恩负义 义不容辞 辞旧迎新 新陈代谢 谢天谢地 地灵人杰
杰出人才 才高八斗 斗志昂扬 扬眉吐气 气象万千 千山万水 水天一色 色香味全 全心全意 意犹未尽
尽心尽力 力挽狂澜 澜倒波随 随波逐流 流芳百世 世外桃源 源远流长 长年累月 月明星稀 稀世珍宝
宝刀未老 老当益壮 壮士断腕 腕力过人 人定胜天 天经地义 义正辞严 严阵以待 待人接物 物以类聚
聚精会神 神采奕奕 奕奕神采 采菊东篱 篱笆墙外 外强中干 干干净净 净化心灵 灵机一动 动人心弦
弦外之音 音容笑貌 貌合神离 离经叛道 道貌岸然 然糠照薪 薪火相传 传宗接代 代代相传 传为佳话
话里有话 话不投机 机不可失 失之交臂 臂力惊人 人云亦云 云蒸霞蔚 蔚为大观 观天之道 道法自然
然则何如 如胶似漆 漆黑一团 团团圆圆 圆满成功 功成名就 就地取材 材大难用 用心良苦 苦口婆心
心照不宣 宣战布告 告老还乡 乡音未改 改邪归正 正襟危坐 坐井观天 天高云淡 淡泊名利 利令智昏
昏天黑地 地覆天翻 翻山越岭 岭南佳果 果不其然 然糠自照 照猫画虎 虎虎生威 威风凛凛 凛若冰霜
霜雪交加 加官进爵 爵位显赫 赫赫有名 名列前茅 茅塞顿开 开门见山 山穷水尽 尽善尽美 美轮美奂
奂然一新 新婚燕尔 尔虞我诈 诈败佯输 输财助边 边尘不惊 惊天动地 地老天荒 荒无人烟 烟消云散
散沙一盘 盘根错节 节衣缩食 食不果腹 腹背受敌 敌众我寡 寡不敌众 众志成城 城下之盟 盟山誓海
海誓山盟 盟约在先 先发制人 人心惶惶 惶恐不安 安然无恙 恙及无辜 辜负期望 望眼欲穿 穿针引线
线断风筝 筝鸣笛响 响彻云霄 霄壤之别 别开生面 面目一新 新仇旧恨 恨之入骨 骨肉相连 连绵不断
断章取义 义无反顾 顾全大局 局促不安 安步当车 车水马龙 龙飞凤舞 舞文弄墨 墨守成规 规行矩步
步调一致 致知格物 物极必反 反客为主 主次分明 明辨是非 非亲非故 故弄玄虚 虚怀若谷 谷贱伤农
农忙时节 节外生枝 枝繁叶茂 茂林修竹 竹报平安 安如泰山 山清水秀 秀外慧中 中流砥柱 柱石之臣
臣心如水 水乳交融 融会贯通 通情达理 理屈词穷 穷则思变 变本加厉 厉兵秣马 马到成功 功亏一篑
篑土之功 功德圆满 满面春风 风调雨顺 顺水推舟 舟车劳顿 顿开茅塞 塞翁失马 马首是瞻 瞻前顾后
后生可畏 畏首畏尾 尾随其后 后会有期 期期艾艾 艾发衰容 容光焕发 发扬光大 大显身手 手不释卷
卷土重来 来者不拒 拒之门外 外交辞令 令行禁止 止戈为武 武艺高强 强身健体 体贴入微 微不足道
道高一尺 尺短寸长 长袖善舞 舞榭歌台 台前幕后 后起之秀 秀色可餐 餐风饮露 露宿风餐 餐云卧石
石沉大海 海底捞针 针锋相对 对答如流 流言蜚语 语重心长 长篇大论 论功行赏 赏心悦目 目瞪口呆
呆若木鸡 鸡飞狗跳 跳梁小丑 丑态百出 出其不意 意在言外 外圆内方 方兴未艾 艾草飘香 香气扑鼻
鼻青脸肿 肿头肿脑 脑满肠肥 肥头大耳 耳目一新 新官上任 任劳任怨 怨天尤人 人杰地灵 灵丹妙药
药到病除 除暴安良 良辰美景 景色宜人 人寿年丰 丰衣足食 食古不化 化险为夷 夷然自若 若即若离
离乡背井 井然有序 序齿排班 班门弄斧 斧正之请 请君入瓮 瓮中捉鳖 鳖甲龟毛 毛手毛脚 脚踏实地
地广人稀 稀奇古怪 怪模怪样 样样俱全 全军覆没 没齿难忘 忘年之交 交头接耳 耳濡目染 染指垂涎
涎皮赖脸 脸红耳赤 赤子之心 心心相印 印刻在心 心猿意马 马不停蹄 蹄疾步稳 稳如泰山 山高水长
长风破浪 浪子回头 头头是道 道不拾遗 遗臭万年 年富力强 强人所难 难舍难分 分道扬镳 镳尘滚滚
滚瓜烂熟 熟能生巧 巧夺天工 工欲善事 事必躬亲 亲密无间 间不容发 发人深省 省吃俭用 用之不竭
竭泽而渔 渔翁得利 利国利民 民富国强 强弩之末 末路穷途 途穷日暮 暮鼓晨钟 钟灵毓秀 秀而不实
实至名归 归真返璞 璞玉浑金 金蝉脱壳 壳破雏出 出谋划策 策马扬鞭 鞭长莫及 及锋而试 试金石上
上善若水 水涨船高 高枕无忧 忧国忧民 民生疾苦 苦尽甘来 来龙去脉 脉脉含情 情投意合 合家欢乐
乐极生悲 悲欢离合 合浦珠还 还我河山 山盟海誓 誓死不屈 屈指可数 数一数二 二三其德 德高望重
重见天日 日新月异 异曲同工 工于心计 计上心来 来势汹汹 汹涌澎湃 澎湃激昂 昂首挺胸 胸无点墨
墨迹未干 干柴烈火 火上浇油 油然而生 生生不息 息事宁人 人面兽心 心如刀割 割袍断义 义薄云天
天花乱坠 坠欢重拾 拾人牙慧 慧心巧思 思前想后 后悔莫及 及笄之年 年逾古稀 稀有金属 属实不易
易如反掌 掌声雷动 动荡不安 安之若素 素昧平生 生死存亡 亡国之音 音信全无 无中生有 有备无患
患得患失 失魂落魄 魄散魂飞 飞蛾扑火 火树银花 花好月圆 圆桌会议 议论纷纷 纷至沓来 来者可追
追悔莫及 及瓜而代 代人受过 过河拆桥 桥归桥路 路不拾遗 遗世独立 立竿见影 影影绰绰 绰绰有余
余勇可贾 贾祸于人 人多势众 众口铄金 金口玉言 言传身教 教导有方 方枘圆凿 凿壁偷光 光阴似箭
箭无虚发 发号施令 令出如山 山崩地裂 裂土分茅 茅屋草舍 舍己为人 人才济济 济济一堂 堂皇冠冕
冕旒之贵 贵不可言 言而有信 信口开河 河东狮吼 吼声如雷 雷厉风行 行将就木 木已成舟 舟行水上
上天入地 地角天涯 涯际无边 边际效应 应接不暇 暇日无多 多多益善 善始善终 终成眷属 属望已久
久别重逢 逢凶化吉 吉祥如意 意气相投 投笔从戎 戎马生涯 涯岸自高 高高在上 上梁不正 正中下怀
怀才不遇 遇事生风 风起云涌 涌泉相报 报仇雪恨 见多识广 广开言路
路远迢迢 迢迢千里 里通外国 国泰民安 安邦定国 国色天香 香消玉殒 殒身不恤 恤孤念寡 寡言少语
语焉不详 详尽无遗 遗漏无几 几经周折 折戟沉沙 沙里淘金 金碧辉煌 煌煌巨著 著书立说 说长道短
短兵相接 接二连三 三长两短 短小精悍 悍然不顾 顾此失彼 彼竭我盈 盈满则亏 亏心事少 少见多怪
怪力乱神 神出鬼没 没完没了 了断尘缘 缘木求鱼 鱼贯而入 入乡随俗 俗不可耐 耐人寻味 味同嚼蜡
蜡炬成灰 灰飞烟灭 灭顶之灾 灾难深重 重蹈覆辙 辙乱旗靡 靡靡之音 音容宛在 在所难免 免开尊口
口若悬河 河汉无极 极目远眺 眺望远方 方圆百里 里外夹攻 攻无不克 克勤克俭 俭以养德 德才兼备
备受瞩目 目空一切 切肤之痛 痛改前非 非分之想 想入非非 非同寻常 常胜将军 军令如山 山珍海味
味美价廉 廉洁奉公 公而忘私 私心杂念 念念不忘 忘我工作 作威作福 福星高照 照本宣科 科班出身
身临其境 境由心生 生机勃勃 勃然大怒 怒发冲冠 冠冕堂皇 皇天后土 土崩瓦解 解甲归田 田园将芜
芜秽不堪 堪称一绝 绝处逢生 生不逢时 时来运转 转危为安 安营扎寨 寨栅森严 严惩不贷 贷而不还
还淳反朴 朴实无华 华丽转身 身不由己 己饥己溺 溺爱不明 明争暗斗 斗转星移 移山倒海 海枯石烂
烂醉如泥 泥牛入海 海纳百川 川流不息 息息相关 关怀备至 至高无上 上下其手 手到擒来 来之不易
易地而处 处心积虑 虑无不周 周而复始 始料未及 及早防备 备而不用 用尽心机 机谋善断 断断续续
续凫断鹤 鹤立鸡群 群龙无首 首屈一指 指鹿为马 马革裹尸 尸位素餐 餐霞饮景 景星庆云 云淡风轻
轻描淡写 写意传神 神魂颠倒 倒行逆施 施恩望报 报喜不报 安身立命 命途多舛
舛误百出 出生入死 死里逃生 生死之交 交相辉映 映雪读书 书香门第 此起彼伏
伏虎降龙 龙腾虎跃 跃跃欲试 试探虚实 实话实说 说东道西 西窗剪烛 烛光晚餐 餐后百步 步履蹒跚
跚跚来迟 迟疑不决 决一死战 战无不胜 胜券在握 握手言和 和盘托出 出言不逊 逊色不少 少壮不努力
力不从心 心力交瘁 瘁心劳力 力透纸背 背水一战 战战兢兢 兢兢业业 业余爱好 好学不倦 倦鸟知还
还乡团圆 圆颅方趾 趾高气扬 扬长而去 去伪存真 真知灼见 见义勇为 为民除害 害群之马 马马虎虎
虎视眈眈 眈眈相向 向隅而泣 泣涕如雨 雨打风吹 吹毛求疵 疵瑕必报 报效祖国 国破家亡 亡羊补牢
牢不可破 破镜重圆 圆满落幕 幕天席地 地广人多 多才多艺 艺高人胆 胆战心惊 惊慌失措 措手不及
及门弟子 子虚乌有 有口难辩 辩才无碍 碍手碍脚 脚不沾地 地利人和 和气生财 财大气粗 粗茶淡饭
饭来张口 口口相传 传经送宝 宝贵经验 验明正身 身正不怕 怕这怕那 那山那水 水秀山明 明镜高悬
悬崖勒马 马到功成 成家立业 业精于勤 勤学好问 问心无愧 愧不敢当 当机立断 断壁残垣 垣墙倾颓
颓废不振 振奋人心 心惊肉跳 跳出三界 界限分明 明察暗访 访贫问苦 苦思冥想 想方设法 法不责众
众叛亲离 离心离德 德薄才疏 疏财仗义 义气相投 投桃报李 李代桃僵 僵持不下 下里巴人 人间烟火
火眼金睛 睛明目亮 亮丽风景 景色如画 画龙点睛 睛光四射 射人先射 马放南山 山高路远 远近闻名
名扬四海 海角天涯 涯海之滨 滨海城市 市井之徒 徒有虚名 名不虚传 传道授业 业精于勤 勤俭持家
家喻户晓 晓行夜宿 宿弊一清 清风明月 月下老人 人老珠黄 黄道吉日 日理万机 机智过人 人困马乏
乏善可陈 陈词滥调 调虎离山 山清水秀 秀色可餐 餐风露宿 宿雨餐风 风餐露宿 宿弊沉疴 疴疾缠身
身手不凡 凡夫俗子 子承父业 业峻鸿绩 绩学之士 士饱马腾 腾云驾雾 雾里看花 花团锦簇 簇拥而上
上上下下 下马威风 风平浪静 静观其变 变幻莫测 测字算命 命悬一线 线索全无 无价之宝 宝刀不老
老马识途 途遥日暮 暮去朝来 来因去果 果熟蒂落 落落大方 方方面面 面红耳赤 赤胆忠心 心花怒放
放虎归山 山高水低 低三下四 四平八稳 稳扎稳打 打草惊蛇 蛇蝎心肠 肠断心碎 碎玉零珠 珠圆玉润
润物无声 声名远播 播种希望 望梅止渴 渴望成功 功名利禄 禄位高升 升堂入室 室雅人和 和颜悦色
色胆包天 天旋地转 转败为胜 胜之不武 武装到牙 牙尖嘴利 利欲熏心 心安理得 得意忘形 形影不离
离合悲欢 欢天喜地 地动山摇 摇旗呐喊 喊冤叫屈 屈打成招 招兵买马 马齿徒增 增砖添瓦 瓦釜雷鸣
鸣金收兵 兵强马壮 壮志未酬 酬功报德 德重恩弘 弘扬正气 气贯长虹 虹销雨霁 霁月光风 风花雪月
月白风清 清心寡欲 欲壑难填 填海移山 山明水秀 秀外慧中 中西合璧 璧合珠联 联袂而至 至理名言
言简意赅 赅括无遗 遗风余韵 韵味无穷 穷山恶水 水泄不通 通宵达旦 旦夕之间 间不容发 发奋图强
强颜欢笑 笑逐颜开 开天辟地 地久天长 长歌当哭 哭笑不得 得天独厚 厚德载物 物是人非 非驴非马
马首是瞻 瞻望咨嗟 嗟来之食 食肉寝皮 皮开肉绽 绽放光彩 彩云易散 散兵游勇 勇冠三军 军民鱼水
水深火热 热泪盈眶 眶中含泪 泪如雨下 下笔有神 神清气爽 爽心悦目 目不暇接 接风洗尘 尘埃落定
定国安邦 邦国之光 光彩照人 人心所向 向善而行 行善积德 德行兼备 备尝艰辛 辛勤耕耘 耘耔不辍
辍学在家 家徒四壁 壁垒森严 严于律己 己所不欲 欲速不达 达官显贵 贵人相助 助人为乐 乐善好施
施舍于人 人浮于事 事无巨细 细水长流 流光溢彩 彩虹之约 约法三章 章程明确 确凿无疑 疑神疑鬼
鬼斧神工 工整对仗 仗势欺人 人神共愤 愤愤不平 平心静气 气定神闲 闲云野鹤 鹤发童颜 颜面扫地
地平天成 成双成对 对牛弹琴 琴瑟和鸣 鸣锣开道 道高魔重 重整旗鼓 鼓舞人心 心驰神往 往事如烟
烟雨蒙蒙 蒙混过关 关门大吉 吉人天相 相得益彰 彰明较著 著名景点 点石成金 金玉良言 言之凿凿
凿凿有据 据理力争 争先恐后 后发制人 人仰马翻 翻天覆地 地覆天翻 翻江倒海 海市蜃楼 楼台亭阁
阁楼之上 上乘之作 作茧自缚 缚手缚脚 脚踏实地 地广人稀 稀世之宝 宝光四射 射石饮羽 羽毛丰满
满腹经纶 纶巾羽扇 扇风点火 火冒三丈 丈二和尚 尚方宝剑 剑拔弩张 张灯结彩 彩凤随鸦 鸦雀无声
声泪俱下 下里巴人 人云亦云 云开见日 日月如梭 梭织如飞 飞针走线 线断鸢飞 飞檐走壁 壁立千仞
仞高千尺 尺水丈波 波澜壮阔 阔步向前 前程似锦 锦上添花 花言巧语 语出惊人 人模人样 样板工程
程控电话 话里藏刀 刀光剑影 影只形单 单枪匹马 马不停蹄 蹄间三寻 寻根问底 底气十足 足智多谋
谋定后动 动如脱兔 兔死狐悲 悲天悯人 人间正道 道义之交 交浅言深 深藏不露 露才扬己 己见自封
封官许愿 愿者上钩 钩心斗角 角弓反张 张冠李戴 戴罪立功 功成身退 退避三舍 舍生取义 义无反顾
顾影自怜 怜香惜玉 玉石俱焚 焚书坑儒 儒生风范 范围之内 内忧外患 患难与共 共商国是 是古非今
今非昔比 比翼双飞 飞黄腾达 达人知命 命若悬丝 丝丝入扣 扣人心弦 弦歌不辍 辍耕垄上 上下求索
索然无味 味如鸡肋 肋骨骨折 折冲樽俎 俎上之肉 肉眼凡胎 胎死腹中 中饱私囊 囊中羞涩 涩于言辞
辞不达意 意在笔先 先斩后奏 奏凯而归 归心如箭 箭步如飞 飞来横祸 祸从口出 出口成章 章句之徒
徒劳无功 功败垂成 成败在此 枪林弹雨 雨顺风调 调兵遣将 将计就计 计穷力竭
竭尽全力 力所能及 及锋而试 试玉烧石 石破天惊 惊弓之鸟 鸟语花香 香草美人 人约黄昏 昏昏欲睡
睡眼惺忪 忪然自失 失道寡助 助桀为虐 虐待成性 性情中人 人面桃花 花开富贵 贵在坚持 持之以恒
恒久不变 变幻无常 常备不懈 懈怠之心 心灵手巧 巧舌如簧 簧鼓之声 声势浩大 大张旗鼓 鼓角齐鸣
鸣冤叫屈 屈膝求全 全力以赴 赴汤蹈火 火中取栗 栗栗危惧 惧怕三分 分崩离析 析产分家 家和万事
事在人为 为人师表 表里如一 一了百了 了无生趣 趣味横生 生搬硬套 套用公式 式微之叹 叹为观止
止于至善 善解人意 意气用事 事半功倍 倍加珍惜 惜字如金 金榜题名 名正言顺 顺理成章 章台杨柳
柳暗花明 明月清风 风清气正 正气凛然 无足轻重 重于泰山 山重水复 复旧如初
初出茅庐 庐山真面 面面相觑 觑然无言 言不由衷 衷肠难诉 诉苦连天 天南海北 北辕适楚 楚楚动人
人定胜天 天造地设 设身处地 地大物博 博闻强识 识文断字 字斟句酌 酌情处理 理顺关系 系铃解铃
铃声大作 作壁上观 观过知仁 仁者见仁 仁至义尽 尽人皆知 知足常乐 乐天知命 命里注定 定于一尊
尊师重道 道听途说 说一不二 二人世界 界线分明 明察秋毫 毫厘不差 差强人意 意兴阑珊 珊珊来迟
迟暮之年 年华似水 水性杨花 花前月下 下不为例 例外处理 理直气壮 壮气凌云 云程万里 里程碑式
式样新颖 颖悟绝伦 伦常之道 道貌岸然 然则何如 如出一辙 辙迹斑斑 斑驳陆离 离奇古怪 怪诞不经
经久不衰 衰草寒烟 烟波浩渺 渺无音信 信誓旦旦 旦种暮成 成竹在胸 胸有成竹 竹马之友 友情岁月
月朗星稀 稀里糊涂 涂脂抹粉 粉墨登场 场面宏大 大快人心 心满意足 足不出户 户枢不蠹 蠹国害民
民不聊生 生灵涂炭 炭火取栗 栗色头发 发短心长 长驱直入 入情入理 理屈词穷 穷凶极恶 恶贯满盈
盈盈一水 水光潋滟 滟滟随波 波光粼粼 粼粼波光 光怪陆离 离经叛道 道听途说 说三道四 四海为家
家破人亡 亡命之徒 徒子徒孙 孙刘联盟 盟誓之言 言而无信 信口雌黄 黄粱一梦 梦寐以求 求之不得
得寸进尺 尺璧寸阴 阴差阳错 错综复杂 杂乱无章 章法有度 度日如年 年轻力壮 壮志凌云 云开雾散
散发披肩 肩摩毂击 击鼓传花 花好月圆 圆满成功 功德无量 量力而行 行之有效 效尤之风 风行草偃
偃旗息鼓 鼓盆之戚 戚戚具尔 尔虞我诈 诈死佯活 活灵活现 现身说法 法外施仁 仁心仁术 术业有专
专心致志 志同道合 合纵连横 横冲直撞 撞破南墙 墙倒众人 推心置腹 腹有诗书 书香四溢 溢于言表
表里不一 一模一样 样样精通 通宵达旦 旦夕祸福 福祸相依 依依不舍 舍近求远 远亲近邻 邻里和睦
睦邻友好 好景不长 长话短说 说长道短 短小精悍 悍然不顾 顾名思义 义正词严 严以律己 己所不欲
欲罢不能 能者多劳 劳苦功高 高瞻远瞩 瞩目成就 就事论事 事出有因 因小失大 大智若愚 愚不可及
及早准备 备战备荒 荒诞不经 经天纬地 地覆天翻 翻然悔悟 悟道参禅 禅心静气 气冲斗牛 牛刀小试
试金之石 石沉大海 海阔天空 空穴来风 风声鹤唳 唳天之鹤 鹤立鸡群 群策群力 力排众议 议论风生
生死攸关 关怀备至 至善至美 美不胜收 收获颇丰 丰功伟绩 绩学之士 士别三日 日新月异 异想天开
开卷有益 益国利民 民安国泰 泰然自若 若无其事 事在必行 行云流水 水到渠成 成千上万 万紫千红
红颜薄命 命途多舛 舛途坎坷 坷垃满地 地利人和 和风细雨 雨后春笋 笋芽初露 露宿风餐 餐云卧石
石破天惊 惊天动地 地动山摇 摇摇晃晃 晃晃悠悠 悠然自得 得意洋洋 洋洋大观 观者云集 集思广益
益寿延年 年年有余 余音袅袅 袅袅炊烟 烟雾缭绕 绕梁三日 日月星辰 辰光熹微 微乎其微 微言大义
义无反顾 顾全大局 局外之人 人山人海 海誓山盟 盟约已定 定海神针 针尖麦芒 芒刺在背 背信弃义
义愤填膺 膺箓受图 图穷匕见 见缝插针 针锋相对 对症下药 药石之言 言简意赅 赅博无遗 遗世独立
立身处世 世事洞明 明心见性 性命攸关 关门闭户 户户皆知 知人善任 任人唯贤 贤良方正 正本清源
源头活水 水乳交融 融为一体 体大思精 精益求精 精诚团结 结草衔环 环环相扣 扣人心弦 弦外之音
音容笑貌 貌美如花 花容月貌 貌合神离 离鸾别凤 凤毛麟角 角逐群雄 雄心壮志 志存高远 远见卓识
识途老马 马到成功 功成名就 就地取材 材疏学浅 浅尝辄止 止步不前 前车之鉴 鉴往知来 来日方长
长治久安 安居乐业 业精于勤 勤能补拙 拙于言辞 辞严义正 正气浩然 然糠照薪 薪尽火传 传为美谈
谈笑风生 生龙活虎 虎啸龙吟 吟风弄月 月明星稀 稀世珍宝 宝贵财富 富贵荣华 华灯初上 上下同心
心心相印 印信昭昭 昭然若揭 揭竿而起 起死回生 生生不息 息息相关 关怀备至 至高无上 上善若水
水滴石穿 穿云裂石 石破天惊 惊心动魄 魄力十足 足智多谋 谋事在人 人定胜天 天道酬勤 勤学苦练
练就本领 领袖群伦 伦常纲纪 纪律严明 明辨是非 非同小可 可乘之机 机不可失 失之交臂 臂力过人
人中龙凤 凤凰于飞 飞蛾投火 火光冲天 天翻地覆 覆水难收 收放自如 如日中天 天高地厚 厚积薄发
发奋图强 强身健体 体贴入微 微不足道 道听途说 说一不二 二话不说 说来话长 长话短说 说东道西
西装革履 履险如夷 夷为平地 地大物博 博大精深 深谋远虑 虑事周详 详察细审 审时度势 势如破竹
竹篮打水 水深火热 热火朝天 天长地久 久而久之 之乎者也 了如指掌 掌上明珠 珠光宝气
气吞山河 河清海晏 晏然自若 若无其事 事半功倍 倍道兼程 程门立雪 雪中送炭 炭火通红 红光满面
面面俱到 到此为止 止步不前 前仆后继 继往开来 来日方长 长驱直入 入木三分 分秒必争 争分夺秒
""".split()
IDIOMS = sorted(set(_HANDOU_IDIOMS) | {w for w in IDIOM_EXTRA if len(w) == 4})
IDIOM_SET = set(IDIOMS)
IDIOM_BY_FIRST = {}
for _w in IDIOMS:
    IDIOM_BY_FIRST.setdefault(_w[0], []).append(_w)
IDIOM_TTL_TURN = 120  # 每步限时秒

def _idiom_settle(state, ctx, sess, reason, reason_ja=None):
    ja = _is_ja(ctx)
    ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
    if ja:
        lines = [f"🐉 四字熟語しりとり終了（{reason_ja or reason}）、全部で{len(sess['chain'])}個つながりました：{' → '.join(sess['chain'][-8:])}"]
    else:
        lines = [f"🐉 成语接龙结束（{reason}），共接了 {len(sess['chain'])} 个：{' → '.join(sess['chain'][-8:])}"]
    for i, (uid, v) in enumerate(ranked[:3]):
        got, note = award(state, {"uid": uid, "name": v["name"]}, (80, 50, 30)[i],
                          rule_break=ctx["rule_break"] and uid == ctx["uid"], ja=ja)
        if ja:
            lines.append(f"{i + 1}. {v['name']} {v['pts']}点、報酬{got}コイン{note}")
        else:
            lines.append(f"{i + 1}. {v['name']} {v['pts']}分，奖励{got}金币{note}")
    if not ranked:
        lines.append("まだ誰も得点していません。" if ja else "还没人得分。")
    return ok("\n".join(lines))

def cmd_idiom_chain(state, ctx, arg):
    arg = (arg or "").strip()
    ja = _is_ja(ctx)
    # 日文子指令归一(直调子模块时也认;dispatch 已映射时无影响)
    arg = {"開始": "开局", "終了": "结束", "状態": "状态", "ヒント": "提示",
           "降参": "认输"}.get(arg, arg)
    sess = session(state, "idiom_chain", ctx)
    if sess and time.time() - sess["last_at"] > IDIOM_TTL_TURN and arg != "开局":
        del_session(state, "idiom_chain", ctx)
        return _idiom_settle(state, ctx, sess, "超时没人接上",
                             "時間切れで誰も続けられませんでした")
    if arg == "开局" or (not arg and not sess):
        if sess:
            if ja:
                return ok(f"🐉 すでにしりとり中です。次は「{sess['chain'][-1][-1]}」から始まる四字熟語を答えてください：/四字熟語しりとり <四字熟語>。")
            return ok(f"🐉 已经在接龙了，当前要接「{sess['chain'][-1][-1]}」字开头：/成语接龙 <成语>。")
        starts = [w for w in IDIOMS if len(IDIOM_BY_FIRST.get(w[-1], [])) >= 3]
        first = random.choice(starts or IDIOMS)
        sess = {"chain": [first], "scores": {}, "last_uid": "", "last_at": time.time(),
                "started": time.time()}
        set_session(state, "idiom_chain", ctx, sess)
        if ja:
            return ok(f"🐉 四字熟語しりとり開始！ルール：前の四字熟語の最後の漢字から始まる四字熟語（中国語の成語、漢字4文字）を答えてください。"
                      f"私から「{first}」、次は「{first[-1]}」から始まる熟語です。1手{IDIOM_TTL_TURN}秒以内、速いほど高得点。"
                      f"/四字熟語しりとり <四字熟語>、思いつかなければ /四字熟語しりとり ヒント。")
        return ok(f"🐉 成语接龙开局！我先出「{first}」，请接「{first[-1]}」开头的成语，"
                  f"每步限时{IDIOM_TTL_TURN}秒，越快分越高。/成语接龙 <成语>，想不出 /成语接龙 提示。")
    if not sess:
        if ja:
            return ok("🐉 まだ始まっていません。/四字熟語しりとり 開始 してください。")
        return ok("🐉 还没开局。/成语接龙 开局。")
    if arg in ("状态", ""):
        remain = max(0, int(IDIOM_TTL_TURN - (time.time() - sess["last_at"])))
        ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
        if ja:
            score_txt = "、".join(f"{v['name']} {v['pts']}点" for _u, v in ranked[:5]) or "まだ誰も得点していません"
            return ok(f"🐉 現在{len(sess['chain'])}個つながっています。前は「{sess['chain'][-1]}」、"
                      f"次は「{sess['chain'][-1][-1]}」から、残り{remain}秒。\n得点：{score_txt}")
        score_txt = "、".join(f"{v['name']} {v['pts']}分" for _u, v in ranked[:5]) or "还没人得分"
        return ok(f"🐉 已接{len(sess['chain'])}个，上一个「{sess['chain'][-1]}」，"
                  f"接「{sess['chain'][-1][-1]}」开头，还剩{remain}秒。\n得分：{score_txt}")
    if arg in ("结束", "认输"):
        del_session(state, "idiom_chain", ctx)
        return _idiom_settle(state, ctx, sess, f"{ctx['name']} 喊停",
                             f"{ctx['name']}さんが終了を宣言しました")
    if arg == "提示":
        cands = [w for w in IDIOM_BY_FIRST.get(sess["chain"][-1][-1], []) if w not in sess["chain"]]
        if not cands:
            if ja:
                return ok(f"🐉 「{sess['chain'][-1][-1]}」から始まる熟語は辞書で続けられなくなりました。みんなの勝ちです。/四字熟語しりとり 終了 で精算してください。")
            return ok(f"🐉 「{sess['chain'][-1][-1]}」开头的成语词库里接不下去了，这局算大家赢。/成语接龙 结束 结算。")
        hint = random.choice(cands)
        if ja:
            return ok(f"🐉 ヒント：「{hint[0]}{hint[1]}…」が使えます（ヒントを使った手は得点半分です）。")
        return ok(f"🐉 提示：「{hint[0]}{hint[1]}…」可以接（用了提示这步分减半）。")
    word = re.sub(r"[^一-鿿]", "", arg)
    if len(word) != 4:
        if ja:
            return err(f"しりとりは漢字4文字の四字熟語で答えてください。入力は「{arg}」でした。")
        return err(f"接龙要四字成语，你写的是「{arg}」。")
    need = sess["chain"][-1][-1]
    if word[0] != need:
        if ja:
            return ok(f"🐉 「{need}」から始まる熟語が必要です。「{word}」は「{word[0]}」から始まるのでつながりません。")
        return ok(f"🐉 要接「{need}」开头的成语，「{word}」是「{word[0]}」开头，接不上。")
    if word in sess["chain"]:
        if ja:
            return ok(f"🐉 「{word}」はこのゲームですでに使われました。別の熟語にしてください。")
        return ok(f"🐉 「{word}」这局已经用过了，换一个。")
    if word not in IDIOM_SET:
        if ja:
            return ok(f"🐉 ローカルの四字熟語辞書に「{word}」が見つからないので認められません。よくある熟語で試すか、/四字熟語しりとり ヒント をどうぞ。")
        return ok(f"🐉 本地成语库里查不到「{word}」，不敢认。换个常见成语试试，或 /成语接龙 提示。")
    if sess["last_uid"] == ctx["uid"] and not ctx["rule_break"]:
        if ja:
            return ok(f"🐉 {ctx['name']}さんは直前に答えたばかりです。他の人にも答えさせてあげてください。")
        return ok(f"🐉 {ctx['name']} 刚接过一个，让别人也接一手吧。")
    remain = max(0, IDIOM_TTL_TURN - (time.time() - sess["last_at"]))
    pts = 10 + int(remain // 12)
    sess["chain"].append(word); sess["last_uid"] = ctx["uid"]; sess["last_at"] = time.time()
    rec = sess["scores"].setdefault(ctx["uid"], {"name": ctx["name"], "pts": 0})
    rec["name"] = ctx["name"]; rec["pts"] += pts
    nxt = [w for w in IDIOM_BY_FIRST.get(word[-1], []) if w not in sess["chain"]]
    if not nxt:
        del_session(state, "idiom_chain", ctx)
        return _idiom_settle(state, ctx, sess, f"「{word}」把龙接死了，{ctx['name']} 绝杀",
                             f"「{word}」で続けられなくなり、{ctx['name']}さんの決め手になりました")
    if ja:
        return ok(f"🐉 {ctx['name']}さん「{word}」+{pts}点（合計{rec['pts']}点）。"
                  f"次は「{word[-1]}」から始まる熟語、{IDIOM_TTL_TURN}秒以内です。")
    return ok(f"🐉 {ctx['name']} 接「{word}」+{pts}分（共{rec['pts']}分）。"
              f"下一个接「{word[-1]}」开头，{IDIOM_TTL_TURN}秒内。")

# ------------------------------------------------------------------ 找茬
# 本地生成图：左右两幅简笔画场景，5 处不同，网格 A-D × 1-4 抢答坐标。
SPOT_TTL = 10 * 60
SPOT_SLOTS = [
    ("太阳", 0, 0, "sun"), ("云朵", 2, 0, "cloud"), ("小鸟", 3, 0, "bird"),
    ("房子", 1, 1, "house"), ("大树", 3, 1, "tree"), ("窗户", 0, 1, "window"),
    ("花朵", 0, 3, "flower"), ("小猫", 2, 3, "cat"), ("栅栏", 1, 3, "fence"),
    ("气球", 3, 3, "balloon"), ("星星", 1, 0, "star"), ("蘑菇", 0, 2, "mushroom"),
    ("小船", 2, 2, "boat"), ("月亮", 3, 2, "moon"), ("蝴蝶", 1, 2, "butterfly"),
]
SPOT_DIFF_KINDS = ["变色了", "不见了", "多了一个", "变大了", "位置挪了"]
SPOT_COLORS = [(245, 180, 40), (255, 255, 255), (70, 90, 160), (240, 200, 160), (70, 170, 80),
               (120, 160, 210), (240, 110, 160), (250, 160, 90), (170, 120, 80), (230, 70, 70),
               (250, 210, 60), (220, 70, 60), (150, 100, 60), (250, 225, 120), (170, 110, 220)]
SPOT_ALT = [(230, 70, 70), (180, 210, 240), (230, 120, 60), (170, 210, 170), (240, 180, 60),
            (240, 160, 190), (120, 190, 240), (120, 120, 120), (90, 170, 120), (80, 160, 230),
            (240, 130, 180), (90, 170, 90), (230, 90, 90), (200, 200, 200), (80, 200, 170)]

def _spot_draw_shape(d, kind, x, y, s, color, scale=1.0, dx=0, dy=0):
    import math
    x, y, s = x + dx, y + dy, s * scale
    if kind == "sun":
        d.ellipse([x, y, x + s, y + s], fill=color)
        for a in range(8):
            d.line([x + s / 2 + math.cos(a * 0.785) * s * 0.62,
                    y + s / 2 + math.sin(a * 0.785) * s * 0.62,
                    x + s / 2 + math.cos(a * 0.785) * s * 0.85,
                    y + s / 2 + math.sin(a * 0.785) * s * 0.85], fill=color, width=5)
    elif kind == "cloud":
        for ox, oy, r in [(0, 0.3, 0.55), (0.35, 0.1, 0.7), (0.65, 0.35, 0.5)]:
            d.ellipse([x + ox * s, y + oy * s, x + (ox + r) * s, y + (oy + r * 0.7) * s], fill=color)
    elif kind == "bird":
        d.arc([x, y, x + s * 0.55, y + s * 0.6], 200, 340, fill=color, width=6)
        d.arc([x + s * 0.45, y, x + s, y + s * 0.6], 200, 340, fill=color, width=6)
    elif kind == "house":
        d.rectangle([x + s * 0.15, y + s * 0.45, x + s * 0.85, y + s], fill=color)
        d.polygon([(x, y + s * 0.45), (x + s / 2, y), (x + s, y + s * 0.45)], fill=(200, 80, 60))
        d.rectangle([x + s * 0.42, y + s * 0.68, x + s * 0.6, y + s], fill=(120, 80, 40))
    elif kind == "tree":
        d.rectangle([x + s * 0.45, y + s * 0.6, x + s * 0.58, y + s], fill=(120, 80, 40))
        d.ellipse([x + s * 0.1, y, x + s * 0.9, y + s * 0.7], fill=color)
    elif kind == "window":
        d.rectangle([x + s * 0.15, y + s * 0.15, x + s * 0.85, y + s * 0.85], outline=color, width=6)
        d.line([x + s / 2, y + s * 0.15, x + s / 2, y + s * 0.85], fill=color, width=4)
        d.line([x + s * 0.15, y + s / 2, x + s * 0.85, y + s / 2], fill=color, width=4)
    elif kind == "flower":
        for ox, oy in [(0.5, 0.15), (0.2, 0.4), (0.8, 0.4), (0.35, 0.65), (0.65, 0.65)]:
            d.ellipse([x + (ox - 0.18) * s, y + (oy - 0.18) * s,
                       x + (ox + 0.18) * s, y + (oy + 0.18) * s], fill=color)
        d.ellipse([x + s * 0.38, y + s * 0.3, x + s * 0.62, y + s * 0.54], fill=(255, 210, 60))
        d.line([x + s / 2, y + s * 0.6, x + s / 2, y + s], fill=(60, 160, 60), width=5)
    elif kind == "cat":
        d.ellipse([x + s * 0.15, y + s * 0.3, x + s * 0.85, y + s], fill=color)
        d.polygon([(x + s * 0.25, y + s * 0.35), (x + s * 0.3, y), (x + s * 0.45, y + s * 0.28)], fill=color)
        d.polygon([(x + s * 0.75, y + s * 0.35), (x + s * 0.7, y), (x + s * 0.55, y + s * 0.28)], fill=color)
        d.ellipse([x + s * 0.35, y + s * 0.55, x + s * 0.45, y + s * 0.65], fill=(40, 40, 40))
        d.ellipse([x + s * 0.58, y + s * 0.55, x + s * 0.68, y + s * 0.65], fill=(40, 40, 40))
    elif kind == "fence":
        for i in range(4):
            d.rectangle([x + i * s * 0.26, y + s * 0.25, x + i * s * 0.26 + s * 0.16, y + s], fill=color)
        d.rectangle([x, y + s * 0.45, x + s, y + s * 0.58], fill=color)
    elif kind == "balloon":
        d.ellipse([x + s * 0.2, y, x + s * 0.8, y + s * 0.7], fill=color)
        d.line([x + s / 2, y + s * 0.7, x + s / 2, y + s], fill=(90, 90, 90), width=3)
    elif kind == "star":
        pts = []
        for i in range(10):
            r = s * 0.5 if i % 2 == 0 else s * 0.22
            a = -math.pi / 2 + i * math.pi / 5
            pts.append((x + s / 2 + r * math.cos(a), y + s / 2 + r * math.sin(a)))
        d.polygon(pts, fill=color)
    elif kind == "mushroom":
        d.pieslice([x, y, x + s, y + s * 0.9], 180, 360, fill=color)
        d.rectangle([x + s * 0.38, y + s * 0.45, x + s * 0.62, y + s], fill=(245, 235, 220))
        d.ellipse([x + s * 0.3, y + s * 0.15, x + s * 0.45, y + s * 0.3], fill=(255, 255, 255))
    elif kind == "boat":
        d.polygon([(x, y + s * 0.65), (x + s, y + s * 0.65),
                   (x + s * 0.8, y + s), (x + s * 0.2, y + s)], fill=color)
        d.polygon([(x + s * 0.5, y), (x + s * 0.5, y + s * 0.6), (x + s * 0.85, y + s * 0.6)],
                  fill=(255, 255, 255), outline=(150, 150, 150))
    elif kind == "moon":
        d.ellipse([x + s * 0.15, y, x + s * 0.85, y + s * 0.85], fill=color)
        d.ellipse([x + s * 0.4, y - s * 0.05, x + s, y + s * 0.7], fill=(200, 228, 250))
    elif kind == "butterfly":
        d.ellipse([x, y + s * 0.1, x + s * 0.5, y + s * 0.6], fill=color)
        d.ellipse([x + s * 0.5, y + s * 0.1, x + s, y + s * 0.6], fill=color)
        d.ellipse([x + s * 0.1, y + s * 0.55, x + s * 0.48, y + s * 0.95], fill=color)
        d.ellipse([x + s * 0.52, y + s * 0.55, x + s * 0.9, y + s * 0.95], fill=color)
        d.line([x + s / 2, y + s * 0.15, x + s / 2, y + s * 0.9], fill=(60, 60, 60), width=5)

def _spot_image(sess, reveal=False):
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    cell = 130; panel = cell * 4; pad = 40; gap = 30
    W = pad * 2 + panel * 2 + gap; H = pad + panel + 30
    img = Image.new("RGB", (W, H), (200, 228, 250))
    d = ImageDraw.Draw(img)
    f = get_font(24)
    diffs = {x["slot"]: x for x in sess["diffs"]}
    for side in (0, 1):
        ox = pad + side * (panel + gap)
        d.rectangle([ox, pad, ox + panel, pad + panel], fill=(200, 228, 250),
                    outline=(120, 140, 160), width=3)
        d.rectangle([ox, pad + panel * 0.78, ox + panel, pad + panel], fill=(150, 205, 140))
        for i, (name, col, row, kind) in enumerate(SPOT_SLOTS):
            x = ox + col * cell + 18; y = pad + row * cell + 18; s = cell - 36
            color = SPOT_COLORS[i]
            diff = diffs.get(i)
            if side == 1 and diff:
                if diff["kind"] == "不见了":
                    continue
                if diff["kind"] == "变色了":
                    color = SPOT_ALT[i]
                elif diff["kind"] == "变大了":
                    _spot_draw_shape(d, kind, x - 12, y - 12, s, color, scale=1.28); continue
                elif diff["kind"] == "位置挪了":
                    _spot_draw_shape(d, kind, x, y, s, color, dx=26, dy=-14); continue
                elif diff["kind"] == "多了一个":
                    _spot_draw_shape(d, kind, x, y, s, color)
                    _spot_draw_shape(d, kind, x + 34, y + 30, s * 0.55, SPOT_ALT[i]); continue
            _spot_draw_shape(d, kind, x, y, s, color)
        for c in range(4):
            d.line([ox + c * cell, pad, ox + c * cell, pad + panel], fill=(255, 255, 255), width=2)
            if f:
                d.text((ox + c * cell + cell // 2 - 8, 8), chr(65 + c), font=f, fill=(70, 90, 110))
        for r in range(4):
            d.line([ox, pad + r * cell, ox + panel, pad + r * cell], fill=(255, 255, 255), width=2)
            if side == 0 and f:
                d.text((12, pad + r * cell + cell // 2 - 12), str(r + 1), font=f, fill=(70, 90, 110))
        if reveal:
            for diff in sess["diffs"]:
                _n, col, row, _k = SPOT_SLOTS[diff["slot"]]
                x, y = ox + col * cell, pad + row * cell
                d.ellipse([x + 6, y + 6, x + cell - 6, y + cell - 6], outline=(230, 40, 40), width=5)
    path = img_path("spotdiff")
    img.save(path, "PNG")
    return path

def cmd_spot_diff(state, ctx, arg):
    arg = (arg or "").strip()
    sess = session(state, "spot_diff", ctx)
    if sess and expired(sess, SPOT_TTL):
        del_session(state, "spot_diff", ctx); sess = None
        if arg != "开局":
            return ok("🔍 上一局找茬超时结束了。/找茬 开局 再来。")
    if arg == "开局" or (not arg and not sess):
        if sess:
            r = ok(f"🔍 已经有一局找茬了，还剩{5 - len(sess['found'])}处没找到。/找茬 <坐标> 抢答。")
            p = _spot_image(sess)
            if p: r["image_path"] = p
            return r
        seen = set(); uniq = []
        for i in random.sample(range(len(SPOT_SLOTS)), len(SPOT_SLOTS)):
            coord = (SPOT_SLOTS[i][1], SPOT_SLOTS[i][2])
            if coord not in seen:
                seen.add(coord); uniq.append(i)
            if len(uniq) == 5:
                break
        sess = {"diffs": [{"slot": i, "kind": k} for i, k in
                          zip(uniq, random.sample(SPOT_DIFF_KINDS, 5))],
                "found": [], "scores": {}, "started": time.time(), "host": ctx["uid"]}
        set_session(state, "spot_diff", ctx, sess)
        r = ok("🔍 找茬开局！左右两图有 5 处不同，找到一处就报坐标，比如 /找茬 B2。"
               "每处20分，10分钟内找完。")
        p = _spot_image(sess)
        if p: r["image_path"] = p
        return r
    if not sess:
        return ok("🔍 还没开局。/找茬 开局。")
    if arg in ("状态", ""):
        r = ok(f"🔍 还剩{5 - len(sess['found'])}处没找到。/找茬 <坐标> 抢答，比如 /找茬 B2。")
        p = _spot_image(sess)
        if p: r["image_path"] = p
        return r
    if arg == "提示":
        left = [x for x in sess["diffs"] if x["slot"] not in sess["found"]]
        x = random.choice(left)
        _n, col, row, _k = SPOT_SLOTS[x["slot"]]
        return ok(f"🔍 提示：有一处在第{row + 1}行{'左半边' if col < 2 else '右半边'}，是「{x['kind']}」那类。")
    if arg in ("结束", "揭晓"):
        del_session(state, "spot_diff", ctx)
        desc = "；".join(f"{chr(65 + SPOT_SLOTS[x['slot']][1])}{SPOT_SLOTS[x['slot']][2] + 1} "
                         f"{SPOT_SLOTS[x['slot']][0]}{x['kind']}" for x in sess["diffs"])
        r = ok(f"🔍 揭晓，5处不同是：{desc}。")
        p = _spot_image(sess, reveal=True)
        if p: r["image_path"] = p
        return r
    m = re.fullmatch(r"([A-Da-d])\s*([1-4])", arg)
    if not m:
        return err("找茬用法：/找茬 开局，抢答 /找茬 B2（列A-D行1-4），/找茬 提示，/找茬 结束。")
    cd = cooldown_left(state, ctx, "spot_guess", 5)
    if cd:
        return ok(f"🔍 {ctx['name']} 猜太快啦，{cd}秒后再报。")
    stamp_cooldown(state, ctx, "spot_guess")
    col, row = ord(m.group(1).upper()) - 65, int(m.group(2)) - 1
    hit = next((x for x in sess["diffs"]
                if SPOT_SLOTS[x["slot"]][1] == col and SPOT_SLOTS[x["slot"]][2] == row), None)
    coord = f"{chr(65 + col)}{row + 1}"
    if not hit:
        return ok(f"🔍 {coord} 这里两边一样，不是不同处。再看看。")
    if hit["slot"] in sess["found"]:
        return ok(f"🔍 {coord} 这处已经被找到了，换一处。")
    sess["found"].append(hit["slot"])
    rec = sess["scores"].setdefault(ctx["uid"], {"name": ctx["name"], "pts": 0})
    rec["name"] = ctx["name"]; rec["pts"] += 20
    name = SPOT_SLOTS[hit["slot"]][0]
    if len(sess["found"]) >= 5:
        del_session(state, "spot_diff", ctx)
        ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
        lines = []
        for i, (uid, v) in enumerate(ranked[:3]):
            got, note = award(state, {"uid": uid, "name": v["name"]}, (80, 50, 30)[i],
                              rule_break=ctx["rule_break"] and uid == ctx["uid"])
            lines.append(f"{i + 1}. {v['name']} {v['pts']}分，奖励{got}金币{note}")
        r = ok(f"🎉 {ctx['name']} 找到最后一处（{coord} {name}{hit['kind']}），5处全找到了！\n"
               + "\n".join(lines))
        p = _spot_image(sess, reveal=True)
        if p: r["image_path"] = p
        return r
    return ok(f"✅ {ctx['name']} 找到一处：{coord} {name}{hit['kind']}（+20分）。"
              f"还剩{5 - len(sess['found'])}处。")

# ------------------------------------------------------------------ 真心话大冒险（清洁题库）
TRUTH_BANK = [
"最近一次让你笑出声的小事是什么？", "你手机里最舍不得删的一张照片拍的是什么？",
"小时候最想长大当什么？现在还想吗？", "你最近单曲循环的一首歌是什么？",
"说一个你假装懂、其实一直没搞懂的东西。", "你最拿手的一道菜是什么？翻车过吗？",
"最近一次熬夜是为了什么？", "你有什么一直想学但还没开始的技能？",
"说一个你收藏了很久却从没用过的东西。", "你最喜欢的季节和理由？",
"最近收到的一句夸奖是什么？", "你有什么奇怪但好用的生活小习惯？",
"如果明天放假一天，你最想怎么过？", "你最近一次被感动到是什么事？",
"说一个你小时候深信不疑、长大才发现是假的事。", "你包里现在最没用但一直带着的东西是啥？",
"最近一次运动是什么时候、做了什么？", "你最想去的一个地方和理由？",
"说一个你最近学会的新词或新梗。", "你有什么别人觉得难、你觉得简单的事？",
"最近一次让你觉得「啊，活着真好」的瞬间？", "你最喜欢自己身上的哪个优点？",
"说一个你一直想改掉的小毛病。", "你最近在追的番/剧/游戏是什么，推荐吗？",
"如果能和任意虚构角色吃一顿饭，你选谁、聊什么？", "你小时候最怕什么？现在还怕吗？",
"最近一次花钱买快乐买了什么？值吗？", "说一个你偷偷练习过的小技能。",
"你最喜欢的天气和对应的想做的事？", "最近一次和老朋友联系聊了什么？",
]
DARE_BANK = [
"用播音腔念一句「今天的风儿甚是喧嚣」发语音或打字带语气。", "模仿一种动物叫三声（打字拟声也行）。",
"用三个词夸一下上一位发言的群友。", "把头像换成一张搞笑图保持10分钟（自愿，不换就发一张搞笑图）。",
"用rap的节奏打一句自我介绍。", "学机器人说话发三条消息。", "给群里任意一人发一句彩虹屁。",
"用左手（或非惯用手）打一句完整的话发出来。", "模仿天气预报播报你所在城市的天气。",
"把最近一条朋友圈/动态的文案念出来（没有就编一条）。", "用方言（或假装方言）说一句「我爱这个群」。",
"做一个鬼脸自拍发群里（不方便就发一个鬼脸表情包）。", "唱两句你最拿手的歌（语音或打歌词带音调标记）。",
"用肢体语言（打字描述动作）表演「企鹅走路」。", "给锐喵起一个新外号并说明理由。",
"模仿游戏NPC的语气发一条任务公告。", "用倒装句说三句话。", "学猫叫并配一句猫的内心独白。",
"把你的昵称倒过来读三遍打出来。", "用新闻联播腔播报「群里有人抽中大冒险」。",
"表演一个「被老板叫去办公室」的反应（打字版）。", "用五个表情包讲一个小故事。",
"模仿一种乐器的声音打字拟声十秒。", "对着镜子说「我最帅/我最美」并汇报感受。",
"用古文腔说一句现代话，比如把「点外卖」说成古文。", "学小狗摇尾巴的样子描述出来并配拟声。",
"把上一条群消息用翻译腔（机翻味）重说一遍。", "做十个深蹲并汇报完成（量力而行）。",
"用播客主持人的语气介绍一下你自己。", "模仿闹钟响了又被按掉的全过程（打字版）。",
]

# 日文题库(2026-12-18 全译): 与 TRUTH_BANK/DARE_BANK 同序各30题。
TRUTH_BANK_JA = [
"最近、声を出して笑った小さな出来事は？", "スマホで一番消せない写真には何が写っている？",
"小さい頃、大人になったら何になりたかった？今もそう思う？", "最近リピート再生している曲は？",
"分かったふりをしているけど、実はずっと分かっていないものは？", "一番得意な料理は？失敗したことはある？",
"最近夜更かしした理由は？", "ずっと学びたいけどまだ始めていないスキルは？",
"長く集めているのに一度も使っていないものは？", "一番好きな季節とその理由は？",
"最近もらった褒め言葉は？", "変だけど便利な生活の習慣はある？",
"明日1日休みになったら、一番何をしたい？", "最近感動した出来事は？",
"小さい頃信じ切っていたけど、大人になって嘘だと分かったことは？", "今バッグに入っている一番役に立たないのに持ち歩いているものは？",
"最近運動したのはいつ、何をした？", "一番行きたい場所とその理由は？",
"最近覚えた新しい言葉やネタは？", "他の人は難しいと言うけど、自分は簡単だと思うことは？",
"最近「ああ、生きててよかった」と思った瞬間は？", "自分の長所で一番好きなところは？",
"ずっと直したい小さな癖は？", "最近追っているアニメ・ドラマ・ゲームは？おすすめ？",
"架空のキャラと食事できるなら誰と何を話す？", "小さい頃一番怖かったものは？今も怖い？",
"最近「幸せを買った」買い物は何？価値はあった？", "こっそり練習している小さなスキルは？",
"一番好きな天気と、その日にしたいことは？", "最近旧友と連絡して何を話した？",
]
DARE_BANK_JA = [
"アナウンサー風に「今日の風は実に騒がしい」と読んでください（ボイスでも、雰囲気のある文字でも可）。", "動物の鳴き真似を3回してください（文字の擬音でも可）。",
"直前に発言したメンバーを3つの言葉で褒めてください。", "アイコンを面白い画像に10分だけ変えてください（任意。変えない場合は面白い画像を1枚投稿）。",
"ラップのリズムで自己紹介を1文打ってください。", "ロボットみたいな話し方で3回メッセージを送ってください。", "グループの誰か1人にベタ褒めの言葉を送ってください。",
"左手（または利き手じゃない方）で完全な文を1つ打って送ってください。", "天気予報キャスター風に、自分の街の天気を伝えてください。",
"最近のSNS投稿の文面を読み上げてください（なければ1つ作ってください）。", "方言（関西弁風の真似でも可）で「このグループが大好き」と言ってください。",
"変顔の自撮りをグループに送ってください（難しければ変顔スタンプで可）。", "一番得意な歌を2フレーズ歌ってください（ボイス、または音程記号付きの歌詞でも可）。",
"「ペンギンの歩き方」を動作の説明（文字）で演じてください。", "鋭にゃんに新しいあだ名をつけて、理由も説明してください。",
"ゲームのNPCみたいな口調でクエストのお知らせを1つ送ってください。", "倒置法で3文話してください。", "猫の鳴き真似をして、猫の心の声も添えてください。",
"自分のニックネームを逆さまに3回読んで打ってください。", "ニュースキャスター風に「グループの誰かが挑戦を引いた」と伝えてください。",
"「上司にオフィスへ呼ばれた」ときの反応を演じてください（文字版）。", "スタンプ5つで小さな物語を作ってください。",
"楽器の音を文字の擬音で10秒まねしてください。", "鏡に向かって「私は一番かっこいい／かわいい」と言って、感想を報告してください。",
"現代の言葉を古文風に言ってください。例えば「出前を頼む」を古文風に。", "子犬がしっぽを振る様子を説明して、擬音も添えてください。",
"直前のグループメッセージを翻訳調（機械翻訳っぽく）で言い直してください。", "スクワットを10回して完了を報告してください（無理のない範囲で）。",
"ポッドキャストの司会者みたいな口調で自己紹介してください。", "目覚ましが鳴って止められるまでを演じてください（文字版）。",
]

def cmd_truth_dare(state, ctx, arg):
    arg = (arg or "").strip()
    ja = _is_ja(ctx)
    wait = cooldown_left(state, ctx, "truth_dare", 10)
    if wait:
        if ja:
            return ok("引くのが速すぎます。%d秒後にまた引いてください。" % wait)
        return ok("抽太快啦，%d秒后再抽。" % wait)
    stamp_cooldown(state, ctx, "truth_dare")
    if "真心话" in arg or "真実" in arg:
        kind, bank = ("真実", TRUTH_BANK_JA) if ja else ("真心话", TRUTH_BANK)
    elif "大冒险" in arg or "挑戦" in arg:
        kind, bank = ("挑戦", DARE_BANK_JA) if ja else ("大冒险", DARE_BANK)
    elif ja:
        kind, bank = random.choice([("真実", TRUTH_BANK_JA), ("挑戦", DARE_BANK_JA)])
    else:
        kind, bank = random.choice([("真心话", TRUTH_BANK), ("大冒险", DARE_BANK)])
    tgt = target_of(ctx)
    who = tgt["name"] if tgt else ctx["name"]
    if ja:
        text = "%sさんが【%s】を引きました：%s" % (who, kind, random.choice(bank))
        text += "\n（健全な質問集です。答えたくなければ /真実か挑戦か で引き直せます。クールダウン10秒）"
        return ok(text)
    text = "%s 抽到【%s】：%s" % (who, kind, random.choice(bank))
    text += "\n（清洁题库，不想答可以 /真心话大冒险 换一题，10秒冷却）"
    return ok(text)

# ------------------------------------------------------------------ 猜剪影
SIL_TTL = 5 * 60
SIL_SKIP_DIRS = {"涩图", "草图", "草", "梗图", "grass", "meme"}

def _gallery_chars():
    if not os.path.isdir(GALLERY):
        return {}
    out = {}
    for d in os.listdir(GALLERY):
        if d in SIL_SKIP_DIRS:
            continue
        dd = os.path.join(GALLERY, d)
        if os.path.isdir(dd):
            imgs = [os.path.join(dd, f) for f in os.listdir(dd)
                    if f.lower().endswith((".jpg", ".png", ".webp"))]
            if imgs:
                out[d] = imgs
    return out

def _alias_map():
    out = {}
    try:
        a = json.load(open(ALIASES_F, encoding="utf-8"))
        for game in ("genshin", "starrail"):
            for alias, char in (a.get(game) or {}).items():
                out[str(alias)] = str(char)
        for alias, char in (a.get("learned") or {}).items():
            out[str(alias)] = str(char)
    except Exception:
        pass
    return out

def _sil_image(sess):
    try:
        from PIL import Image, ImageFilter
    except Exception:
        return None
    try:
        im = Image.open(sess["image"]).convert("RGB")
    except Exception:
        return None
    level = sess["hint_level"]
    if sess["mode"] == "局部":
        frac = (0.32, 0.45, 0.65, 0.85)[level]
        w, h = im.size
        cw, ch = int(w * frac), int(h * frac)
        x = int(sess["crop"][0] * (w - cw))
        y = int(sess["crop"][1] * (h - ch))
        out = im.crop((x, y, x + cw, y + ch)).resize((640, int(640 * ch / max(cw, 1))))
        if level == 0:
            out = out.filter(ImageFilter.GaussianBlur(3))
    else:
        im.thumbnail((640, 640))
        gray = im.convert("L")
        mask = gray.point(lambda v: 0 if v < 150 else 255)
        sil = Image.new("RGB", im.size, (35, 35, 45))
        bg = Image.new("RGB", im.size, (245, 242, 238))
        out = Image.composite(sil, bg, mask.point(lambda v: 255 - v))
        if level >= 1:
            out = Image.blend(out, im, (0.25, 0.5, 0.8)[level - 1])
        out = out.filter(ImageFilter.GaussianBlur(1.2 if level == 0 else 0.6))
    path = img_path("silhouette")
    out.save(path, "PNG")
    return path

def cmd_silhouette(state, ctx, arg):
    arg = (arg or "").strip()
    sess = session(state, "silhouette", ctx)
    if sess and expired(sess, SIL_TTL):
        del_session(state, "silhouette", ctx)
        if not arg.startswith("开局"):
            return ok("👤 上一局猜剪影超时了，答案是「%s」。/猜剪影 开局 再来。" % sess["char"])
        sess = None
    if arg.startswith("开局") or (not arg and not sess):
        if sess:
            r = ok("👤 已经有一局在猜了。/猜剪影 猜 <角色名>，猜不出 /猜剪影 提示。")
            p = _sil_image(sess)
            if p:
                r["image_path"] = p
            return r
        chars = _gallery_chars()
        if not chars:
            return ok("👤 本地图库现在是空的，出不了题。等图库补齐了再玩。")
        char = random.choice(list(chars))
        if "局部" in arg:
            mode = "局部"
        elif "剪影" in arg:
            mode = "剪影"
        else:
            mode = random.choice(["剪影", "局部"])
        sess = {"char": char, "image": random.choice(chars[char]), "mode": mode,
                "hint_level": 0, "wrong": 0, "crop": [random.random(), random.random()],
                "started": time.time(), "host": ctx["uid"]}
        set_session(state, "silhouette", ctx, sess)
        r = ok("👤 猜剪影开局（%s模式）！图里是哪个角色？/猜剪影 猜 <角色名>（别名也认），"
               "5分钟内猜中。猜错5次自动给提示。" % mode)
        p = _sil_image(sess)
        if p:
            r["image_path"] = p
        return r
    if not sess:
        return ok("👤 还没开局。/猜剪影 开局（可加 剪影/局部）。")
    if arg in ("状态", ""):
        r = ok("👤 %s模式，已猜错%d次，提示等级%d/3。" % (sess["mode"], sess["wrong"], sess["hint_level"]))
        p = _sil_image(sess)
        if p:
            r["image_path"] = p
        return r
    if arg == "提示":
        if sess["hint_level"] >= 3:
            return ok("👤 提示到头啦，再透一点：名字是%d个字，首字「%s」。"
                      % (len(sess["char"]), sess["char"][0]))
        sess["hint_level"] += 1
        r = ok("👤 提示来了（等级%d/3），图变清楚一点了，奖励也少一点。" % sess["hint_level"])
        p = _sil_image(sess)
        if p:
            r["image_path"] = p
        return r
    if arg in ("结束", "揭晓"):
        del_session(state, "silhouette", ctx)
        return ok("👤 揭晓：是「%s」。/猜剪影 开局 再来一局。" % sess["char"],
                  image_path=sess["image"])
    guess = re.sub(r"^猜\s*", "", arg).strip()
    if not guess:
        return err("猜剪影用法：/猜剪影 开局 [剪影|局部]，/猜剪影 猜 <角色名>，/猜剪影 提示，/猜剪影 结束。")
    resolved = _alias_map().get(guess, guess)
    if resolved == sess["char"] or guess == sess["char"]:
        del_session(state, "silhouette", ctx)
        base = (100, 80, 60, 40)[sess["hint_level"]]
        got, note = award(state, ctx, base, rule_break=ctx["rule_break"])
        return ok("🎉 %s 猜中了！就是「%s」，奖励%d金币%s。"
                  % (ctx["name"], sess["char"], got, note), image_path=sess["image"])
    sess["wrong"] += 1
    r = ok("👤 「%s」不对哦（已猜错%d次）。" % (guess, sess["wrong"]))
    if sess["wrong"] % 5 == 0 and sess["hint_level"] < 3:
        sess["hint_level"] += 1
        r["text"] += "\n猜错满5次，自动提示（等级%d/3），图变清楚一点了。" % sess["hint_level"]
        p = _sil_image(sess)
        if p:
            r["image_path"] = p
    return r
# ------------------------------------------------------------------ 20问
TWENTY_ATTRS = [
    ("alive", ["活", "生物", "生命"], "是活的"), ("animal", ["动物"], "是动物"),
    ("plant", ["植物"], "是植物"), ("edible", ["能吃", "吃的", "食物"], "能吃"),
    ("electronic", ["电器", "电子", "用电", "插电"], "是电器/电子产品"),
    ("big", ["比手大", "大件", "很大"], "比手大"), ("indoor", ["室内", "屋里", "家里"], "常见于室内"),
    ("natural", ["天然", "自然", "大自然"], "天然的"), ("manmade", ["人造", "人工", "制造"], "人造的"),
    ("wearable", ["能穿", "穿的", "衣服"], "能穿戴"), ("vehicle", ["交通工具", "能开", "能坐"], "是交通工具"),
    ("round", ["圆形", "圆的", "球形"], "是圆的"), ("metal", ["金属", "铁的"], "含金属"),
    ("wheels", ["轮子", "轮胎"], "有轮子"), ("fly", ["会飞", "飞的"], "会飞"),
    ("water", ["水里", "水中", "游泳"], "和水有关"), ("sound", ["声音", "会响", "音乐"], "会发声"),
    ("light", ["发光", "照明", "亮"], "会发光"), ("cold", ["冷", "冰"], "是冷的"),
    ("hot", ["热", "烫"], "是热的"), ("paper", ["纸"], "是纸做的"),
    ("screen", ["屏幕", "显示屏"], "有屏幕"), ("furniture", ["家具"], "是家具"),
    ("tool", ["工具"], "是工具"), ("toy", ["玩具"], "是玩具"),
]
def _tq(**kw):
    base = {k: False for k, _w, _n in TWENTY_ATTRS}
    base.update(kw)
    return base
TWENTY_BANK = [
    ("猫", _tq(alive=True, animal=True, indoor=True, natural=True, sound=True)),
    ("苹果", _tq(plant=True, edible=True, natural=True, round=True)),
    ("手机", _tq(electronic=True, manmade=True, indoor=True, metal=True, sound=True, light=True, screen=True)),
    ("自行车", _tq(manmade=True, vehicle=True, metal=True, wheels=True)),
    ("冰箱", _tq(electronic=True, manmade=True, big=True, indoor=True, metal=True, cold=True)),
    ("雨伞", _tq(manmade=True, metal=True, tool=True)),
    ("太阳", _tq(natural=True, big=True, round=True, light=True, hot=True)),
    ("书", _tq(manmade=True, indoor=True, paper=True)),
    ("椅子", _tq(manmade=True, big=True, indoor=True, furniture=True)),
    ("飞机", _tq(manmade=True, big=True, vehicle=True, metal=True, wheels=True, fly=True, sound=True)),
    ("鱼", _tq(alive=True, animal=True, natural=True, water=True, edible=True)),
    ("西瓜", _tq(plant=True, edible=True, natural=True, big=True, round=True)),
    ("眼镜", _tq(manmade=True, wearable=True, metal=True)),
    ("吉他", _tq(manmade=True, big=True, indoor=True, sound=True)),
    ("雪人", _tq(manmade=True, big=True, cold=True, water=True)),
    ("灯泡", _tq(electronic=True, manmade=True, indoor=True, metal=True, light=True, hot=True, round=True)),
    ("鞋子", _tq(manmade=True, wearable=True)),
    ("月亮", _tq(natural=True, big=True, round=True, light=True, cold=True)),
    ("蛋糕", _tq(edible=True, manmade=True, indoor=True, round=True)),
    ("风扇", _tq(electronic=True, manmade=True, indoor=True, metal=True, sound=True, round=True)),
    ("大树", _tq(alive=True, plant=True, natural=True, big=True)),
    ("钥匙", _tq(manmade=True, metal=True, tool=True, sound=True)),
    ("足球", _tq(manmade=True, round=True, toy=True)),
    ("火车", _tq(manmade=True, big=True, vehicle=True, metal=True, wheels=True, sound=True, light=True)),
    ("冰淇淋", _tq(edible=True, manmade=True, cold=True)),
    ("牙刷", _tq(manmade=True, indoor=True, tool=True)),
    ("蝴蝶", _tq(alive=True, animal=True, natural=True, fly=True)),
    ("电视", _tq(electronic=True, manmade=True, big=True, indoor=True, metal=True, sound=True, light=True, screen=True)),
    ("帽子", _tq(manmade=True, wearable=True)),
    ("蜡烛", _tq(manmade=True, indoor=True, light=True, hot=True)),
]
TWENTY_TTL = 15 * 60

def cmd_twenty_q(state, ctx, arg):
    arg = (arg or "").strip()
    sess = session(state, "twenty_q", ctx)
    if sess and expired(sess, TWENTY_TTL):
        del_session(state, "twenty_q", ctx)
        if arg != "开局":
            return ok(f"❓ 上一局20问超时了，答案是「{sess['answer']}」。/20问 开局 再来。")
        sess = None
    if arg == "开局" or (not arg and not sess):
        if sess:
            return ok(f"❓ 已经在玩了，已问{sess['asked']}/20个问题。直接 /20问 <问题> 提问。")
        name, attrs = random.choice(TWENTY_BANK)
        sess = {"answer": name, "attrs": attrs, "asked": 0, "history": [],
                "started": time.time(), "host": ctx["uid"]}
        set_session(state, "twenty_q", ctx, sess)
        return ok("❓ 20问开局！我想好了一样东西（答案已冻结，不会偷改），你们最多问20个是非问题，"
                  "我只答「是/否/无关」。比如 /20问 是活的吗、/20问 能吃吗、/20问 是电器吗；"
                  "有把握了 /20问 猜 猫。")
    if not sess:
        return ok("❓ 还没开局。/20问 开局。")
    if arg in ("状态", ""):
        hist = "\n".join(sess["history"][-10:]) or "还没问过"
        return ok(f"❓ 已问{sess['asked']}/20。\n{hist}")
    if arg in ("结束", "揭晓"):
        del_session(state, "twenty_q", ctx)
        return ok(f"❓ 揭晓：是「{sess['answer']}」。/20问 开局 再来。")
    if arg.startswith("猜"):
        guess = arg[1:].strip()
        if not guess:
            return err("猜的时候要写东西，比如 /20问 猜 猫。")
        sess["asked"] += 1
        if guess == sess["answer"]:
            del_session(state, "twenty_q", ctx)
            base = 60 + max(0, 20 - sess["asked"]) * 4
            got, note = award(state, ctx, base, rule_break=ctx["rule_break"])
            return ok(f"🎉 {ctx['name']} 猜中了，就是「{sess['answer']}」！"
                      f"用了{sess['asked']}问，奖励{got}金币{note}。")
        if sess["asked"] >= 20:
            del_session(state, "twenty_q", ctx)
            return ok(f"❓ 20问用完了，还没猜中。答案是「{sess['answer']}」。")
        sess["history"].append(f"猜「{guess}」→ 不是（第{sess['asked']}问）")
        return ok(f"❓ 不是「{guess}」（第{sess['asked']}/20问），继续问。")
    matched = None
    for key, words, label in TWENTY_ATTRS:
        if any(w in arg for w in words):
            matched = (key, label); break
    if not matched:
        labels = "、".join(n for _k, _w, n in TWENTY_ATTRS[:12])
        return ok(f"❓ 这个问题我没法用是/否回答（无关，不扣次数）。可以问这类：{labels}…，"
                  f"比如 /20问 是活的吗。")
    sess["asked"] += 1
    key, label = matched
    ans = "是" if sess["attrs"].get(key) else "否"
    sess["history"].append(f"{label}？→ {ans}（第{sess['asked']}问）")
    if sess["asked"] >= 20:
        del_session(state, "twenty_q", ctx)
        return ok(f"❓ {ans}。20问用完了，答案是「{sess['answer']}」。")
    return ok(f"❓ {ans}。（第{sess['asked']}/20问）")

# ------------------------------------------------------------------ 人生重开
LIFE_TALENTS = [
("天生丽质", "颜值+3", {"颜值": 3}), ("过目不忘", "智力+3", {"智力": 3}),
("钢筋铁骨", "体质+3", {"体质": 3}), ("含着金汤匙", "家境+4", {"家境": 4}),
("乐天派", "快乐+3", {"快乐": 3}), ("卷王附体", "智力+2 体质-1", {"智力": 2, "体质": -1}),
("运动健将", "体质+2 颜值+1", {"体质": 2, "颜值": 1}),
("社交达人", "快乐+2 颜值+1", {"快乐": 2, "颜值": 1}),
("理财小能手", "家境+2 智力+1", {"家境": 2, "智力": 1}),
("夜猫子", "快乐+1 体质-1 智力+1", {"快乐": 1, "体质": -1, "智力": 1}),
("佛系青年", "快乐+2 家境-1", {"快乐": 2, "家境": -1}),
("颜值担当", "颜值+2 快乐+1", {"颜值": 2, "快乐": 1}),
("学霸光环", "智力+2 快乐-1", {"智力": 2, "快乐": -1}),
("养生达人", "体质+2 快乐+1", {"体质": 2, "快乐": 1}),
("天选打工人", "家境+1 体质+1 快乐-1", {"家境": 1, "体质": 1, "快乐": -1}),
("艺术细胞", "颜值+1 快乐+2", {"颜值": 1, "快乐": 2}),
("欧皇附体", "全属性+1", {"颜值": 1, "智力": 1, "体质": 1, "家境": 1, "快乐": 1}),
("非酋本酋", "快乐-2 家境+2", {"快乐": -2, "家境": 2}),
("干饭人", "体质+1 快乐+2", {"体质": 1, "快乐": 2}),
("熬夜冠军", "体质-2 智力+2", {"体质": -2, "智力": 2}),
("长寿基因", "体质+2", {"体质": 2}), ("记忆大师", "智力+2", {"智力": 2}),
("家里有矿", "家境+3 快乐-1", {"家境": 3, "快乐": -1}),
("小透明", "快乐+1 颜值-1", {"快乐": 1, "颜值": -1}),
]
LIFE_EVENTS = [
((0, 3), "你学会了走路，摔了个屁股墩，全家笑翻。", {"快乐": 1}, None),
((0, 3), "你抓周抓到了一本书，家里人直呼有出息。", {"智力": 1}, None),
((4, 6), "幼儿园里你成了孩子王，玩具都归你管。", {"快乐": 1}, None),
((4, 6), "你把邻居家的花拔了，被拎着耳朵道歉。", {"快乐": -1}, None),
((7, 12), "你考试拿了双百，奖状贴满了墙。", {"智力": 1, "快乐": 1}, ("智力", 6)),
((7, 12), "你迷上了打游戏，作业本上全是涂鸦。", {"快乐": 1, "智力": -1}, None),
((7, 12), "运动会上你跑了第一名，成了班级明星。", {"体质": 1, "快乐": 1}, ("体质", 6)),
((7, 12), "你偷偷养了一只仓鼠，藏在书包里带去学校。", {"快乐": 1}, None),
((13, 18), "你考上了重点高中，家里摆了三桌。", {"智力": 1, "家境": 1}, ("智力", 7)),
((13, 18), "青春期的你开始注意形象，镜子前一站半小时。", {"颜值": 1}, None),
((13, 18), "你组了个乐队，在学校晚会上大出风头。", {"快乐": 2, "颜值": 1}, None),
((13, 18), "你沉迷小说，语文成绩反而突飞猛进。", {"智力": 1}, None),
((13, 18), "你和死党约定一起考同一所大学。", {"快乐": 1}, None),
((19, 25), "你考上了心仪的大学，开启了新地图。", {"智力": 1, "快乐": 1}, ("智力", 6)),
((19, 25), "你开始兼职打工，第一笔工资请爸妈吃了饭。", {"家境": 1, "快乐": 1}, None),
((19, 25), "你谈了一场甜甜的恋爱。", {"快乐": 2}, ("颜值", 6)),
((19, 25), "你失恋了，躲在被窝里哭了一晚，第二天照常上课。", {"快乐": -1}, None),
((19, 25), "你参加了马拉松，跑完全程腿抖了三天。", {"体质": 1, "快乐": 1}, None),
((26, 35), "你升职加薪，成了部门骨干。", {"家境": 2, "快乐": 1}, ("智力", 7)),
((26, 35), "你创业了，第一年差点把裤子赔掉。", {"家境": -2, "快乐": -1}, None),
((26, 35), "你的小店火了，排队的人绕了半条街。", {"家境": 3, "快乐": 1}, ("家境", 6)),
((26, 35), "你结婚了，婚礼上哭得比新娘还惨。", {"快乐": 2}, None),
((26, 35), "你买了房，背上了三十年房贷，痛并快乐着。", {"家境": 1, "快乐": -1}, ("家境", 7)),
((26, 35), "你开始健身，腹肌若隐若现。", {"体质": 1, "颜值": 1}, None),
((26, 35), "你熬夜加班成了常态，发际线悄悄后退。", {"体质": -1, "颜值": -1}, None),
((36, 50), "你的孩子出生了，你第一次体会到什么叫牵挂。", {"快乐": 2}, None),
((36, 50), "你成了行业里小有名气的人物。", {"家境": 2, "快乐": 1}, ("智力", 8)),
((36, 50), "你投资赚了一笔，提前还清了房贷。", {"家境": 2, "快乐": 1}, None),
((36, 50), "体检报告亮了红灯，你开始戒酒戒熬夜。", {"体质": -1}, None),
((36, 50), "你带全家去旅行，拍了一千多张照片。", {"快乐": 2, "家境": -1}, None),
((36, 50), "你学会了钓鱼，周末雷打不动去水库。", {"快乐": 1}, None),
((51, 65), "你退休了，广场舞跳得比谁都带劲。", {"快乐": 1, "体质": 1}, None),
((51, 65), "你抱上了孙子/孙女，笑得合不拢嘴。", {"快乐": 2}, None),
((51, 65), "你写起了回忆录，写着写着自己先哭了。", {"智力": 1, "快乐": 1}, None),
((51, 65), "你和老伴去补拍了婚纱照。", {"快乐": 2, "颜值": 1}, None),
((51, 65), "你成了小区棋王，谁来挑战都铩羽而归。", {"智力": 1, "快乐": 1}, None),
((66, 200), "你九十多岁还能自己下楼买菜，邻居都羡慕。", {"快乐": 1}, ("体质", 7)),
((66, 200), "你把一辈子的故事讲给重孙听，讲了一遍又一遍。", {"快乐": 1}, None),
((66, 200), "你和老朋友们喝茶聊天，感慨这辈子值了。", {"快乐": 2}, None),
((66, 200), "你学会了用智能手机视频通话，天天和晚辈聊天。", {"智力": 1, "快乐": 1}, None),
]
LIFE_ATTRS = ["颜值", "智力", "体质", "家境", "快乐"]

def _life_summary(sess):
    a = sess["attrs"]
    total = sum(a.values())
    if sess.get("dead"):
        if total >= 45:
            title = "传奇一生"
        elif total >= 38:
            title = "圆满人生"
        elif total >= 30:
            title = "平凡是福"
        elif total >= 22:
            title = "坎坷但精彩"
        else:
            title = "下辈子再战"
        return ("🕯️ 你享年%d岁。最终属性：" % sess["age"]
                + " ".join("%s%d" % (k, a[k]) for k in LIFE_ATTRS)
                + "（总分%d），评价【%s】。天赋「%s」。" % (total, title, sess["talent"]))
    return ("🌱 %d岁，属性：" % sess["age"]
            + " ".join("%s%d" % (k, a[k]) for k in LIFE_ATTRS)
            + "，天赋「%s」。" % sess["talent"])

def cmd_life_restart(state, ctx, arg):
    arg = (arg or "").strip()
    key = "%s|%s" % (gkey(ctx), ctx["uid"])
    lives = state.setdefault("life", {})
    sess = lives.get(key)
    if arg in ("开局", "重开") or (not arg and not sess):
        if sess and not sess.get("dead") and arg not in ("开局", "重开"):
            return ok(_life_summary(sess) + "\n/人生重开 推进 继续过日子。")
        talents = random.sample(LIFE_TALENTS, 3)
        attrs = {k: random.randint(2, 8) for k in LIFE_ATTRS}
        sess = {"age": 0, "attrs": attrs, "talent": "",
                "choices": [t[0] for t in talents], "dead": False,
                "started": time.time(), "rewarded": False}
        lives[key] = sess
        lines = ["🌱 %s 人生重开！初始属性：" % ctx["name"]
                 + " ".join("%s%d" % (k, attrs[k]) for k in LIFE_ATTRS),
                 "抽到3个天赋，选一个："]
        for i, (name, desc, _m) in enumerate(talents, 1):
            lines.append("%d. 【%s】%s" % (i, name, desc))
        lines.append("/人生重开 选 1（选完 /人生重开 推进 开始过日子）")
        return ok("\n".join(lines))
    if not sess:
        return ok("🌱 还没开局。/人生重开 开局。")
    if arg.startswith("选"):
        if sess["talent"]:
            return ok("🌱 已经选了天赋「%s」。/人生重开 推进 开始过日子。" % sess["talent"])
        m = re.search(r"[1-3]", arg)
        if not m:
            return err("选天赋要写编号，比如 /人生重开 选 1。")
        name = sess["choices"][int(m.group(0)) - 1]
        _n, desc, mods = next(t for t in LIFE_TALENTS if t[0] == name)
        sess["talent"] = name
        for k, v in mods.items():
            sess["attrs"][k] = max(0, min(12, sess["attrs"][k] + v))
        return ok("🌱 选了天赋【%s】（%s）。%s\n/人生重开 推进 一次过10年。"
                  % (name, desc, _life_summary(sess)))
    if arg in ("状态", ""):
        if not sess["talent"]:
            return ok("🌱 还没选天赋：/人生重开 选 1/2/3（%s）。" % "、".join(sess["choices"]))
        tail = "\n/人生重开 开局 再活一世。" if sess["dead"] else "\n/人生重开 推进 继续。"
        return ok(_life_summary(sess) + tail)
    if arg in ("结束", "放弃"):
        lives.pop(key, None)
        return ok("🌱 这辈子先到这儿。/人生重开 开局 再活一世。")
    if arg.startswith("推进") or arg in ("继续", "过日子"):
        if not sess["talent"]:
            return ok("🌱 先选天赋：/人生重开 选 1/2/3。")
        if sess["dead"]:
            return ok(_life_summary(sess) + "\n/人生重开 开局 再活一世。")
        m = re.search(r"(\d+)", arg)
        years = max(1, min(30, int(m.group(1)))) if m else 10
        lines = []
        for _ in range(years):
            sess["age"] += 1
            age = sess["age"]
            death_p = 0.0
            if age > 55:
                death_p = (age - 55) * 0.006 + max(0, 6 - sess["attrs"]["体质"]) * 0.01
            if age >= 105 or random.random() < death_p:
                sess["dead"] = True
                lines.append("%d岁：你在睡梦中安详离世，儿孙满堂。" % age)
                break
            if random.random() < 0.55:
                cands = [e for e in LIFE_EVENTS if e[0][0] <= age <= e[0][1]
                         and (e[3] is None or sess["attrs"][e[3][0]] >= e[3][1])]
                if cands:
                    _r, text, mods, _c = random.choice(cands)
                    for k, v in mods.items():
                        sess["attrs"][k] = max(0, min(12, sess["attrs"][k] + v))
                    lines.append("%d岁：%s" % (age, text))
        if not lines:
            lines.append("%d岁：平平淡淡又一年。" % sess["age"])
        out = "\n".join(lines) + "\n" + _life_summary(sess)
        if sess["dead"] and not sess["rewarded"]:
            sess["rewarded"] = True
            total = sum(sess["attrs"].values())
            got, note = award(state, ctx, min(100, 20 + total), rule_break=ctx["rule_break"])
            out += "\n🎁 这一世奖励%d金币%s。/人生重开 开局 再活一世。" % (got, note)
        elif not sess["dead"]:
            out += "\n/人生重开 推进 继续过日子。"
        return ok(out)
    return err("人生重开用法：/人生重开 开局，/人生重开 选 1，/人生重开 推进 [年数]，/人生重开 状态。")
# ------------------------------------------------------------------ 波长
WAVELENGTH_BANK = [
    ("冷", "热", [("冰箱", 8), ("冰淇淋", 15), ("空调房", 30), ("温水", 50), ("被窝", 68), ("火锅", 85), ("桑拿房", 95)]),
    ("安静", "吵闹", [("图书馆", 5), ("深夜的街道", 18), ("办公室", 45), ("菜市场", 78), ("演唱会前排", 92), ("装修现场", 97)]),
    ("便宜", "昂贵", [("一根辣条", 6), ("一杯奶茶", 25), ("一双球鞋", 55), ("一台手机", 78), ("一辆小汽车", 95)]),
    ("慢", "快", [("蜗牛", 3), ("乌龟", 12), ("骑自行车", 45), ("高铁", 82), ("飞机", 95), ("光", 100)]),
    ("软", "硬", [("棉花糖", 5), ("枕头", 18), ("橡皮", 45), ("木头", 72), ("石头", 90), ("钻石", 100)]),
    ("小", "大", [("蚂蚁", 4), ("猫", 30), ("大象", 78), ("鲸鱼", 92), ("地球", 100)]),
    ("无聊", "刺激", [("等公交", 15), ("开会", 25), ("看电影", 55), ("过山车", 88), ("蹦极", 97)]),
    ("难吃", "美味", [("苦瓜汁", 12), ("白米饭", 45), ("红烧肉", 80), ("满汉全席", 96)]),
    ("弱", "强", [("蚂蚁", 5), ("普通人", 45), ("运动员", 70), ("大象", 88), ("超级英雄", 100)]),
    ("旧", "新", [("古董", 5), ("二手手机", 35), ("刚买的衣服", 80), ("刚出厂的车", 95)]),
]
WAVE_TTL = 5 * 60

def cmd_wavelength(state, ctx, arg):
    arg = (arg or "").strip()
    sess = session(state, "wavelength", ctx)
    if sess and expired(sess, WAVE_TTL):
        del_session(state, "wavelength", ctx); sess = None
        if arg != "开局":
            return ok(f"🌊 上一局波长超时了，答案位置是{sess['pos']}。/波长 开局 再来。")
    if arg == "开局" or (not arg and not sess):
        if sess:
            return ok(f"🌊 已经在玩了：光谱「{sess['left']} ←→ {sess['right']}」，线索「{sess['clue']}」，"
                      f"已{len(sess['guesses'])}人猜。/波长 猜 <0-100>。")
        left, right, clues = random.choice(WAVELENGTH_BANK)
        clue, pos = random.choice(clues)
        sess = {"left": left, "right": right, "clue": clue, "pos": pos,
                "guesses": {}, "started": time.time(), "host": ctx["uid"]}
        set_session(state, "wavelength", ctx, sess)
        return ok(f"🌊 波长开局！光谱：{left}（0）←→ {right}（100）。"
                  f"线索词是「{clue}」，它在光谱上大概哪个位置？/波长 猜 <0-100>，每人一次，"
                  f"猜满5人或主持人 /波长 揭晓。")
    if not sess:
        return ok("🌊 还没开局。/波长 开局。")
    if arg in ("状态", ""):
        return ok(f"🌊 光谱「{sess['left']} ←→ {sess['right']}」，线索「{sess['clue']}」，"
                  f"已{len(sess['guesses'])}人猜。/波长 猜 <0-100>。")
    if arg in ("揭晓", "结束"):
        return _wave_reveal(state, ctx, sess)
    m = re.search(r"(\d{1,3})", arg)
    if not m:
        return err("波长用法：/波长 开局，/波长 猜 <0-100>，/波长 揭晓。")
    pos = int(m.group(1))
    if pos > 100:
        return err("位置要在0-100之间。")
    if ctx["uid"] in sess["guesses"] and not ctx["rule_break"]:
        return ok(f"🌊 {ctx['name']} 已经猜过了（{sess['guesses'][ctx['uid']]['pos']}），等揭晓吧。")
    sess["guesses"][ctx["uid"]] = {"name": ctx["name"], "pos": pos}
    if len(sess["guesses"]) >= 5:
        return _wave_reveal(state, ctx, sess)
    return ok(f"🌊 {ctx['name']} 猜了{pos}（已{len(sess['guesses'])}人猜，满5人自动揭晓）。")

def _wave_reveal(state, ctx, sess):
    del_session(state, "wavelength", ctx)
    if not sess["guesses"]:
        return ok(f"🌊 还没人猜就揭晓啦，答案位置是{sess['pos']}（线索「{sess['clue']}」）。")
    ranked = sorted(sess["guesses"].items(), key=lambda kv: abs(kv[1]["pos"] - sess["pos"]))
    lines = [f"🌊 揭晓！「{sess['clue']}」在光谱「{sess['left']}←→{sess['right']}」的位置是 {sess['pos']}。"]
    for i, (uid, v) in enumerate(ranked):
        diff = abs(v["pos"] - sess["pos"])
        zone = "🎯正中靶心" if diff <= 5 else "很接近" if diff <= 12 else "有点偏" if diff <= 25 else "偏远了"
        line = f"{i + 1}. {v['name']} 猜{v['pos']}，差{diff}（{zone}）"
        if i == 0:
            got, note = award(state, {"uid": uid, "name": v["name"]},
                              100 if diff <= 5 else 70 if diff <= 12 else 40,
                              rule_break=ctx["rule_break"] and uid == ctx["uid"])
            line += f"，奖励{got}金币{note}"
        lines.append(line)
    return ok("\n".join(lines))

# ------------------------------------------------------------------ 荒诞法庭
COURT_BANK = [
    ("一只橘猫", "偷吃了邻居家的三条小鱼干",
     ["案发现场有橘色猫毛", "被告嘴角沾着鱼干碎屑", "监控显示被告当晚在窗台晒月亮，没下楼"], False),
    ("扫地机器人", "半夜三点在客厅开派对吵醒全家",
     ["机器人日志显示凌晨在充电", "客厅地毯上有圆形轨迹", "邻居家装修的电钻声传了三条街"], False),
    ("一棵大树", "故意把叶子掉进游泳池",
     ["秋天到了，叶子自然脱落", "被告根部发现一封道歉信（风吹来的）", "泳池管理员上周请假没捞叶子"], False),
    ("冰箱里的布丁", "自己长腿跑到了餐桌上",
     ["布丁包装上有牙印", "室友的嘴角有布丁渍", "冰箱门监控显示凌晨有人开过冰箱"], False),
    ("一只鸽子", "在广场上抢游客的薯条",
     ["三名游客指认被告", "被告翅膀下藏着薯条包装", "被告表示：那是它用咕咕声换来的"], True),
    ("闹钟", "故意在周末早上六点响",
     ["闹钟设定显示周一到周五", "主人周五晚上误触了开关", "闹钟电池快没电了，走时不准"], False),
    ("一朵云", "在野餐时故意飘过来下雨",
     ["气象台提前发了降雨预报", "被告形状像一只羊，毫无恶意", "野餐的人没带伞还选了露天"], False),
    ("金鱼", "在鱼缸里搞地下组织密谋越狱",
     ["鱼缸水面有规律的气泡", "被告每天对着缸壁吐泡泡像在发信号", "其实它只是在呼吸"], False),
    ("一双袜子", "洗完后只剩一只，另一只潜逃",
     ["洗衣机滚筒夹层发现失踪袜子", "被告全程保持沉默（因为是袜子）", "主人自己把另一只塞进了沙发缝"], False),
    ("月亮", "偷走了太阳的光芒冒充自己发光",
     ["科学证据：月亮反射太阳光", "被告每晚准时出现，从不缺席", "太阳本人表示不介意"], False),
    ("一只蚊子", "在耳边嗡嗡了一整夜",
     ["受害者手臂上有三个包", "被告被当场抓获（拍扁了）", "被告同伙还在窗帘后潜伏"], True),
    ("打印机", "关键时刻卡纸报复主人",
     ["纸盒里塞了受潮的纸", "主人三个月没清理过打印机", "打印机表示它也很委屈"], False),
]
# 日文案件库(2026-12-18 全译): 与 COURT_BANK 一一对应(同序12件,guilty同判定)。
COURT_BANK_JA = [
    ("茶トラ猫", "隣の家の小魚の干物を3匹盗み食いした",
     ["事件現場に茶色い猫の毛があった", "被告の口元に干物の欠片がついていた", "防犯カメラでは被告はその夜ベランダで月見をしていて、下りていない"], False),
    ("お掃除ロボット", "深夜3時にリビングでパーティーをして家族全員を起こした",
     ["ロボットのログでは深夜は充電中だった", "リビングのカーペットに円形の跡があった", "隣の家のリフォームのドリル音が3ブロック先まで響いていた"], False),
    ("大きな木", "わざと葉っぱをプールに落とした",
     ["秋になって葉が自然に落ちた", "被告の根元で謝罪の手紙が見つかった（風で飛んできた）", "プールの管理人が先週休んで葉をすくわなかった"], False),
    ("冷蔵庫のプリン", "自分で脚を生やして食卓まで歩いて行った",
     ["プリンの容器に歯形があった", "ルームメイトの口元にプリンの跡があった", "冷蔵庫のカメラでは深夜に誰かが冷蔵庫を開けていた"], False),
    ("ハト", "広場で観光客のフライドポテトを奪った",
     ["観光客3人が被告を指認した", "被告の翼の下にポテトの袋が隠れていた", "被告の主張：クークー鳴いて交換してもらった"], True),
    ("目覚まし時計", "わざと週末の朝6時に鳴った",
     ["目覚ましの設定は月曜から金曜だった", "持ち主が金曜の夜に誤ってスイッチに触れた", "電池が切れかけで時刻がずれていた"], False),
    ("雲", "ピクニックのときにわざと漂ってきて雨を降らせた",
     ["気象台が事前に降雨予報を出していた", "被告の形は羊みたいで、悪意はまったくない", "ピクニックの人たちは傘を持たず屋外を選んだ"], False),
    ("金魚", "水槽の中で地下組織を作って脱獄を企てた",
     ["水面に規則的な泡があった", "被告は毎日水槽の壁に向かって信号みたいに泡を吐いていた", "実はただ呼吸していただけだった"], False),
    ("靴下", "洗濯後に片方だけ残り、もう片方は逃亡した",
     ["洗濯機のドラムの隙間で行方不明の靴下が見つかった", "被告はずっと黙秘した（靴下なので）", "持ち主自身がもう片方をソファの隙間に押し込んでいた"], False),
    ("月", "太陽の光を盗んで自分が光っているふりをした",
     ["科学的証拠：月は太陽の光を反射している", "被告は毎晩時間通りに現れ、一度も欠席していない", "太陽本人は気にしていないと言っている"], False),
    ("蚊", "耳元で一晩中ブンブンうるさくした",
     ["被害者の腕に3か所刺された跡があった", "被告は現行犯で捕まった（叩き潰された）", "被告の共犯がまだカーテンの後ろに潜んでいる"], True),
    ("プリンター", "大事なときに紙詰まりを起こして持ち主に復讐した",
     ["給紙トレイに湿った紙が詰まっていた", "持ち主は3か月プリンターを掃除していなかった", "プリンターも自分は不憫だと言っている"], False),
]
COURT_TTL = 15 * 60

def _court_case(sess, ja):
    """按 case_idx 取中/日案件;旧会话无 idx 时按中文被告名反查,查不到回退存档原文。"""
    idx = sess.get("case_idx")
    if idx is None:
        idx = next((i for i, c in enumerate(COURT_BANK) if c[0] == sess.get("defendant")), None)
    if idx is not None and 0 <= idx < len(COURT_BANK):
        return (COURT_BANK_JA if ja else COURT_BANK)[idx]
    return (sess.get("defendant", ""), sess.get("charge", ""),
            sess.get("evidence", []), sess.get("guilty", False))

def cmd_court(state, ctx, arg):
    arg = (arg or "").strip()
    ja = _is_ja(ctx)
    # 日文子指令归一(直调子模块时也认;dispatch 已映射时无影响)
    for _jp, _zh in (("証拠確認", "查证"), ("証拠", "查证"), ("調査", "查证"),
                     ("判決", "宣判"), ("宣告", "宣判"), ("開始", "开局"),
                     ("状態", "状态"), ("終了", "结束")):
        if arg == _jp or arg.startswith(_jp + " "):
            arg = _zh + arg[len(_jp):]
            break
    sess = session(state, "court", ctx)
    if sess and expired(sess, COURT_TTL):
        del_session(state, "court", ctx); sess = None
        if arg != "开局":
            if ja:
                return ok("⚖️ 前の裁判は時間切れで閉廷しました。/荒唐裁判 開始 で再開廷してください。")
            return ok("⚖️ 上一庭超时休庭了。/荒诞法庭 开局 再开庭。")
    if arg == "开局" or (not arg and not sess):
        if sess:
            defendant, charge, _ev, _g = _court_case(sess, ja)
            if ja:
                return ok(f"⚖️ 審理中です：被告は{defendant}、罪状は「{charge}」。"
                          f"/荒唐裁判 証拠確認 で証拠を見て、/荒唐裁判 投票 有罪/無罪 で投票してください。")
            return ok(f"⚖️ 正在审理：被告{sess['defendant']}，指控「{sess['charge']}」。"
                      f"/荒诞法庭 查证 看证据，/荒诞法庭 投票 有罪/无罪。")
        case_idx = random.randrange(len(COURT_BANK))
        defendant, charge, evidence, guilty = COURT_BANK[case_idx]
        sess = {"defendant": defendant, "charge": charge, "evidence": evidence,
                "guilty": guilty, "case_idx": case_idx, "seen": [], "votes": {},
                "started": time.time(), "host": ctx["uid"]}
        set_session(state, "court", ctx, sess)
        if ja:
            d_ja, c_ja, ev_ja, _g = COURT_BANK_JA[case_idx]
            return ok(f"⚖️ 荒唐裁判、開廷！被告：{d_ja}。罪状：{c_ja}。\n"
                      f"まず /荒唐裁判 証拠確認 で証拠を1つずつ見てください（全{len(ev_ja)}件、重要な事実は固定済みで変わりません）。"
                      f"次に /荒唐裁判 投票 有罪 または 無罪、3票集まるか司会者が /荒唐裁判 判決 してください。")
        return ok(f"⚖️ 荒诞法庭开庭！被告：{defendant}。指控：{charge}。\n"
                  f"先 /荒诞法庭 查证 逐条看证据（共{len(evidence)}条，关键事实已冻结不会改），"
                  f"再 /荒诞法庭 投票 有罪 或 无罪，满3票或主持人 /荒诞法庭 宣判。")
    if not sess:
        if ja:
            return ok("⚖️ まだ開廷していません。/荒唐裁判 開始 してください。")
        return ok("⚖️ 还没开庭。/荒诞法庭 开局。")
    defendant, charge, evidence, _guilty = _court_case(sess, ja)
    if arg in ("状态", ""):
        if ja:
            seen = "\n".join(f"証拠{i + 1}：{evidence[i]}" for i in sess["seen"]) or "まだ証拠を確認していません"
            return ok(f"⚖️ 被告は{defendant}、罪状は「{charge}」。\n{seen}\n投票済み{len(sess['votes'])}人。")
        seen = "\n".join(f"证据{i + 1}：{sess['evidence'][i]}" for i in sess["seen"]) or "还没查证"
        return ok(f"⚖️ 被告{sess['defendant']}，指控「{sess['charge']}」。\n{seen}\n已投票{len(sess['votes'])}人。")
    if arg.startswith("查证"):
        m = re.search(r"([1-9])", arg)
        idx = int(m.group(1)) - 1 if m else len(sess["seen"])
        if idx >= len(evidence):
            if ja:
                return ok("⚖️ 証拠は全部見終わりました。投票してください：/荒唐裁判 投票 有罪/無罪。")
            return ok("⚖️ 证据都看完了，投票吧：/荒诞法庭 投票 有罪/无罪。")
        if idx not in sess["seen"]:
            sess["seen"].append(idx)
        if ja:
            return ok(f"⚖️ 証拠{idx + 1}/{len(evidence)}：{evidence[idx]}"
                      + ("\n証拠は全部見終わりました。投票できます。" if len(sess["seen"]) >= len(evidence)
                         else "\n/荒唐裁判 証拠確認 で次の証拠を見てください。"))
        return ok(f"⚖️ 证据{idx + 1}/{len(sess['evidence'])}：{sess['evidence'][idx]}"
                  + ("\n证据看完了，可以投票了。" if len(sess["seen"]) >= len(sess['evidence'])
                     else "\n/荒诞法庭 查证 看下一条。"))
    if arg.startswith("投票") or arg in ("有罪", "无罪", "無罪"):
        vote = "有罪" if "有罪" in arg else "无罪" if ("无罪" in arg or "無罪" in arg) else None
        if not vote:
            if ja:
                return err("投票は有罪か無罪で書いてください。例：/荒唐裁判 投票 無罪。")
            return err("投票要写有罪或无罪，比如 /荒诞法庭 投票 无罪。")
        sess["votes"][ctx["uid"]] = {"name": ctx["name"], "vote": vote}
        if len(sess["votes"]) >= 3:
            return _court_verdict(state, ctx, sess)
        if ja:
            vote_ja = "有罪" if vote == "有罪" else "無罪"
            return ok(f"⚖️ {ctx['name']}さんが「{vote_ja}」に投票しました（現在{len(sess['votes'])}票、3票で判決）。")
        return ok(f"⚖️ {ctx['name']} 投了「{vote}」（已{len(sess['votes'])}票，满3票宣判）。")
    if arg in ("宣判", "结束"):
        return _court_verdict(state, ctx, sess)
    if ja:
        return err("荒唐裁判の使い方：/荒唐裁判 開始、/荒唐裁判 証拠確認、/荒唐裁判 投票 有罪/無罪、/荒唐裁判 判決。")
    return err("荒诞法庭用法：/荒诞法庭 开局，/荒诞法庭 查证，/荒诞法庭 投票 有罪/无罪，/荒诞法庭 宣判。")

def _court_verdict(state, ctx, sess):
    ja = _is_ja(ctx)
    del_session(state, "court", ctx)
    defendant, _charge, _ev, guilty = _court_case(sess, ja)
    truth = "有罪" if guilty else "无罪"
    if ja:
        truth_ja = "有罪" if guilty else "無罪"
        lines = [f"⚖️ 判決！審理の結果、被告{defendant}は——{truth_ja}！"
                 + ("証拠は十分です。罰として3日間多めに日光浴させます。" if guilty
                    else "罪状は成立しません。即時釈放し、無実を証明します。")]
    else:
        lines = [f"⚖️ 宣判！经审理，被告{sess['defendant']}——{truth}！"
                 + ("证据确凿，罚它多晒三天太阳。" if sess["guilty"] else "指控不成立，当庭释放，还它清白。")]
    for uid, v in sess["votes"].items():
        if v["vote"] == truth:
            got, note = award(state, {"uid": uid, "name": v["name"]}, 50,
                              rule_break=ctx["rule_break"] and uid == ctx["uid"], ja=ja)
            if ja:
                lines.append(f"✅ {v['name']}さんの判断は正解です。報酬{got}コイン{note}")
            else:
                lines.append(f"✅ {v['name']} 判断正确，奖励{got}金币{note}")
        else:
            if ja:
                vote_ja = "有罪" if v["vote"] == "有罪" else "無罪"
                lines.append(f"❌ {v['name']}さんは{vote_ja}に投票しました。冤罪にするところでした。")
            else:
                lines.append(f"❌ {v['name']} 投了{v['vote']}，冤枉好人啦。")
    if not sess["votes"]:
        lines.append("誰も投票しなかったので、裁判所が自ら判決しました。" if ja
                     else "没人投票，本庭自行宣判。")
    return ok("\n".join(lines))

# ------------------------------------------------------------------ 微型搜证
EVIDENCE_BANK = [
("谁偷吃了冰箱里的蛋糕？",
["室友小明", "猫主子", "楼下邻居"],
{"冰箱": "冰箱门把手上有奶油指印，大小像人手。", "厨房": "水槽里有一把沾奶油的叉子。",
"客厅": "沙发上有蛋糕屑，还有一根猫毛。", "阳台": "阳台门锁着，窗台有脚印但很旧了。"},
{"室友小明": "我昨晚加班到十一点，回来蛋糕就没了……好吧我吃了一小口，就一小口！",
"猫主子": "喵。（它舔了舔爪子，爪子上有奶油）",
"楼下邻居": "我昨晚根本没上楼，你们家门禁我也进不去啊。"},
"室友小明"),
("谁把办公室的绿植浇死了？",
["新来的实习生", "保洁阿姨", "部门经理"],
{"窗台": "花盆里积满了水，土都发霉了。", "茶水间": "水壶不见了，量杯上有水渍。",
"工位": "实习生的桌上有一本《植物养护大全》，翻到浇水那页。",
"会议室": "白板上写着：绿植一天浇三次，茁壮成长！——字迹像经理的。"},
{"新来的实习生": "我按书上说的浇的，一天一次，量杯量好的！",
"保洁阿姨": "我只擦桌子，从来不碰花盆。",
"部门经理": "我看它蔫蔫的，就多浇了几次水，爱之深责之切嘛……"},
"部门经理"),
("谁动了我的游戏存档？",
["弟弟", "妈妈", "我自己"],
{"客厅": "手柄放在茶几上，电池是新换的。", "卧室": "电脑没关，游戏还停在主菜单。",
"厨房": "冰箱上贴着便利贴：别老打游戏——妈妈。", "书房": "存档时间是昨晚十点，那时全家在看电视。"},
{"弟弟": "我昨晚在写作业，写到十点半，不信看作业本！",
"妈妈": "我连手柄哪个是开机键都不知道。",
"我自己": "等等……昨晚十点我好像梦游起来打了两把？"},
"我自己"),
("谁把群里的公告改成了表情包？",
["管理员小A", "潜水多年的老B", "刚入群的新人C"],
{"公告栏": "公告最后修改时间是凌晨三点。", "聊天记录": "凌晨三点只有老B发过一条「夜深了」。",
"相册": "表情包是老B上周发过的同款。", "成员列表": "新人C的权限是普通成员，改不了公告。"},
{"管理员小A": "我凌晨三点睡得正香，手机都关机了。",
"潜水多年的老B": "我就是路过看看，公告自己变的吧……好吧是我，手滑。",
"刚入群的新人C": "我连公告在哪都还没找到呢。"},
"潜水多年的老B"),
]
# 日文案件库(2026-12-18 全译): 与 EVIDENCE_BANK 一一对应(同序4件,
# 嫌疑人/地点顺序一致,真凶对应同一人)。
EVIDENCE_BANK_JA = [
("冷蔵庫のケーキを盗み食いしたのは誰？",
["ルームメイトの明くん", "猫様", "下の階の隣人"],
{"冷蔵庫": "冷蔵庫の取っ手にクリームの指紋があった。人の手くらいの大きさだ。", "台所": "流しにクリームのついたフォークがあった。",
"リビング": "ソファにケーキの屑と、猫の毛が1本あった。", "ベランダ": "ベランダの鍵はかかっていた。窓辺の足跡はかなり古い。"},
{"ルームメイトの明くん": "昨夜は11時まで残業で、帰ったらケーキはもうなかった……分かった、一口だけ食べた、一口だけ！",
"猫様": "にゃー。（肉球を舐めた。肉球にクリームがついている）",
"下の階の隣人": "昨夜は上の階に上がってないし、そもそもオートロックで入れないよ。"},
"ルームメイトの明くん"),
("オフィスの観葉植物に水をやりすぎて枯らしたのは誰？",
["新人のインターン", "清掃のおばさん", "部門マネージャー"],
{"窓辺": "鉢に水が溜まっていて、土にカビが生えていた。", "給湯室": "やかんがなく、計量カップに水跡があった。",
"デスク": "インターンの机に『植物の育て方大全』があり、水やりのページが開かれていた。",
"会議室": "ホワイトボードに「観葉植物に1日3回水やり、すくすく育つ！」と書かれていた。字はマネージャーに似ている。"},
{"新人のインターン": "本の通りに1日1回、計量カップで量ってあげました！",
"清掃のおばさん": "私は机を拭くだけで、鉢には触りません。",
"部門マネージャー": "しおれているのを見て、何回か余分に水をあげたんだ。愛ゆえの厳しさだよ……"},
"部門マネージャー"),
("私のゲームのセーブデータを動かしたのは誰？",
["弟", "母", "私自身"],
{"リビング": "コントローラーがテーブルに置かれ、電池は新しく交換されていた。", "寝室": "パソコンはつけっぱなしで、ゲームはメインメニューで止まっていた。",
"台所": "冷蔵庫に付箋があった。「ゲームばかりしないこと——母」", "書斎": "セーブ時刻は昨夜10時。その頃家族全員でテレビを見ていた。"},
{"弟": "昨夜は10時半まで宿題をしていた。宿題ノートを見れば分かる！",
"母": "コントローラーの電源ボタンがどれかも分からないわ。",
"私自身": "待って……昨夜10時頃、夢遊病みたいに起きて2回プレイした気がする？"},
"私自身"),
("グループの告知をスタンプ画像に変えたのは誰？",
["管理人のAさん", "長年ROM専のBさん", "入ったばかりの新人Cさん"],
{"告知板": "告知の最終更新時刻は深夜3時だった。", "チャット履歴": "深夜3時に発言していたのはBさんの「夜が深いね」だけだった。",
"アルバム": "そのスタンプ画像は先週Bさんが送ったものと同じだった。", "メンバーリスト": "新人Cさんの権限は一般メンバーで、告知は変更できない。"},
{"管理人のAさん": "深夜3時はぐっすり寝ていて、スマホも電源を切っていた。",
"長年ROM専のBさん": "通りがかりに見ただけだよ。告知が勝手に変わったんじゃない……分かった、私だ。手が滑った。",
"入ったばかりの新人Cさん": "告知がどこにあるかもまだ見つけていないんです。"},
"長年ROM専のBさん"),
]
EVIDENCE_TTL = 15 * 60

def _evidence_case(sess, ja):
    """按 case_idx 取中/日案件;旧会话无 idx 时按中文案件名反查,查不到回退存档原文。"""
    idx = sess.get("case_idx")
    if idx is None:
        idx = next((i for i, c in enumerate(EVIDENCE_BANK) if c[0] == sess.get("case")), None)
    if idx is not None and 0 <= idx < len(EVIDENCE_BANK):
        return idx, (EVIDENCE_BANK_JA if ja else EVIDENCE_BANK)[idx]
    return None, (sess.get("case", ""), sess.get("suspects", []), sess.get("places", {}),
                  sess.get("statements", {}), sess.get("culprit", ""))

def cmd_evidence(state, ctx, arg):
    arg = (arg or "").strip()
    ja = _is_ja(ctx)
    # 日文子指令归一(直调子模块时也认;dispatch 已映射时无影响)
    for _jp, _zh in (("捜索", "搜"), ("探す", "搜"), ("調べる", "搜"),
                     ("尋問", "盘问"), ("質問", "盘问"), ("聞く", "盘问"),
                     ("指名", "指认"), ("告発", "指认"),
                     ("開始", "开局"), ("状態", "状态"), ("終了", "结束"),
                     ("答え合わせ", "揭晓"), ("公開", "揭晓")):
        if arg == _jp or arg.startswith(_jp + " ") or arg.startswith(_jp + "　"):
            arg = _zh + arg[len(_jp):]
            break
    sess = session(state, "evidence", ctx)
    if sess and expired(sess, EVIDENCE_TTL):
        del_session(state, "evidence", ctx)
        if arg != "开局":
            _idx, _case = _evidence_case(sess, ja)
            if ja:
                return ok("🔎 前の事件は時間切れです。真犯人は「%s」でした。/ミニ捜査 開始 でもう1件どうぞ。" % _case[4])
            return ok("🔎 上一案超时了，真凶是「%s」。/微型搜证 开局 再来。" % sess["culprit"])
        sess = None
    if arg == "开局" or (not arg and not sess):
        if sess:
            _idx, (case, suspects, _places, _st, _cul) = _evidence_case(sess, ja)
            if ja:
                return ok("🔎 調査中です：%s容疑者：%s。/ミニ捜査 捜索 <場所>、/ミニ捜査 尋問 <容疑者>、"
                          "/ミニ捜査 指名 <容疑者>。" % (case, "、".join(suspects)))
            return ok("🔎 正在查：%s嫌疑人：%s。/微型搜证 搜 <地点>，/微型搜证 盘问 <嫌疑人>，"
                      "/微型搜证 指认 <嫌疑人>。" % (sess["case"], "、".join(sess["suspects"])))
        case_idx = random.randrange(len(EVIDENCE_BANK))
        case, suspects, places, statements, culprit = EVIDENCE_BANK[case_idx]
        sess = {"case": case, "suspects": suspects, "places": places,
                "statements": statements, "culprit": culprit, "case_idx": case_idx,
                "searched": [], "searched_idx": [],
                "locked": [], "started": time.time(), "host": ctx["uid"]}
        set_session(state, "evidence", ctx, sess)
        if ja:
            case_ja, suspects_ja, places_ja, _st, _cul = EVIDENCE_BANK_JA[case_idx]
            return ok("🔎 ミニ捜査開始！事件：%s\n容疑者：%s。\n捜索できる場所：%s。"
                      "/ミニ捜査 捜索 <場所> で手がかりを探し、/ミニ捜査 尋問 <容疑者> で証言を聞いてください。"
                      "自信がついたら /ミニ捜査 指名 <容疑者>（間違えた人はこのゲームではもう指名できません）。真相は固定済みで変わりません。"
                      % (case_ja, "、".join(suspects_ja), "、".join(places_ja)))
        return ok("🔎 微型搜证开局！案件：%s\n嫌疑人：%s。\n可搜地点：%s。"
                  "/微型搜证 搜 <地点> 找线索，/微型搜证 盘问 <嫌疑人> 听证词，"
                  "有把握了 /微型搜证 指认 <嫌疑人>（指错的人本局不能再指认）。真相已冻结，不会改。"
                  % (case, "、".join(suspects), "、".join(places)))
    if not sess:
        if ja:
            return ok("🔎 まだ始まっていません。/ミニ捜査 開始 してください。")
        return ok("🔎 还没开局。/微型搜证 开局。")
    case_idx, (case, suspects, places, statements, culprit) = _evidence_case(sess, ja)
    # 中日双语对照表(同一案件两种语言的名字互认)
    if case_idx is not None:
        suspects_zh = EVIDENCE_BANK[case_idx][1]
        suspects_ja = EVIDENCE_BANK_JA[case_idx][1]
        places_zh = list(EVIDENCE_BANK[case_idx][2])
        places_ja = list(EVIDENCE_BANK_JA[case_idx][2])
        culprit_idx = suspects_zh.index(EVIDENCE_BANK[case_idx][4])
    else:
        suspects_zh = suspects_ja = suspects
        places_zh = places_ja = list(places)
        culprit_idx = suspects.index(culprit) if culprit in suspects else -1
    if arg in ("状态", ""):
        searched_idx = sess.get("searched_idx")
        if searched_idx is None:  # 旧会话只有中文地点名
            searched_idx = [places_zh.index(p) for p in sess.get("searched", []) if p in places_zh]
        names = [(places_ja if ja else places_zh)[i] for i in searched_idx
                 if 0 <= i < len(places_zh)]
        if ja:
            return ok("🔎 %s捜索済み：%s。容疑者：%s。"
                      % (case, "、".join(names) or "まだ捜索していません",
                         "、".join(suspects)))
        return ok("🔎 %s已搜：%s。嫌疑人：%s。"
                  % (sess["case"], "、".join(sess["searched"]) or "还没搜",
                     "、".join(sess["suspects"])))
    if arg in ("结束", "揭晓"):
        del_session(state, "evidence", ctx)
        if ja:
            return ok("🔎 答え合わせ：真犯人は「%s」でした。/ミニ捜査 開始 でもう1件どうぞ。" % culprit)
        return ok("🔎 揭晓：真凶是「%s」。/微型搜证 开局 再来一案。" % sess["culprit"])
    if arg.startswith("搜"):
        place = arg[1:].strip()
        pidx = None
        for i, (pz, pj) in enumerate(zip(places_zh, places_ja)):
            if place and (place == pz or place == pj):
                pidx = i; break
        if pidx is None and place:  # 唯一包含匹配(中日都认)
            hits = [i for i, (pz, pj) in enumerate(zip(places_zh, places_ja))
                    if place in pz or place in pj]
            if len(hits) == 1:
                pidx = hits[0]
        if pidx is None:
            if ja:
                return err("捜索できる場所は：%s。例：/ミニ捜査 捜索 %s。"
                           % ("、".join(places_ja), places_ja[0] if places_ja else ""))
            return err("能搜的地点是：%s。比如 /微型搜证 搜 %s。"
                       % ("、".join(sess["places"]), next(iter(sess["places"]))))
        if places_zh[pidx] not in sess["searched"]:
            sess["searched"].append(places_zh[pidx])
        searched_idx = sess.setdefault("searched_idx", [])
        if pidx not in searched_idx:
            searched_idx.append(pidx)
        place_name = (places_ja if ja else places_zh)[pidx]
        return ok("🔎 【%s】%s" % (place_name, places[place_name]))
    if arg.startswith("盘问") or arg.startswith("指认"):
        is_accuse = arg.startswith("指认")
        who = arg[2:].strip()
        sidx = next((i for i, (sz, sj) in enumerate(zip(suspects_zh, suspects_ja))
                     if who and (who in sz or who in sj)), None)
        if sidx is None:
            if ja:
                return err("%s容疑者は：%s。"
                           % ("誰を指名しますか？" if is_accuse else "誰を尋問しますか？", "、".join(suspects_ja)))
            return err("%s谁？嫌疑人是：%s。"
                       % ("指认" if is_accuse else "盘问", "、".join(sess["suspects"])))
        match = suspects[sidx]
        if not is_accuse:
            if ja:
                suffix = "" if (match.endswith("様") or match == "私自身") else "さん"
                return ok("🎤 %s%sの証言：「%s」" % (match, suffix, statements[match]))
            return ok("🎤 %s 说：「%s」" % (match, sess["statements"][match]))
        if ctx["uid"] in sess["locked"] and not ctx["rule_break"]:
            if ja:
                return ok("🔎 %sさんはすでに1回間違えたので、このゲームでは他の人の捜査を見ていてください。" % ctx["name"])
            return ok("🔎 %s 已经指错过一次了，这局先看别人破案吧。" % ctx["name"])
        if sidx == culprit_idx:
            del_session(state, "evidence", ctx)
            got, note = award(state, ctx, 90, rule_break=ctx["rule_break"], ja=ja)
            if ja:
                return ok("🎉 %sさん、指名正解です！真犯人は「%s」でした。報酬%dコイン%s。"
                          % (ctx["name"], match, got, note))
            return ok("🎉 %s 指认正确！真凶就是「%s」，奖励%d金币%s。"
                      % (ctx["name"], match, got, note))
        sess["locked"].append(ctx["uid"])
        if ja:
            suffix = "" if (match.endswith("様") or match == "私自身") else "さん"
            return ok("🔎 指名は間違いです。「%s」%sは無実でした。%sさんはこのゲームではもう指名できません。他の人、続けてください。"
                      % (match, suffix, ctx["name"]))
        return ok("🔎 指认错误，「%s」是清白的。%s 本局不能再指认了，其他人继续。"
                  % (match, ctx["name"]))
    if ja:
        return err("ミニ捜査の使い方：/ミニ捜査 開始、/ミニ捜査 捜索 <場所>、/ミニ捜査 尋問 <容疑者>、/ミニ捜査 指名 <容疑者>。")
    return err("微型搜证用法：/微型搜证 开局，/微型搜证 搜 <地点>，/微型搜证 盘问 <嫌疑人>，/微型搜证 指认 <嫌疑人>。")

# ------------------------------------------------------------------ 麻将算点/约桌
def _mahjong_points(han, fu, dealer, tsumo):
    if han >= 13:
        name, ron, tsumo_all, tsumo_dealer = "役满", 32000, 8000, 16000
    elif han >= 11:
        name, ron, tsumo_all, tsumo_dealer = "三倍满", 24000, 6000, 12000
    elif han >= 8:
        name, ron, tsumo_all, tsumo_dealer = "倍满", 16000, 4000, 8000
    elif han >= 6:
        name, ron, tsumo_all, tsumo_dealer = "跳满", 12000, 3000, 6000
    elif han >= 5 or (han == 4 and fu >= 40) or (han == 3 and fu >= 70):
        name, ron, tsumo_all, tsumo_dealer = "满贯", 8000, 2000, 4000
    else:
        basic = fu * (2 ** (2 + han))

        def ceil100(x):
            return ((x + 99) // 100) * 100

        if dealer:
            ron = ceil100(basic * 6)
            tsumo_all = ceil100(basic * 2)
            if tsumo:
                return "%d番%d符" % (han, fu), "庄家自摸每人%d（共%d）" % (tsumo_all, tsumo_all * 3)
            return "%d番%d符" % (han, fu), "庄家荣和%d" % ron
        ron = ceil100(basic * 4)
        tsumo_dealer = ceil100(basic * 2)
        tsumo_other = ceil100(basic)
        if tsumo:
            return ("%d番%d符" % (han, fu),
                    "闲家自摸：庄家付%d、其他闲家各付%d（共%d）"
                    % (tsumo_dealer, tsumo_other, tsumo_dealer + tsumo_other * 2))
        return "%d番%d符" % (han, fu), "闲家荣和%d" % ron
    if dealer:
        if tsumo:
            return name, "庄家自摸每人%d（共%d）" % (tsumo_dealer, tsumo_dealer * 3)
        return name, "庄家荣和%d" % int(ron * 1.5)
    if tsumo:
        return name, ("闲家自摸：庄家付%d、其他闲家各付%d（共%d）"
                      % (tsumo_dealer, tsumo_all, tsumo_dealer + tsumo_all * 2))
    return name, "闲家荣和%d" % ron

def cmd_mahjong(state, ctx, arg):
    arg = (arg or "").strip()
    tables = state.setdefault("mahjong_tables", {})
    table = tables.get(gkey(ctx))
    if arg.startswith("开桌"):
        if table:
            return ok("🀄 已经有一桌在约了（%s，%d/4人）。/麻将 加入 上桌。"
                      % (table["when"], len(table["players"])))
        when = arg[2:].strip() or "今晚"
        tables[gkey(ctx)] = {"when": when, "host": ctx["uid"],
                             "players": [{"uid": ctx["uid"], "name": ctx["name"]}],
                             "started": time.time()}
        return ok("🀄 %s 约了%s的麻将桌（1/4），想打的 /麻将 加入，凑满4人开打。"
                  % (ctx["name"], when))
    if arg == "加入":
        if not table:
            return ok("🀄 还没人约桌。/麻将 开桌 今晚 先约一桌。")
        if any(p["uid"] == ctx["uid"] for p in table["players"]):
            return ok("🀄 %s 已经在桌上了（%d/4）。" % (ctx["name"], len(table["players"])))
        if len(table["players"]) >= 4:
            return ok("🀄 这桌满了（4/4），等下一桌吧。")
        table["players"].append({"uid": ctx["uid"], "name": ctx["name"]})
        names = "、".join(p["name"] for p in table["players"])
        if len(table["players"]) >= 4:
            tables.pop(gkey(ctx), None)
            return ok("🀄 凑满了！%s麻将桌：%s。开打！记得先说好打国标还是日麻。"
                      % (table["when"], names))
        return ok("🀄 %s 上桌（%d/4）：%s。还差%d人。"
                  % (ctx["name"], len(table["players"]), names, 4 - len(table["players"])))
    if arg == "退出":
        if not table or not any(p["uid"] == ctx["uid"] for p in table["players"]):
            return ok("🀄 你不在桌上。")
        table["players"] = [p for p in table["players"] if p["uid"] != ctx["uid"]]
        if not table["players"]:
            tables.pop(gkey(ctx), None)
            return ok("🀄 桌上没人了，约桌取消。")
        return ok("🀄 %s 下桌了，还剩%d/4人。" % (ctx["name"], len(table["players"])))
    if arg in ("列表", "状态"):
        if not table:
            return ok("🀄 现在没人约桌。/麻将 开桌 今晚 约一桌；算点 /麻将 3番30符。")
        names = "、".join(p["name"] for p in table["players"])
        return ok("🀄 %s麻将桌（%d/4）：%s。/麻将 加入 上桌。"
                  % (table["when"], len(table["players"]), names))
    if arg in ("取消", "结束"):
        if table and (table["host"] == ctx["uid"] or ctx["rule_break"]):
            tables.pop(gkey(ctx), None)
            return ok("🀄 约桌取消了。")
        return ok("🀄 只有约桌的人能取消。")
    dealer = "庄家" in arg or "亲家" in arg
    tsumo = "自摸" in arg
    named = {"满贯": 5, "跳满": 6, "倍满": 8, "三倍满": 11, "役满": 13}
    han = fu = None
    for nm, h in named.items():
        if nm in arg:
            han, fu = h, 30
            break
    if han is None:
        m = re.search(r"(\d+)\s*番\s*(\d+)\s*符", arg)
        if m:
            han, fu = int(m.group(1)), int(m.group(2))
    if han is None:
        return err("麻将用法：算点 /麻将 3番30符（可加 庄家/闲家、自摸/荣和），"
                   "或 /麻将 满贯 庄家 自摸；约桌 /麻将 开桌 今晚，/麻将 加入。")
    if not (1 <= han <= 13):
        return err("番数要在1-13之间（13番以上按役满算）。")
    if fu not in (20, 25, 30, 40, 50, 60, 70, 80, 90, 100, 110):
        return err("符数一般是20/25/30/40/50/60/70/80/90/100/110，你写的是%d。" % fu)
    name, detail = _mahjong_points(han, fu, dealer, tsumo)
    who = "庄家" if dealer else "闲家"
    how = "自摸" if tsumo else "荣和"
    return ok("🀄 日麻算点：%s，%s%s——%s。（没写庄家/自摸默认闲家荣和；国标番种算法不同，这个是日麻的）"
              % (name, who, how, detail))
# ------------------------------------------------------------------ 私密桌游大厅
def _lobby_text(sess, game_name, min_p, max_p):
    names = "、".join(f"{i + 1}.{p['name']}" for i, p in enumerate(sess["players"])) or "还没人"
    return (f"🃏 {game_name}大厅（{len(sess['players'])}/{max_p}人，至少{min_p}人开局）：{names}\n"
            f"/{game_name} 加入 上桌，房主 /{game_name} 开始。")

def _lobby_join(state, ctx, kind, game_name, min_p, max_p):
    sess = session(state, kind, ctx)
    if not sess:
        sess = {"phase": "lobby", "players": [], "host": ctx["uid"], "started": time.time()}
        set_session(state, kind, ctx, sess)
    if sess["phase"] != "lobby":
        return None, ok(f"🃏 {game_name}已经开局了，等这局结束再加入。")
    if any(p["uid"] == ctx["uid"] for p in sess["players"]):
        for p in sess["players"]:
            if p["uid"] == ctx["uid"]:
                p["raw_id"] = ctx.get("raw_id"); p["name"] = ctx["name"]
        return sess, ok(f"🃏 {ctx['name']} 已经在桌上了。\n" + _lobby_text(sess, game_name, min_p, max_p))
    if len(sess["players"]) >= max_p:
        return None, ok(f"🃏 {game_name}这桌满了（{max_p}人），等下一局。")
    sess["players"].append({"uid": ctx["uid"], "name": ctx["name"], "raw_id": ctx.get("raw_id")})
    return sess, ok(f"🃏 {ctx['name']} 加入{game_name}。\n" + _lobby_text(sess, game_name, min_p, max_p))

def _lobby_leave(state, ctx, kind, game_name, min_p, max_p):
    sess = session(state, kind, ctx)
    if not sess or sess["phase"] != "lobby":
        return ok(f"🃏 {game_name}不在大厅阶段，退不了。")
    sess["players"] = [p for p in sess["players"] if p["uid"] != ctx["uid"]]
    if not sess["players"]:
        del_session(state, kind, ctx)
        return ok(f"🃏 {game_name}大厅没人了，散了。")
    if sess["host"] == ctx["uid"]:
        sess["host"] = sess["players"][0]["uid"]
    return ok(f"🃏 {ctx['name']} 离开了{game_name}大厅。\n" + _lobby_text(sess, game_name, min_p, max_p))

def _lobby_start_gate(state, ctx, kind, game_name, min_p, max_p):
    sess = session(state, kind, ctx)
    if not sess:
        return None, ok(f"🃏 还没开大厅。/{game_name} 开局 先凑人。")
    if sess["phase"] != "lobby":
        return None, ok(f"🃏 {game_name}已经开局了。")
    blocked = dm_blocked(ctx, game_name)
    if blocked:
        return None, ok(blocked + f"\n当前大厅{len(sess['players'])}人，可以先在这儿约好再去那边开。")
    if sess["host"] != ctx["uid"] and not ctx["rule_break"]:
        return None, ok(f"🃏 只有房主能开始{game_name}。")
    if len(sess["players"]) < min_p:
        return None, ok(f"🃏 {game_name}至少{min_p}人才能开，现在{len(sess['players'])}人，"
                        f"再喊几个 /{game_name} 加入。")
    return sess, None

def _player_by_ref(sess, ctx, ref):
    tgt = target_of(ctx)
    if tgt:
        for p in sess["players"]:
            if p["uid"] == tgt["uid"]:
                return p
    ref = (ref or "").strip()
    if ref.isdigit():
        i = int(ref) - 1
        if 0 <= i < len(sess["players"]):
            return sess["players"][i]
        return None
    for p in sess["players"]:
        if ref and ref in p["name"]:
            return p
    return None

def _alive_names(sess):
    return "、".join(f"{i + 1}.{p['name']}" + ("" if p.get("alive", True) else "（出局）")
                     for i, p in enumerate(sess["players"]))

# ------------------------------------------------------------------ 谁是卧底
UNDERCOVER_PAIRS = [
    ("苹果", "梨"), ("猫", "狗"), ("咖啡", "奶茶"), ("飞机", "火车"), ("西瓜", "哈密瓜"),
    ("手机", "平板"), ("牙刷", "牙膏"), ("雨伞", "雨衣"), ("篮球", "足球"), ("钢琴", "吉他"),
    ("饺子", "包子"), ("眼镜", "墨镜"), ("冰箱", "空调"), ("书包", "手提包"), ("月亮", "太阳"),
    ("玫瑰", "牡丹"), ("牛奶", "豆浆"), ("面包", "蛋糕"), ("警察", "保安"), ("医生", "护士"),
    ("老师", "校长"), ("游泳", "跑步"), ("唱歌", "跳舞"), ("小说", "漫画"), ("电影", "电视剧"),
    ("地铁", "公交"), ("雪糕", "冰棍"), ("火锅", "烧烤"), ("茶杯", "水壶"), ("枕头", "被子"),
    ("袜子", "手套"), ("帽子", "围巾"), ("钥匙", "门卡"), ("蜡烛", "灯泡"), ("风扇", "空调"),
    ("葡萄", "提子"), ("橙子", "柚子"), ("白菜", "生菜"), ("土豆", "红薯"), ("鸡蛋", "鸭蛋"),
]

def cmd_undercover(state, ctx, arg):
    arg = (arg or "").strip()
    kind, name, min_p, max_p = "undercover", "谁是卧底", 4, 10
    sess = session(state, kind, ctx)
    if arg in ("开局", "加入") or (not arg and not sess):
        _s, r = _lobby_join(state, ctx, kind, name, min_p, max_p)
        if ctx["platform"] not in DM_PLATFORMS:
            r["text"] += "\n⚠️ 这边私聊不了群友，只能凑人；正式开局请去 Telegram / Discord。"
        return r
    if arg == "退出":
        return _lobby_leave(state, ctx, kind, name, min_p, max_p)
    if arg in ("状态", ""):
        if not sess:
            return ok("🕵️ 还没开大厅。/谁是卧底 开局 凑人（TG/DC 才能正式开，QQ 只能凑人）。")
        if sess["phase"] == "lobby":
            return ok(_lobby_text(sess, name, min_p, max_p))
        return ok(f"🕵️ 谁是卧底进行中（第{sess['round']}轮）：{_alive_names(sess)}。"
                  f"轮流描述自己的词，然后 /谁是卧底 投票 <编号>。")
    if arg in ("结束", "散了"):
        if sess and (sess["host"] == ctx["uid"] or ctx["rule_break"]):
            del_session(state, kind, ctx)
            return ok("🕵️ 这局谁是卧底结束了。")
        return ok("🕵️ 只有房主能结束这局。")
    if arg == "开始":
        sess, bad = _lobby_start_gate(state, ctx, kind, name, min_p, max_p)
        if bad:
            return bad
        civil, under = random.choice(UNDERCOVER_PAIRS)
        if random.random() < 0.5:
            civil, under = under, civil
        n_under = 2 if len(sess["players"]) >= 8 else 1
        under_uids = {p["uid"] for p in random.sample(sess["players"], n_under)}
        targets = []
        for p in sess["players"]:
            p["alive"] = True
            p["is_under"] = p["uid"] in under_uids
            word = under if p["is_under"] else civil
            targets.append((p, f"🕵️ 谁是卧底：你的词是「{word}」。别直接说出来，描述时含糊一点。"
                               f"平民词和卧底词很像，听谁的描述对不上就投谁。"))
        sess.update({"phase": "playing", "civil_word": civil, "under_word": under,
                     "round": 1, "votes": {}, "started": time.time()})
        return ok(f"🕵️ 谁是卧底开局！{len(sess['players'])}人，其中{n_under}个卧底。"
                  f"词已经私聊发给每个人了（没收到先私聊我一句再看）。\n"
                  f"玩家：{_alive_names(sess)}\n轮流描述自己的词，描述完 /谁是卧底 投票 <编号>。",
                  action=dm_action(targets))
    if not sess or sess["phase"] != "playing":
        return err("谁是卧底用法：/谁是卧底 开局/加入/开始，/谁是卧底 投票 <编号>，/谁是卧底 状态。")
    if arg.startswith("投票"):
        me = next((p for p in sess["players"] if p["uid"] == ctx["uid"]), None)
        if not me or not me.get("alive", True):
            return ok("🕵️ 你不在这局里（或已出局），不能投票。")
        target = _player_by_ref(sess, ctx, arg[2:].strip())
        if not target or not target.get("alive", True):
            return err(f"投给谁？写编号：{_alive_names(sess)}。比如 /谁是卧底 投票 2。")
        if target["uid"] == ctx["uid"]:
            return ok("🕵️ 不能投自己。")
        sess["votes"][ctx["uid"]] = target["uid"]
        alive = [p for p in sess["players"] if p.get("alive", True)]
        if len(sess["votes"]) < len(alive):
            return ok(f"🕵️ {ctx['name']} 已投票（{len(sess['votes'])}/{len(alive)}），等其他人。")
        return _undercover_tally(state, ctx, sess)
    if arg in ("结算投票", "结算"):
        if sess["host"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("🕵️ 只有房主能提前结算投票。")
        if not sess["votes"]:
            return ok("🕵️ 还没人投票呢。")
        return _undercover_tally(state, ctx, sess)
    return err("谁是卧底用法：/谁是卧底 开局/加入/开始，/谁是卧底 投票 <编号>，/谁是卧底 状态。")

def _undercover_tally(state, ctx, sess):
    counts = {}
    for uid in sess["votes"].values():
        counts[uid] = counts.get(uid, 0) + 1
    sess["votes"] = {}
    top = max(counts.values())
    tied = [uid for uid, c in counts.items() if c == top]
    tally_txt = "、".join(f"{next(p['name'] for p in sess['players'] if p['uid'] == u)} {c}票"
                          for u, c in sorted(counts.items(), key=lambda kv: -kv[1]))
    if len(tied) > 1:
        sess["round"] += 1
        return ok(f"🕵️ 票型：{tally_txt}。平票，这轮没人出局，进入第{sess['round']}轮，"
                  f"再描述一轮然后投票。存活：{_alive_names(sess)}")
    out = next(p for p in sess["players"] if p["uid"] == tied[0])
    out["alive"] = False
    alive = [p for p in sess["players"] if p.get("alive", True)]
    unders_alive = [p for p in alive if p["is_under"]]
    head = f"🕵️ 票型：{tally_txt}。{out['name']} 出局，他{'是卧底' if out['is_under'] else '是平民'}！"
    if not unders_alive:
        del_session(state, "undercover", ctx)
        lines = [head, f"🎉 卧底全被揪出来了，平民获胜！平民词「{sess['civil_word']}」，卧底词「{sess['under_word']}」。"]
        for p in sess["players"]:
            if not p["is_under"]:
                got, note = award(state, p, 60, rule_break=ctx["rule_break"] and p["uid"] == ctx["uid"])
                lines.append(f"{p['name']} 奖励{got}金币{note}")
        return ok("\n".join(lines))
    if len(alive) <= len(unders_alive) * 2:
        del_session(state, "undercover", ctx)
        lines = [head, f"😈 卧底笑到了最后，卧底获胜！平民词「{sess['civil_word']}」，卧底词「{sess['under_word']}」。"]
        for p in sess["players"]:
            if p["is_under"]:
                got, note = award(state, p, 100, rule_break=ctx["rule_break"] and p["uid"] == ctx["uid"])
                lines.append(f"{p['name']}（卧底）奖励{got}金币{note}")
        return ok("\n".join(lines))
    sess["round"] += 1
    return ok(f"{head}\n进入第{sess['round']}轮，存活：{_alive_names(sess)}。再描述一轮然后投票。")

# ------------------------------------------------------------------ 阿瓦隆
AVALON_ROLES = {
5: (["梅林", "派西维尔", "忠臣"], ["莫甘娜", "刺客"], [2, 3, 2, 3, 3]),
6: (["梅林", "派西维尔", "忠臣", "忠臣"], ["莫甘娜", "刺客"], [2, 3, 4, 3, 4]),
7: (["梅林", "派西维尔", "忠臣", "忠臣"], ["莫甘娜", "刺客", "奥伯伦"], [2, 3, 3, 4, 4]),
8: (["梅林", "派西维尔", "忠臣", "忠臣", "忠臣"], ["莫甘娜", "刺客", "爪牙"], [3, 4, 4, 5, 5]),
9: (["梅林", "派西维尔", "忠臣", "忠臣", "忠臣", "忠臣"], ["莫甘娜", "刺客", "莫德雷德"], [3, 4, 4, 5, 5]),
10: (["梅林", "派西维尔", "忠臣", "忠臣", "忠臣", "忠臣"],
["莫甘娜", "刺客", "莫德雷德", "奥伯伦"], [3, 4, 4, 5, 5]),
}
AVALON_EVIL = {"莫甘娜", "刺客", "奥伯伦", "爪牙", "莫德雷德"}

def _avalon_dm_text(sess, p):
    role = p["role"]
    side = "邪恶方" if role in AVALON_EVIL else "正义方"
    lines = ["🏰 阿瓦隆：你的身份是【%s】（%s）。" % (role, side)]
    names = {x["uid"]: x["name"] for x in sess["players"]}
    if role == "梅林":
        seen = [names[x["uid"]] for x in sess["players"]
                if x["role"] in AVALON_EVIL and x["role"] != "莫德雷德"]
        lines.append("你看到的邪恶方（莫德雷德你看不到）：%s。别暴露自己！" % "、".join(seen))
    elif role == "派西维尔":
        pair = [names[x["uid"]] for x in sess["players"] if x["role"] in ("梅林", "莫甘娜")]
        random.shuffle(pair)
        lines.append("梅林和莫甘娜是这两个人（分不清谁是谁）：%s。保护真正的梅林。" % "、".join(pair))
    elif role in AVALON_EVIL and role != "奥伯伦":
        mates = [names[x["uid"]] for x in sess["players"]
                 if x["role"] in AVALON_EVIL and x["role"] != "奥伯伦" and x["uid"] != p["uid"]]
        lines.append("你的邪恶队友（奥伯伦不在其中）：%s。" % ("、".join(mates) or "无"))
    elif role == "奥伯伦":
        lines.append("你是奥伯伦，邪恶方但队友不认识你，你也不认识队友，靠自己搅局。")
    else:
        lines.append("你是忠臣，靠发言和投票找出邪恶方，保护梅林。")
    lines.append("出任务时私聊我发 /阿瓦隆 出任务 成功 或 失败（好人只能成功）。")
    return "\n".join(lines)

def _avalon_status(sess):
    missions = " ".join("✅" if m else "❌" for m in sess["results"]) or "还没做任务"
    leader = sess["players"][sess["leader"]]["name"]
    if len(sess["results"]) < 5:
        need = AVALON_ROLES[len(sess["players"])][2][len(sess["results"])]
    else:
        need = 0
    phase_map = {
        "team": "队长%s组队（本任务需%d人）：/阿瓦隆 组队 <编号...>" % (leader, need),
        "vote": "对队伍投票中（%d/%d）：/阿瓦隆 投票 同意/反对"
                % (len(sess["votes"]), len(sess["players"])),
        "mission": "任务执行中，队员私聊我出任务牌",
        "assassinate": "正义方完成3个任务！刺客 /阿瓦隆 刺杀 <编号> 猜梅林",
    }
    return ("🏰 阿瓦隆：%s\n任务进度：%s（正义方需3个成功，邪恶方需3个失败）\n"
            "当前阶段：%s。组队被否%d/5次（满5邪恶方直接赢）。"
            % (_alive_names(sess), missions, phase_map[sess["phase"]], sess["rejects"]))

def cmd_avalon(state, ctx, arg):
    arg = (arg or "").strip()
    kind, name, min_p, max_p = "avalon", "阿瓦隆", 5, 10
    if arg.startswith("出任务"):
        return _avalon_mission_card(state, ctx, arg)
    sess = session(state, kind, ctx)
    if arg in ("开局", "加入") or (not arg and not sess):
        _s, r = _lobby_join(state, ctx, kind, name, min_p, max_p)
        if ctx["platform"] not in DM_PLATFORMS:
            r["text"] += "\n⚠️ 这边私聊不了群友，只能凑人；正式开局请去 Telegram / Discord。"
        return r
    if arg == "退出":
        return _lobby_leave(state, ctx, kind, name, min_p, max_p)
    if arg in ("状态", ""):
        if not sess:
            return ok("🏰 还没开大厅。/阿瓦隆 开局 凑人（5-10人，TG/DC 才能正式开）。")
        if sess["phase"] == "lobby":
            return ok(_lobby_text(sess, name, min_p, max_p))
        return ok(_avalon_status(sess))
    if arg in ("结束", "散了"):
        if sess and (sess["host"] == ctx["uid"] or ctx["rule_break"]):
            del_session(state, kind, ctx)
            return ok("🏰 这局阿瓦隆结束了。")
        return ok("🏰 只有房主能结束这局。")
    if arg == "开始":
        sess, bad = _lobby_start_gate(state, ctx, kind, name, min_p, max_p)
        if bad:
            return bad
        good, evil, _sizes = AVALON_ROLES[len(sess["players"])]
        roles = good + evil
        random.shuffle(roles)
        for p, role in zip(sess["players"], roles):
            p["role"] = role
            p["alive"] = True
        sess.update({"phase": "team", "leader": random.randrange(len(sess["players"])),
                     "results": [], "rejects": 0, "team": [], "votes": {},
                     "mission_cards": {}, "started": time.time()})
        targets = [(p, _avalon_dm_text(sess, p)) for p in sess["players"]]
        return ok("🏰 阿瓦隆开局！身份已私聊发给每个人（没收到先私聊我一句）。\n"
                  + _avalon_status(sess), action=dm_action(targets))
    if not sess or sess["phase"] == "lobby":
        return err("阿瓦隆用法：/阿瓦隆 开局/加入/开始，/阿瓦隆 组队 <编号...>，"
                   "/阿瓦隆 投票 同意/反对，/阿瓦隆 状态。")
    if arg.startswith("组队"):
        if sess["phase"] != "team":
            return ok("🏰 现在不是组队阶段。\n" + _avalon_status(sess))
        leader = sess["players"][sess["leader"]]
        if leader["uid"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("🏰 这轮队长是%s，等他组队。" % leader["name"])
        need = AVALON_ROLES[len(sess["players"])][2][len(sess["results"])]
        refs = re.findall(r"\d+|[^\s,，、]+", arg[2:].strip())
        team = []
        for ref in refs:
            p = _player_by_ref(sess, ctx, ref)
            if p and p["uid"] not in [t["uid"] for t in team]:
                team.append(p)
        if len(team) != need:
            return err("本任务需要%d人，你选了%d人。写编号比如 /阿瓦隆 组队 1 3%s。玩家：%s"
                       % (need, len(team), " 5" if need > 2 else "", _alive_names(sess)))
        sess["team"] = [p["uid"] for p in team]
        sess["votes"] = {}
        sess["phase"] = "vote"
        return ok("🏰 队长%s 提议队伍：%s。全员 /阿瓦隆 投票 同意 或 反对（过半同意才出发）。"
                  % (leader["name"], "、".join(p["name"] for p in team)))
    if arg.startswith("投票") or arg in ("同意", "反对"):
        if sess["phase"] != "vote":
            return ok("🏰 现在不是投票阶段。\n" + _avalon_status(sess))
        if not any(p["uid"] == ctx["uid"] for p in sess["players"]):
            return ok("🏰 你不在这局里，不能投票。")
        if "同意" in arg:
            vote = True
        elif "反对" in arg:
            vote = False
        else:
            return err("投票要写同意或反对，比如 /阿瓦隆 投票 同意。")
        sess["votes"][ctx["uid"]] = vote
        if len(sess["votes"]) < len(sess["players"]):
            return ok("🏰 %s 已投票（%d/%d）。"
                      % (ctx["name"], len(sess["votes"]), len(sess["players"])))
        agree = sum(1 for v in sess["votes"].values() if v)
        sess["votes"] = {}
        if agree * 2 > len(sess["players"]):
            sess["phase"] = "mission"
            sess["mission_cards"] = {}
            team_names = "、".join(p["name"] for p in sess["players"] if p["uid"] in sess["team"])
            return ok("🏰 投票通过（%d同意）！队伍出发：%s。"
                      "队员请私聊我发 /阿瓦隆 出任务 成功（邪恶方可发 失败），群里发不算、还会泄密。"
                      % (agree, team_names))
        sess["rejects"] += 1
        sess["leader"] = (sess["leader"] + 1) % len(sess["players"])
        if sess["rejects"] >= 5:
            return _avalon_end(state, ctx, sess, evil_win=True,
                               reason="组队被否决5次，邪恶方直接获胜")
        sess["phase"] = "team"
        return ok("🏰 投票没通过（%d同意），组队否决%d/5次，队长换成%s 重新组队。"
                  % (agree, sess["rejects"], sess["players"][sess["leader"]]["name"]))
    if arg.startswith("刺杀"):
        if sess["phase"] != "assassinate":
            return ok("🏰 还没到刺杀阶段。\n" + _avalon_status(sess))
        assassin = next(p for p in sess["players"] if p["role"] == "刺客")
        if assassin["uid"] != ctx["uid"] and not ctx["rule_break"]:
            return ok("🏰 只有刺客能刺杀。")
        target = _player_by_ref(sess, ctx, arg[2:].strip())
        if not target:
            return err("刺杀谁？写编号：%s。" % _alive_names(sess))
        if target["role"] == "梅林":
            return _avalon_end(state, ctx, sess, evil_win=True,
                               reason="刺客一刀命中梅林（%s），邪恶方翻盘" % target["name"])
        return _avalon_end(state, ctx, sess, evil_win=False,
                           reason="刺客刺错了人（%s是%s），梅林安然无恙"
                                  % (target["name"], target["role"]))
    return err("阿瓦隆用法：/阿瓦隆 组队 <编号...>，/阿瓦隆 投票 同意/反对，"
               "出任务牌私聊发 /阿瓦隆 出任务 成功，/阿瓦隆 状态。")

def _avalon_mission_card(state, ctx, arg):
    is_dm = ctx.get("group_kind") == "c2c" or str(ctx["group_key"]).startswith("c2c")
    found = None
    for gk_, sess in (state.get("games", {}).get("avalon") or {}).items():
        if sess.get("phase") == "mission" and ctx["uid"] in sess.get("team", []):
            found = (gk_, sess)
            break
    if not is_dm:
        return ok("🏰 出任务牌要在私聊里发我（/阿瓦隆 出任务 成功），群里发会泄密，这次不算。")
    if not found:
        return ok("🏰 没找到你正在执行的阿瓦隆任务（可能还没到出牌阶段，或你不在队伍里）。")
    gk_, sess = found
    me = next(p for p in sess["players"] if p["uid"] == ctx["uid"])
    success = "成功" in arg
    if "失败" not in arg and not success:
        return err("出任务要写成功或失败，比如 /阿瓦隆 出任务 成功。")
    if not success and me["role"] not in AVALON_EVIL:
        return ok("🏰 你是正义方，只能出成功牌。")
    sess["mission_cards"][ctx["uid"]] = success
    if len(sess["mission_cards"]) < len(sess["team"]):
        return ok("🏰 已记录你的任务牌（%d/%d人已出）。"
                  % (len(sess["mission_cards"]), len(sess["team"])))
    fails = sum(1 for v in sess["mission_cards"].values() if not v)
    need_fails = 2 if (len(sess["results"]) == 3 and len(sess["players"]) >= 7) else 1
    mission_ok = fails < need_fails
    sess["results"].append(mission_ok)
    sess["mission_cards"] = {}
    sess["team"] = []
    sess["leader"] = (sess["leader"] + 1) % len(sess["players"])
    fake_ctx = dict(ctx)
    fake_ctx["group_key"] = gk_.split(":", 1)[1] if ":" in gk_ else gk_
    fake_ctx["platform"] = gk_.split(":", 1)[0] if ":" in gk_ else ctx["platform"]
    result_txt = ("🏰 任务%s！（%d张失败牌）进度："
                  % ("成功" if mission_ok else "失败", fails)
                  + " ".join("✅" if m else "❌" for m in sess["results"]))
    if sess["results"].count(True) >= 3:
        sess["phase"] = "assassinate"
        result_txt += "\n正义方完成3个任务！刺客请在群里 /阿瓦隆 刺杀 <编号> 猜谁是梅林。"
    elif sess["results"].count(False) >= 3:
        end = _avalon_end(state, fake_ctx, sess, evil_win=True, reason="邪恶方破坏了3个任务")
        return ok(end["text"], action=dm_action([(p, end["text"]) for p in sess["players"]]))
    else:
        sess["phase"] = "team"
        result_txt += "\n下一轮队长：%s，请在群里组队。" % sess["players"][sess["leader"]]["name"]
    return ok(result_txt, action=dm_action([(p, result_txt) for p in sess["players"]]))

def _avalon_end(state, ctx, sess, evil_win, reason):
    del_session(state, "avalon", ctx)
    lines = ["🏰 阿瓦隆结束：%s！%s获胜。" % (reason, "😈 邪恶方" if evil_win else "🌟 正义方"),
             "身份揭晓：" + "、".join("%s=%s" % (p["name"], p["role"]) for p in sess["players"])]
    for p in sess["players"]:
        if (p["role"] in AVALON_EVIL) == evil_win:
            got, note = award(state, p, 80,
                              rule_break=ctx["rule_break"] and p["uid"] == ctx["uid"])
            lines.append("%s（%s）奖励%d金币%s" % (p["name"], p["role"], got, note))
    return ok("\n".join(lines))
# ------------------------------------------------------------------ UNO（暗牌）
UNO_COLORS = ["红", "黄", "蓝", "绿"]
UNO_COLOR_EMOJI = {"红": "🟥", "黄": "🟨", "蓝": "🟦", "绿": "🟩", "万能": "⬛"}

def _uno_deck():
    deck = []
    for c in UNO_COLORS:
        deck.append({"c": c, "n": "0"})
        for n in "123456789":
            deck += [{"c": c, "n": n}] * 2
        for n in ("跳过", "反转", "+2"):
            deck += [{"c": c, "n": n}] * 2
    deck += [{"c": "万能", "n": "变色"}] * 4 + [{"c": "万能", "n": "+4"}] * 4
    random.shuffle(deck)
    return deck

def _uno_card_text(card):
    return f"{UNO_COLOR_EMOJI[card['c']]}{card['c']}{card['n']}"

def _uno_hand_text(sess, p):
    cards = "、".join(f"{i + 1}.{_uno_card_text(c)}" for i, c in enumerate(p["hand"]))
    top = sess["discard"][-1]
    return (f"🃏 UNO 你的手牌（{len(p['hand'])}张）：{cards}\n"
            f"桌面顶牌：{_uno_card_text(top)}，当前颜色{sess['color']}。"
            f"轮到你时在群里 /UNO 出牌 <序号>（万能牌加颜色，如 /UNO 出牌 3 红），"
            f"没牌可出 /UNO 摸牌。")

def _uno_status(sess):
    cur = sess["players"][sess["turn"]]["name"]
    counts = "、".join(f"{p['name']} {len(p['hand'])}张" for p in sess["players"])
    return (f"🃏 UNO：顶牌{_uno_card_text(sess['discard'][-1])}，当前颜色{sess['color']}，"
            f"方向{'顺时针' if sess['direction'] > 0 else '逆时针'}，轮到{cur}。\n手牌数：{counts}")

def _uno_draw(sess, p, n):
    drawn = []
    for _ in range(n):
        if not sess["deck"]:
            top = sess["discard"].pop()
            sess["deck"] = sess["discard"]; random.shuffle(sess["deck"])
            sess["discard"] = [top]
            if not sess["deck"]:
                break
        card = sess["deck"].pop()
        p["hand"].append(card); drawn.append(card)
    return drawn

def _uno_advance(sess, steps=1):
    sess["turn"] = (sess["turn"] + sess["direction"] * steps) % len(sess["players"])
    sess["turn_at"] = time.time()

def cmd_uno(state, ctx, arg):
    arg = (arg or "").strip()
    kind, name, min_p, max_p = "uno", "UNO", 2, 6
    sess = session(state, kind, ctx)
    if arg in ("开局", "加入") or (not arg and not sess):
        _s, r = _lobby_join(state, ctx, kind, name, min_p, max_p)
        if ctx["platform"] not in DM_PLATFORMS:
            r["text"] += "\n⚠️ 这边私聊不了群友发手牌，只能凑人；正式开局请去 Telegram / Discord。"
        return r
    if arg == "退出":
        return _lobby_leave(state, ctx, kind, name, min_p, max_p)
    if arg in ("状态", ""):
        if not sess:
            return ok("🃏 还没开大厅。/UNO 开局 凑人（2-6人，TG/DC 才能正式开）。")
        if sess["phase"] == "lobby":
            return ok(_lobby_text(sess, name, min_p, max_p))
        return ok(_uno_status(sess))
    if arg in ("结束", "散了"):
        if sess and (sess["host"] == ctx["uid"] or ctx["rule_break"]):
            del_session(state, kind, ctx)
            return ok("🃏 这局 UNO 结束了。")
        return ok("🃏 只有房主能结束这局。")
    if arg == "开始":
        sess, bad = _lobby_start_gate(state, ctx, kind, name, min_p, max_p)
        if bad:
            return bad
        deck = _uno_deck()
        for p in sess["players"]:
            p["hand"] = [deck.pop() for _ in range(7)]; p["alive"] = True
        first = deck.pop()
        while first["c"] == "万能" or first["n"] in ("跳过", "反转", "+2", "+4"):
            deck.insert(0, first); first = deck.pop()
        sess.update({"phase": "playing", "deck": deck, "discard": [first],
                     "color": first["c"], "direction": 1, "turn": 0,
                     "turn_at": time.time(), "started": time.time()})
        targets = [(p, _uno_hand_text(sess, p)) for p in sess["players"]]
        return ok("🃏 UNO 开局！每人7张，手牌已私聊发给每个人（没收到先私聊我一句，"
                  "或 /UNO 手牌 重发）。\n" + _uno_status(sess)
                  + f"\n{sess['players'][0]['name']} 先出：/UNO 出牌 <序号>，没牌 /UNO 摸牌。",
                  action=dm_action(targets))
    if not sess or sess["phase"] != "playing":
        return err("UNO用法：/UNO 开局/加入/开始，/UNO 出牌 <序号> [颜色]，/UNO 摸牌，/UNO 手牌，/UNO 状态。")
    me_idx = next((i for i, p in enumerate(sess["players"]) if p["uid"] == ctx["uid"]), None)
    if arg == "手牌":
        if me_idx is None:
            return ok("🃏 你不在这局里。")
        p = sess["players"][me_idx]
        return ok(f"🃏 {ctx['name']} 的手牌已私聊重发（群里不公开）。",
                  action=dm_action([(p, _uno_hand_text(sess, p))]))
    if arg in ("跳过回合", "催促"):
        if time.time() - sess.get("turn_at", 0) < 120 and not ctx["rule_break"]:
            return ok("🃏 还没到2分钟，再等等当前玩家。")
        cur = sess["players"][sess["turn"]]
        _uno_advance(sess)
        nxt = sess["players"][sess["turn"]]
        return ok(f"🃏 {cur['name']} 超时跳过，轮到{nxt['name']}。\n" + _uno_status(sess),
                  action=dm_action([(nxt, _uno_hand_text(sess, nxt))]))
    if me_idx is None:
        return ok("🃏 你不在这局里，等下一局吧。")
    if me_idx != sess["turn"]:
        return ok(f"🃏 还没轮到你，现在是{sess['players'][sess['turn']]['name']} 的回合。")
    me = sess["players"][me_idx]
    if arg == "摸牌":
        drawn = _uno_draw(sess, me, 1)
        _uno_advance(sess)
        nxt = sess["players"][sess["turn"]]
        return ok(f"🃏 {ctx['name']} 摸了1张（共{len(me['hand'])}张），轮到{nxt['name']}。",
                  action=dm_action([(me, f"🃏 你摸到了{_uno_card_text(drawn[0]) if drawn else '（牌堆空了）'}。\n"
                                         + _uno_hand_text(sess, me)),
                                    (nxt, _uno_hand_text(sess, nxt))]))
    if arg.startswith("出牌"):
        rest = arg[2:].strip()
        card = None; card_idx = None
        m = re.match(r"(\d+)", rest)
        color_choice = None
        if m and 1 <= int(m.group(1)) <= len(me["hand"]):
            card_idx = int(m.group(1)) - 1; card = me["hand"][card_idx]
            color_choice = next((c for c in UNO_COLORS if c in rest[m.end():]), None)
        else:
            for i, c in enumerate(me["hand"]):
                if f"{c['c']}{c['n']}" in rest or (c["c"] == "万能" and c["n"] in rest):
                    card_idx, card = i, c; break
            if card is not None:
                tail = rest.replace(f"{card['c']}{card['n']}", "").replace(card["n"], "")
                color_choice = next((c for c in UNO_COLORS if c in tail), None)
        if card is None:
            return err("出哪张？写手牌序号比如 /UNO 出牌 3，或牌面 /UNO 出牌 红5。/UNO 手牌 看自己的牌。")
        top = sess["discard"][-1]
        playable = (card["c"] == "万能" or card["c"] == sess["color"]
                    or card["n"] == top["n"])
        if not playable:
            return ok(f"🃏 {_uno_card_text(card)} 跟不上顶牌{_uno_card_text(top)}"
                      f"（当前颜色{sess['color']}），换一张或 /UNO 摸牌。")
        if card["c"] == "万能" and not color_choice:
            return err("万能牌要选颜色，比如 /UNO 出牌 " + str(card_idx + 1) + " 红。")
        me["hand"].pop(card_idx)
        sess["discard"].append(card)
        sess["color"] = color_choice if card["c"] == "万能" else card["c"]
        if not me["hand"]:
            del_session(state, kind, ctx)
            got, note = award(state, me, 100, rule_break=ctx["rule_break"])
            return ok(f"🎉 {ctx['name']} 打出{_uno_card_text(card)}，手牌出完了，UNO 获胜！"
                      f"奖励{got}金币{note}。")
        uno_note = f"\n⚠️ {ctx['name']} 只剩1张牌了，UNO！" if len(me["hand"]) == 1 else ""
        effect = ""
        steps = 1
        victim = None
        if card["n"] == "跳过":
            skipped = sess["players"][(sess["turn"] + sess["direction"]) % len(sess["players"])]
            effect = f"，{skipped['name']} 被跳过"
            steps = 2
        elif card["n"] == "反转":
            sess["direction"] *= -1
            effect = "，方向反转"
            if len(sess["players"]) == 2:
                steps = 2
        elif card["n"] in ("+2", "+4"):
            victim = sess["players"][(sess["turn"] + sess["direction"]) % len(sess["players"])]
            _uno_draw(sess, victim, 2 if card["n"] == "+2" else 4)
            effect = f"，{victim['name']} 摸{2 if card['n'] == '+2' else 4}张并被跳过"
            steps = 2
        _uno_advance(sess, steps)
        nxt = sess["players"][sess["turn"]]
        targets = [(nxt, _uno_hand_text(sess, nxt))]
        if victim is not None:
            targets.append((victim, _uno_hand_text(sess, victim)))
        return ok(f"🃏 {ctx['name']} 打出{_uno_card_text(card)}"
                  + (f"，选了{color_choice}色" if card["c"] == "万能" else "")
                  + f"{effect}。轮到{nxt['name']}（手牌已私聊）。{uno_note}",
                  action=dm_action(targets))
    return err("UNO用法：/UNO 出牌 <序号> [颜色]，/UNO 摸牌，/UNO 手牌，/UNO 状态。")

COMMANDS = {
    "minesweeper": cmd_minesweeper, "idiom_chain": cmd_idiom_chain,
    "spot_diff": cmd_spot_diff, "truth_dare": cmd_truth_dare,
    "silhouette": cmd_silhouette, "twenty_q": cmd_twenty_q,
    "life_restart": cmd_life_restart, "wavelength": cmd_wavelength,
    "court": cmd_court, "evidence": cmd_evidence, "mahjong": cmd_mahjong,
    "undercover": cmd_undercover, "avalon": cmd_avalon, "uno": cmd_uno,
}

def main():
    p = argparse.ArgumentParser(description="QQ 锐喵第二批游戏模块 batch2")
    p.add_argument("cmd", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a, _unknown = p.parse_known_args()
    if a.cmd not in COMMANDS:
        emit(err(f"未知游戏指令「{a.cmd}」，可用：{', '.join(COMMANDS)}。"))
    ctx = parse_ctx(a.ctx)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    lock_fd = os.open(LOCK_PATH, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(lock_fd, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        state = load_state()
        try:
            result = COMMANDS[a.cmd](state, ctx, a.arg or "")
        except Exception as exc:
            result = err(f"游戏模块出错啦（{type(exc).__name__}），稍后再试。")
        save_state(state)
    emit(result)

if __name__ == "__main__":
    main()
