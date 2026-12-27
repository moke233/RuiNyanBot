#!/usr/bin/env python3
"""Light economy system for QQ 锐喵 (Zhenxun-style sign-in / coins / mini-games).

Pure local, no network, no credentials. Accounts are keyed by a stable
identity hash (--uid, derived from openid by the bridge); nickname is only
a display name. Legacy nickname-keyed accounts are kept but never auto-claimed by
nickname alone (anti-impersonation).

Usage:
  python3 economy.py signin    --name 昵称            每日签到
  python3 economy.py balance   --name 昵称            查余额
  python3 economy.py work      --name 昵称            打工（每日3次）
  python3 economy.py russian   --name 昵称 --bet N    俄罗斯轮盘
  python3 economy.py blackjack --name 昵称 --bet N    21点
  python3 economy.py rank      [--name 昵称]          金币排行榜前10

Output: one line of JSON, {ok:true, text, ...} or {ok:false, error}.
State: data/economy_state.json, written atomically (tmp file + rename).
Dates use Asia/Shanghai game day (04:00 reset, 2026-12-18).
"""
import argparse
import fcntl
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("ECONOMY_STATE_PATH") or os.path.join(BASE_DIR, "data", "economy_state.json")

SIGNIN_MIN, SIGNIN_MAX = 50, 150
STREAK_BONUS_PER_DAY, STREAK_BONUS_CAP = 5, 50
WORK_DAILY_LIMIT = 3
WORK_MIN, WORK_MAX = 30, 120
BET_MIN, BET_MAX = 10, 1000
# 整活债豁免(2026-12-21主人定): 余额 < -20000 的用户, 花金币门槛当0看、
# 能正常玩各种游戏(押注仍走 BET_MIN/BET_MAX 正常上限); 输赢照常记账、债不清,
# 余额平回 >=0 自动恢复原门槛(天然如此, 不用标记); -20000以内小负数不豁免。
# 例外: 转账转出走 --strict-balance 按真实余额查, 负数转不了(别人转入照常)。
DEBT_RELIEF_THRESHOLD = -20000


def debt_relief(balance):
    return balance < DEBT_RELIEF_THRESHOLD


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        emit({"ok": False, "error": f"参数错误：{message}"})


def _now():
    # 测试注入: ECONOMY_NOW_ISO=2026-12-18T03:59:00+08:00
    iso = os.environ.get("ECONOMY_NOW_ISO")
    if iso:
        try:
            return datetime.fromisoformat(iso)
        except ValueError:
            pass
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def game_date():
    """游戏日界凌晨4点(2026-12-18主人定): 0-4点算前一游戏日,
    与行动力/每日核心统一。签到/打工/轮盘每日上限共用。"""
    return (_now() - timedelta(hours=4)).date()


def today_str():
    return game_date().strftime("%Y-%m-%d")


# ------------------------------------------------------------------ state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {"users": {}}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, json.JSONDecodeError):
        emit({"ok": False, "error": "经济系统状态文件损坏，暂时无法记账，请联系主人处理。"})
    if not isinstance(state, dict) or not isinstance(state.get("users"), dict):
        emit({"ok": False, "error": "经济系统状态文件格式异常，暂时无法记账，请联系主人处理。"})
    return state


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp_path = f"{STATE_PATH}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, STATE_PATH)


def norm_uid(uid):
    """统一规范化: 空/name: 前缀视为无稳定ID; 剥重复 id: 前缀, 防 id:name:/id:id: 账户。"""
    u = str(uid or "").strip()
    while u.startswith("id:"):
        u = u[3:]
    if not u or u.startswith("name:"):
        return None
    return u


def get_user(state, name, create=False, uid=None):
    uid = norm_uid(uid)
    key = f"id:{uid}" if uid else name
    user = state["users"].get(key)
    # 旧昵称账户不再凭同名自动移交(防冒充 claim); 旧数据保留不删,
    # 带稳定ID的新账户走自己的 id: 账户。无 uid 时仍按昵称键(旧路径)。
    if user is None and create:
        user = {"balance": 0, "total_signin_days": 0, "streak": 0,
                "last_signin_date": None, "work_date": None, "work_count": 0}
        state["users"][key] = user
    if user is not None and name:
        user["display_name"] = name
    return user


