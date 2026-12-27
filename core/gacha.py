#!/usr/bin/env python3
"""米哈游四款抽卡期望/模拟十连 for QQ 锐喵. Pure local math, no network.

Usage:
  python3 gacha.py calc [--game genshin|starrail|zzz|bh3] --pulls 160
                        [--pity 30] [--guaranteed 0] [--target 1]
  python3 gacha.py sim  [--game genshin|starrail|zzz|bh3] [--up5 胡桃]
                        [--up4 行秋,班尼特,香菱] [--pity5 0] [--pity4 0]
                        [--guaranteed 0] [--uid <id>] [--reset]

Output: one line of JSON, {ok:true, text, ...} or {ok:false, error}.
All results are simulations （模拟）, they never touch a real game account.

Models (public banner rules + community approximation for soft pity):
  genshin  原神角色池: 5星基础0.6%, 74抽起软保底每抽+6%, 90硬保底,
           UP 50%, 歪后下个必UP; 捕获明光近似为歪时10%转UP(有效约55%)。
           4星基础5.1%, 第9抽约51.1%, 第10抽必出, UP 50%/歪后必UP。
  starrail 星铁角色池: 同原神概率曲线, 无捕获明光(UP严格50%)。
  zzz      绝区零独家频段: S级基础0.6%(综合1.6%), 仿星铁软保底
           (74抽起每抽+6%), 90硬保底, UP S 50%, 歪后下个必UP;
           A级基础9.4%(综合14.4%), 10抽必出A或以上, UP A 50%/歪后必UP。
  bh3      崩坏三角色补给(7.3版起, 原扩充补给): S级基础1.5%平概率
           (无软保底递增), 90抽内必出当期UP S(不会歪, 无大小保底),
           10抽必出A级或以上; A级基础约13.5%(模拟近似, 碎片等杂项
           统一按材料算), 单抽280水晶。
"""
import argparse
import fcntl
import json
import os
import random
import sys

CAPTURE_RATE = 0.10  # 原神捕获明光: approximate trigger on a lost 50/50

GAMES = {
    "genshin": {
        "name": "原神", "pool": "角色池", "top": "五星", "mid": "四星",
        "low": "三星", "currency": "原石", "cost": 160,
        "base_top": 0.006, "soft_from": 74, "soft_step": 0.06, "hard": 90,
        "up_rate": 0.5, "capture": True,
        "base_mid": 0.051, "mid_ninth": 0.511, "mid_up_guarantee": True,
        "top_resets_mid": False,
        "non_up_top": ["刻晴", "莫娜", "七七", "迪卢克", "琴", "提纳里", "迪希雅"],
        "generic_mid": ["祭礼剑", "西风猎弓", "匣里灭辰", "昭心", "笛剑", "绝弦",
                        "流浪乐章", "雨裁", "西风长枪", "祭礼残章", "弓藏",
                        "匣里龙吟", "西风秘典", "暗巷猎手"],
        "generic_low": ["黎明神剑", "弹弓", "讨龙英杰谭", "黑缨枪", "铁影阔剑",
                        "神射手之誓", "魔导绪论", "飞天御剑", "翡玉法球",
                        "以理服人", "鸦羽弓", "冷刃", "吃虎鱼刀"],
        "note": "软保底/捕获明光为社区近似模型：74抽起每抽+6%，歪时约10%触发捕获明光",
    },
    "starrail": {
        "name": "星铁", "pool": "角色池", "top": "五星", "mid": "四星",
        "low": "三星", "currency": "星琼", "cost": 160,
        "base_top": 0.006, "soft_from": 74, "soft_step": 0.06, "hard": 90,
        "up_rate": 0.5, "capture": False,
        "base_mid": 0.051, "mid_ninth": 0.511, "mid_up_guarantee": True,
        "top_resets_mid": False,
        "non_up_top": ["姬子", "瓦尔特", "布洛妮娅", "杰帕德", "克拉拉",
                       "彦卿", "白露"],
        "generic_mid": ["四星光锥", "四星角色", "四星光锥", "四星角色"],
        "generic_low": ["三星光锥"],
        "note": "软保底为社区近似模型：74抽起每抽+6%，UP严格50%（无捕获明光）",
    },
    "zzz": {
        "name": "绝区零", "pool": "独家频段", "top": "S级", "mid": "A级",
        "low": "B级", "currency": "菲林", "cost": 160,
        "base_top": 0.006, "soft_from": 74, "soft_step": 0.06, "hard": 90,
        "up_rate": 0.5, "capture": False,
        "base_mid": 0.094, "mid_ninth": None, "mid_up_guarantee": True,
        "top_resets_mid": False,
        "non_up_top": ["猫又", "11号", "珂蕾妲", "莱卡恩", "格莉丝", "丽娜"],
        "generic_mid": ["A级音擎", "A级代理人", "A级音擎", "A级代理人"],
        "generic_low": ["B级音擎"],
        "note": "S级基础0.6%/A级基础9.4%为频段公示概率，软保底仿星铁近似（74抽起每抽+6%）",
    },
    "bh3": {
        "name": "崩坏三", "pool": "角色补给", "top": "S级", "mid": "A级",
        "low": "材料", "currency": "水晶", "cost": 280,
        "base_top": 0.015, "soft_from": None, "soft_step": 0.0, "hard": 90,
        "up_rate": 1.0, "capture": False,
        "base_mid": 0.135, "mid_ninth": None, "mid_up_guarantee": False,
        "top_resets_mid": True,
        "non_up_top": [],  # 角色补给S级必为当期UP, 不会歪
        "generic_mid": ["A级女武神", "A级女武神碎片"],
        "generic_low": ["补给材料", "女武神碎片", "装备材料", "金币"],
        "note": "S级基础1.5%平概率、无软保底递增，90抽内必出当期UP（不会歪）；A级/材料为模拟近似",
    },
}


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def game_of(args):
    return GAMES[getattr(args, "game", "genshin") or "genshin"]


