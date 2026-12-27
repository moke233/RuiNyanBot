#!/usr/bin/env python3
"""QQ 锐喵第一批复刻【游戏模块】batch1_games.py

纯本地、无网络。状态存 data/batch1_games_state.json（0600，原子写 + flock）。
金币一律 subprocess 调同目录 economy.py adjust，不直接改 economy_state.json；
环境变量 BATCH1_DRY_COINS=1 时跳过真实金币（本地假余额，初始 1000/人，仅供自测）。

CLI 契约：
  python3 batch1_games.py <cmd> --ctx '<json>' --arg '<参数>'
ctx 字段：platform, group_key, group_kind(acg/wos/unknown/c2c), uid(稳定哈希),
          name, rule_break(bool), mentions[{uid,name,bot,owner}],
          prev_speakers[{uid,name}], is_owner
输出一行 JSON：{ok:true,text:"...",image_path:可选,action:可选} 或 {ok:false,error:"..."}
约定：参数错误/余额不足 -> ok:false,error（与 economy.py 一致）；
      冷却/每日上限/游戏状态提示 -> ok:true,text（大白话，直接发群里）。
rule_break=true 时跳过冷却与每日上限，扣金币带 --allow-negative。

cmd 与 arg 约定（协调者映射中文指令）：
  guess_fist  猜拳      arg="石头|剪刀|布 [押注10-200]"，冷却5秒
  guess_num   猜数字    arg="开局"|"<1-100的数>"|"结束"|"状态"（空=无局开局/有局看状态）
                        一群一局、每人猜测冷却3秒、10分钟过期
  dice_bet    押大小    arg="大|小 [押注10-500，默认10]"，三骰豹子通吃，每日20次
  dice        掷骰子    arg="2d6+3"|"d20"|"1d100"；COC检定 arg="60"|"侦查 60"|"coc 侦查 60"
  point24     24点      arg="开局"|"<表达式>"|"结束"|"排行"（空=无局开局/有局看题）
  handou      汉兜      arg="<四字>"|"状态"|"规则"（空=状态），每日一题、每人6次
  quiz        抢答      arg="开局 [原神|星铁|寒霜]"|"<答案>"|"结束"|"状态"（空=无题出题）
                        限时60秒，答对40金币，每人每日奖励上限200
  either      二选一    arg="开局"|"A"|"B"|"揭晓"|"状态"（空=无题出题/有题看题）
                        凑满5票自动揭晓
  ahoge       呆毛      arg=""(我的呆毛)|"比划"(对弹)|"摸"|"拔"|"梳理"|"修剪 [cm]"|
                        "排行 [长度|战绩]"|"粘回去"|"护理液"|"定型"
                        目标取 mentions 第一个非机器人非自己的人，
                        无 @ 则取 prev_speakers 第一个不是自己的人。
                        呆毛状态按 uid 跨群共享（不按群隔离），其余游戏按 group_key+uid 隔离。
"""
import argparse
import ast
import fcntl
import hashlib
import itertools
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime
from fractions import Fraction
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH1_GAMES_STATE_PATH") or os.path.join(BASE_DIR, "data", "batch1_games_state.json")
LOCK_PATH = STATE_PATH + ".lock"
ECONOMY_PATH = os.path.join(BASE_DIR, "economy.py")
DRY_COINS = os.environ.get("BATCH1_DRY_COINS") == "1" and bool(os.environ.get("BATCH1_GAMES_STATE_PATH"))


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def ok(text, **extra):
    return {"ok": True, "text": text, **extra}


def err(msg):
    return {"ok": False, "error": msg}


def today_str():
    from datetime import timedelta as _td
    return (datetime.now(ZoneInfo("Asia/Shanghai")) - _td(hours=4)).strftime("%Y-%m-%d")  # 4点日界


def now_ts():
    return time.time()


# ------------------------------------------------------------------ state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, json.JSONDecodeError):
        emit(err("游戏状态文件损坏，暂时玩不了，请联系主人处理。"))
    return state if isinstance(state, dict) else {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp_path = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, STATE_PATH)
    os.chmod(STATE_PATH, 0o600)


# ------------------------------------------------------------------ coins
def adjust_coins(state, ctx, delta, reason=""):
    """调 economy.py adjust。返回 (成功bool, 余额或None, 错误文案)。
    delta>0 加钱，delta<0 扣钱（余额不足 ok:false）。"""
    if delta == 0:
        return True, None, ""
    if DRY_COINS:
        balances = state.setdefault("dry_balances", {})
        bal = balances.get(ctx["uid"], 1000)
        # 整活债豁免(2026-12-21, 与 economy.py DEBT_RELIEF_THRESHOLD 同口径): 余额<-20000 干跑预检也放行
        if delta < 0 and bal < -delta and bal >= -20000 and not ctx["rule_break"]:
            return False, bal, f"余额不足：你有 {bal} 金币，需要 {-delta}。先签到或打工攒一点吧。"
        bal += delta
        balances[ctx["uid"]] = bal
        return True, bal, ""
    cmd = [sys.executable, ECONOMY_PATH, "adjust",
           "--name", ctx["name"], "--uid", ctx["uid"], "--delta", str(delta)]
    if ctx["rule_break"] and delta < 0:
        cmd.append("--allow-negative")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False, None, "金币系统暂时没响应，这局先不扣不发，稍后再试。"
    line = (proc.stdout or "").strip().splitlines()
    try:
        res = json.loads(line[-1]) if line else {}
    except json.JSONDecodeError:
        res = {}
    if res.get("ok"):
        return True, res.get("balance"), ""
    return False, res.get("balance"), res.get("error") or "金币系统出错，这局先不扣不发，稍后再试。"


def bal_text(balance):
    return f"当前余额 {balance} 金币。" if isinstance(balance, int) else ""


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
    if "暂时没响应" in msg or "暂时无法" in msg:
        return "コインシステムが一時的に応答していません。後で再試行してください。"
    if "金币" in msg or "经济系统" in msg:
        return "コインシステムでエラーが発生しました。後で再試行してください。"
    return msg


# ------------------------------------------------------------------ helpers
def gkey(ctx):
    return f"{ctx['platform']}:{ctx['group_key']}"


def ukey(ctx):
    return f"{gkey(ctx)}|{ctx['uid']}"


def check_cooldown(state, ctx, kind, seconds):
    """返回 None 表示可玩；否则返回提示文案。rule_break 跳过。"""
    if ctx["rule_break"]:
        return None
    last = state.setdefault("cooldowns", {}).get(f"{kind}|{ukey(ctx)}", 0)
    remain = seconds - (now_ts() - last)
    if remain > 0:
        return f"⏳ {ctx['name']} 手速太快啦，{int(remain) + 1} 秒后再来。"
    return None


def stamp_cooldown(state, ctx, kind):
    state.setdefault("cooldowns", {})[f"{kind}|{ukey(ctx)}"] = now_ts()


def daily_count(state, key):
    rec = state.setdefault("daily", {}).get(key)
    if not rec or rec.get("date") != today_str():
        return 0
    return rec.get("count", 0)


def daily_bump(state, key, amount=1):
    daily = state.setdefault("daily", {})
    rec = daily.get(key)
    if not rec or rec.get("date") != today_str():
        rec = {"date": today_str(), "count": 0}
        daily[key] = rec
    rec["count"] += amount
    return rec["count"]


def parse_bet(text, lo, hi, ctx):
    """解析押注，返回 (bet, 错误文案)。rule_break 放宽上下限（仍须正数）。"""
    try:
        bet = int(text)
    except (TypeError, ValueError):
        return None, f"押注要写数字哦，比如 {lo}。你写的是「{text}」。"
    if bet <= 0:
        return None, "押注得是正数，不能押 0 或负数。"
    if not ctx["rule_break"] and not (lo <= bet <= hi):
        return None, f"押注要在 {lo}-{hi} 金币之间，你押的是 {bet}。"
    return bet, None


def stable_rng(*parts):
    seed = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return random.Random(seed)

# ------------------------------------------------------------------ 猜拳
FIST = {"石头": "✊", "剪刀": "✌️", "布": "🖐️"}
FIST_ALIAS = {"锤": "石头", "拳头": "石头", "剪": "剪刀", "包": "布", "✊": "石头",
              "✌️": "剪刀", "✌": "剪刀", "🖐️": "布", "🖐": "布", "✋": "布"}
FIST_BEATS = {"石头": "剪刀", "剪刀": "布", "布": "石头"}


def cmd_guess_fist(state, ctx, arg):
    parts = arg.split()
    if not parts:
        return ok("✊✌️🖐️ 猜拳怎么玩：/猜拳 石头（或剪刀/布），想押金币就 /猜拳 石头 50，押注 10-200，赢了翻倍。")
    mine = FIST_ALIAS.get(parts[0], parts[0])
    if mine not in FIST:
        return err(f"猜拳只能出石头、剪刀、布，你出的是「{parts[0]}」。")
    bet = 0
    if len(parts) > 1:
        bet, e = parse_bet(parts[1], 10, 200, ctx)
        if e:
            return err(e)
    cd = check_cooldown(state, ctx, "fist", 5)
    if cd:
        return ok(cd)
    balance = None
    if bet:
        good, balance, e = adjust_coins(state, ctx, -bet, "猜拳押注")
        if not good:
            return err(e)
    stamp_cooldown(state, ctx, "fist")
    bot = random.choice(list(FIST))
    head = f"{ctx['name']} 出 {FIST[mine]}{mine}，锐喵 出 {FIST[bot]}{bot} —— "
    if mine == bot:
        if bet:
            _ok, balance, _e = adjust_coins(state, ctx, bet, "猜拳平局退款")
            if not _ok:
                return err(f"平局，但退注没成功（{_e}），押注 {bet} 金币先记着，找主人核对。")
            return ok(head + f"平局！押注 {bet} 金币退回。{bal_text(balance)}")
        return ok(head + "平局！再来一局？")
    if FIST_BEATS[mine] == bot:
        if bet:
            _ok, balance, _e = adjust_coins(state, ctx, bet * 2, "猜拳获胜")
            if not _ok:
                return err(f"你赢了，但奖金发放失败（{_e}），应得 {bet * 2} 金币先记着，找主人核对。")
            return ok(head + f"你赢啦🎉 押 {bet} 赢 {bet}，到账 {bet * 2} 金币。{bal_text(balance)}")
        return ok(head + "你赢啦🎉 锐喵认输！")
    if bet:
        return ok(head + f"锐喵赢啦，押注 {bet} 金币归我啦。{bal_text(balance)}")
    return ok(head + "锐喵赢啦嘿嘿。")


# ------------------------------------------------------------------ 猜数字
GUESS_NUM_EXPIRE = 600


def _guess_num_game(state, ctx):
    game = state.setdefault("guess_num", {}).get(gkey(ctx))
    if game and now_ts() - game["started_at"] > GUESS_NUM_EXPIRE:
        del state["guess_num"][gkey(ctx)]
        return None, game  # (当前局, 刚过期局)
    return game, None