def effective_streak(user):
    """Streak decays to 0 once a day is missed (display must not lie)."""
    last = user.get("last_signin_date")
    if not last:
        return 0
    today = game_date()
    from datetime import date as _date
    try:
        last_d = _date.fromisoformat(last)
    except ValueError:
        return 0
    return user.get("streak", 0) if (today - last_d).days <= 1 else 0


def check_name(name):
    name = (name or "").strip()
    if not name:
        emit({"ok": False, "error": "缺少昵称（--name）。"})
    if len(name) > 64:
        emit({"ok": False, "error": "昵称太长了（最多64字）。"})
    return name


def check_bet(user, bet, rule_break=False):
    if bet is None:
        emit({"ok": False, "error": "缺少赌注（--bet N）。"})
    if rule_break:
        return  # 指定的人可打破押注规则: 负数/超限/余额不足都放行
    if not (BET_MIN <= bet <= BET_MAX):
        emit({"ok": False, "error": f"赌注要在 {BET_MIN}-{BET_MAX} 金币之间，你押的是 {bet}。"})
    if user["balance"] < bet and not debt_relief(user["balance"]):
        emit({"ok": False,
              "error": f"余额不足：你有 {user['balance']} 金币，押注需要 {bet}。先签到或打工攒一点吧。"})


# ----------------------------------------------------------------- signin
def cmd_signin(name, uid=None):
    state = load_state()
    user = get_user(state, name, create=True, uid=uid)
    today = today_str()
    if user["last_signin_date"] == today:
        emit({"ok": True,
              "text": (f"📅 {name} 今天已经签到过啦，明天再来。\n"
                       f"当前余额 {user['balance']} 金币，已连续签到 {user['streak']} 天"
                       f"（累计 {user['total_signin_days']} 天）。"),
              "balance": user["balance"], "streak": user["streak"],
              "total_signin_days": user["total_signin_days"], "already_signed": True})
    yesterday = (game_date() - timedelta(days=1)).strftime("%Y-%m-%d")
    user["streak"] = user["streak"] + 1 if user["last_signin_date"] == yesterday else 1
    base = random.randint(SIGNIN_MIN, SIGNIN_MAX)
    bonus = min((user["streak"] - 1) * STREAK_BONUS_PER_DAY, STREAK_BONUS_CAP)
    milestone = 0
    if user["streak"] in (7, 30, 100):
        milestone = {7: 100, 30: 500, 100: 2000}[user["streak"]]
    gained = base + bonus + milestone
    user["balance"] += gained
    user["total_signin_days"] += 1
    user["last_signin_date"] = today
    save_state(state)
    bonus_text = f"（含连签加成 +{bonus}）" if bonus else ""
    if milestone:
        bonus_text += f"🎉 连签{user['streak']}天里程碑 +{milestone}！"
    emit({"ok": True,
          "text": (f"📅 {name} 签到成功！获得 {gained} 金币{bonus_text}。\n"
                   f"已连续签到 {user['streak']} 天（累计 {user['total_signin_days']} 天），"
                   f"当前余额 {user['balance']} 金币。"),
          "gained": gained, "bonus": bonus, "balance": user["balance"],
          "streak": user["streak"], "total_signin_days": user["total_signin_days"],
          "already_signed": False})


def cmd_balance(name, uid=None):
    state = load_state()
    user = get_user(state, name, uid=uid)
    if user is None:
        emit({"ok": True,
              "text": f"💰 {name} 还没有账户，余额 0 金币。先来签个到吧！",
              "balance": 0, "streak": 0, "total_signin_days": 0})
    emit({"ok": True,
          "text": (f"💰 {name} 的钱包：{user['balance']} 金币。\n"
                   f"累计签到 {user['total_signin_days']} 天，当前连签 {effective_streak(user)} 天"
                   + ("（连签已断，重新签到从1天算）" if user['streak'] and not effective_streak(user) else "") + "。"),
          "balance": user["balance"], "streak": effective_streak(user),
          "total_signin_days": user["total_signin_days"]})