def p_top(g, pity):
    """Probability the next pull (pity+1-th since last top) is top rarity."""
    n = pity + 1
    if n >= g["hard"]:
        return 1.0
    if g["soft_from"] and n >= g["soft_from"]:
        return min(1.0, g["base_top"] + g["soft_step"] * (n - g["soft_from"] + 1))
    return g["base_top"]


def p_mid(g, pity):
    """Probability the next pull is mid rarity (given it is not top).

    10th pull since last mid-or-above is guaranteed; 原神/星铁第9抽有
    软保底近似51.1%, 绝区零/崩坏三基础概率高、平概率到第10抽保底。
    """
    n = pity + 1
    if n >= 10:
        return 1.0
    if n == 9 and g["mid_ninth"]:
        return g["mid_ninth"]
    return g["base_mid"]


# 旧名兼容(外部若有引用): 原神曲线
def p5(pity):
    return p_top(GAMES["genshin"], pity)


def p4(pity):
    return p_mid(GAMES["genshin"], pity)


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        emit({"ok": False, "error": f"参数错误：{message}"})


def cmd_calc(args):
    g = game_of(args)
    hard = g["hard"]
    if args.pulls < 0:
        emit({"ok": False, "error": f"--pulls 不能为负数（已有抽数，{g['currency']}请先除以{g['cost']}换算）"})
    if not 0 <= args.pity <= hard - 1:
        emit({"ok": False, "error": f"--pity 应在 0~{hard - 1} 之间（距上个{g['top']}已垫的抽数）"})
    if args.guaranteed not in (0, 1):
        emit({"ok": False, "error": "--guaranteed 只能是 0 或 1"})
    if not 1 <= args.target <= 10:
        emit({"ok": False, "error": f"--target 应在 1~10 之间（想抽的 UP {g['top']}个数）"})

    # Exact DP over (pity, guaranteed, obtained). Track the distribution of
    # total pulls needed to reach the target.
    dist = {(args.pity, bool(args.guaranteed), 0): 1.0}
    finish_cdf = []  # finish_cdf[i] = P(finished within i+1 pulls)
    finished = 0.0
    expected = 0.0
    pull = 0
    while dist and pull < 5000:
        pull += 1
        expected += sum(dist.values())  # E[T] = sum of survival probabilities
        nxt = {}
        for (pity, guar, got), prob in dist.items():
            hit = p_top(g, pity)
            # No top rarity: pity grows.
            if hit < 1.0:
                key = (pity + 1, guar, got)
                nxt[key] = nxt.get(key, 0.0) + prob * (1 - hit)
            # Top rarity: UP if guaranteed / pool never misses （崩坏三）,
            # else up_rate, plus 原神捕获明光 conversion on a loss.
            if guar or g["up_rate"] >= 1.0:
                p_up = 1.0
            elif g["capture"]:
                p_up = g["up_rate"] + (1 - g["up_rate"]) * CAPTURE_RATE
            else:
                p_up = g["up_rate"]
            p_got = prob * hit * p_up
            if got + 1 >= args.target:
                finished += p_got
            else:
                key = (0, False, got + 1)
                nxt[key] = nxt.get(key, 0.0) + p_got
            p_lose = prob * hit * (1 - p_up)
            if p_lose > 0:
                key = (0, True, got)
                nxt[key] = nxt.get(key, 0.0) + p_lose
        dist = {k: v for k, v in nxt.items() if v > 1e-15}
        finish_cdf.append(finished)

    def quantile(q):
        for i, c in enumerate(finish_cdf):
            if c >= q:
                return i + 1
        return len(finish_cdf)

    prob_within = finish_cdf[args.pulls - 1] if 0 < args.pulls <= len(finish_cdf) else (
        1.0 if args.pulls > len(finish_cdf) else 0.0)
    median = quantile(0.5)
    p90 = quantile(0.9)
    if g["up_rate"] >= 1.0:
        guar_text = "不会歪"
    else:
        guar_text = "大保底" if args.guaranteed else "小保底"
    text = (
        f"{g['name']}{g['pool']}模拟计算：目标 {args.target} 个 UP {g['top']}，"
        f"当前垫 {args.pity} 抽（{guar_text}）。\n"
        f"· 手里 {args.pulls} 抽抽满的概率：{prob_within * 100:.1f}%\n"
        f"· 期望还需：{expected:.1f} 抽（约 {expected * g['cost']:.0f} {g['currency']}）\n"
        f"· 中位数还需：{median} 抽；90% 把握还需：{p90} 抽\n"
        f"（模拟计算，{g['note']}，结果仅供参考）"
    )
    emit({
        "ok": True,
        "text": text,
        "game": args.game,
        "probability": round(prob_within, 4),
        "expected_pulls": round(expected, 1),
        "median_pulls": median,
        "p90_pulls": p90,
    })