def cmd_guess_num(state, ctx, arg):
    arg = arg.strip()
    game, expired = _guess_num_game(state, ctx)
    if arg in ("开局", "开始", "来一局") or (not arg and not game):
        if game:
            return ok(f"🔢 已经有一局在猜啦（{game['starter_name']} 开的，已猜 {game['guesses']} 次，"
                      f"范围 {game['low']}-{game['high']}）。直接 /猜数字 <数> 接着猜，或 /猜数字 结束 看答案。")
        state.setdefault("guess_num", {})[gkey(ctx)] = {
            "answer": random.randint(1, 100), "starter_uid": ctx["uid"],
            "starter_name": ctx["name"], "started_at": now_ts(),
            "guesses": 0, "low": 1, "high": 100}
        note = f"（上一局过期了，答案是 {expired['answer']}）\n" if expired else ""
        return ok(note + f"🔢 猜数字开局！{ctx['name']} 出题，锐喵心里想了个 1-100 的数，"
                         "大家 /猜数字 <数> 来猜，我会提示大了还是小了，猜中奖励金币，10 分钟过期。")
    if arg in ("结束", "看答案", "放弃"):
        if not game:
            return ok("🔢 现在没有在猜的局，/猜数字 开局 来一局吧。")
        del state["guess_num"][gkey(ctx)]
        return ok(f"🔢 这局结束，答案是 {game['answer']}（一共猜了 {game['guesses']} 次）。")
    if arg in ("状态", ""):
        if not game:
            return ok("🔢 现在没有在猜的局，/猜数字 开局 来一局吧。")
        left = int((GUESS_NUM_EXPIRE - (now_ts() - game["started_at"])) // 60) + 1
        return ok(f"🔢 猜数字进行中：{game['starter_name']} 开的局，已猜 {game['guesses']} 次，"
                  f"范围缩小到 {game['low']}-{game['high']}，还剩约 {left} 分钟。/猜数字 <数> 继续猜。")
    try:
        num = int(arg)
    except ValueError:
        return err(f"猜数字要写 1-100 的整数，你写的是「{arg}」。开新局用 /猜数字 开局。")
    if not game:
        return ok("🔢 现在没有在猜的局，先 /猜数字 开局 再猜。")
    if not (1 <= num <= 100):
        return err(f"要猜 1-100 之间的数，你猜的是 {num}。")
    cd = check_cooldown(state, ctx, "guess_num", 3)
    if cd:
        return ok(cd)
    stamp_cooldown(state, ctx, "guess_num")
    game["guesses"] += 1
    if num == game["answer"]:
        del state["guess_num"][gkey(ctx)]
        reward = 100 if game["guesses"] <= 5 else 60 if game["guesses"] <= 10 else 30
        wins_key = f"guess_num_wins|{ctx['uid']}"
        if not ctx["rule_break"] and daily_count(state, wins_key) >= 5:
            return ok(f"🎉 {ctx['name']} 猜中啦！答案就是 {num}（全场第 {game['guesses']} 次猜中）。"
                      "不过你今天猜数字奖励已经领满 5 次啦，这次只有掌声👏 明天再来赚。")
        daily_bump(state, wins_key)
        _ok, balance, _e = adjust_coins(state, ctx, reward, "奖励")
        _pay_note = "" if _ok else f"（奖励 {reward} 金币发放失败未到账：{_e}）"
        return ok(f"🎉 {ctx['name']} 猜中啦！答案就是 {num}（全场第 {game['guesses']} 次猜中），"
                  f"奖励 {reward} 金币。{bal_text(balance)}{_pay_note}")
    if num < game["answer"]:
        game["low"] = max(game["low"], num + 1)
        return ok(f"🔢 {ctx['name']} 猜 {num} —— 小了，再大一点（现在范围 {game['low']}-{game['high']}，已猜 {game['guesses']} 次）。")
    game["high"] = min(game["high"], num - 1)
    return ok(f"🔢 {ctx['name']} 猜 {num} —— 大了，再小一点（现在范围 {game['low']}-{game['high']}，已猜 {game['guesses']} 次）。")


# ------------------------------------------------------------------ 押大小
def cmd_dice_bet(state, ctx, arg):
    parts = arg.split()
    if not parts or parts[0] not in ("大", "小"):
        return ok("🎲 押大小怎么玩：/押大小 大 50（或小），三颗骰子总和 11-17 算大、4-10 算小，"
                  "押注 10-500，猜中翻倍；开出豹子（三颗一样）庄家通吃。每天最多玩 20 次。")
    side = parts[0]
    bet = 10
    if len(parts) > 1:
        bet, e = parse_bet(parts[1], 10, 500, ctx)
        if e:
            return err(e)
    count_key = f"dice_bet|{ctx['uid']}"
    if not ctx["rule_break"] and daily_count(state, count_key) >= 20:
        return ok(f"🎲 {ctx['name']} 今天押大小已经玩满 20 次啦，收手歇歇，明天再来。")
    good, balance, e = adjust_coins(state, ctx, -bet, "押大小押注")
    if not good:
        return err(e)
    daily_bump(state, count_key)
    dice = [random.randint(1, 6) for _ in range(3)]
    total = sum(dice)
    faces = " ".join("⚀⚁⚂⚃⚄⚅"[d - 1] for d in dice)
    left = 20 - daily_count(state, count_key)
    tail = f"今天还能玩 {left} 次。" if not ctx["rule_break"] else ""
    if len(set(dice)) == 1:
        return ok(f"🎲 {ctx['name']} 押{side} {bet} 金币，开出 {faces}（{dice[0]}+{dice[1]}+{dice[2]}={total}）"
                  f"—— 豹子！庄家通吃，{bet} 金币没啦。{bal_text(balance)}{tail}")
    result = "大" if total >= 11 else "小"
    if result == side:
        _ok, balance, _e = adjust_coins(state, ctx, bet * 2, "奖励")
        _pay_note = "" if _ok else f"（奖励 {bet * 2} 金币发放失败未到账：{_e}）"
        return ok(f"🎲 {ctx['name']} 押{side} {bet} 金币，开出 {faces}（{dice[0]}+{dice[1]}+{dice[2]}={total}）"
                  f"—— {result}！押中啦🎉 到账 {bet * 2} 金币。{bal_text(balance)}{tail}{_pay_note}")
    return ok(f"🎲 {ctx['name']} 押{side} {bet} 金币，开出 {faces}（{dice[0]}+{dice[1]}+{dice[2]}={total}）"
              f"—— 是{result}，没押中，{bet} 金币归庄家啦。{bal_text(balance)}{tail}")


# ------------------------------------------------------------------ 掷骰子 / COC
DICE_TERM = re.compile(r"^(\d*)d(\d+)$", re.IGNORECASE)


def _roll_dice_expr(expr):
    """解析 2d6+3 / d20 / 1d100 / 2d6+1d4-1，返回 (文案明细, 总和) 或 (None, 错误)。"""
    expr = expr.replace(" ", "").lower()
    if not re.fullmatch(r"[+-]?(\d*d\d+|\d+)([+-](\d*d\d+|\d+))*", expr):
        return None, f"骰子写法看不懂：「{expr}」。例子：2d6+3、d20、1d100。"
    tokens = re.findall(r"[+-]?[^+-]+", expr)
    total, details = 0, []
    for tok in tokens:
        sign = -1 if tok.startswith("-") else 1
        body = tok.lstrip("+-")
        m = DICE_TERM.match(body)
        if m:
            count = int(m.group(1) or 1)
            sides = int(m.group(2))
            if not (1 <= count <= 100):
                return None, f"骰子个数要在 1-100 之间，你写的是 {count} 个。"
            if not (2 <= sides <= 1000):
                return None, f"骰子面数要在 2-1000 之间，你写的是 d{sides}。"
            rolls = [random.randint(1, sides) for _ in range(count)]
            total += sign * sum(rolls)
            details.append(("+" if sign > 0 and details else "-" if sign < 0 else "")
                           + f"{count}d{sides}[" + ",".join(map(str, rolls)) + "]")
        else:
            total += sign * int(body)
            details.append(("+" if sign > 0 and details else "-" if sign < 0 else "") + body)
    return (" ".join(details), total), None


def _coc_check(name, skill_name, skill):
    roll = random.randint(1, 100)
    label = f"{skill_name} {skill}" if skill_name else f"技能值 {skill}"
    if roll <= 5:
        verdict = "🌟 大成功！"
    elif roll >= 96:
        verdict = "💀 大失败！"
    elif roll <= skill // 5:
        verdict = "✨ 极难成功！"
    elif roll <= skill // 2:
        verdict = "✅ 困难成功！"
    elif roll <= skill:
        verdict = "✅ 成功。"
    else:
        verdict = "❌ 失败。"
    return ok(f"🎲 {name} {label} 检定：1d100 = {roll} —— {verdict}"
              f"（极难≤{skill // 5} / 困难≤{skill // 2} / 成功≤{skill}）")


def cmd_dice(state, ctx, arg):
    arg = arg.strip()
    if not arg:
        return ok("🎲 掷骰子怎么玩：/骰子 2d6+3、/骰子 d20；COC 检定：/骰子 侦查 60 或 /骰子 60。")
    m = re.match(r"^(?:coc|检定)\s*(.*)$", arg, re.IGNORECASE)
    body = m.group(1).strip() if m else arg
    if m or re.fullmatch(r"\d{1,3}", body) or re.fullmatch(r"\S+\s+\d{1,3}", body):
        parts = body.split()
        if len(parts) == 1 and parts[0].isdigit():
            skill_name, skill = "", int(parts[0])
        elif len(parts) == 2 and parts[1].isdigit():
            skill_name, skill = parts[0][:12], int(parts[1])
        else:
            return err(f"COC 检定写法：/骰子 侦查 60（技能名可省）。你写的是「{arg}」。")
        if not (1 <= skill <= 100):
            return err(f"技能值要在 1-100 之间，你写的是 {skill}。")
        return _coc_check(ctx["name"], skill_name, skill)
    result, e = _roll_dice_expr(body)
    if e:
        return err(e)
    detail, total = result
    return ok(f"🎲 {ctx['name']} 掷骰：{detail} = {total}")


# ------------------------------------------------------------------ 24点
def _solve24(nums):
    """本地验证有解并返回一个解法表达式（Fraction 精确运算），无解返回 None。"""
    ops = [("+", lambda a, b: a + b), ("-", lambda a, b: a - b),
           ("*", lambda a, b: a * b), ("/", lambda a, b: a / b if b else None)]
    for perm in set(itertools.permutations(nums)):
        a, b, c, d = [Fraction(x) for x in perm]
        for (s1, f1), (s2, f2), (s3, f3) in itertools.product(ops, repeat=3):
            shapes = []
            v = f1(a, b)
            if v is not None:
                v2 = f2(v, c)
                if v2 is not None and f3(v2, d) == 24:
                    shapes.append(f"(({perm[0]}{s1}{perm[1]}){s2}{perm[2]}){s3}{perm[3]}")
                v3 = f3(c, d)
                if v3 is not None and f2(v, v3) == 24:
                    shapes.append(f"({perm[0]}{s1}{perm[1]}){s2}({perm[2]}{s3}{perm[3]})")
            v = f2(b, c)
            if v is not None:
                v2 = f1(a, v)
                if v2 is not None and f3(v2, d) == 24:
                    shapes.append(f"({perm[0]}{s1}({perm[1]}{s2}{perm[2]})){s3}{perm[3]}")
                v3 = f3(v, d)
                if v3 is not None and f1(a, v3) == 24:
                    shapes.append(f"{perm[0]}{s1}(({perm[1]}{s2}{perm[2]}){s3}{perm[3]})")
            v = f3(c, d)
            if v is not None:
                v2 = f2(b, v)
                if v2 is not None and f1(a, v2) == 24:
                    shapes.append(f"{perm[0]}{s1}({perm[1]}{s2}({perm[2]}{s3}{perm[3]}))")
            if shapes:
                return shapes[0]
    return None


def _eval24(expr, nums):
    """安全求值：只允许数字与 +-*/()，且用足给定的 4 个数。返回 (Fraction值, 错误)。"""
    expr = (expr.replace("×", "*").replace("÷", "/").replace("（", "(").replace("）", ")")
            .replace("＋", "+").replace("－", "-").replace("＝", "=").strip())
    expr = expr.rstrip("=").strip()
    if expr.endswith("24") and "=" in expr:
        expr = expr[:expr.rfind("=")].strip()
    if not re.fullmatch(r"[0-9+\-*/() ]+", expr) or not expr:
        return None, "表达式只能用数字和 + - * / ( )，比如 (8-4)*(3+3)。"
    used = sorted(int(x) for x in re.findall(r"\d+", expr))
    if used != sorted(nums):
        return None, (f"要用足这 4 个数 {nums}，每个正好用一次；你用了 {used}。")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None, "表达式写得有点问题，检查一下括号和运算符。"

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return Fraction(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = ev(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if b == 0:
                raise ZeroDivisionError
            return a / b
        raise ValueError

    try:
        return ev(tree), None
    except ZeroDivisionError:
        return None, "表达式里除以 0 啦，换个算法。"
    except (ValueError, RecursionError):
        return None, "表达式只能用数字和 + - * / ( )。"


POINT24_EXPIRE = 600


def cmd_point24(state, ctx, arg):
    arg = arg.strip()
    games = state.setdefault("point24", {})
    game = games.get(gkey(ctx))
    if game and now_ts() - game["started_at"] > POINT24_EXPIRE:
        del games[gkey(ctx)]
        game = None
    if arg in ("排行", "排名"):
        scores = state.setdefault("point24_scores", {}).get(gkey(ctx), {})
        if not scores:
            return ok("🃏 本群 24 点还没人答对过，/24点 开局 来抢第一名。")
        top = sorted(scores.values(), key=lambda s: -s["wins"])[:10]
        lines = [f"{i + 1}. {s['name']} —— 答对 {s['wins']} 局" for i, s in enumerate(top)]
        return ok("🃏 本群 24 点排行：\n" + "\n".join(lines))
    if arg in ("结束", "放弃", "看答案"):
        if not game:
            return ok("🃏 现在没有在玩的 24 点，/24点 开局 来一局。")
        if ctx["uid"] != game["starter_uid"] and not ctx["is_owner"] and not ctx["rule_break"]:
            return ok(f"🃏 这局是 {game['starter_name']} 开的，只有开局的人能结束。题目：{game['nums']}，继续抢答吧！")
        del games[gkey(ctx)]
        return ok(f"🃏 这局结束。题目 {game['nums']} 的一种解法：{game['solution']} = 24。")
    if arg in ("开局", "开始", "来一局") or (not arg and not game):
        if game:
            return ok(f"🃏 已经有一局在玩啦，题目 {game['nums']}，/24点 <表达式> 抢答，比如 /24点 (8-4)*(3+3)。")
        day_key = f"point24_games|{gkey(ctx)}"
        if not ctx["rule_break"] and daily_count(state, day_key) >= 30:
            return ok("🃏 本群今天 24 点已经开满 30 局啦，歇歇脑子，明天再来。")
        nums, solution = None, None
        for _ in range(200):
            cand = [random.randint(1, 13) for _ in range(4)]
            solution = _solve24(cand)
            if solution:
                nums = cand
                break
        if nums is None:
            nums, solution = [1, 2, 3, 4], _solve24([1, 2, 3, 4])
        daily_bump(state, day_key)
        games[gkey(ctx)] = {"nums": nums, "solution": solution, "starter_uid": ctx["uid"],
                            "starter_name": ctx["name"], "started_at": now_ts()}
        return ok(f"🃏 24 点开局！题目：{nums[0]}、{nums[1]}、{nums[2]}、{nums[3]}，"
                  "用 + - * / 和括号凑出 24，每个数正好用一次。/24点 <表达式> 抢答，答对奖励 60 金币！")
    if not arg:
        return ok(f"🃏 24 点进行中，题目 {game['nums']}，/24点 <表达式> 抢答。")
    if not game:
        return ok("🃏 现在没有在玩的 24 点，先 /24点 开局。")
    value, e = _eval24(arg, game["nums"])
    if e:
        return ok(f"🃏 {ctx['name']}，{e} 题目还是 {game['nums']}，再想想。")
    if value != 24:
        shown = int(value) if value.denominator == 1 else f"{value.numerator}/{value.denominator}"
        return ok(f"🃏 {ctx['name']} 算出来是 {shown}，不是 24，再想想。题目 {game['nums']}。")
    del games[gkey(ctx)]
    scores = state.setdefault("point24_scores", {}).setdefault(gkey(ctx), {})
    rec = scores.setdefault(ctx["uid"], {"name": ctx["name"], "wins": 0})
    rec["name"], rec["wins"] = ctx["name"], rec["wins"] + 1
    rank = 1 + sum(1 for s in scores.values() if s["wins"] > rec["wins"])
    wins_key = f"point24_wins|{ctx['uid']}"
    if not ctx["rule_break"] and daily_count(state, wins_key) >= 10:
        return ok(f"🎉 {ctx['name']} 答对啦！{arg} = 24。本群累计答对 {rec['wins']} 局（第 {rank} 名）。"
                  "不过你今天 24 点奖励领满 10 次啦，这次只有掌声👏")
    daily_bump(state, wins_key)
    _ok, balance, _e = adjust_coins(state, ctx, 60, "奖励")
    _pay_note = "" if _ok else f"（奖励 60 金币发放失败未到账：{_e}）"
    return ok(f"🎉 {ctx['name']} 答对啦！{arg} = 24，奖励 60 金币。{bal_text(balance)}{_pay_note}"
              f"本群累计答对 {rec['wins']} 局，排第 {rank} 名（/24点 排行 看榜）。")


# ------------------------------------------------------------------ 汉兜
# 本地四字词库（常见成语，带拼音），每日一题按日期种子选，全群同题。
HANDOU_WORDS = [
    ("一心一意", "yī xīn yī yì"), ("三心二意", "sān xīn èr yì"), ("四面八方", "sì miàn bā fāng"),
    ("五颜六色", "wǔ yán liù sè"), ("七上八下", "qī shàng bā xià"), ("九牛一毛", "jiǔ niú yī máo"),
    ("十全十美", "shí quán shí měi"), ("百发百中", "bǎi fā bǎi zhòng"), ("千方百计", "qiān fāng bǎi jì"),
    ("万众一心", "wàn zhòng yī xīn"), ("画龙点睛", "huà lóng diǎn jīng"), ("守株待兔", "shǒu zhū dài tù"),
    ("亡羊补牢", "wáng yáng bǔ láo"), ("狐假虎威", "hú jiǎ hǔ wēi"), ("井底之蛙", "jǐng dǐ zhī wā"),
    ("对牛弹琴", "duì niú tán qín"), ("杯弓蛇影", "bēi gōng shé yǐng"), ("掩耳盗铃", "yǎn ěr dào líng"),
    ("自相矛盾", "zì xiāng máo dùn"), ("刻舟求剑", "kè zhōu qiú jiàn"), ("买椟还珠", "mǎi dú huán zhū"),
    ("滥竽充数", "làn yú chōng shù"), ("叶公好龙", "yè gōng hào lóng"), ("胸有成竹", "xiōng yǒu chéng zhú"),
    ("画蛇添足", "huà shé tiān zú"), ("望梅止渴", "wàng méi zhǐ kě"), ("纸上谈兵", "zhǐ shàng tán bīng"),
    ("卧薪尝胆", "wò xīn cháng dǎn"), ("破釜沉舟", "pò fǔ chén zhōu"), ("四面楚歌", "sì miàn chǔ gē"),
    ("草木皆兵", "cǎo mù jiē bīng"), ("风声鹤唳", "fēng shēng hè lì"), ("闻鸡起舞", "wén jī qǐ wǔ"),
    ("悬梁刺股", "xuán liáng cì gǔ"), ("囊萤映雪", "náng yíng yìng xuě"), ("程门立雪", "chéng mén lì xuě"),
    ("三顾茅庐", "sān gù máo lú"), ("负荆请罪", "fù jīng qǐng zuì"), ("完璧归赵", "wán bì guī zhào"),
    ("毛遂自荐", "máo suì zì jiàn"), ("一鸣惊人", "yī míng jīng rén"), ("惊弓之鸟", "jīng gōng zhī niǎo"),
    ("塞翁失马", "sài wēng shī mǎ"), ("愚公移山", "yú gōng yí shān"), ("精卫填海", "jīng wèi tián hǎi"),
    ("夸父逐日", "kuā fù zhú rì"), ("女娲补天", "nǚ wā bǔ tiān"), ("开天辟地", "kāi tiān pì dì"),
    ("山清水秀", "shān qīng shuǐ xiù"), ("鸟语花香", "niǎo yǔ huā xiāng"), ("春暖花开", "chūn nuǎn huā kāi"),
    ("秋高气爽", "qiū gāo qì shuǎng"), ("冰天雪地", "bīng tiān xuě dì"), ("风和日丽", "fēng hé rì lì"),
    ("心花怒放", "xīn huā nù fàng"), ("眉开眼笑", "méi kāi yǎn xiào"), ("手舞足蹈", "shǒu wǔ zú dǎo"),
    ("专心致志", "zhuān xīn zhì zhì"), ("聚精会神", "jù jīng huì shén"), ("全神贯注", "quán shén guàn zhù"),
    ("废寝忘食", "fèi qǐn wàng shí"), ("日夜兼程", "rì yè jiān chéng"), ("马不停蹄", "mǎ bù tíng tí"),
    ("争先恐后", "zhēng xiān kǒng hòu"), ("井井有条", "jǐng jǐng yǒu tiáo"), ("有条不紊", "yǒu tiáo bù wěn"),
    ("小心翼翼", "xiǎo xīn yì yì"), ("光明正大", "guāng míng zhèng dà"), ("堂堂正正", "táng táng zhèng zhèng"),
    ("大公无私", "dà gōng wú sī"), ("助人为乐", "zhù rén wéi lè"), ("见义勇为", "jiàn yì yòng wéi"),
    ("拾金不昧", "shí jīn bù mèi"), ("诚心诚意", "chéng xīn chéng yì"), ("真心实意", "zhēn xīn shí yì"),
]


def _handou_today():
    idx = int(hashlib.sha256(f"handou|{today_str()}".encode()).hexdigest(), 16) % len(HANDOU_WORDS)
    return HANDOU_WORDS[idx]


def _handou_feedback(guess, answer):
    """两遍扫描处理重复字：先绿后黄。返回色块串。"""
    marks = ["⬜"] * 4
    rest = list(answer)
    for i in range(4):
        if guess[i] == answer[i]:
            marks[i] = "🟩"
            rest[i] = None
    for i in range(4):
        if marks[i] == "🟩":
            continue
        if guess[i] in rest:
            marks[i] = "🟨"
            rest[rest.index(guess[i])] = None
    return "".join(marks)


HANDOU_REWARDS = [100, 80, 60, 40, 30, 20]


def cmd_handou(state, ctx, arg):
    arg = arg.strip()
    word, pinyin = _handou_today()
    users = state.setdefault("handou", {})
    rec = users.get(ukey(ctx))
    if not rec or rec.get("date") != today_str():
        rec = {"date": today_str(), "guesses": [], "won": False}
        users[ukey(ctx)] = rec
    if arg in ("规则", "怎么玩", "help"):
        return ok("🀄 汉兜：每天一个四字成语，全群同题，每人 6 次机会。/汉兜 <四字> 猜，"
                  "🟩=字和位置都对，🟨=有这个字但位置不对，⬜=没有这个字。猜中奖励金币，越早猜中越多。")
    if arg in ("状态", ""):
        if rec["won"]:
            return ok(f"🀄 {ctx['name']} 今天已经猜中啦（用了 {len(rec['guesses'])} 次），明天换新题。")
        if len(rec["guesses"]) >= 6:
            return ok(f"🀄 {ctx['name']} 今天 6 次都用完啦，明天换新题再来。")
        lines = [f"{g} {_handou_feedback(g, word)}" for g in rec["guesses"]]
        prog = ("\n" + "\n".join(lines)) if lines else "还没猜过"
        return ok(f"🀄 {ctx['name']} 的汉兜进度：已猜 {len(rec['guesses'])}/6 次。{prog}\n/汉兜 <四字成语> 继续猜。")
    if len(arg) != 4 or not all("一" <= ch <= "鿿" for ch in arg):
        return err(f"汉兜要猜四个汉字，比如 /汉兜 一心一意。你写的是「{arg}」。")
    if rec["won"]:
        return ok(f"🀄 {ctx['name']} 今天已经猜中啦，明天换新题。")
    if len(rec["guesses"]) >= 6 and not ctx["rule_break"]:
        return ok(f"🀄 {ctx['name']} 今天 6 次都用完啦，明天换新题再来（答案先不剧透）。")
    if arg in rec["guesses"]:
        return ok(f"🀄 「{arg}」你已经猜过啦，换一个试试（不扣次数）。")
    rec["guesses"].append(arg)
    tries = len(rec["guesses"])
    marks = _handou_feedback(arg, word)
    if arg == word:
        rec["won"] = True
        reward = HANDOU_REWARDS[min(tries, 6) - 1]
        _ok, balance, _e = adjust_coins(state, ctx, reward, "奖励")
        _pay_note = "" if _ok else f"（奖励 {reward} 金币发放失败未到账：{_e}）"
        return ok(f"🀄 {arg} {marks}\n🎉 {ctx['name']} 第 {tries} 次猜中！今日成语「{word}」（{pinyin}），"
                  f"奖励 {reward} 金币。{bal_text(balance)}{_pay_note}")
    left = 6 - tries
    if left <= 0:
        return ok(f"🀄 {arg} {marks}\n{ctx['name']} 6 次用完啦，今天没猜中，明天换新题（答案先不剧透，"
                  "免得耽误还没猜的群友）。")
    return ok(f"🀄 {arg} {marks}\n{ctx['name']} 还剩 {left} 次机会（🟩字对位对 🟨字对位错 ⬜没有）。")


# ------------------------------------------------------------------ 抢答题库
# (分类, 题目, [可接受答案...], 解析)；选择题答案含字母与选项文本，校验宽容（去空格/标点/大小写）。
QUIZ_BANK = [
    # 原神 15
    ("原神", "提瓦特七元素不包括下面哪个？\nA.火 B.水 C.光 D.风", ["c", "光"], "七元素是火、水、风、雷、草、冰、岩，没有光。"),
    ("原神", "旅行者和派蒙旅途第一站去的城市是？", ["蒙德"], "自由之城蒙德。"),
    ("原神", "风神巴巴托斯的凡人身份叫什么？", ["温迪"], "吟游诗人温迪。"),
    ("原神", "岩神摩拉克斯的凡人化身叫什么？", ["钟离"], "往生堂客卿钟离。"),
    ("原神", "稻妻的雷神是谁？", ["雷电将军", "雷电影", "影"], "雷电将军（影）。"),
    ("原神", "须弥的草神叫什么名字？", ["纳西妲"], "小吉祥草王纳西妲。"),
    ("原神", "枫丹的大明星、曾扮演水神的是谁？", ["芙宁娜"], "芙宁娜。"),
    ("原神", "纳塔的火神叫什么名字？", ["玛薇卡"], "火神玛薇卡。"),
    ("原神", "《原神》的开发商是？", ["米哈游", "mihoyo"], "米哈游。"),
    ("原神", "「应急食品」是旅行者给谁起的外号？", ["派蒙"], "派蒙才不是应急食品！"),
    ("原神", "蒙德西风骑士团的代理团长是？", ["琴"], "琴团长。"),
    ("原神", "璃月七星中的天权星是？", ["凝光"], "天权凝光。"),
    ("原神", "提升世界等级主要靠提升什么等阶？", ["冒险等阶"], "冒险等阶。"),
    ("原神", "火元素 + 水元素触发什么反应？", ["蒸发"], "蒸发反应。"),
    ("原神", "草元素 + 雷元素触发什么反应？", ["激化", "原激化"], "激化反应。"),
    # 星铁 15
    ("星铁", "星穹列车的列车长（吉祥物）叫什么？", ["帕姆"], "帕姆列车长。"),
    ("星铁", "星穹列车的领航员是？", ["姬子"], "姬子。"),
    ("星铁", "开拓者最初在哪座空间站醒来？", ["黑塔空间站", "黑塔"], "黑塔空间站。"),
    ("星铁", "雅利洛-VI 上最后的城市叫什么？", ["贝洛伯格"], "贝洛伯格。"),
    ("星铁", "仙舟「罗浮」的将军是？", ["景元"], "神策将军景元。"),
    ("星铁", "匹诺康尼被称为什么之星？", ["盛会", "盛会之星"], "盛会之星匹诺康尼。"),
    ("星铁", "「毁灭」命途的星神是？", ["纳努克"], "毁灭星神纳努克。"),
    ("星铁", "「存护」命途的星神是？", ["克里珀"], "存护星神克里珀。"),
    ("星铁", "「巡猎」命途的星神是？", ["岚"], "巡猎星神岚。"),
    ("星铁", "「智识」命途的星神是？", ["博识尊"], "智识星神博识尊。"),
    ("星铁", "三月七用的武器是什么？", ["弓", "长弓"], "三月七用弓。"),
    ("星铁", "丹恒的另一形态称号是？", ["饮月君", "丹恒饮月", "饮月"], "丹恒·饮月。"),
    ("星铁", "卡芙卡所属的组织是？", ["星核猎手"], "星核猎手。"),
    ("星铁", "银狼修改现实靠的是什么技术？", ["以太编辑", "黑客"], "以太编辑。"),
    ("星铁", "黑塔空间站的站长是？", ["黑塔"], "黑塔女士。"),
    # 寒霜/无尽 15
    ("寒霜", "《寒霜启示录》的英文名缩写是？", ["wos", "whiteout survival"], "Whiteout Survival，简称 WOS。"),
    ("寒霜", "《无尽冬日》是《寒霜启示录》的什么版本？", ["国服", "国服版", "国内版"], "无尽冬日是国服版，寒霜启示录是海外版。"),
    ("寒霜", "大家叫的「熊坑」活动，官方中文名是？", ["狩猎陷阱"], "狩猎陷阱（Bear Trap）。"),
    ("寒霜", "主城最核心的建筑叫什么？", ["熔炉"], "熔炉，升级解锁一切。"),
    ("寒霜", "下面哪个不属于游戏三兵种？\nA.盾兵 B.矛兵 C.射手 D.骑兵", ["d", "骑兵"], "三兵种是盾兵、矛兵、射手。"),
    ("寒霜", "传说品质英雄的边框是什么颜色？", ["橙色", "橙", "金色"], "传说是橙色框。"),
    ("寒霜", "一面联盟旗帜的领地是几乘几格？", ["7x7", "7乘7", "七乘七", "49"], "旗帜领地 7×7。"),
    ("寒霜", "联盟总部的领地是几乘几格？", ["15x15", "15乘15", "十五乘十五", "225"], "总部领地 15×15。"),
    ("寒霜", "可以任意选位置迁城的道具叫什么？", ["高级迁城", "迁城"], "高级迁城。"),
    ("寒霜", "游戏里除金币外最通用的货币是？", ["钻石"], "钻石。"),
    ("寒霜", "游戏背景里席卷世界的灾难是？", ["暴风雪", "极寒", "寒潮"], "暴风雪带来的极寒。"),
    ("寒霜", "四种基础资源不包括下面哪个？\nA.生肉 B.木材 C.煤炭 D.钻石", ["d", "钻石"], "基础资源是生肉、木材、煤炭、铁矿。"),
    ("寒霜", "英雄茉莉的兵种类型是？", ["射手"], "茉莉是射手英雄。"),
    ("寒霜", "英雄谢尔盖的兵种类型是？", ["盾兵"], "谢尔盖是盾兵英雄。"),
    ("寒霜", "完成任务攒积分的经典联盟活动叫？", ["联盟总动员", "总动员"], "联盟总动员。"),
]

# 日文题库(2026-12-18 全译): 与 QUIZ_BANK 一一对应(同序45题),
# (分类, 题目, [可接受答案...], 解析); 答题校验中日答案都认。
QUIZ_BANK_JA = [
    # 原神 15
    ("原神", "テイワットの七元素に含まれないのはどれ？\nA.炎 B.水 C.光 D.風", ["c", "光"], "七元素は炎・水・風・雷・草・氷・岩で、光はありません。"),
    ("原神", "旅人とパイモンが旅の最初に訪れた都市は？", ["モンド"], "自由の都モンドです。"),
    ("原神", "風神バルバトスの人間としての姿の名前は？", ["ウェンティ"], "吟遊詩人ウェンティです。"),
    ("原神", "岩神モラクスの人間としての化身の名前は？", ["鍾離"], "往生堂の客卿・鍾離です。"),
    ("原神", "稲妻の雷神は誰？", ["雷電将軍", "雷電影", "影"], "雷電将軍（影）です。"),
    ("原神", "スメールの草神の名前は？", ["ナヒーダ"], "クラクサナリデビ（ナヒーダ）です。"),
    ("原神", "フォンテーヌの大スターで、水神を演じていたのは誰？", ["フリーナ"], "フリーナです。"),
    ("原神", "ナタの炎神の名前は？", ["マーヴィカ"], "炎神マーヴィカです。"),
    ("原神", "『原神』の開発会社は？", ["miHoYo", "ミホヨ"], "miHoYoです。"),
    ("原神", "「非常食」は旅人が誰につけたあだ名？", ["パイモン"], "パイモンは非常食じゃありません！"),
    ("原神", "モンド西風騎士団の代理団長は？", ["ジン"], "ジン団長です。"),
    ("原神", "璃月七星の天権は誰？", ["凝光"], "天権・凝光です。"),
    ("原神", "世界ランクを上げるには、主に何のランクを上げる？", ["冒険ランク"], "冒険ランクです。"),
    ("原神", "炎元素＋水元素で起きる元素反応は？", ["蒸発"], "蒸発反応です。"),
    ("原神", "草元素＋雷元素で起きる元素反応は？", ["激化", "原激化"], "激化反応です。"),
    # スターレイル 15
    ("スターレイル", "星穹列車の車掌（マスコット）の名前は？", ["パム"], "パム車掌です。"),
    ("スターレイル", "星穹列車の航海士は誰？", ["姫子"], "姫子です。"),
    ("スターレイル", "開拓者が最初に目覚めた宇宙ステーションは？", ["ヘルタ宇宙ステーション", "ヘルタ"], "ヘルタ宇宙ステーションです。"),
    ("スターレイル", "ヤリーロ-VIに残る最後の都市の名前は？", ["ベロブルグ"], "ベロブルグです。"),
    ("スターレイル", "仙舟「羅浮」の将軍は誰？", ["景元"], "神策将軍・景元です。"),
    ("スターレイル", "ピノコニーは何の星と呼ばれる？", ["盛会の星", "盛会"], "盛会の星ピノコニーです。"),
    ("スターレイル", "「壊滅」の運命の星神は誰？", ["ナヌーク"], "壊滅の星神ナヌークです。"),
    ("スターレイル", "「存護」の運命の星神は誰？", ["クリッポ"], "存護の星神クリッポです。"),
    ("スターレイル", "「巡狩」の運命の星神は誰？", ["嵐", "ラン"], "巡狩の星神・嵐です。"),
    ("スターレイル", "「知恵」の運命の星神は誰？", ["ヌース", "博識尊"], "知恵の星神ヌースです。"),
    ("スターレイル", "三月七の武器は何？", ["弓"], "三月七は弓を使います。"),
    ("スターレイル", "丹恒のもう一つの姿の称号は？", ["飲月君", "丹恒・飲月", "飲月"], "丹恒・飲月です。"),
    ("スターレイル", "カフカが所属する組織は？", ["星核ハンター"], "星核ハンターです。"),
    ("スターレイル", "銀狼が現実を改変する技術は？", ["エーテル編集"], "エーテル編集です。"),
    ("スターレイル", "ヘルタ宇宙ステーションの所長は誰？", ["ヘルタ"], "ヘルタ女士です。"),
    # ホワサバ 15
    ("ホワサバ", "『ホワイトアウト・サバイバル』の英語名の略称は？", ["Whiteout Survival", "WOS"], "Whiteout Survival、略してWOSです。"),
    ("ホワサバ", "『無尽冬日』は『ホワイトアウト・サバイバル』の何版？", ["中国版", "中国本土版"], "無尽冬日は中国版、ホワイトアウト・サバイバルは海外版です。"),
    ("ホワサバ", "みんなが「熊罠」と呼ぶイベントの正式名は？", ["狩猟トラップ", "狩猟罠", "ベアトラップ", "Bear Trap"], "狩猟トラップ（Bear Trap）です。"),
    ("ホワサバ", "都市の中心となる一番大事な建物は？", ["溶鉱炉"], "溶鉱炉です。レベルを上げると色々解放されます。"),
    ("ホワサバ", "次のうち、ゲームの3兵種に含まれないのはどれ？\nA.盾兵 B.槍兵 C.射手 D.騎兵", ["d", "騎兵"], "3兵種は盾兵・槍兵・射手です。"),
    ("ホワサバ", "伝説ランクの英雄の枠の色は？", ["オレンジ色", "オレンジ", "橙色"], "伝説はオレンジ色の枠です。"),
    ("ホワサバ", "同盟の旗1本の領地は何×何マス？", ["7x7", "7×7", "49"], "旗の領地は7×7です。"),
    ("ホワサバ", "同盟本部の領地は何×何マス？", ["15x15", "15×15", "225"], "本部の領地は15×15です。"),
    ("ホワサバ", "好きな場所を選んで都市を移転できるアイテムは？", ["高級移転", "上級移転", "移転"], "高級移転です。"),
    ("ホワサバ", "コイン以外で一番汎用的な通貨は？", ["ダイヤ", "ダイヤモンド"], "ダイヤです。"),
    ("ホワサバ", "ゲームの世界を襲った災害は？", ["猛吹雪", "寒波", "極寒"], "猛吹雪による極寒です。"),
    ("ホワサバ", "4種の基本資源に含まれないのはどれ？\nA.生肉 B.木材 C.石炭 D.ダイヤ", ["d", "ダイヤ"], "基本資源は生肉・木材・石炭・鉄鉱石です。"),
    ("ホワサバ", "英雄ジャスミンの兵種タイプは？", ["射手"], "ジャスミンは射手の英雄です。"),
    ("ホワサバ", "英雄セルゲイの兵種タイプは？", ["盾兵"], "セルゲイは盾兵の英雄です。"),
    ("ホワサバ", "任務をこなしてポイントを貯める定番の同盟イベントは？", ["同盟総動員", "総動員"], "同盟総動員です。"),
]

QUIZ_TIME = 60
QUIZ_REWARD = 40
QUIZ_DAILY_CAP = 200


def _norm_answer(s):
    s = str(s).strip().lower()
    s = s.replace("×", "x").replace("·", "").replace("・", "").replace(" ", "").replace("\u3000", "")
    return re.sub(r"[，。！？、,.!?：:；;「」『』（）()]", "", s)


def _quiz_answer(q):
    """公布答案时优先显示文字答案，单字母选项附在后面。"""
    words = [a for a in q[2] if len(a) > 1]
    letters = [a.upper() for a in q[2] if len(a) == 1]
    if words and letters:
        return f"{words[0]}（{letters[0]}）"
    return q[2][0]


def cmd_quiz(state, ctx, arg):
    arg = arg.strip()
    ja = _is_ja(ctx)
    bank = QUIZ_BANK_JA if ja else QUIZ_BANK
    games = state.setdefault("quiz", {})
    game = games.get(gkey(ctx))
    expired = None
    if game and now_ts() - game["started_at"] > QUIZ_TIME:
        expired = game
        del games[gkey(ctx)]
        game = None
    cat_alias = {"原神": "原神", "星铁": "星铁", "崩铁": "星铁", "寒霜": "寒霜",
                 "无尽": "寒霜", "无尽冬日": "寒霜", "寒霜启示录": "寒霜",
                 "スターレイル": "星铁", "崩壊スターレイル": "星铁", "星鉄": "星铁",
                 "ホワサバ": "寒霜", "ホワイトアウト・サバイバル": "寒霜",
                 "ホワイトアウトサバイバル": "寒霜"}
    parts = arg.split()
    if (parts and parts[0] in ("开局", "开始", "出题", "開始", "出題")) or (not arg and not game):
        if game:
            q = bank[game["qid"]]
            left = int(QUIZ_TIME - (now_ts() - game["started_at"]))
            if ja:
                return ok(f"❓ すでにクイズが出題中です（残り{left}秒）：\n【{q[0]}】{q[1]}\n/クイズ <答え> で回答してください。")
            return ok(f"❓ 已经有一题在抢啦（还剩 {left} 秒）：\n【{q[0]}】{q[1]}\n/抢答 <答案> 回答。")
        cat = cat_alias.get(parts[1]) if len(parts) > 1 else None
        if not cat:
            cat = {"acg": None, "wos": "寒霜"}.get(ctx["group_kind"])
        pool = [i for i, q in enumerate(QUIZ_BANK)
                if (cat and q[0] == cat)
                or (not cat and ctx["group_kind"] == "acg" and q[0] in ("原神", "星铁"))
                or (not cat and ctx["group_kind"] != "acg")]
        recent = state.setdefault("quiz_recent", {}).setdefault(gkey(ctx), [])
        fresh = [i for i in pool if i not in recent] or pool
        qid = random.choice(fresh)
        recent.append(qid)
        del recent[:-10]
        games[gkey(ctx)] = {"qid": qid, "started_at": now_ts(),
                            "starter_uid": ctx["uid"], "starter_name": ctx["name"]}
        q = bank[qid]
        note = ""
        if expired:
            eq = bank[expired["qid"]]
            if ja:
                note = f"⏰ 前の問題は誰も正解できませんでした。答えは「{_quiz_answer(eq)}」。{eq[3]}\n"
            else:
                note = f"⏰ 上一题没人答对，答案是「{_quiz_answer(eq)}」。{eq[3]}\n"
        if ja:
            return ok(note + f"❓ クイズ開始！【{q[0]}】{q[1]}\n制限時間{QUIZ_TIME}秒、/クイズ <答え> で回答、正解で{QUIZ_REWARD}コイン！")
        return ok(note + f"❓ 抢答开始！【{q[0]}】{q[1]}\n限时 {QUIZ_TIME} 秒，/抢答 <答案> 回答，答对奖励 {QUIZ_REWARD} 金币！")
    if arg in ("结束", "公布", "看答案", "終了", "答え", "答え合わせ"):
        if not game:
            if expired:
                eq = bank[expired["qid"]]
                if ja:
                    return ok(f"⏰ 時間切れです。答えは「{_quiz_answer(eq)}」。{eq[3]}")
                return ok(f"⏰ 时间到啦，答案是「{_quiz_answer(eq)}」。{eq[3]}")
            if ja:
                return ok("❓ 現在出題中のクイズはありません。/クイズ 開始 で1問どうぞ。")
            return ok("❓ 现在没有在抢的题，/抢答 开局 来一题。")
        if ctx["uid"] != game["starter_uid"] and not ctx["is_owner"] and not ctx["rule_break"]:
            if ja:
                return ok(f"❓ この問題は{game['starter_name']}さんが出題しました。答えを早めに公開できるのは出題者だけです。回答を続けてください！")
            return ok(f"❓ 这题是 {game['starter_name']} 出的，只有出题的人能提前公布。继续抢答吧！")
        q = bank[game["qid"]]
        del games[gkey(ctx)]
        if ja:
            return ok(f"❓ 答えの発表：「{_quiz_answer(q)}」。{q[3]}")
        return ok(f"❓ 公布答案：「{_quiz_answer(q)}」。{q[3]}")
    if arg in ("状态", "状態", ""):
        if not game:
            if ja:
                return ok("❓ 現在出題中のクイズはありません。/クイズ 開始 で1問どうぞ。")
            return ok("❓ 现在没有在抢的题，/抢答 开局 来一题。")
        q = bank[game["qid"]]
        left = int(QUIZ_TIME - (now_ts() - game["started_at"]))
        if ja:
            return ok(f"❓ クイズ進行中（残り{left}秒）：【{q[0]}】{q[1]}\n/クイズ <答え> で回答してください。")
        return ok(f"❓ 抢答进行中（还剩 {left} 秒）：【{q[0]}】{q[1]}\n/抢答 <答案> 回答。")
    if not game:
        if expired:
            eq = bank[expired["qid"]]
            if ja:
                return ok(f"⏰ 一歩遅かったです。この問題は時間切れになりました。答えは「{_quiz_answer(eq)}」。{eq[3]}\n/クイズ 開始 でもう1問どうぞ。")
            return ok(f"⏰ 晚了一步，这题已经超时啦，答案是「{_quiz_answer(eq)}」。{eq[3]}\n/抢答 开局 再来一题。")
        if ja:
            return ok("❓ 現在出題中のクイズはありません。まず /クイズ 開始 してください。")
        return ok("❓ 现在没有在抢的题，先 /抢答 开局。")
    q = bank[game["qid"]]
    # 答题校验中日答案都认(跨语言群同一题谁答都行)
    accepted = QUIZ_BANK[game["qid"]][2] + QUIZ_BANK_JA[game["qid"]][2]
    if _norm_answer(arg) in [_norm_answer(a) for a in accepted]:
        del games[gkey(ctx)]
        cap_key = f"quiz_reward|{ctx['uid']}"
        earned = daily_count(state, cap_key)
        if not ctx["rule_break"] and earned >= QUIZ_DAILY_CAP:
            if ja:
                return ok(f"🎉 {ctx['name']}さん、正解です！{q[3]} ただし本日のクイズ報酬はすでに上限{QUIZ_DAILY_CAP}コインに達しているので、今回は拍手だけです👏")
            return ok(f"🎉 {ctx['name']} 答对啦！{q[3]} 不过你今天抢答奖励已经领满 {QUIZ_DAILY_CAP} 金币啦，这次只有掌声👏")
        daily_bump(state, cap_key, QUIZ_REWARD)
        _ok, balance, _e = adjust_coins(state, ctx, QUIZ_REWARD, "奖励")
        if ja:
            _pay_note = "" if _ok else f"（報酬{QUIZ_REWARD}コインの付与に失敗しました：{_ja_coin_err(_e)}）"
            _bal = f"現在の残高は{balance}コインです。" if isinstance(balance, int) else ""
            return ok(f"🎉 {ctx['name']}さん、正解です！{q[3]} 報酬{QUIZ_REWARD}コイン。{_bal}{_pay_note}")
        _pay_note = "" if _ok else f"（奖励 {QUIZ_REWARD} 金币发放失败未到账：{_e}）"
        return ok(f"🎉 {ctx['name']} 抢答成功！{q[3]} 奖励 {QUIZ_REWARD} 金币。{bal_text(balance)}{_pay_note}")
    if ja:
        return ok(f"❓ {ctx['name']}さんの答え「{arg}」は違います。もう一度考えてみてください！問題：【{q[0]}】{q[1]}")
    return ok(f"❓ {ctx['name']} 答「{arg}」不对，再想想！题目：【{q[0]}】{q[1]}")


# ------------------------------------------------------------------ 二选一
EITHER_BANK = [
    ("养猫还是养狗？", "猫", "狗"), ("豆腐脑吃甜的还是咸的？", "甜的", "咸的"),
    ("火锅还是烤肉？", "火锅", "烤肉"), ("早起还是熬夜？", "早起", "熬夜"),
    ("夏天开空调还是冬天开暖气更舒服？", "空调", "暖气"), ("奶茶加珍珠还是加椰果？", "珍珠", "椰果"),
    ("先洗澡还是先刷牙？", "先洗澡", "先刷牙"), ("看电影还是追剧？", "电影", "追剧"),
    ("海边度假还是山里避暑？", "海边", "山里"), ("吃辣还是吃甜？", "吃辣", "吃甜"),
    ("手机先看消息还是先刷视频？", "看消息", "刷视频"), ("跑步还是游泳？", "跑步", "游泳"),
    ("纸质书还是电子书？", "纸质书", "电子书"), ("坐高铁还是坐飞机？", "高铁", "飞机"),
    ("包子还是饺子？", "包子", "饺子"), ("米饭还是面条？", "米饭", "面条"),
    ("晴天还是雨天更喜欢？", "晴天", "雨天"), ("一个人旅行还是结伴旅行？", "一个人", "结伴"),
    ("听歌还是听播客？", "听歌", "播客"), ("玩单机游戏还是联机游戏？", "单机", "联机"),
    ("抽卡先垫刀还是直接抽？", "先垫刀", "直接抽"), ("角色强度优先还是颜值优先？", "强度", "颜值"),
    ("剧情跳过还是认真看？", "跳过", "认真看"), ("大世界探索还是打深渊？", "探索", "深渊"),
    ("攒原石等复刻还是新角色就抽？", "等复刻", "新就抽"), ("联盟活动准时参加还是随缘？", "准时", "随缘"),
    ("熊坑站内圈还是外圈？", "内圈", "外圈"), ("先升熔炉还是先升科技？", "熔炉", "科技"),
    ("存钻石还是有就花？", "存着", "花掉"), ("迁城到盟友旁边还是自己找地？", "盟友旁", "自己找"),
    ("早起收菜还是睡前收菜？", "早起收", "睡前收"), ("语音聊天还是打字聊天？", "语音", "打字"),
]
EITHER_REVEAL_VOTES = 5


def _either_text(q):
    return (f"🤔 {q[0]}\nA. {q[1]}    B. {q[2]}\n"
            f"/二选一 A 或 /二选一 B 投票，凑满 {EITHER_REVEAL_VOTES} 票自动揭晓（也可 /二选一 揭晓）。")


def _either_reveal(game):
    q = EITHER_BANK[game["qid"]]
    votes = list(game["votes"].values())
    a, b = votes.count("A"), votes.count("B")
    total = a + b
    if total == 0:
        return f"🤔 揭晓：{q[0]} 还没人投票呢，这题作废啦。"
    return (f"🤔 揭晓！{q[0]}\nA. {q[1]}：{a} 票（{a * 100 // total}%）\n"
            f"B. {q[2]}：{b} 票（{b * 100 // total}%）\n共 {total} 人投票。")


def cmd_either(state, ctx, arg):
    arg = arg.strip()
    games = state.setdefault("either", {})
    game = games.get(gkey(ctx))
    if arg in ("揭晓", "公布", "结束"):
        if not game:
            return ok("🤔 现在没有在投的二选一，/二选一 开局 来一题。")
        del games[gkey(ctx)]
        return ok(_either_reveal(game))
    if arg in ("开局", "开始", "出题", "换一题") or (not arg and not game):
        if game and arg != "换一题":
            q = EITHER_BANK[game["qid"]]
            return ok(f"🤔 已经有一题在投啦（已投 {len(game['votes'])} 票）：\n" + _either_text(q))
        qid = random.randrange(len(EITHER_BANK))
        if game and len(EITHER_BANK) > 1:
            while qid == game["qid"]:
                qid = random.randrange(len(EITHER_BANK))
        games[gkey(ctx)] = {"qid": qid, "started_at": now_ts(), "votes": {},
                            "starter_uid": ctx["uid"], "starter_name": ctx["name"]}
        return ok("🤔 二选一来啦！\n" + _either_text(EITHER_BANK[qid]))
    if arg in ("状态", ""):
        if not game:
            return ok("🤔 现在没有在投的二选一，/二选一 开局 来一题。")
        return ok(f"🤔 投票进行中（已投 {len(game['votes'])} 票）：\n" + _either_text(EITHER_BANK[game["qid"]]))
    if not game:
        return ok("🤔 现在没有在投的二选一，先 /二选一 开局。")
    q = EITHER_BANK[game["qid"]]
    vote = {"a": "A", "1": "A", "b": "B", "2": "B"}.get(arg.lower())
    if not vote:
        if _norm_answer(arg) == _norm_answer(q[1]):
            vote = "A"
        elif _norm_answer(arg) == _norm_answer(q[2]):
            vote = "B"
    if not vote:
        return err(f"二选一只能投 A 或 B，你投的是「{arg}」。")
    changed = ctx["uid"] in game["votes"] and game["votes"][ctx["uid"]] != vote
    game["votes"][ctx["uid"]] = vote
    picked = q[1] if vote == "A" else q[2]
    head = f"🗳️ {ctx['name']} {'改投' if changed else '投'}了 {vote}（{picked}），已投 {len(game['votes'])} 票。"
    if len(game["votes"]) >= EITHER_REVEAL_VOTES:
        del games[gkey(ctx)]
        return ok(head + "\n" + _either_reveal(game))
    return ok(head + f"还差 {EITHER_REVEAL_VOTES - len(game['votes'])} 票揭晓。")


# ------------------------------------------------------------------ 呆毛
# 按呆毛本身的属性设计（不是换皮比大小）：
# - 长度是慢变量：只随时间慢慢长（约0.2cm/天）、自己修剪、被拔掉时变化，
#   胜负绝不凭空增减长度。太长会垂下来（对弹杠杆变差），太短弹不起来，
#   约10cm是甜点区。
# - 弹力是核心属性：天生底子（base）+当前状态，拨一下弹回来的劲儿。
#   对弹/被拽会疲劳弯曲，休息、梳理、护理慢慢恢复到天生底子附近。
# - 状态：挺拔 / 弯了（被弹弯/拽弯/睡压弯，定时恢复）/ 蔫了（弹力低）/
#   炸毛（静电，对弹劲大但不稳，梳理可解）/ 黑化无呆毛（被拔掉）。
# - 心情感知：呆毛形状随当日状态变（稳定种子，当天不变），小幅影响弹力表现。
# - 黑化梗：拔掉整根呆毛→黑化10分钟（没呆毛感知不到心情、眼神变了），
#   /粘回去 粘回原长度但弹力受损；不粘则黑化结束后从小芽重新长。
# - 金币只买护理用品（护理液/定型喷雾），不买长度和弹力本身。
# 呆毛状态按 uid 跨群共享（同一人在哪个群都是同一根呆毛），其余游戏按群隔离。
AHOGE_COMPARE_CD = 1800          # 对弹冷却30分钟（呆毛要恢复弹力）
AHOGE_DAILY_LIMIT = 10
AHOGE_PULL_CD = 1800
AHOGE_TOUCH_CD = 600             # 摸别人冷却
AHOGE_COMB_CD = 7200             # 梳理冷却2小时
AHOGE_BLACK_SECONDS = 600
AHOGE_CARE_COST = 30
AHOGE_CARE_DAILY = 3
AHOGE_SPRAY_COST = 30
AHOGE_GROW_PER_DAY = 0.2         # 自然生长 cm/天
AHOGE_LENGTH_CAP = 25.0


def _ahoge_lang(ctx):
    lang = ctx.get("menu_lang") or ctx.get("trigger_lang") or "zh"
    return lang if lang in ("zh", "ja", "en", "zh-tw") else "zh"


def _L(ctx, zh, ja):
    """呆毛文案：Discord日文群出日文，其余中文（繁/英菜单别名照常触发）。"""
    return ja if _ahoge_lang(ctx) == "ja" else zh


def _ahoge_title(length):
    if length <= 0:
        return "光秃秃（养回中）"
    if length < 3:
        return "小芽呆毛"
    if length < 6:
        return "小呆毛"
    if length < 10:
        return "标准呆毛"
    if length < 15:
        return "精神呆毛"
    if length < 20:
        return "威风呆毛"
    return "垂天呆毛"


def _ahoge_mood(uid):
    """当日心情感知：稳定种子，同一天不变。返回(状态词, 弹力修正)。"""
    r = stable_rng("ahoge-mood", uid, today_str()).random()
    if r < 0.2:
        return "困困的，呆毛有点垂", -6
    if r < 0.45:
        return "平平常常", 0
    if r < 0.75:
        return "精神不错，呆毛挺直", 5
    if r < 0.9:
        return "心情很好，呆毛一翘一翘", 8
    return "静电天，呆毛有点炸", 3


def _ahoge_user(state, uid, name=""):
    users = state.setdefault("ahoge", {})
    rec = users.get(uid)
    now = now_ts()
    if rec is None:
        rng = stable_rng("ahoge-init", uid)
        base = round(rng.uniform(40, 80))
        rec = {"name": name, "length": round(rng.uniform(5.0, 12.0), 1),
               "base_elasticity": base, "elasticity": base,
               "bent_until": 0, "static_until": 0, "spray_until": 0,
               "black_until": 0, "plucked": False, "saved_length": None,
               "care_boost_until": 0, "last_growth_at": now,
               "last_compare_at": 0, "compare_date": None, "compare_count": 0,
               "vs": {}, "care_date": None, "care_count": 0,
               "last_pull_at": 0, "last_touch_at": 0, "last_comb_at": 0,
               "last_trim_date": None, "wins": 0, "losses": 0}
        users[uid] = rec
    # ---- 旧数据迁移：保留长度，补弹力/状态字段 ----
    if "base_elasticity" not in rec:
        rng = stable_rng("ahoge-elasticity", uid)
        rec["base_elasticity"] = round(rng.uniform(40, 80))
        rec["elasticity"] = rec["base_elasticity"]
        rec.setdefault("bent_until", 0)
        rec.setdefault("static_until", 0)
        rec.setdefault("spray_until", 0)
        rec.setdefault("care_boost_until", 0)
        rec.setdefault("last_growth_at", now)
        rec.setdefault("last_touch_at", 0)
        rec.setdefault("last_comb_at", 0)
        rec.setdefault("last_trim_date", None)
        rec.setdefault("wins", 0)
        rec.setdefault("losses", 0)
        # 旧版「掉了养回中」=被拔光重新长；旧版黑化中=呆毛已被拔
        if rec.get("black_until", 0) > now:
            rec["plucked"] = True
            rec["saved_length"] = rec["length"]
            rec["length"] = 0.0
        elif rec.get("dropped_at"):
            rec["plucked"] = True
            rec["saved_length"] = None
        else:
            rec.setdefault("plucked", False)
            rec.setdefault("saved_length", None)
        rec.pop("dropped_at", None)
    if name:
        rec["name"] = name
    # ---- 懒结算：自然生长（护理液加成期翻倍）+ 弹力向天生底子恢复 ----
    last_g = rec.get("last_growth_at", now)
    elapsed_days = (now - last_g) / 86400
    if elapsed_days >= 0.05:
        # 护理液加成只算加成期内的那段, 过期后不整段翻倍
        boost_days = max(0.0, (min(now, rec.get("care_boost_until", 0)) - last_g)) / 86400 \
            if rec.get("care_boost_until", 0) > last_g else 0.0
        grow = AHOGE_GROW_PER_DAY * (elapsed_days + boost_days)
        if rec["length"] < AHOGE_LENGTH_CAP:
            rec["length"] = round(min(AHOGE_LENGTH_CAP,
                                      rec["length"] + grow), 2)
        if rec.get("plucked") and rec["length"] >= 3.0:
            rec["plucked"] = False  # 小芽长成小呆毛，不再算光秃秃
        # 弹力恢复：约每小时往底子靠拢 8 点（定型喷雾期间不掉）
        recover = 8 * elapsed_days * 24
        if rec["elasticity"] < rec["base_elasticity"]:
            rec["elasticity"] = round(min(rec["base_elasticity"],
                                          rec["elasticity"] + recover))
        rec["last_growth_at"] = now
    # 黑化结束还没粘回去：呆毛没了，从小芽重新长（长度已是0，靠自然生长）
    return rec


def _ahoge_state(rec, uid):
    """当前状态词。优先级：黑化无呆毛 > 光秃秃养回 > 炸毛 > 弯了 > 蔫了 > 挺拔。"""
    now = now_ts()
    if rec.get("black_until", 0) > now:
        return "black"
    if rec.get("plucked") or rec["length"] <= 0:
        return "bald"
    if rec.get("static_until", 0) > now:
        return "static"
    if rec.get("bent_until", 0) > now and rec.get("spray_until", 0) <= now:
        return "bent"
    if rec["elasticity"] < 30:
        return "wilted"
    if rec["length"] > 18:
        return "droopy"
    return "upright"


_AHOGE_STATE_ZH = {
    "black": "黑化中（呆毛被拔了，感知不到心情，眼神都变了）",
    "bald": "光秃秃，小芽养回中",
    "static": "炸毛中（静电噼里啪啦）",
    "bent": "弯了（还没弹回来）",
    "wilted": "蔫蔫的（弹力不足）",
    "droopy": "太长了，有点垂",
    "upright": "挺拔精神",
}
_AHOGE_STATE_JA = {
    "black": "黒化中（アホ毛を抜かれて、感情が分からなくなっている）",
    "bald": "つるつる、芽を育て直し中",
    "static": "静電気で爆発中",
    "bent": "曲がったまま戻っていない",
    "wilted": "しおしお（弾力不足）",
    "droopy": "長すぎて垂れている",
    "upright": "ピンと立って元気",
}


def _ahoge_bounce_score(rec, uid):
    """对弹表现 = 弹力 × 长度杠杆（约10cm最佳，太长垂/太短弹不起）× 状态。"""
    length = rec["length"]
    lever = max(0.4, 1.0 - abs(length - 10.0) * 0.035)
    st = _ahoge_state(rec, uid)
    factor = {"upright": 1.0, "droopy": 0.9, "static": 1.15,
              "bent": 0.6, "wilted": 0.7, "bald": 0.0, "black": 0.0}[st]
    mood_mod = _ahoge_mood(uid)[1]
    return (rec["elasticity"] + mood_mod) * lever * factor


def _ahoge_target(ctx):
    """目标：mentions 第一个非机器人非自己；无则 prev_speakers 第一个非自己。"""
    for m in ctx["mentions"]:
        if m.get("uid") and m["uid"] != ctx["uid"] and not m.get("bot"):
            return m["uid"], m.get("name") or "群友"
    for m in ctx["mentions"]:
        if m.get("bot"):
            return None, "bot"
    for s in ctx["prev_speakers"]:
        if s.get("uid") and s["uid"] != ctx["uid"]:
            return s["uid"], s.get("name") or "群友"
    return None, None


def _ahoge_hit_guard(target, attacker_uid):
    """目标被轮打保护: 30分钟内被拔/对弹>=3次后护体, 新攻击者先歇。返回True=拦下。"""
    now = now_ts()
    hits = [h for h in target.get("hit_log", []) if now - h[0] < 1800]
    target["hit_log"] = hits
    return len(hits) >= 3 and all(h[1] != attacker_uid for h in hits[-3:])

def _ahoge_record_hit(target, attacker_uid):
    target.setdefault("hit_log", []).append([now_ts(), attacker_uid])
    target["hit_log"] = target["hit_log"][-10:]

def _black_left(rec):
    return int((rec["black_until"] - now_ts()) // 60) + 1


def cmd_ahoge(state, ctx, arg):
    arg = arg.strip()
    me = _ahoge_user(state, ctx["uid"], ctx["name"])
    sub = arg.split()[0] if arg.split() else ""
    rest = arg[len(sub):].strip()
    my_state = _ahoge_state(me, ctx["uid"])
    state_zh = _AHOGE_STATE_ZH[my_state]
    state_ja = _AHOGE_STATE_JA[my_state]

    # ---------------------------------------------------------- 查状态
    if sub in ("", "我的", "我的呆毛", "查", "状态"):
        mood_zh, _ = _ahoge_mood(ctx["uid"])
        tip_zh = {
            "black": f"黑化还剩约{_black_left(me)}分钟，/粘回去 能粘回原呆毛。",
            "bald": "慢慢长，/护理液 能加速，急不来。",
            "static": "/梳理 一下就顺了，炸毛对弹劲大但不稳。",
            "bent": "歇一会儿自己弹回来，/梳理 也能扶正。",
            "wilted": "/梳理 或歇一会儿恢复弹力。",
            "droopy": "太长垂下来了，/修剪 到10cm左右对弹最顺手。",
            "upright": "/比划 @群友 来一场呆毛对弹，/摸呆毛 @群友 逗逗人。",
        }[my_state]
        return ok(_L(ctx,
            f"🌱 {ctx['name']} 的呆毛 {me['length']:.1f}cm「{_ahoge_title(me['length'])}」，"
            f"弹力 {me['elasticity']}（天生底子{me['base_elasticity']}），状态：{state_zh}；"
            + ("" if my_state in ("black", "bald") else f"今日感知：{mood_zh}。")
            + f"对弹战绩 {me.get('wins',0)}胜{me.get('losses',0)}负。{tip_zh}",
            f"🌱 {ctx['name']} のアホ毛 {me['length']:.1f}cm、弾力 {me['elasticity']}"
            f"（素質{me['base_elasticity']}）、状態：{state_ja}。"
            f"アホ毛勝負 {me.get('wins',0)}勝{me.get('losses',0)}敗。"))

    # ---------------------------------------------------------- 排行
    if sub in ("排行", "排名", "呆毛排行"):
        users = state.setdefault("ahoge", {})
        for uid in list(users):
            _ahoge_user(state, uid)
        mode = rest or "弹力"
        if "长" in mode:
            key, label = (lambda r: -r["length"]), "长度"
            fmt = lambda r: f"{r['length']:.1f}cm「{_ahoge_title(r['length'])}」"
        elif "胜" in mode or "战绩" in mode:
            key, label = (lambda r: -(r.get("wins", 0) - r.get("losses", 0))), "对弹战绩"
            fmt = lambda r: f"{r.get('wins',0)}胜{r.get('losses',0)}负"
        else:
            key, label = (lambda r: -r["elasticity"]), "弹力"
            fmt = lambda r: f"弹力{r['elasticity']}（{r['length']:.1f}cm）"
        top = sorted(users.values(), key=key)[:10]
        lines = [f"{i + 1}. {r.get('name') or '群友'} —— {fmt(r)}"
                 for i, r in enumerate(top)]
        return ok(_L(ctx,
            f"🌱 呆毛{label}排行（跨群同一根呆毛，/呆毛排行 长度|战绩 可换榜）：\n"
            + "\n".join(lines),
            "🌱 アホ毛ランキング：\n" + "\n".join(lines)))

    # ---------------------------------------------------------- 粘回去
    if sub in ("粘回去", "粘", "解除黑化"):
        if me.get("black_until", 0) > now_ts():
            me["black_until"] = 0
            me["plucked"] = False
            me["length"] = me.get("saved_length") or 5.0
            me["saved_length"] = None
            me["elasticity"] = max(10, me["elasticity"] - 20)
            me["bent_until"] = now_ts() + 1800
            return ok(_L(ctx,
                f"🌱 {ctx['name']} 把呆毛粘回去啦，黑化解除，眼神恢复清澈。"
                f"粘回去的呆毛 {me['length']:.1f}cm，就是有点弯、弹力受损，歇会儿就好。",
                f"🌱 {ctx['name']} はアホ毛を貼り戻した。黒化解除、目は澄んだ。"
                "ただ少し曲がっていて弾力も落ちている。"))
        return ok(_L(ctx, f"🌱 {ctx['name']} 现在没有黑化，呆毛好好的，不用粘。",
                     f"🌱 {ctx['name']} は黒化していない。貼る必要なし。"))

    # ---------------------------------------------------------- 梳理
    if sub in ("梳理", "梳", "梳头"):
        if my_state == "black":
            return ok(_L(ctx, "🌱 黑化中没有呆毛可梳，/粘回去 先把呆毛粘回来。",
                         "🌱 黒化中はアホ毛がない。まず貼り戻して。"))
        if my_state == "bald":
            return ok(_L(ctx, "🌱 光秃秃的没什么可梳，小芽在努力长，摸摸头鼓励一下吧。",
                         "🌱 つるつるで梳くものがない。芽が育つのを待とう。"))
        if not ctx["rule_break"] and now_ts() - me.get("last_comb_at", 0) < AHOGE_COMB_CD:
            wait = int((AHOGE_COMB_CD - (now_ts() - me["last_comb_at"])) // 60) + 1
            return ok(_L(ctx, f"🌱 刚梳过，呆毛顺顺的，约{wait}分钟后再梳。",
                         f"🌱 さっき梳いたばかり。あと約{wait}分待って。"))
        me["last_comb_at"] = now_ts()
        was_static = my_state == "static"
        me["static_until"] = 0
        me["bent_until"] = 0
        me["elasticity"] = min(me["base_elasticity"] + 10, me["elasticity"] + 12)
        note = "静电消了，炸毛顺下来了。" if was_static else "弯的地方扶正了。"
        return ok(_L(ctx,
            f"🌱 {ctx['name']} 仔细梳理了呆毛，{note}弹力恢复到 {me['elasticity']}，挺拔精神。",
            f"🌱 {ctx['name']} はアホ毛を梳いた。弾力 {me['elasticity']} まで回復、ピンと立った。"))

    # ---------------------------------------------------------- 修剪
    if sub in ("修剪", "剪", "剪呆毛"):
        if my_state in ("black", "bald"):
            return ok(_L(ctx, "🌱 现在没有呆毛可剪，先把呆毛养回来再说。",
                         "🌱 今は切るアホ毛がない。"))
        if not ctx["rule_break"] and me.get("last_trim_date") == today_str():
            return ok(_L(ctx, "🌱 今天已经修剪过了，呆毛也要休息，明天再剪。",
                         "🌱 今日はもう切った。明日また。"))
        m = re.search(r"(\d+(?:\.\d+)?)", rest)
        target_len = float(m.group(1)) if m else 10.0
        target_len = max(2.0, min(target_len, me["length"]))
        if target_len >= me["length"] - 0.05:
            return ok(_L(ctx,
                f"🌱 现在 {me['length']:.1f}cm，不用剪。想剪短就 /修剪 8 这样写目标长度，"
                "10cm左右对弹最顺手，太长会垂。",
                f"🌱 今は {me['length']:.1f}cm、切る必要なし。"))
        old = me["length"]
        me["length"] = round(target_len, 1)
        me["last_trim_date"] = today_str()
        me["bent_until"] = 0
        me["elasticity"] = min(me["base_elasticity"] + 10, me["elasticity"] + 5)
        return ok(_L(ctx,
            f"🌱 咔嚓，{ctx['name']} 把呆毛从 {old:.1f}cm 修剪到 {me['length']:.1f}cm，"
            f"不垂了，弹起来更利索（弹力 {me['elasticity']}）。剪掉的会慢慢长回来。",
            f"🌱 {ctx['name']} はアホ毛を {old:.1f}cm から {me['length']:.1f}cm に切った。垂れなくなった。"))

    # ---------------------------------------------------------- 护理液 / 定型喷雾
    if sub in ("护理液", "护理"):
        if me.get("care_date") != today_str():
            me["care_date"], me["care_count"] = today_str(), 0
        if not ctx["rule_break"] and me["care_count"] >= AHOGE_CARE_DAILY:
            return ok(_L(ctx, f"🌱 今天护理液用满 {AHOGE_CARE_DAILY} 次啦，明天再来。",
                         "🌱 今日のケア剤はもう上限。明日また。"))
        good, balance, e = adjust_coins(state, ctx, -AHOGE_CARE_COST, "呆毛护理液")
        if not good:
            return err(e)
        me["care_count"] += 1
        me["care_boost_until"] = now_ts() + 86400
        me["elasticity"] = min(me["base_elasticity"] + 10, me["elasticity"] + 15)
        if my_state == "bald":
            msg = "涂在小芽上，接下来24小时生长速度翻倍，弹力也养着。"
        elif my_state == "black":
            msg = "黑化中没呆毛可涂，先存着……算了，涂在头顶，粘回去时弹力少损一点。"
            me["elasticity"] = min(me["base_elasticity"] + 10, me["elasticity"] + 10)
        else:
            msg = "呆毛吸收了营养，接下来24小时长得快一点，弹力也恢复了。"
        return ok(_L(ctx,
            f"🌱 {ctx['name']} 涂了护理液（-{AHOGE_CARE_COST}金币），{msg}"
            f"现在 {me['length']:.1f}cm、弹力 {me['elasticity']}。{bal_text(balance)}",
            f"🌱 {ctx['name']} はケア剤を使った（-{AHOGE_CARE_COST}コイン）。"
            f"24時間成長2倍、弾力 {me['elasticity']}。"))

    if sub in ("定型", "定型喷雾", "喷雾"):
        if my_state in ("black", "bald"):
            return ok(_L(ctx, "🌱 没有呆毛定不了型，先把呆毛养回来。",
                         "🌱 アホ毛がないとセットできない。"))
        good, balance, e = adjust_coins(state, ctx, -AHOGE_SPRAY_COST, "呆毛定型喷雾")
        if not good:
            return err(e)
        me["spray_until"] = now_ts() + 7200
        me["bent_until"] = 0
        me["static_until"] = 0
        return ok(_L(ctx,
            f"🌱 呲——{ctx['name']} 喷了定型喷雾（-{AHOGE_SPRAY_COST}金币），"
            "接下来2小时呆毛挺拔定型，弯不了也炸不了。洗掉就恢复原样。",
            f"🌱 {ctx['name']} は整髪スプレーを使った（-{AHOGE_SPRAY_COST}コイン）。"
            "2時間ピンと固定される。"))

    # ---------------------------------------------------------- 摸呆毛
    if sub in ("摸", "摸呆毛", "摸头"):
        if "自己" in rest:
            target_uid, target_name = ctx["uid"], ctx["name"]
        else:
            target_uid, target_name = _ahoge_target(ctx)
        if target_name == "bot":
            return ok(_L(ctx, "🌱 锐喵的呆毛摸不得摸不得，会炸毛的！",
                         "🌱 鋭にゃんのアホ毛は触っちゃダメ！"))
        if not target_uid or target_uid == ctx["uid"]:
            # 摸自己 = 顺手整理
            if my_state in ("black", "bald"):
                return ok(_L(ctx, "🌱 摸了摸头顶，空空的……呆毛不在，有点寂寞。",
                             "🌱 頭を触っても空っぽ……アホ毛がいない。"))
            if not ctx["rule_break"] and now_ts() - me.get("last_self_touch_at", 0) < AHOGE_TOUCH_CD:
                wait = int((AHOGE_TOUCH_CD - (now_ts() - me["last_self_touch_at"])) // 60) + 1
                return ok(_L(ctx, f"🌱 刚摸过自己的呆毛啦，约{wait}分钟后再摸（一直摸弹力也不会涨）。",
                             f"🌱 さっき触ったばかり。あと約{wait}分。"))
            me["last_self_touch_at"] = now_ts()
            me["elasticity"] = min(me["base_elasticity"] + 10, me["elasticity"] + 3)
            return ok(_L(ctx,
                f"🌱 {ctx['name']} 摸了摸自己的呆毛，拨一下——啪地弹回来，"
                f"状态{state_zh}，弹力 {me['elasticity']}。",
                f"🌱 {ctx['name']} は自分のアホ毛を触った。ぱちんと跳ね返る、弾力 {me['elasticity']}。"))
        if not ctx["rule_break"] and now_ts() - me.get("last_touch_at", 0) < AHOGE_TOUCH_CD:
            wait = int((AHOGE_TOUCH_CD - (now_ts() - me["last_touch_at"])) // 60) + 1
            return ok(_L(ctx, f"🌱 刚摸过呆毛，手要歇会儿，约{wait}分钟后再摸。",
                         f"🌱 さっき触ったばかり。あと約{wait}分。"))
        target = _ahoge_user(state, target_uid, target_name)
        t_state = _ahoge_state(target, target_uid)
        me["last_touch_at"] = now_ts()
        if t_state == "black":
            return ok(_L(ctx,
                f"🌱 {ctx['name']} 伸手摸 {target_name} 的头顶……摸了个空，"
                f"{target_name} 黑化中眼神冷冷地看过来。呆毛不在，摸不得。",
                f"🌱 {ctx['name']} が {target_name} の頭を触ろうとしたが空振り。"
                "黒化中の冷たい視線。"))
        if t_state == "bald":
            return ok(_L(ctx,
                f"🌱 {ctx['name']} 摸了摸 {target_name} 的小芽，软软的，"
                f"{target_name} 护住头顶：别摸啦，还在长呢。",
                f"🌱 {ctx['name']} は {target_name} の芽を触った。柔らかい、育て中。"))
        if t_state == "static":
            target["static_until"] = 0
            me["static_until"] = now_ts() + 1800
            return ok(_L(ctx,
                f"🌱 噼里啪啦！{target_name} 炸毛的静电传到 {ctx['name']} 手上，"
                f"{ctx['name']} 的呆毛也炸起来了，{target_name} 的倒顺了。",
                f"🌱 バチッ！{target_name} の静電気が {ctx['name']} に移り、"
                "こっちのアホ毛が爆発した。"))
        # 正常摸：弹力高弹回来，弹力低软趴趴；摸顺了小幅恢复
        target["elasticity"] = min(target["base_elasticity"] + 10,
                                    target["elasticity"] + 2)
        if target["elasticity"] >= 55:
            react = f"拨一下——啪地弹回来，还晃了两晃，{target_name} 的呆毛精神着呢"
        elif target["elasticity"] >= 30:
            react = f"轻轻拨动，呆毛晃了晃慢慢立回去，{target_name} 眯起眼睛"
        else:
            react = f"呆毛软趴趴的，拨过去就倒在那边，{target_name} 蔫蔫的没精神"
        return ok(_L(ctx,
            f"🌱 {ctx['name']} 摸了摸 {target_name} 的呆毛，{react}（弹力{target['elasticity']}）。",
            f"🌱 {ctx['name']} は {target_name} のアホ毛を触った。弾力{target['elasticity']}。"))

    # ---------------------------------------------------------- 拔呆毛
    if sub in ("拔", "拔呆毛"):
        self_pull = "自己" in rest or "自己" in arg
        if self_pull:
            target_uid, target_name, target = ctx["uid"], ctx["name"], me
        else:
            target_uid, target_name = _ahoge_target(ctx)
            if target_name == "bot":
                return ok(_L(ctx, "🌱 锐喵的呆毛是本体，拔不得拔不得！",
                             "🌱 鋭にゃんのアホ毛は抜いちゃダメ！"))
            if not target_uid:
                return ok(_L(ctx, "🌱 要拔谁的呆毛？@ 一下对方，或者 /拔呆毛 自己。",
                             "🌱 誰のアホ毛を抜く？@してね。"))
            target = _ahoge_user(state, target_uid, target_name)
        t_state = _ahoge_state(target, target_uid)
        if t_state == "black":
            return ok(_L(ctx, f"🌱 {target_name} 已经黑化了，呆毛早没了，放过人家吧。",
                         f"🌱 {target_name} はもう黒化している。アホ毛はない。"))
        if t_state == "bald":
            return ok(_L(ctx, f"🌱 {target_name} 光秃秃的只有小芽，没得拔啦。",
                         f"🌱 {target_name} はつるつるで抜くものがない。"))
        if not self_pull and not ctx["rule_break"] and _ahoge_hit_guard(target, ctx["uid"]):
            return ok(_L(ctx, f"🌱 {target_name} 的呆毛刚被轮番折腾过，护体中，先放过人家半小时。",
                         f"🌱 {target_name} のアホ毛は守られている。少し休ませて。"))
        if not ctx["rule_break"] and now_ts() - me.get("last_pull_at", 0) < AHOGE_PULL_CD:
            wait = int((AHOGE_PULL_CD - (now_ts() - me["last_pull_at"])) // 60) + 1
            return ok(_L(ctx, f"🌱 刚拔过呆毛，手还酸着，约{wait}分钟后再拔。",
                         f"🌱 さっき抜いたばかり。あと約{wait}分。"))
        me["last_pull_at"] = now_ts()
        if not self_pull:
            _ahoge_record_hit(target, ctx["uid"])
        # 弹力越高越难拔（弹回去打手），蔫了的容易拽弯，定型喷雾护体
        p_pluck = 0.15 - (target["elasticity"] - 50) * 0.0015
        if target.get("spray_until", 0) > now_ts():
            p_pluck *= 0.4
        if self_pull:
            p_pluck = 0.85  # 自己拔自己，下得去手
        if random.random() < max(0.03, p_pluck):
            target["saved_length"] = target["length"]
            target["length"] = 0.0
            target["plucked"] = True
            target["black_until"] = now_ts() + AHOGE_BLACK_SECONDS
            target["bent_until"] = 0
            target["static_until"] = 0
            who = "自己把自己的呆毛拔掉了" if self_pull else f"拔掉了 {target_name} 的呆毛"
            return ok(_L(ctx,
                f"⚫ {ctx['name']} {who}！！{target_name} 头顶空了，"
                "眼神一下子变了，感知不到心情——黑化10分钟。"
                "（/粘回去 可粘回原呆毛解除，不粘就等小芽重新长）",
                f"⚫ {ctx['name']} が {target_name} のアホ毛を抜いた！！"
                "目つきが変わり、感情が分からなくなった——黒化10分。"))
        # 没拔下来：按弹力分结果
        if target["elasticity"] >= 55:
            target["elasticity"] = max(5, target["elasticity"] - 4)
            return ok(_L(ctx,
                f"🌱 {ctx['name']} 拽住 {target_name} 的呆毛一拉——啪！弹回去打在手上，"
                f"没拔着。{target_name} 的呆毛晃了晃又挺直了，弹力真好。",
                f"🌱 {ctx['name']} が引っ張ったが、ぱちんと跳ね返って手に当たった。抜けない。"))
        target["bent_until"] = now_ts() + 1800
        target["elasticity"] = max(5, target["elasticity"] - 8)
        return ok(_L(ctx,
            f"🌱 {ctx['name']} 拽了拽 {target_name} 的呆毛，没拔下来，"
            f"倒是把呆毛拽弯了，软软地耷拉着（弹力{target['elasticity']}），歇会儿/梳理能恢复。",
            f"🌱 {ctx['name']} が引っ張って、{target_name} のアホ毛が曲がってしまった。"))

    # ---------------------------------------------------------- 呆毛对弹（比划）
    if sub in ("比划", "比", "对决", "对弹"):
        target_uid, target_name = _ahoge_target(ctx)
        if target_name == "bot":
            return ok(_L(ctx, "🌱 锐喵的呆毛是本体，不能拿来对弹啦，找群友比吧。",
                         "🌱 鋭にゃんのアホ毛とは勝負できないよ。"))
        if not target_uid:
            return ok(_L(ctx, "🌱 要和谁对弹？@ 一下对方，或者等对方先说句话再比。",
                         "🌱 誰とアホ毛勝負する？@してね。"))
        if my_state in ("black", "bald"):
            return ok(_L(ctx,
                f"🌱 {ctx['name']} 现在{state_zh}，没有呆毛可弹，先把呆毛养回来/粘回去。",
                f"🌱 {ctx['name']} は今アホ毛がないので勝負できない。"))
        target = _ahoge_user(state, target_uid, target_name)
        t_state = _ahoge_state(target, target_uid)
        if t_state in ("black", "bald"):
            return ok(_L(ctx,
                f"🌱 {target_name} 现在{_AHOGE_STATE_ZH[t_state]}，没呆毛可弹，换个人吧。",
                f"🌱 {target_name} は今アホ毛がない。別の人を探して。"))
        if me.get("compare_date") != today_str():
            me["compare_date"], me["compare_count"] = today_str(), 0
        if not ctx["rule_break"]:
            if me["compare_count"] >= AHOGE_DAILY_LIMIT:
                return ok(_L(ctx, f"🌱 今天对弹满 {AHOGE_DAILY_LIMIT} 次啦，呆毛累了，明天再比。",
                             "🌱 今日のアホ毛勝負は上限。明日また。"))
            remain = AHOGE_COMPARE_CD - (now_ts() - me.get("last_compare_at", 0))
            if remain > 0:
                return ok(_L(ctx,
                    f"🌱 刚对弹完，呆毛要恢复弹力，约{int(remain // 60) + 1}分钟后再比。",
                    f"🌱 さっき勝負したばかり。あと約{int(remain // 60) + 1}分。"))
        if not ctx["rule_break"] and _ahoge_hit_guard(target, ctx["uid"]):
            return ok(_L(ctx, f"🌱 {target_name} 的呆毛刚被轮番对弹过，护体中，换个人或歇半小时。",
                         f"🌱 {target_name} のアホ毛は守られている。"))
        me["last_compare_at"] = now_ts()
        me["compare_count"] += 1
        _ahoge_record_hit(target, ctx["uid"])
        vs = me.setdefault("vs", {}).get(target_uid)
        if not vs or vs.get("date") != today_str():
            vs = {"date": today_str(), "count": 0}
            me["vs"][target_uid] = vs
        vs["count"] += 1
        # 对弹：两根呆毛弯向对方松手互弹，比谁弹得劲、谁先被弹弯。
        # 表现=弹力×长度杠杆×状态×当日心情，带随机；同对手连刷双方疲劳加重。
        fatigue = 4 + 2 * (vs["count"] - 1)
        my_score = _ahoge_bounce_score(me, ctx["uid"]) * random.uniform(0.8, 1.2)
        tg_score = _ahoge_bounce_score(target, target_uid) * random.uniform(0.8, 1.2)
        if t_state == "static":
            tg_score *= random.uniform(0.7, 1.3)  # 炸毛劲大但不稳
        if my_state == "static":
            my_score *= random.uniform(0.7, 1.3)
        # 双方都消耗弹力（物理疲劳），长度不变
        me["elasticity"] = max(5, me["elasticity"] - fatigue)
        target["elasticity"] = max(5, target["elasticity"] - fatigue)
        if abs(my_score - tg_score) < 4:
            me["bent_until"] = now_ts() + 900
            target["bent_until"] = now_ts() + 900
            return ok(_L(ctx,
                f"🌱 呆毛对弹：{ctx['name']}（{me['length']:.1f}cm）vs {target_name}"
                f"（{target['length']:.1f}cm），啪啪两下势均力敌，两根呆毛都弹弯了，"
                "晃晃悠悠打平。歇会儿恢复弹力再战。",
                f"🌱 アホ毛勝負：{ctx['name']} vs {target_name}、互角で引き分け。"
                "両方曲がってしまった。"))
        i_win = my_score > tg_score
        winner, loser = (me, target) if i_win else (target, me)
        winner_name = ctx["name"] if i_win else target_name
        loser_name = target_name if i_win else ctx["name"]
        winner["wins"] = winner.get("wins", 0) + 1
        loser["losses"] = loser.get("losses", 0) + 1
        loser["bent_until"] = now_ts() + 1800
        loser["elasticity"] = max(5, loser["elasticity"] - 6)
        decay_note = "（同对手连刷，呆毛都累了）" if vs["count"] > 1 else ""
        return ok(_L(ctx,
            f"🌱 呆毛对弹：{ctx['name']}（{me['length']:.1f}cm·弹力{me['elasticity']}）vs "
            f"{target_name}（{target['length']:.1f}cm·弹力{target['elasticity']}）——"
            f"啪！{winner_name} 的呆毛弹得更劲，{loser_name} 的呆毛被弹弯了，"
            f"耷拉着恢复中{decay_note}。长度没变，弯的是状态，梳理/歇会儿就直回来。",
            f"🌱 アホ毛勝負：{ctx['name']} vs {target_name}——"
            f"{winner_name} のアホ毛が勝ち、{loser_name} のアホ毛は曲がってしまった。"))
    return ok(_L(ctx,
        "🌱 呆毛玩法：/我的呆毛 看状态，/比划 @群友 呆毛对弹，/摸呆毛 @群友，"
        "/拔呆毛 @群友（小心黑化），/梳理 扶正顺毛，/修剪 [cm] 剪短，"
        "/护理液 养毛，/定型 喷雾定型，/粘回去 解除黑化，/呆毛排行 看弹力榜。",
        "🌱 アホ毛の遊び方：/アホ毛 状態、/アホ毛勝負 @相手、/アホ毛抜き @相手、"
        "梳く・切る・ケア剤・スプレー・貼り戻す。"))


# ------------------------------------------------------------------ main
COMMANDS = {
    "guess_fist": cmd_guess_fist,
    "guess_num": cmd_guess_num,
    "dice_bet": cmd_dice_bet,
    "dice": cmd_dice,
    "point24": cmd_point24,
    "handou": cmd_handou,
    "quiz": cmd_quiz,
    "either": cmd_either,
    "ahoge": cmd_ahoge,
}


def parse_ctx(raw):
    try:
        ctx = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        emit(err("--ctx 不是合法 JSON。"))
    if not isinstance(ctx, dict):
        emit(err("--ctx 必须是 JSON 对象。"))
    ctx.setdefault("platform", "qq")
    ctx.setdefault("group_key", "default")
    ctx.setdefault("group_kind", "unknown")
    ctx.setdefault("uid", "")
    ctx.setdefault("name", "群友")
    ctx.setdefault("rule_break", False)
    ctx.setdefault("mentions", [])
    ctx.setdefault("prev_speakers", [])
    ctx.setdefault("is_owner", False)
    ctx["uid"] = str(ctx["uid"] or ctx["name"])
    ctx["name"] = str(ctx["name"] or "群友")[:64]
    ctx["group_key"] = str(ctx["group_key"])
    ctx["rule_break"] = bool(ctx["rule_break"])
    ctx["is_owner"] = bool(ctx["is_owner"])
    if not isinstance(ctx["mentions"], list):
        ctx["mentions"] = []
    if not isinstance(ctx["prev_speakers"], list):
        ctx["prev_speakers"] = []
    return ctx


def main():
    parser = argparse.ArgumentParser(description="QQ 锐喵游戏模块 batch1")
    parser.add_argument("cmd", nargs="?", default="")
    parser.add_argument("--ctx", default="{}")
    parser.add_argument("--arg", default="")
    args, _unknown = parser.parse_known_args()
    if args.cmd not in COMMANDS:
        emit(err(f"未知游戏指令「{args.cmd}」，可用：{', '.join(COMMANDS)}。"))
    ctx = parse_ctx(args.ctx)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    lock_fd = os.open(LOCK_PATH, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(lock_fd, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        state = load_state()
        try:
            result = COMMANDS[args.cmd](state, ctx, args.arg or "")
        except Exception as exc:  # 兜底：不把 traceback 发到群里
            result = err(f"游戏模块出错啦（{type(exc).__name__}），稍后再试。")
        save_state(state)
    emit(result)


if __name__ == "__main__":
    main()