# ------------------------------------------------------------------- work
WORK_EVENTS = [
    "去奶茶店帮忙摇了一下午奶茶，手都酸了",
    "帮邻居遛狗，狗子很乖，还多给了小费",
    "在便利店值了个夜班，顺便学会了做关东煮",
    "给人代打了一局游戏，险胜",
    "去漫展当了一天志愿者，嗓子都喊哑了",
    "帮学弟学妹辅导功课，讲得口干舌燥",
    "在快递站分拣包裹，练出了麒麟臂",
    "去猫咖打工，被猫主子们轮流宠幸",
    "帮人修好了电脑，对方千恩万谢",
    "在夜市摆摊卖烤肠，生意意外地好",
    "去图书馆整理书架，安安静静干了一天",
    "帮朋友搬家，抬冰箱的时候差点闪了腰",
    "在烘焙店打下手，偷师了两招",
    "去当了一天外卖骑手，风里来雨里去",
    "帮人遛弯陪聊，听了一下午人生故事",
    "在花店帮忙包花束，手上全是花香",
    "去健身房当陪练，自己先练趴下了",
    "帮小店做了一天客服，回复消息到手软",
]


def cmd_work(name, uid=None):
    state = load_state()
    user = get_user(state, name, create=True, uid=uid)
    today = today_str()
    if user["work_date"] != today:
        user["work_date"] = today
        user["work_count"] = 0
    if user["work_count"] >= WORK_DAILY_LIMIT:
        emit({"ok": True,
              "text": (f"🧱 {name} 今天已经打工 {WORK_DAILY_LIMIT} 次啦，累坏了，"
                       f"明天再来吧。当前余额 {user['balance']} 金币。"),
              "balance": user["balance"], "work_count": user["work_count"],
              "work_limit": WORK_DAILY_LIMIT})
    last_work = user.get("last_work_at") or 0
    if time.time() - last_work < 1800:
        wait = int((1800 - (time.time() - last_work)) // 60) + 1
        emit({"ok": True,
              "text": f"🧱 {name} 刚打完工歇会儿，约 {wait} 分钟后再来。当前余额 {user['balance']} 金币。",
              "balance": user["balance"], "cooldown_minutes": wait})
    event = random.choice(WORK_EVENTS)
    roll = random.random()
    if roll < 0.1:
        income, tier = random.randint(120, 200), "大单！"
    elif roll < 0.7:
        income, tier = random.randint(50, 119), ""
    else:
        income, tier = random.randint(20, 49), "活儿不多，"
    user["last_work_at"] = time.time()
    user["balance"] += income
    user["work_count"] += 1
    save_state(state)
    remaining = WORK_DAILY_LIMIT - user["work_count"]
    emit({"ok": True,
          "text": (f"🧱 {name} {event}，{tier}赚了 {income} 金币。\n"
                   f"当前余额 {user['balance']} 金币，今天还能打工 {remaining} 次。"),
          "income": income, "balance": user["balance"],
          "work_count": user["work_count"], "work_limit": WORK_DAILY_LIMIT})


# ---------------------------------------------------------------- russian
def cmd_russian(name, bet, uid=None, rule_break=False):
    state = load_state()
    user = get_user(state, name, create=True, uid=uid)
    check_bet(user, bet, rule_break)
    today = today_str()
    if user.get("russian_date") != today:
        user["russian_date"], user["russian_count"] = today, 0
    if user["russian_count"] >= 5:
        emit({"ok": True, "text": f"🔫 {name} 今天轮盘玩满5次啦，明天再来。当前余额 {user['balance']} 金币。",
              "balance": user["balance"]})
    user["russian_count"] += 1
    chamber = random.randint(1, 6)
    if chamber == 1:
        user["balance"] -= bet
        save_state(state)
        emit({"ok": True,
              "text": (f"🔫 {name} 深吸一口气，扣下扳机——砰！彩带喷了满脸，"
                       f"这一发是响的，输掉 {bet} 金币。\n"
                       f"当前余额 {user['balance']} 金币。下次悠着点。"),
              "win": False, "bet": bet, "delta": -bet, "balance": user["balance"]})
    profit = bet // 5 if bet < 0 else max(1, bet // 5)  # fair EV=0; 负押注反向结算
    user["balance"] += profit
    save_state(state)
    emit({"ok": True,
          "text": (f"🔫 {name} 转动弹巢，扣下扳机——咔哒，空响！虚惊一场，"
                   f"赢得 {profit} 金币。\n当前余额 {user['balance']} 金币。"),
          "win": True, "bet": bet, "delta": profit, "balance": user["balance"]})


# -------------------------------------------------------------- blackjack
SUITS = ["♠", "♥", "♦", "♣"]
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]