STATE_F = os.environ.get("GACHA_STATE_PATH") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "gacha_state.json")


def _load_state():
    try:
        with open(STATE_F, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception:
        emit({"ok": False, "error": "抽卡状态文件损坏，已停下没敢覆盖，找主人处理。"})
    if not isinstance(state, dict):
        emit({"ok": False, "error": "抽卡状态文件损坏，已停下没敢覆盖，找主人处理。"})
    # 旧版单游戏结构 {uid: {pity5,...}} 迁移为 {uid: {game: {pity5,...}}},
    # 旧记录是原神的, 不丢垫抽。
    for uid, rec in list(state.items()):
        if isinstance(rec, dict) and "pity5" in rec:
            state[uid] = {"genshin": rec}
    return state


def cmd_sim(args):
    g = game_of(args)
    hard = g["hard"]
    if not 0 <= args.pity5 <= hard - 1:
        emit({"ok": False, "error": f"--pity5 应在 0~{hard - 1} 之间"})
    if not 0 <= args.pity4 <= 9:
        emit({"ok": False, "error": "--pity4 应在 0~9 之间"})
    if args.guaranteed not in (0, 1):
        emit({"ok": False, "error": "--guaranteed 只能是 0 或 1"})
    up5 = args.up5.strip() or f"UP{g['top']}"
    up4 = [s.strip() for s in args.up4.split(",") if s.strip()] or [f"UP{g['mid']}"]
    if len(up4) > 6:
        emit({"ok": False, "error": "--up4 最多 6 个名字，逗号分隔"})

    rng = random.Random()
    pity5, pity4 = args.pity5, args.pity4
    guar5 = bool(args.guaranteed) and g["up_rate"] < 1.0
    guar4 = False
    total_pulls = 0
    lock = None
    state = {}
    if args.uid:
        os.makedirs(os.path.dirname(STATE_F), exist_ok=True)
        lock = open(STATE_F + ".lock", "a+")
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _load_state()
        mine = state.get(args.uid)
        if not isinstance(mine, dict):
            mine = {}
        if args.reset:
            mine.pop(args.game, None)
            if mine:
                state[args.uid] = mine
            else:
                state.pop(args.uid, None)
            pity5 = pity4 = 0; guar5 = guar4 = False; total_pulls = 0
        else:
            rec = mine.get(args.game) or {}
            pity5 = rec.get("pity5", pity5); pity4 = rec.get("pity4", pity4)
            guar5 = rec.get("guaranteed", guar5) and g["up_rate"] < 1.0
            guar4 = rec.get("guar4", False)
            total_pulls = rec.get("total_pulls", 0)
    stars = {"genshin": ("★★★★★", "★★★★", "★★★"),
             "starrail": ("★★★★★", "★★★★", "★★★"),
             "zzz": ("S级", "A级", "B级"),
             "bh3": ("S级", "A级", "材料")}[args.game]
    lines = []
    golds = purples = 0
    got_up5 = False
    for i in range(1, 11):
        if rng.random() < p_top(g, pity5):
            golds += 1
            pity5 = 0
            pity4 = 0 if g["top_resets_mid"] else pity4 + 1
            if g["up_rate"] >= 1.0:
                name, tag = up5, "UP，不会歪"
                got_up5 = True
            elif guar5 or rng.random() < g["up_rate"]:
                name, tag = up5, "UP"
                guar5 = False
                got_up5 = True
            elif g["capture"] and rng.random() < CAPTURE_RATE:
                name, tag = up5, "捕获明光！"
                guar5 = False
                got_up5 = True
            else:
                name, tag = rng.choice(g["non_up_top"]), "歪了，下个必UP"
                guar5 = True
            lines.append(f"{i}. {stars[0]} {name}（{tag}）")
        elif rng.random() < p_mid(g, pity4):
            purples += 1
            pity4 = 0
            pity5 += 1
            if guar4 or rng.random() < 0.5:
                name, tag = rng.choice(up4), "UP"
                guar4 = False
            else:
                name = rng.choice(g["generic_mid"])
                if g["mid_up_guarantee"]:
                    tag = f"非UP，下个{g['mid']}必UP"
                    guar4 = True
                else:
                    tag = "非UP"
            lines.append(f"{i}. {stars[1]} {name}（{tag}）")
        else:
            pity5 += 1
            pity4 += 1
            lines.append(f"{i}. {stars[2]} {rng.choice(g['generic_low'])}")

    if golds >= 2:
        comment = f"双{g['top']}起步，这波是欧皇附体（{golds} 个{g['top']}）"
    elif golds == 1 and got_up5:
        comment = f"出 UP {g['top']}了，血赚"
    elif golds == 1:
        comment = f"出{g['top']}但歪了，大保底到手"
    elif purples >= 3:
        comment = f"没{g['top']}但 {purples} 个{g['mid']}，紫气东来"
    elif purples >= 1:
        comment = "常规十连，垫抽进行中"
    else:
        comment = "全是保底材料……下个十连必转运" if args.game == "bh3" \
            else "全蓝天白云……下个十连必转运"
    if args.uid:
        total_pulls += 10
        mine = state.get(args.uid)
        if not isinstance(mine, dict):
            mine = {}
        mine[args.game] = {"pity5": pity5, "pity4": pity4,
                           "guaranteed": guar5, "guar4": guar4,
                           "total_pulls": total_pulls}
        state[args.uid] = mine
        tmp = f"{STATE_F}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600); os.replace(tmp, STATE_F)
    text = (
        f"{g['name']}模拟十连（UP{g['top']}：{up5}）：\n" + "\n".join(lines) +
        f"\n结果：{golds} 个{g['top']} {purples} 个{g['mid']}，{comment}。"
        f"当前垫抽：{g['top']} {pity5} 抽{'（大保底）' if guar5 else ''}，"
        f"{g['mid']} {pity4} 抽。"
        + (f"（你的{g['name']}模拟累计 {total_pulls} 抽，垫抽已记住；"
           f"/抽卡 {g['name']} 重置 可清零）" if args.uid else "")
        + "\n（纯模拟，不影响游戏账号）"
    )
    emit({"ok": True, "text": text, "game": args.game,
          "golds": golds, "purples": purples,
          "pity5": pity5, "pity4": pity4, "guaranteed": int(guar5)})


def main():
    parser = JsonArgumentParser(description="米哈游四款抽卡计算/模拟")
    sub = parser.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("calc", help="抽卡期望计算")
    c.add_argument("--game", choices=sorted(GAMES), default="genshin")
    c.add_argument("--pulls", type=int, required=True, help="已有抽数")
    c.add_argument("--pity", type=int, default=0, help="当前垫抽")
    c.add_argument("--guaranteed", type=int, default=0, help="是否大保底 0/1")
    c.add_argument("--target", type=int, default=1, help="想抽的 UP 个数")
    c.set_defaults(func=cmd_calc)

    s = sub.add_parser("sim", help="模拟十连")
    s.add_argument("--game", choices=sorted(GAMES), default="genshin")
    s.add_argument("--up5", default="")
    s.add_argument("--up4", default="", help="逗号分隔")
    s.add_argument("--pity5", type=int, default=0)
    s.add_argument("--pity4", type=int, default=0)
    s.add_argument("--guaranteed", type=int, default=0)
    s.add_argument("--uid", default=None)
    s.add_argument("--reset", action="store_true")
    s.set_defaults(func=cmd_sim)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