def hand_value(hand):
    total = 0
    aces = 0
    for _, rank in hand:
        if rank == "A":
            aces += 1
            total += 11
        elif rank in ("J", "Q", "K"):
            total += 10
        else:
            total += int(rank)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def fmt_hand(hand):
    return " ".join(f"{suit}{rank}" for suit, rank in hand)


def play_out(hand, deck):
    """Auto strategy: hit below 17, stand on 17+ (aces count 11/1)."""
    while hand_value(hand) < 17:
        hand.append(deck.pop())
    return hand


def cmd_blackjack(name, bet, uid=None, rule_break=False):
    state = load_state()
    user = get_user(state, name, create=True, uid=uid)
    check_bet(user, bet, rule_break)
    deck = [(s, r) for s in SUITS for r in RANKS]
    random.shuffle(deck)
    player = [deck.pop(), deck.pop()]
    dealer = [deck.pop(), deck.pop()]
    p_val, d_val = hand_value(player), hand_value(dealer)
    p_bj, d_bj = p_val == 21, d_val == 21

    if p_bj and d_bj:
        delta, result = 0, "双方都是黑杰克，平局退注。"
    elif p_bj:
        delta = bet * 3 // 2
        result = f"黑杰克！赔率 1.5 倍，赢得 {delta} 金币。"
    elif d_bj:
        delta = -bet
        result = f"庄家黑杰克，输掉 {bet} 金币。"
    else:
        play_out(player, deck)
        p_val = hand_value(player)
        if p_val > 21:
            delta = -bet
            result = f"你爆牌了（{p_val} 点），输掉 {bet} 金币。"
        else:
            play_out(dealer, deck)
            d_val = hand_value(dealer)
            if d_val > 21:
                delta = bet
                result = f"庄家爆牌（{d_val} 点），你赢得 {bet} 金币！"
            elif p_val > d_val:
                delta = bet
                result = f"{p_val} 点对 {d_val} 点，你赢得 {bet} 金币！"
            elif p_val < d_val:
                delta = -bet
                result = f"{p_val} 点对 {d_val} 点，输掉 {bet} 金币。"
            else:
                delta = 0
                result = f"双方都是 {p_val} 点，平局退注。"

    user["balance"] += delta
    save_state(state)
    emit({"ok": True,
          "text": (f"🃏 21点（押注 {bet} 金币）\n"
                   f"{name}：{fmt_hand(player)}（{hand_value(player)} 点）\n"
                   f"庄家：{fmt_hand(dealer)}（{hand_value(dealer)} 点）\n"
                   f"{result}\n当前余额 {user['balance']} 金币。"),
          "bet": bet, "delta": delta, "balance": user["balance"],
          "player_value": hand_value(player), "dealer_value": hand_value(dealer)})


# ------------------------------------------------------------------- rank
def cmd_rank(name, uid=None):
    state = load_state()
    users = state["users"]
    if not users:
        emit({"ok": True, "text": "🏆 还没有人有金币，快来签到开个张吧！", "ranking": []})
    def disp(k, u):
        return u.get("display_name") or (k if not k.startswith("id:") else "群友")
    ordered = sorted(users.items(), key=lambda kv: (-kv[1]["balance"], disp(*kv)))
    ranking = ordered[:10]
    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 金币排行榜"]
    for i, (k, user) in enumerate(ranking):
        mark = medals[i] if i < len(medals) else f"{i + 1}."
        lines.append(f"{mark} {disp(k, user)}：{user['balance']} 金币")
    uid = norm_uid(uid)
    my_key = f"id:{uid}" if uid else name
    my_rank = None
    if my_key and my_key in users:
        my_rank = [k for k, _ in ordered].index(my_key) + 1
        if my_rank > 10:
            lines.append(f"你排第 {my_rank} 名：{users[my_key]['balance']} 金币，签到打工往上冲。")
        else:
            lines.append(f"你在榜上第 {my_rank} 名。")
    emit({"ok": True, "text": "\n".join(lines), "my_rank": my_rank,
          "ranking": [{"name": disp(k, u), "balance": u["balance"]} for k, u in ranking]})


def cmd_adjust(name, delta, uid=None, allow_negative=False, strict_balance=False):
    """Internal coin adjust for batch1 plugins (games/activity settle).

    delta>0 credit, delta<0 debit; debit fails cleanly when balance is
    insufficient unless allow_negative (rule-break users only, decided
    by the bridge, never by group text). Debt-relief users (balance <
    DEBT_RELIEF_THRESHOLD) may debit for gameplay; strict_balance
    (transfers out) always checks the real balance."""
    state = load_state()
    user = get_user(state, name, create=True, uid=uid)
    if delta < 0 and not allow_negative and user["balance"] < -delta and (strict_balance or not debt_relief(user["balance"])):
        emit({"ok": False, "error": f"余额不足：你有 {user['balance']} 金币，需要 {-delta}。先签到或打工攒一点吧。",
              "balance": user["balance"]})
    user["balance"] += delta
    save_state(state)
    emit({"ok": True, "text": f"{name} {'+' if delta >= 0 else ''}{delta} 金币，当前余额 {user['balance']}。",
          "delta": delta, "balance": user["balance"]})


# -------------------------------------------------------------------- cli
def main():
    parser = JsonArgumentParser(description="QQ 锐喵轻经济系统")
    sub = parser.add_subparsers(dest="command")
    for cmd in ("signin", "balance", "work", "russian", "blackjack", "rank", "adjust"):
        p = sub.add_parser(cmd)
        p.add_argument("--name", required=(cmd != "rank"), default=None)
        p.add_argument("--uid", default=None)
        if cmd in ("russian", "blackjack"):
            p.add_argument("--bet", type=int, required=True)
            p.add_argument("--rule-break", action="store_true")
        if cmd == "adjust":
            p.add_argument("--delta", type=int, required=True)
            p.add_argument("--allow-negative", action="store_true")
            p.add_argument("--strict-balance", action="store_true")
    args = parser.parse_args()

    if not args.command:
        emit({"ok": False, "error": "缺少子命令：signin/balance/work/russian/blackjack/rank/adjust。"})
    name = check_name(args.name) if args.name is not None else None

    # Serialize whole read-modify-write under flock: concurrent fast
    # commands must not lose each other's balance updates.
    lock_f = open(STATE_PATH + ".lock", "a+")
    fcntl.flock(lock_f, fcntl.LOCK_EX)
    if args.command == "signin":
        cmd_signin(name, uid=args.uid)
    elif args.command == "balance":
        cmd_balance(name, uid=args.uid)
    elif args.command == "work":
        cmd_work(name, uid=args.uid)
    elif args.command == "russian":
        cmd_russian(name, args.bet, uid=args.uid, rule_break=args.rule_break)
    elif args.command == "blackjack":
        cmd_blackjack(name, args.bet, uid=args.uid, rule_break=args.rule_break)
    elif args.command == "rank":
        cmd_rank(name, uid=args.uid)
    elif args.command == "adjust":
        cmd_adjust(name, args.delta, uid=args.uid,
                   allow_negative=args.allow_negative,
                   strict_balance=args.strict_balance)


if __name__ == "__main__":
    main()
