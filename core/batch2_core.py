#!/usr/bin/env python3
"""第二批模块A：共享行动力/每日核心 + 异世界冒险主线 + 使魔菜园支线。

CLI（与 batch1 一致，协调者在 dispatch 里映射 cmd -> sub）:
  python3 batch2_core.py <sub> --ctx '<json>' --arg '<参数>'
  sub: adventurer quests training job promotion equipment prestige demon
       familiar garden ap crafting daily_status daily_mark weekly_rank
       （也接受中文 sub：冒险者/委托/训练/转职/晋升/装备/转生/魔王/使魔/
         菜园/行动力/制作/每日/挂机）
ctx: platform,group_key,group_kind,uid,name,rule_break,is_owner,mentions,
     prev_speakers,menu_lang,signed_today(可选,菜单合并时可传)
输出一行 JSON {ok,text,...}；游戏内拒绝也是 ok:true+text，只有系统错误 ok:false。
状态 data/batch2/core_state.json（0600+flock+原子写；
     env BATCH2_STATE_PATH 覆盖供自测，BATCH2_DRY_COINS=1 跳过记账）。
金币走 economy.py adjust 子进程；任一步失败整单回滚（状态快照+反向 adjust），
回滚再失败会在文案里明说。rule_break（指定的人）跳过行动力/周上限/每日上限，
扣金币带 --allow-negative。通知克制：只回当前消息，不 @ 任何人。

行动力（产出型共享池，每日 10 点，纯娱乐/查看不耗）:
  委托做一个 3｜训练/冥想开始 2｜晋升试炼 2｜魔王出刀 2｜使魔契约 2
  种菜 1｜收菜(全部成熟地块一次) 1｜喂使魔 1｜装备锻造/强化 1｜制作药水/料理 1
  查看/列表/图鉴/互动摸摸/浇水/报名魔王/转职/转生/结算挂机 0
  例：3 个委托(9)+收菜(1)=10 正好走完每日核心；或 2委托+训练+收菜+喂食=10。
挂机离线收益封顶 24 小时，一键结算（/训练 结算）。
周奖励递减：本模块金币周内前 600 全额，600-1000 半额，1000 以上四分之一；
周榜按周积分（委托/收菜/挂机/魔王/晋升等），周一(Asia/Shanghai)重置。
"""
import copy, fcntl, hashlib, json, os, random, re, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH2_STATE_PATH") or os.path.join(
    BASE, "data", "batch2", "core_state.json")
ECONOMY = os.path.join(BASE, "core", "economy.py")
DRY = os.environ.get("BATCH2_DRY_COINS") == "1" and bool(os.environ.get("BATCH2_STATE_PATH"))
TZ = ZoneInfo("Asia/Shanghai")

AP_MAX = 10
AP_COST = {"quest": 3, "training": 2, "promotion": 2, "demon_hit": 2,
           "contract": 2, "plant": 1, "harvest": 1, "feed": 1,
           "forge": 1, "enhance": 1, "craft": 1}
IDLE_CAP_HOURS = 24
WEEK_COIN_FULL, WEEK_COIN_HALF = 600, 1000

RANKS = ["F", "E", "D", "C", "B", "A", "S"]
RANK_EXP = [0, 100, 300, 700, 1500, 3000, 6000]  # 晋升到该级所需累计经验
ELEMENTS = ["火", "水", "风", "雷", "光", "暗"]
ELEM_ICON = {"火": "🔥", "水": "💧", "风": "🌪️", "雷": "⚡", "光": "✨", "暗": "🌙"}
CLASSES = {
    "剑士": {"icon": "⚔️", "stat": "攻击", "skills": ["重斩", "疾风连斩", "破军一闪"]},
    "魔法师": {"icon": "🔮", "stat": "魔力", "skills": ["元素飞弹", "连锁咏唱", "禁咒·星陨"]},
    "弓手": {"icon": "🏹", "stat": "速度", "skills": ["二连射", "鹰眼标记", "箭雨倾盆"]},
    "牧师": {"icon": "🕊️", "stat": "治疗", "skills": ["治愈术", "守护结界", "神圣复苏"]},
}
QUEST_TEMPLATES = [
    ("讨伐{name}", "城外{name}又闹事了，去收拾一顿"),
    ("护送商队", "护送商队穿过{name}出没的林子"),
    ("采集{name}素材", "公会收购{name}身上的素材"),
    ("巡逻{name}巢穴", "确认{name}巢穴有没有扩散"),
    ("清理{name}", "田里的{name}快把菜啃光了"),
]
MONSTERS = ["史莱姆", "哥布林", "野猪王", "骷髅兵", "毒蜘蛛", "石像鬼",
            "暗影狼", "沼泽巨蛙", "火焰蜥蜴", "冰霜幽魂", "巨魔", "魔化树人"]
DROPS = ["魔晶", "铁矿", "兽皮", "药草"]
CROPS = {  # 种子金币 / 生长小时 / 产量
    "药草": {"seed": 10, "hours": 4, "yield": (2, 3), "icon": "🌿"},
    "小麦": {"seed": 10, "hours": 6, "yield": (2, 4), "icon": "🌾"},
    "番茄": {"seed": 15, "hours": 8, "yield": (2, 3), "icon": "🍅"},
    "魔力果": {"seed": 30, "hours": 12, "yield": (1, 2), "icon": "🫐"},
    "星辉花": {"seed": 60, "hours": 24, "yield": (1, 2), "icon": "🌟"},
}
RECIPES = {
    "药水": {"need": {"药草": 2}, "desc": "下一次委托/试炼/魔王出刀成功率与伤害提升"},
    "料理": {"need": {"小麦": 1, "番茄": 1}, "desc": "下一次委托/挂机结算经验+30%"},
}
FAMILIARS = [  # 物种, 元素, 稀有度权重, 性格
    ("火狐", "火", 10, "傲娇"), ("水团子", "水", 10, "软乎乎"),
    ("风雀", "风", 10, "话痨"), ("雷猫", "雷", 8, "手欠"),
    ("光兔", "光", 8, "胆小"), ("暗鸦", "暗", 8, "中二"),
    ("岩龟", "风", 6, "慢吞吞"), ("冰蝶", "水", 5, "高冷"),
    ("炎龙幼崽", "火", 2, "贪吃"), ("星鲸幼崽", "光", 2, "梦游"),
    ("影狼", "暗", 3, "护主"), ("雷麒麟幼崽", "雷", 1, "威严但怕痒"),
]
RARITIES = [("普通", 55, 1.0), ("稀有", 28, 1.5), ("史诗", 12, 2.2),
            ("传说", 4, 3.2), ("神器", 1, 5.0)]
SLOTS = ["武器", "防具", "饰品"]
GEAR_NAMES = {"武器": ["铁剑", "精钢刃", "符文剑", "龙牙刃", "星陨神剑"],
              "防具": ["皮甲", "锁子甲", "秘银铠", "龙鳞甲", "苍穹圣铠"],
              "饰品": ["铜戒指", "魔力坠", "幸运符", "贤者之石", "时之沙漏"]}
BOSS_NAMES = ["魔王·巴尔", "魔王·莉莉丝", "魔王·阿撒兹勒", "魔王·贝利亚",
              "魔王·玛门", "魔王·阿斯蒙蒂斯"]

TX = []  # 本次调用已成功的金币流水 (name,uid,delta)，失败时反向回滚


class Refuse(Exception):
    """游戏内拒绝：ok:true + text，状态与金币整单回滚。"""


class Fail(Exception):
    """系统错误：ok:false + error，状态与金币整单回滚。"""


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def now():
    return datetime.now(TZ)


def today():
    return (now() - timedelta(hours=4)).strftime("%Y-%m-%d")  # 游戏日界凌晨4点


def week_key():
    d = (now() - timedelta(hours=4)).date()  # 周界同4点日界
    monday = d - timedelta(days=d.weekday())
    return monday.strftime("%Y-%m-%d")


def uid_of(ctx):
    return str(ctx.get("uid") or "").strip() or f"name:{ctx.get('name') or '匿名'}"


def name_of(ctx):
    return str(ctx.get("name") or "匿名").strip()[:64] or "匿名"


def group_of(ctx):
    gk = str(ctx.get("group_key") or "").strip()
    return gk or f"{ctx.get('platform') or 'qq'}:private:{uid_of(ctx)}"


def rb(ctx):
    return bool(ctx.get("rule_break"))


# ------------------------------------------------------------------ state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {"users": {}, "groups": {}}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, json.JSONDecodeError):
        raise Fail("异世界模块状态文件损坏，暂时用不了，请联系主人处理。")
    if not isinstance(s, dict):
        raise Fail("异世界模块状态文件格式异常，请联系主人处理。")
    for k in ("users", "groups"):
        if not isinstance(s.get(k), dict):
            s[k] = {}
    return s


def save_state(s):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE_PATH)
    try:
        os.chmod(STATE_PATH, 0o600)
    except OSError:
        pass


def seeded_rng(*parts):
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def user_of(s, ctx):
    """取/建冒险者档案。亲和按 uid 稳定种子抽（同一个人不会重抽刷属性）。"""
    uid, name = uid_of(ctx), name_of(ctx)
    u = s["users"].get(uid)
    created = False
    if u is None:
        rng = seeded_rng("affinity", uid)
        u = {
            "name": name, "created": today(),
            "affinity": rng.choice(ELEMENTS),
            "class": None, "rank_idx": 0, "level": 1, "exp": 0,
            "prestige": 0, "materials": {}, "items": {"药水": 0, "料理": 0},
            "buffs": {"药水": False, "料理": False},
            "equip": {}, "familiars": [], "familiar_active": None, "dex": [],
            "garden": [None] * 6, "idle": None,
            "daily": {}, "quests": {}, "weekly": {},
            "stats": {"quests": 0, "harvests": 0, "demon_hits": 0, "contracts": 0},
        }
        s["users"][uid] = u
        created = True
    if name:
        u["name"] = name
    # 每日/每周懒重置
    if u.get("daily", {}).get("date") != today():
        u["daily"] = {"date": today(), "ap_used": 0, "quests_done": [],
                      "harvested": False, "signin": False,
                      "interacted": False, "demon_hits": 0}
    if u.get("weekly", {}).get("week") != week_key():
        u["weekly"] = {"week": week_key(), "score": 0, "coins": 0}
    if ctx.get("signed_today"):
        u["daily"]["signin"] = True
    return u, created


def ap_left(u):
    return max(0, AP_MAX - u["daily"]["ap_used"])


def spend_ap(ctx, u, action):
    cost = AP_COST[action]
    if not rb(ctx) and ap_left(u) < cost:
        raise Refuse(
            f"行动力不够了：这件事要 {cost} 点，你今天只剩 {ap_left(u)}/{AP_MAX} 点。"
            f"查看/互动/浇水这些不耗行动力，明天再来产出吧（/行动力 看明细）。")
    u["daily"]["ap_used"] += cost
    return cost


def ap_note(ctx, u):
    if rb(ctx):
        return f"行动力已用 {u['daily']['ap_used']} 点（规则打破，不限）"
    return f"行动力剩 {ap_left(u)}/{AP_MAX}"


# ------------------------------------------------------------------ coins
def adjust(ctx, name, uid, delta):
    if delta == 0 or DRY:
        return True, ""
    cmd = [sys.executable, ECONOMY, "adjust", "--name", str(name or "匿名"),
           "--delta", str(int(delta))]
    if uid and not str(uid).startswith("name:"):
        cmd += ["--uid", str(uid)]
    if rb(ctx) and delta < 0:
        cmd.append("--allow-negative")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"金币系统调用失败（{e}）"
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        if o.get("ok"):
            return True, str(o.get("text") or "")
        return False, str(o.get("error") or o.get("text") or "金币操作失败（可能余额不足）")
    return False, "金币系统无有效返回"


def pay(ctx, name, uid, delta):
    """记一笔金币；失败抛 Refuse，由 main 整单回滚。"""
    ok, msg = adjust(ctx, name, uid, delta)
    if not ok:
        raise Refuse(f"金币结算没成功，这次操作已取消：{msg}")
    if delta:
        TX.append((name, uid, delta))


def reward_coins(ctx, u, base):
    """周递减后实际发放并记账，返回 (实际, 说明)。"""
    if base <= 0:
        return 0, ""
    if rb(ctx):
        actual, note = base, ""
    else:
        earned = u["weekly"]["coins"]
        if earned >= WEEK_COIN_HALF:
            actual, note = max(1, base // 4), "（本周金币已过1000，递减为四分之一）"
        elif earned >= WEEK_COIN_FULL:
            actual, note = max(1, base // 2), "（本周金币已过600，递减为半额）"
        else:
            actual, note = base, ""
    pay(ctx, u["name"], uid_of(ctx), actual)
    u["weekly"]["coins"] += actual
    return actual, note


def add_score(u, pts):
    u["weekly"]["score"] += pts


def add_material(u, mat, n):
    if n:
        u["materials"][mat] = u["materials"].get(mat, 0) + n


def gain_exp(u, exp):
    """加经验并升级，返回升级说明。"""
    u["exp"] += exp
    notes = []
    while u["exp"] >= level_exp_need(u["level"]):
        u["exp"] -= level_exp_need(u["level"])
        u["level"] += 1
        notes.append(f"⬆️ 升到 {u['level']} 级！")
    return notes


def level_exp_need(level):
    return 50 + level * 20


def familiar_of(u):
    idx = u.get("familiar_active")
    if idx is not None and 0 <= idx < len(u["familiars"]):
        return u["familiars"][idx]
    return None


def familiar_bonus(u):
    f = familiar_of(u)
    if not f:
        return 0
    return min(20, 4 + f["level"] * 2)  # 委托奖励/伤害加成 %


def power_of(u):
    p = 100 + u["level"] * 12 + u["rank_idx"] * 90
    p += sum(g.get("power", 0) for g in u["equip"].values())
    if u["class"]:
        p += 30
    p = int(p * (1 + 0.10 * u["prestige"]))
    p += familiar_bonus(u) * 2
    return p


def skills_of(u):
    if not u["class"]:
        return []
    # 技能树三阶：转职解锁一阶，C级二阶，A级三阶
    tiers = 1 + (1 if u["rank_idx"] >= 3 else 0) + (1 if u["rank_idx"] >= 5 else 0)
    return CLASSES[u["class"]]["skills"][:tiers]


def profile_text(ctx, u, created=False):
    head = (f"🌍 异世界建档成功！{u['name']} 被召唤到异世界，"
            f"属性亲和抽到了 {ELEM_ICON[u['affinity']]}{u['affinity']}。\n"
            if created else "")
    cls = (f"{CLASSES[u['class']]['icon']}{u['class']}" if u["class"]
           else "未转职（/转职 剑士/魔法师/弓手/牧师）")
    fam = familiar_of(u)
    fam_txt = (f"{fam['species']} Lv{fam['level']}（委托加成+{familiar_bonus(u)}%）"
               if fam else "还没有（/使魔 契约）")
    nxt = (f"，距{RANKS[u['rank_idx']+1]}级晋升还差经验 "
           f"{max(0, RANK_EXP[u['rank_idx']+1]-u['exp_total'] if 'exp_total' in u else RANK_EXP[u['rank_idx']+1]-u['exp'])}"
           if u["rank_idx"] < len(RANKS) - 1 else "，已是最高级")
    lines = [
        head + f"🧙 {u['name']}｜{RANKS[u['rank_idx']]}级冒险者 Lv{u['level']}"
               f"（经验 {u['exp']}/{level_exp_need(u['level'])}{nxt}）",
        f"亲和 {ELEM_ICON[u['affinity']]}{u['affinity']}｜职业 {cls}"
        + (f"｜转生 {u['prestige']} 次（全属性+{u['prestige']*10}%）" if u["prestige"] else ""),
        f"战力 {power_of(u)}｜技能 {'、'.join(skills_of(u)) or '无'}",
        f"使魔 {fam_txt}｜{ap_note(ctx, u)}",
        f"每日核心：{daily_core_line(u)}（/每日 看详情）",
    ]
    if u["idle"]:
        hrs = min(IDLE_CAP_HOURS, (time.time() - u["idle"]["since"]) / 3600)
        lines.append(f"💤 正在{u['idle']['kind']}挂机，已挂 {hrs:.1f} 小时"
                     f"（封顶{IDLE_CAP_HOURS}h），/训练 结算 领收益。")
    return "\n".join(lines)


def daily_core_line(u):
    d = u["daily"]
    return (f"签到{'✅' if d['signin'] else '⬜'} "
            f"委托{len(d['quests_done'])}/3{'✅' if len(d['quests_done'])>=1 else ''} "
            f"收菜{'✅' if d['harvested'] else '⬜'}")


# ------------------------------------------------------------------ 委托
def quests_of(u, ctx):
    if u.get("quests", {}).get("date") != today():
        rng = seeded_rng("quests", uid_of(ctx), today())
        lst = []
        for i in range(3):
            monster = rng.choice(MONSTERS)
            title_t, desc_t = rng.choice(QUEST_TEMPLATES)
            diff = rng.choice([0.7, 1.0, 1.3])  # 简单/普通/困难
            base_power = 100 + u["rank_idx"] * 90 + u["level"] * 10
            lst.append({
                "title": title_t.format(name=monster),
                "desc": desc_t.format(name=monster),
                "req": int(base_power * diff),
                "coins": int((30 + u["rank_idx"] * 15) * diff) + rng.randint(0, 15),
                "exp": int((25 + u["rank_idx"] * 10) * diff) + rng.randint(0, 10),
                "drop": rng.choice(DROPS),
            })
        u["quests"] = {"date": today(), "list": lst}
    return u["quests"]["list"]


def cmd_quests(ctx, arg, s):
    u, created = user_of(s, ctx)
    lst = quests_of(u, ctx)
    arg = (arg or "").strip()
    m = re.search(r"([123])", arg)
    if not arg or arg in ("列表", "查看", "list"):
        lines = [f"📜 今日委托（{u['name']}，{RANKS[u['rank_idx']]}级，战力{power_of(u)}，"
                 f"做一个耗{AP_COST['quest']}行动力，{ap_note(ctx,u)}）"]
        for i, q in enumerate(lst, 1):
            done = "✅已完成" if i in u["daily"]["quests_done"] else f"需求战力{q['req']}"
            lines.append(f"{i}. {q['title']}｜{q['desc']}｜{done}"
                         f"｜奖励 {q['coins']}金币+{q['exp']}经验+{q['drop']}")
        lines.append("接哪个：/委托 做 1（使魔加成、药水/料理 buff 会自动生效）")
        return "\n".join(lines)
    if not m:
        raise Refuse("用法：/委托 看列表，/委托 做 1 做第1个。")
    idx = int(m.group(1))
    if idx in u["daily"]["quests_done"] and not rb(ctx):
        raise Refuse(f"第{idx}个委托今天已经做过了，换一个或明天再来。")
    spend_ap(ctx, u, "quest")
    q = lst[idx - 1]
    power = power_of(u)
    chance = 0.55 + (power - q["req"]) / max(200, q["req"] * 2)
    if u["buffs"]["药水"]:
        chance += 0.15
    chance = max(0.15, min(0.97, chance))
    if power >= q["req"] * 1.3:
        chance = 1.0
    buff_notes = []
    if u["buffs"]["药水"]:
        u["buffs"]["药水"] = False
        buff_notes.append("药水生效")
    meal = u["buffs"]["料理"]
    if meal:
        u["buffs"]["料理"] = False
        buff_notes.append("料理生效")
    if random.random() > chance:
        exp = max(3, q["exp"] // 4)
        notes = gain_exp(u, exp)
        u["daily"]["quests_done"].append(idx)
        return (f"💥 委托「{q['title']}」没打过（成功率约{chance:.0%}），"
                f"狼狈跑回来，只拿到 {exp} 经验安慰奖。"
                + (" ".join(notes) + " " if notes else "")
                + f"{ap_note(ctx,u)}。喝药水/换装备/带使魔能提高成功率。")
    bonus = familiar_bonus(u)
    coins_base = int(q["coins"] * (1 + bonus / 100) * (1 + 0.05 * u["prestige"]))
    exp = int(q["exp"] * (1.3 if meal else 1) * (1 + bonus / 200))
    coins, note = reward_coins(ctx, u, coins_base)
    drop_n = random.randint(1, 2)
    add_material(u, q["drop"], drop_n)
    artifact = ""
    if random.random() < 0.03:
        artifact = grant_gear(u, force_rarity="神器")
    notes = gain_exp(u, exp)
    u["daily"]["quests_done"].append(idx)
    u["stats"]["quests"] += 1
    add_score(u, 30)
    return (f"✅ 委托「{q['title']}」完成！"
            + (f"（{'、'.join(buff_notes)}）" if buff_notes else "")
            + f"+{coins}金币{note}、+{exp}经验、{q['drop']}×{drop_n}"
            + (f"、使魔加成+{bonus}%" if bonus else "")
            + (f"\n🎁 掉落神器：{artifact}！" if artifact else "")
            + ("\n" + " ".join(notes) if notes else "")
            + f"\n{ap_note(ctx,u)}，每日核心 {daily_core_line(u)}。")


def grant_gear(u, force_rarity=None):
    slot = random.choice(SLOTS)
    if force_rarity:
        rarity, mult = force_rarity, dict((r, m) for r, _, m in RARITIES)[force_rarity]
    else:
        roll, acc, rarity, mult = random.uniform(0, 100), 0, "普通", 1.0
        for r, w, m in RARITIES:
            acc += w
            if roll <= acc:
                rarity, mult = r, m
                break
    tier = [r for r, _, _ in RARITIES].index(rarity)
    name = GEAR_NAMES[slot][tier]
    power = int((15 + u["rank_idx"] * 12 + random.randint(0, 10)) * mult)
    cur = u["equip"].get(slot)
    if cur and cur["power"] >= power:
        add_material(u, "铁矿", 1)
        return f"{rarity}·{name}（战力{power}，不如现有{cur['name']}，已分解为铁矿×1）"
    u["equip"][slot] = {"name": name, "rarity": rarity, "power": power}
    return f"{rarity}·{name}（{slot}，战力+{power}，已装备）"


# ------------------------------------------------------------------ 训练/晋升/转职
def cmd_training(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg in ("结算", "领取", "收", "settle"):
        if not u["idle"]:
            raise Refuse("你没在挂机。/训练 开始 或 /训练 冥想 开始挂机（耗2行动力），"
                         "之后随时 /训练 结算。")
        kind, since = u["idle"]["kind"], u["idle"]["since"]
        hours = min(IDLE_CAP_HOURS, max(0.0, (time.time() - since) / 3600))
        u["idle"] = None
        meal = u["buffs"]["料理"]
        if meal:
            u["buffs"]["料理"] = False
        exp = int(hours * (3 + u["rank_idx"] * 2) * (1.3 if meal else 1))
        coins_base = int(hours * 2)
        mat = "铁矿" if kind == "训练" else "魔晶"
        mat_n = int(hours // 6)
        coins, note = reward_coins(ctx, u, coins_base) if coins_base else (0, "")
        add_material(u, mat, mat_n)
        notes = gain_exp(u, exp)
        add_score(u, 10)
        return (f"💤 {kind}挂机结算：挂了 {hours:.1f} 小时（封顶{IDLE_CAP_HOURS}h），"
                f"+{exp}经验" + (f"、+{coins}金币{note}" if coins else "")
                + (f"、{mat}×{mat_n}" if mat_n else "")
                + ("（料理生效）" if meal else "")
                + ("\n" + " ".join(notes) if notes else "")
                + f"\n再挂：/训练 开始（耗{AP_COST['training']}行动力）。")
    if arg in ("开始", "训练", "冥想", "挂机") or arg.startswith(("开始", "冥想")):
        kind = "冥想" if "冥想" in arg else "训练"
        if u["idle"] and not rb(ctx):
            hrs = min(IDLE_CAP_HOURS, (time.time() - u["idle"]["since"]) / 3600)
            raise Refuse(f"你已经在{u['idle']['kind']}挂机了（{hrs:.1f}小时），"
                         f"先 /训练 结算 再重新开始。")
        spend_ap(ctx, u, "training")
        u["idle"] = {"kind": kind, "since": time.time()}
        return (f"💤 {u['name']} 开始{kind}挂机（耗{AP_COST['training']}行动力，"
                f"{ap_note(ctx,u)}）。离线也算，封顶{IDLE_CAP_HOURS}小时，"
                f"回来 /训练 结算 一键领经验"
                f"{'和铁矿' if kind=='训练' else '和魔晶'}。")
    if u["idle"]:
        hrs = min(IDLE_CAP_HOURS, (time.time() - u["idle"]["since"]) / 3600)
        return (f"💤 正在{u['idle']['kind']}挂机，已挂 {hrs:.1f}/{IDLE_CAP_HOURS} 小时。"
                f"/训练 结算 领收益。")
    return ("💤 训练/冥想挂机：/训练 开始（偏铁矿）或 /训练 冥想（偏魔晶），"
            f"开始耗{AP_COST['training']}行动力，离线收益封顶{IDLE_CAP_HOURS}小时，"
            "/训练 结算 一键领。")


def total_exp(u):
    """累计经验近似：当前等级经验 + 已升级消耗 + 晋升门槛基线。
    为简单可查，晋升判定用 level 与 exp 折算的累计值并存 exp_total。"""
    return u.get("exp_total", 0)


def cmd_promotion(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if u["rank_idx"] >= len(RANKS) - 1:
        return f"🏆 {u['name']} 已是 S 级冒险者，晋升到头了。可以考虑 /转生。"
    need = RANK_EXP[u["rank_idx"] + 1]
    have = u.get("exp_total", 0)
    if arg not in ("试炼", "挑战", "晋升", "开始"):
        return (f"🎖️ 晋升试炼：当前 {RANKS[u['rank_idx']]} 级 → "
                f"{RANKS[u['rank_idx']+1]} 级需要累计经验 {need}，你有 {have}"
                f"（{'已够' if have>=need else f'还差{need-have}，做委托/挂机攒'}）。"
                f"够了就 /晋升 试炼（耗{AP_COST['promotion']}行动力，战力越高越稳，"
                f"药水 buff 也有效）。")
    if have < need and not rb(ctx):
        raise Refuse(f"累计经验还不够：要 {need}，你有 {have}。先做委托/挂机攒经验。")
    spend_ap(ctx, u, "promotion")
    req = 120 + u["rank_idx"] * 110
    chance = 0.5 + (power_of(u) - req) / max(300, req * 2)
    if u["buffs"]["药水"]:
        chance += 0.15
        u["buffs"]["药水"] = False
    chance = max(0.2, min(0.97, chance))
    if power_of(u) >= req * 1.2:
        chance = 1.0
    if random.random() > chance:
        notes = gain_exp(u, 10)
        return (f"💥 晋升试炼没过（成功率约{chance:.0%}），考官让你回去再练练，"
                f"给了 10 经验安慰。" + (" ".join(notes) if notes else "")
                + f"{ap_note(ctx,u)}。")
    u["rank_idx"] += 1
    add_score(u, 50)
    coins, note = reward_coins(ctx, u, 50 + u["rank_idx"] * 30)
    return (f"🎉 晋升成功！{u['name']} 现在是 {RANKS[u['rank_idx']]} 级冒险者，"
            f"奖励 {coins}金币{note}。技能树：{'、'.join(skills_of(u)) or '先 /转职 解锁'}。"
            f"{ap_note(ctx,u)}。")


def cmd_job(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    target = next((c for c in CLASSES if c in arg), None)
    if not target:
        lines = [f"🧭 职业：当前 {u['class'] or '未转职'}。四选一（首次免费，"
                 f"之后换职业 200金币）："]
        for c, info in CLASSES.items():
            lines.append(f"{info['icon']} {c}（主{info['stat']}）技能树："
                         f"{' → '.join(info['skills'])}（C级解锁二阶、A级三阶）")
        lines.append("转职：/转职 剑士")
        return "\n".join(lines)
    if u["class"] == target:
        raise Refuse(f"你已经是{target}了。")
    if u["class"] and not rb(ctx):
        pay(ctx, u["name"], uid_of(ctx), -200)
    u["class"] = target
    return (f"{CLASSES[target]['icon']} 转职成功，{u['name']} 现在是{target}！"
            f"已解锁技能「{CLASSES[target]['skills'][0]}」，战力 {power_of(u)}。")


# ------------------------------------------------------------------ 装备/制作/转生
def cmd_equipment(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg.startswith("锻造"):
        spend_ap(ctx, u, "forge")
        pay(ctx, u["name"], uid_of(ctx), -80)
        got = grant_gear(u)
        return f"🔨 锻造完成（80金币）：{got}。当前战力 {power_of(u)}，{ap_note(ctx,u)}。"
    if arg.startswith("强化"):
        slot = next((x for x in SLOTS if x in arg), None)
        if not slot or slot not in u["equip"]:
            raise Refuse("用法：/装备 强化 武器（要有这件装备，耗50金币+铁矿×1+1行动力）。")
        if u["materials"].get("铁矿", 0) < 1 and not rb(ctx):
            raise Refuse("铁矿不够（要1个）。做委托、训练挂机、分解装备都能拿到。")
        spend_ap(ctx, u, "enhance")
        pay(ctx, u["name"], uid_of(ctx), -50)
        if u["materials"].get("铁矿", 0) >= 1:
            u["materials"]["铁矿"] -= 1
        gain = random.randint(3, 8)
        u["equip"][slot]["power"] += gain
        return (f"🔨 {u['equip'][slot]['name']} 强化成功，战力+{gain}"
                f"（现 {u['equip'][slot]['power']}），总战力 {power_of(u)}。{ap_note(ctx,u)}。")
    lines = [f"🎒 {u['name']} 的装备（总战力 {power_of(u)}）："]
    for slot in SLOTS:
        g = u["equip"].get(slot)
        lines.append(f"{slot}：{g['rarity']}·{g['name']}（+{g['power']}）" if g
                     else f"{slot}：空")
    mats = "、".join(f"{k}×{v}" for k, v in sorted(u["materials"].items()) if v) or "无"
    lines.append(f"材料：{mats}｜药水×{u['items']['药水']} 料理×{u['items']['料理']}"
                 f"（buff：{'药水 ' if u['buffs']['药水'] else ''}"
                 f"{'料理' if u['buffs']['料理'] else ''}"
                 f"{'无' if not any(u['buffs'].values()) else ''}）")
    lines.append(f"/装备 锻造（80金币+{AP_COST['forge']}行动力，随机部位/稀有度，"
                 f"神器小概率）｜/装备 强化 武器（50金币+铁矿）｜/制作 药水/料理")
    return "\n".join(lines)


def cmd_crafting(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg in ("用药水", "喝药水"):
        if u["items"]["药水"] < 1 and not rb(ctx):
            raise Refuse("没有药水。/制作 药水（药草×2），菜园种药草或委托掉落。")
        if u["items"]["药水"] >= 1:
            u["items"]["药水"] -= 1
        u["buffs"]["药水"] = True
        return "🧪 喝下药水，下一次委托/试炼/魔王出刀更稳更疼。"
    if arg in ("吃料理", "用料理"):
        if u["items"]["料理"] < 1 and not rb(ctx):
            raise Refuse("没有料理。/制作 料理（小麦×1+番茄×1），菜园种。")
        if u["items"]["料理"] >= 1:
            u["items"]["料理"] -= 1
        u["buffs"]["料理"] = True
        return "🍲 吃了料理，下一次委托/挂机结算经验+30%。"
    target = next((r for r in RECIPES if r in arg), None)
    if not target:
        lines = ["🍳 制作（耗1行动力，食材来自菜园/委托）："]
        for r, info in RECIPES.items():
            need = "+".join(f"{k}×{v}" for k, v in info["need"].items())
            lines.append(f"{r}：{need}，{info['desc']}。你有 {u['items'][r]} 个。")
        lines.append("/制作 药水｜/制作 料理｜/制作 用药水｜/制作 吃料理")
        return "\n".join(lines)
    need = RECIPES[target]["need"]
    lack = [f"{k}差{v-u['materials'].get(k,0)}" for k, v in need.items()
            if u["materials"].get(k, 0) < v]
    if lack and not rb(ctx):
        raise Refuse(f"食材不够：{'、'.join(lack)}。/菜园 种菜 或做委托攒。")
    spend_ap(ctx, u, "craft")
    for k, v in need.items():
        u["materials"][k] = max(0, u["materials"].get(k, 0) - v)
    u["items"][target] += 1
    return (f"🍳 做出{target}×1（现有{u['items'][target]}个），{ap_note(ctx,u)}。"
            f"用：/制作 {'用药水' if target=='药水' else '吃料理'}。")


def cmd_prestige(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg != "确认":
        return (f"♻️ 转生 prestige：要求 B 级以上。转生后等级/经验/冒险者等级/职业重置，"
                f"装备战力减半；亲和、使魔、菜园、材料保留，永久全属性+10%、"
                f"委托金币+5%（可叠加）。你现在 {RANKS[u['rank_idx']]} 级、"
                f"已转生 {u['prestige']} 次。想好了：/转生 确认")
    if u["rank_idx"] < 4 and not rb(ctx):
        raise Refuse(f"转生要 B 级以上，你现在 {RANKS[u['rank_idx']]} 级，先晋升。")
    u["prestige"] += 1
    u["rank_idx"], u["level"], u["exp"], u["exp_total"] = 0, 1, 0, 0
    u["class"] = None
    for g in u["equip"].values():
        g["power"] = max(1, g["power"] // 2)
    add_score(u, 50)
    return (f"♻️ 转生成功！{u['name']} 第 {u['prestige']} 次转生，回到 F 级 Lv1，"
            f"但永久加成已生效（全属性+{u['prestige']*10}%）。"
            f"重新 /转职，亲和还是{ELEM_ICON[u['affinity']]}{u['affinity']}。")


# ------------------------------------------------------------------ 魔王周常
def boss_of(s, ctx):
    gk = group_of(ctx)
    g = s["groups"].setdefault(gk, {})
    wk = week_key()
    boss = g.get("demon")
    if not boss or boss.get("week") != wk:
        if boss and not boss.get("settled") and boss.get("participants"):
            g.setdefault("demon_pending", []).append(boss)
        rng = seeded_rng("boss", gk, wk)
        boss = {"week": wk, "name": rng.choice(BOSS_NAMES),
                "element": rng.choice(ELEMENTS), "hp": 5000, "max_hp": 5000,
                "participants": {}, "settled": False}
        g["demon"] = boss
    return gk, g, boss


def settle_boss(ctx, s, boss, killed):
    """按伤害占比发奖；金币失败抛 Refuse 整单回滚，可 /魔王 结算 重试。"""
    parts = boss["participants"]
    if not parts:
        boss["settled"] = True
        return "没人参战，不发奖。"
    total_dmg = sum(p["damage"] for p in parts.values()) or 1
    # 单人分奖权重封顶总伤害30%(伤害记录不封顶, 只封顶分奖; 2026-12-18审计待定)
    capped = {uid: min(p["damage"], total_dmg * 0.3) for uid, p in parts.items()}
    capped_total = sum(capped.values()) or 1
    pool = 800 if killed else 300
    lines = []
    for uid, p in sorted(parts.items(), key=lambda kv: -kv[1]["damage"]):
        share = capped[uid] / capped_total
        coins = min(300, max(10, int(pool * share)))
        # 参战者各自走周递减（档案在则记，rule_break 只对调用者生效）
        pu = s["users"].get(uid)
        if pu is not None:
            if pu.get("weekly", {}).get("week") != week_key():
                pu["weekly"] = {"week": week_key(), "score": 0, "coins": 0}
            if pu["weekly"]["coins"] >= WEEK_COIN_HALF:
                coins = max(1, coins // 4)
            elif pu["weekly"]["coins"] >= WEEK_COIN_FULL:
                coins = max(1, coins // 2)
            pu["weekly"]["coins"] += coins
            gain_exp(pu, 80 if killed else 30)
            add_material(pu, "魔晶", 2 if killed else 1)
            if killed and random.random() < 0.15:
                lines.append(f"🎁 {p['name']} 摸到神器：{grant_gear(pu, '神器')}")
        pay(ctx, p["name"], uid, coins)
        lines.append(f"{p['name']} 伤害{p['damage']}（{share:.0%}）+{coins}金币")
    boss["settled"] = True
    return "；".join(lines)


def cmd_demon(ctx, arg, s):
    u, _ = user_of(s, ctx)
    gk, g, boss = boss_of(s, ctx)
    arg = (arg or "").strip()
    if ctx.get("group_kind") == "c2c" and arg in ("报名", "出刀", "打"):
        raise Refuse("魔王讨伐是群里组团打的，去群里 /魔王 报名。")
    if arg == "结算":
        pending = [b for b in g.get("demon_pending", []) if not b.get("settled")]
        if boss["hp"] <= 0 and not boss["settled"]:
            pending.append(boss)
        if not pending:
            raise Refuse("没有待结算的魔王。打死会自动结算，上周没打死也会在这里补发参与奖。")
        out = []
        for b in pending:
            out.append(f"{b['name']}（{b['week']}周）："
                       + settle_boss(ctx, s, b, killed=b["hp"] <= 0))
        g["demon_pending"] = [b for b in g.get("demon_pending", []) if not b.get("settled")]
        return "🏆 魔王结算完成：\n" + "\n".join(out)
    if arg == "报名":
        uid = uid_of(ctx)
        if uid in boss["participants"]:
            return f"✅ 你已经报名本周讨伐了，/魔王 出刀（耗{AP_COST['demon_hit']}行动力，每天1刀）。"
        boss["participants"][uid] = {"name": u["name"], "damage": 0, "hits": 0}
        return (f"✅ {u['name']} 报名讨伐{boss['name']}（{ELEM_ICON[boss['element']]}"
                f"{boss['element']}属性，HP {boss['hp']}/{boss['max_hp']}）。"
                f"/魔王 出刀 打一刀。")
    if arg in ("出刀", "打", "攻击"):
        if boss["hp"] <= 0:
            raise Refuse(f"{boss['name']} 本周已经被打死了，下周一刷新新魔王。")
        if u["daily"]["demon_hits"] >= 1 and not rb(ctx):
            raise Refuse("你今天已经出过刀了，明天再来（每天1刀，行动力也要省着用）。")
        spend_ap(ctx, u, "demon_hit")
        uid = uid_of(ctx)
        part = boss["participants"].setdefault(
            uid, {"name": u["name"], "damage": 0, "hits": 0})
        part["name"] = u["name"]
        dmg = int(power_of(u) * random.uniform(0.8, 1.4))
        if u["affinity"] == boss["element"]:
            dmg = int(dmg * 1.2)
        if u["buffs"]["药水"]:
            dmg = int(dmg * 1.15)
            u["buffs"]["药水"] = False
        dmg = max(1, dmg)
        boss["hp"] = max(0, boss["hp"] - dmg)
        part["damage"] += dmg
        part["hits"] += 1
        u["daily"]["demon_hits"] += 1
        u["stats"]["demon_hits"] += 1
        add_score(u, 20)
        text = (f"⚔️ {u['name']} 对{boss['name']} 打出 {dmg} 伤害"
                + ("（同属性克制+20%）" if u["affinity"] == boss["element"] else "")
                + f"，魔王 HP {boss['hp']}/{boss['max_hp']}，{ap_note(ctx,u)}。")
        if boss["hp"] <= 0:
            text += "\n🏆 魔王被讨伐了！结算：\n" + settle_boss(ctx, s, boss, killed=True)
        return text
    parts = sorted(boss["participants"].values(), key=lambda p: -p["damage"])
    lines = [f"👹 本周魔王：{boss['name']}（{ELEM_ICON[boss['element']]}{boss['element']}，"
             f"HP {boss['hp']}/{boss['max_hp']}，周一刷新）",
             f"已报名 {len(parts)} 人" + (
                 "，输出榜：" + "、".join(f"{p['name']}{p['damage']}" for p in parts[:5])
                 if parts else "，还没人报名。"),
             f"/魔王 报名（免费）｜/魔王 出刀（耗{AP_COST['demon_hit']}行动力，每天1刀）"
             f"｜打死按伤害占比分800金币（单人分奖权重封顶总伤害30%、到手封顶300）+经验+魔晶，没打死下周结算参与奖。"]
    return "\n".join(lines)


# ------------------------------------------------------------------ 使魔
def cmd_familiar(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg.startswith("契约"):
        spend_ap(ctx, u, "contract")
        cost = 0 if not u["familiars"] else 150
        if cost:
            pay(ctx, u["name"], uid_of(ctx), -cost)
        species, elem, _w, nature = random.choices(
            FAMILIARS, weights=[f[2] for f in FAMILIARS])[0]
        fam = {"species": species, "element": elem, "nature": nature,
               "level": 1, "affinity": 0}
        u["familiars"].append(fam)
        u["familiar_active"] = len(u["familiars"]) - 1
        if species not in u["dex"]:
            u["dex"].append(species)
        u["stats"]["contracts"] += 1
        add_score(u, 10)
        return (f"🐾 契约成功！{ELEM_ICON[elem]}{species}（{nature}）成了你的使魔，"
                f"委托奖励/伤害加成+{familiar_bonus(u)}%，喂食升级加成更高。"
                f"{'首次契约免费。' if not cost else f'花了{cost}金币。'}{ap_note(ctx,u)}。")
    if arg.startswith("喂食") or arg.startswith("喂"):
        fam = familiar_of(u)
        if not fam:
            raise Refuse("还没有使魔，先 /使魔 契约。")
        food = next((f for f in ("料理", "番茄", "小麦", "魔力果", "药草")
                     if (u["items"].get(f, 0) if f == "料理"
                         else u["materials"].get(f, 0)) > 0), None)
        if not food and not rb(ctx):
            raise Refuse("没吃的喂。菜园种点番茄/小麦，或 /制作 料理 再喂。")
        spend_ap(ctx, u, "feed")
        if food == "料理":
            u["items"]["料理"] -= 1
            gain = 30
        elif food:
            u["materials"][food] -= 1
            gain = 20 if food == "魔力果" else 12
        else:
            food, gain = "空气（规则打破）", 12
        fam["affinity"] += gain
        new_level = min(10, 1 + fam["affinity"] // 50)
        leveled = new_level > fam["level"]
        fam["level"] = new_level
        return (f"🍽️ 喂了{fam['species']}一个{food}，亲密度+{gain}（{fam['affinity']}）"
                + (f"，升到 Lv{fam['level']}，委托加成+{familiar_bonus(u)}%！" if leveled
                   else f"，Lv{fam['level']}，委托加成+{familiar_bonus(u)}%。")
                + f"{ap_note(ctx,u)}。")
    if arg in ("互动", "摸摸", "摸", "玩"):
        fam = familiar_of(u)
        if not fam:
            raise Refuse("还没有使魔，先 /使魔 契约。")
        if u["daily"]["interacted"] and not rb(ctx):
            return f"🐾 {fam['species']} 今天已经被摸够了，翻个身睡了。明天再互动（免费）。"
        u["daily"]["interacted"] = True
        fam["affinity"] += 5
        fam["level"] = min(10, 1 + fam["affinity"] // 50)
        return (f"🐾 你摸了摸{fam['species']}（{fam['nature']}），亲密度+5"
                f"（{fam['affinity']}，Lv{fam['level']}）。互动不耗行动力。")
    if arg in ("图鉴", "收集"):
        lines = [f"📖 使魔图鉴 {len(u['dex'])}/{len(FAMILIARS)}："]
        for species, elem, _w, nature in FAMILIARS:
            lines.append(f"{'✅' if species in u['dex'] else '⬜'} "
                         f"{ELEM_ICON[elem]}{species}（{nature}）")
        return "\n".join(lines)
    if arg.startswith("切换"):
        target = arg[2:].strip()
        for i, fam in enumerate(u["familiars"]):
            if target and target in fam["species"]:
                u["familiar_active"] = i
                return f"🐾 已切换出战使魔：{fam['species']} Lv{fam['level']}，加成+{familiar_bonus(u)}%。"
        raise Refuse("用法：/使魔 切换 火狐（写已有使魔的名字）。")
    fam = familiar_of(u)
    if not fam:
        return (f"🐾 还没有使魔。/使魔 契约（耗{AP_COST['contract']}行动力，首次免费）"
                f"随机契约一只，带委托加成；/使魔 图鉴 看收集。")
    others = "、".join(f"{f['species']}Lv{f['level']}" for f in u["familiars"])
    return (f"🐾 出战使魔：{ELEM_ICON[fam['element']]}{fam['species']} Lv{fam['level']}"
            f"（{fam['nature']}，亲密度{fam['affinity']}，委托加成+{familiar_bonus(u)}%）\n"
            f"全部使魔：{others}｜图鉴 {len(u['dex'])}/{len(FAMILIARS)}\n"
            f"/使魔 喂食（耗{AP_COST['feed']}行动力+食材）｜/使魔 互动（免费）"
            f"｜/使魔 契约（再契约150金币）｜/使魔 切换 名字")


# ------------------------------------------------------------------ 菜园
def plot_status(plot):
    if not plot:
        return "空地"
    crop = CROPS[plot["crop"]]
    ready_at = plot["planted_at"] + crop["hours"] * 3600 - (3600 if plot.get("watered") else 0)
    left = ready_at - time.time()
    if left <= 0:
        return f"{crop['icon']}{plot['crop']}✅可收"
    return f"{crop['icon']}{plot['crop']}还需{left/3600:.1f}h"


def cmd_garden(ctx, arg, s):
    u, _ = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg.startswith(("种", "播种")):
        crop = next((c for c in CROPS if c in arg), None)
        if not crop:
            raise Refuse("种什么？/菜园 种 药草（可选："
                         + "、".join(f"{c}{v['hours']}h" for c, v in CROPS.items()) + "）")
        m = re.search(r"([1-6])\s*号?", arg)
        idx = (int(m.group(1)) - 1) if m else next(
            (i for i, p in enumerate(u["garden"]) if not p), None)
        if idx is None:
            raise Refuse("6块地都种满了，先 /菜园 收菜。")
        if u["garden"][idx]:
            raise Refuse(f"{idx+1}号地已经种了{u['garden'][idx]['crop']}，换块空地。")
        spend_ap(ctx, u, "plant")
        pay(ctx, u["name"], uid_of(ctx), -CROPS[crop]["seed"])
        u["garden"][idx] = {"crop": crop, "planted_at": time.time(), "watered": False}
        return (f"🌱 {idx+1}号地种下{crop}（种子{CROPS[crop]['seed']}金币，"
                f"{CROPS[crop]['hours']}小时成熟，浇水-1h），{ap_note(ctx,u)}。")
    if arg in ("收菜", "收获", "收", "一键收菜", "収穫", "收穫", "harvest"):
        mature = []
        for i, plot in enumerate(u["garden"]):
            if plot and "可收" in plot_status(plot):
                mature.append(i)
        if not mature and not rb(ctx):
            growing = [plot_status(p) for p in u["garden"] if p]
            raise Refuse("还没有能收的菜。" + ("地里：" + "、".join(growing)
                         if growing else "先 /菜园 种 药草。"))
        if not mature:  # rule_break: 没成熟也强收已种的
            mature = [i for i, p in enumerate(u["garden"]) if p]
            if not mature:
                raise Refuse("地里啥也没有，先 /菜园 种 药草。")
        spend_ap(ctx, u, "harvest")
        got = {}
        for i in mature:
            crop = u["garden"][i]["crop"]
            n = random.randint(*CROPS[crop]["yield"])
            got[crop] = got.get(crop, 0) + n
            add_material(u, crop, n)
            u["garden"][i] = None
        u["daily"]["harvested"] = True
        u["stats"]["harvests"] += 1
        add_score(u, 10)
        return (f"🧺 收菜完成：" + "、".join(f"{k}×{v}" for k, v in got.items())
                + f"。食材可 /制作 药水/料理 或喂使魔。{ap_note(ctx,u)}，"
                f"每日核心 {daily_core_line(u)}。")
    if arg.startswith("浇水"):
        watered = 0
        for plot in u["garden"]:
            if plot and not plot.get("watered") and "可收" not in plot_status(plot):
                plot["watered"] = True
                watered += 1
        if not watered:
            return "💧 没有需要浇水的地（每块地浇一次-1小时，免费）。"
        return f"💧 浇了{watered}块地，各提前1小时成熟。浇水不耗行动力。"
    lines = [f"🌻 {u['name']} 的公会菜园（6块地，种/收各耗1行动力，收菜一次收全部成熟的）："]
    for i, plot in enumerate(u["garden"], 1):
        lines.append(f"{i}号地：{plot_status(plot)}")
    lines.append("作物：" + "、".join(
        f"{v['icon']}{k}({v['hours']}h,种子{v['seed']}金币)" for k, v in CROPS.items()))
    lines.append("/菜园 种 药草｜/菜园 浇水（免费-1h）｜/菜园 收菜"
                 "（一天收1~2次正好，食材喂药水/料理/使魔）")
    return "\n".join(lines)


# ------------------------------------------------------------------ 行动力/每日/周榜
def cmd_ap(ctx, arg, s):
    u, _ = user_of(s, ctx)
    if (arg or "").strip() in ("周榜", "排行", "榜"):
        return weekly_rank_text(s, ctx)
    return (f"⚡ {u['name']} 今日行动力 {ap_left(u)}/{AP_MAX}"
            f"（已用{u['daily']['ap_used']}"
            + ("，规则打破不限" if rb(ctx) else "") + "）\n"
            f"耗点：委托{AP_COST['quest']}｜训练/晋升/魔王出刀/契约2｜"
            f"种菜/收菜/喂食/锻造/制作1\n"
            f"不耗：查看、互动、浇水、报名、转职、转生、结算挂机、纯娱乐功能\n"
            f"每日核心：{daily_core_line(u)}")


def weekly_rank_text(s, ctx):
    wk = week_key()
    rows = [(u["name"], u["weekly"]["score"], u["weekly"]["coins"])
            for u in s["users"].values()
            if u.get("weekly", {}).get("week") == wk and u["weekly"]["score"] > 0]
    rows.sort(key=lambda r: -r[1])
    if not rows:
        return "🏆 本周异世界周榜还没人上榜，做委托/收菜/打魔王攒积分吧（周一重置）。"
    lines = [f"🏆 异世界周榜（{wk}周，周一重置）："]
    for i, (name, score, coins) in enumerate(rows[:10], 1):
        lines.append(f"{i}. {name} {score}分（本周本模块金币{coins}）")
    return "\n".join(lines)


def daily_status_obj(ctx, u):
    d = u["daily"]
    idle_ready = bool(u["idle"]) and (time.time() - u["idle"]["since"]) >= 3600
    return {
        "date": d["date"], "ap_left": ap_left(u), "ap_max": AP_MAX,
        "signin": bool(d["signin"]), "quests_done": len(d["quests_done"]),
        "quests_total": 3, "harvested": bool(d["harvested"]),
        "core_done": int(bool(d["signin"])) + int(len(d["quests_done"]) >= 1)
                     + int(bool(d["harvested"])),
        "idle": u["idle"]["kind"] if u["idle"] else None,
        "idle_ready": idle_ready,
    }



def bidi_close(name):
    """昵称含未闭合方向隔离符时补 PDI 闭合, 保留其显示效果(如 喵~)且不卷入后续文本。"""
    opens=sum(name.count(c) for c in "\u2066\u2067\u2068")
    closes=name.count("\u2069")
    return name+"\u2069"*max(0,opens-closes)

def cmd_daily_status(ctx, arg, s):
    u, _ = user_of(s, ctx)
    st = daily_status_obj(ctx, u)
    text = (f"📋 每日核心（{bidi_close(u['name'])}）：签到{'✅' if st['signin'] else '⬜(/签到)'}｜"
            f"委托{st['quests_done']}/3{'✅' if st['quests_done']>=1 else '(/委托，做1个算完成)'}｜"
            f"收菜{'✅' if st['harvested'] else '⬜(/菜园 收菜)'}\n"
            f"⚡ 行动力 {st['ap_left']}/{AP_MAX}"
            + (f"｜💤 {st['idle']}挂机中，/训练 结算" if st["idle"] else "")
            + f"\n三件事做完今天就算齐活，剩下的行动力自由支配。")
    return {"text": text, "daily": st}


def cmd_daily_mark(ctx, arg, s):
    """供协调者合并：/签到 成功后调用 daily_mark --arg 签到，同步每日核心。"""
    u, _ = user_of(s, ctx)
    what = (arg or "").strip()
    if what in ("签到", "signin", "sign"):
        u["daily"]["signin"] = True
        return {"text": f"📋 已记录今日签到。每日核心：{daily_core_line(u)}",
                "daily": daily_status_obj(ctx, u)}
    raise Refuse("用法：daily_mark --arg 签到（签到成功后由桥调用同步每日核心）。")


def cmd_adventurer(ctx, arg, s):
    u, created = user_of(s, ctx)
    arg = (arg or "").strip()
    if arg in ("周榜", "排行"):
        return weekly_rank_text(s, ctx)
    if arg in ("背包", "材料", "物品"):
        return cmd_equipment(ctx, "", s)
    if arg in ("结算", "挂机结算"):
        return cmd_training(ctx, "结算", s)
    return profile_text(ctx, u, created)


def cmd_spend_ap(ctx, arg, s):
    """共享行动力池CLI: arg='<点数> <用途>' -> {ok,text,ap_left} 供其他模块调用。"""
    m=re.match(r"\s*(-?\d+)\s*(.*)", arg or "")
    cost=int(m.group(1)) if m else 1
    if not (1 <= cost <= AP_MAX):
        return {"ok":False,"text":f"行动力消耗要在1-{AP_MAX}点之间。","ap_left":ap_left(user_of(s,ctx)[0])}
    u,_=user_of(s,ctx)
    if not rb(ctx) and ap_left(u)<cost:
        return {"ok":False,"text":f"行动力不够了：要{cost}点，今天只剩{ap_left(u)}/{AP_MAX}点，明天再来产出吧。","ap_left":ap_left(u)}
    u["daily"]["ap_used"]+=cost
    return {"ok":True,"text":f"行动力-{cost}，剩{ap_left(u)}/{AP_MAX}。","ap_left":ap_left(u)}

def cmd_refund_ap(ctx, arg, s):
    m=re.match(r"\s*(-?\d+)\s*(.*)", arg or "")
    cost=int(m.group(1)) if m else 0
    u,_=user_of(s,ctx)
    if not (1 <= cost <= AP_MAX):
        return {"ok":False,"text":"行动力退款点数不对。","ap_left":ap_left(u)}
    u["daily"]["ap_used"]=max(0,u["daily"]["ap_used"]-cost)
    return {"ok":True,"text":f"行动力+{cost}，剩{ap_left(u)}/{AP_MAX}。","ap_left":ap_left(u)}

HANDLERS = {
    "adventurer": cmd_adventurer, "quests": cmd_quests,
    "training": cmd_training, "job": cmd_job, "promotion": cmd_promotion,
    "equipment": cmd_equipment, "prestige": cmd_prestige, "demon": cmd_demon,
    "familiar": cmd_familiar, "garden": cmd_garden, "ap": cmd_ap,
    "crafting": cmd_crafting, "daily_status": cmd_daily_status,
    "daily_mark": cmd_daily_mark, "spend_ap": cmd_spend_ap, "refund_ap": cmd_refund_ap,
    "weekly_rank": lambda c, a, s: weekly_rank_text(s, c),
    # 中文 sub 别名（协调者也可直接按 cmd 名映射）
    "冒险者": cmd_adventurer, "委托": cmd_quests, "训练": cmd_training,
    "挂机": cmd_training, "转职": cmd_job, "晋升": cmd_promotion,
    "装备": cmd_equipment, "转生": cmd_prestige, "魔王": cmd_demon,
    "使魔": cmd_familiar, "菜园": cmd_garden, "行动力": cmd_ap,
    "制作": cmd_crafting, "每日": cmd_daily_status, "每日核心": cmd_daily_status,
}


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] not in HANDLERS:
        emit({"ok": False, "error": "未知命令。可用：" + "/".join(
            k for k in HANDLERS if k.isascii())})
    cmd = argv[0]
    ctx, arg = {}, ""
    i = 1
    while i < len(argv):
        if argv[i] == "--ctx" and i + 1 < len(argv):
            try:
                ctx = json.loads(argv[i + 1])
            except json.JSONDecodeError:
                emit({"ok": False, "error": "--ctx 不是合法 JSON。"})
            i += 2
        elif argv[i] == "--arg" and i + 1 < len(argv):
            arg = argv[i + 1]
            i += 2
        else:
            i += 1
    if not isinstance(ctx, dict):
        emit({"ok": False, "error": "--ctx 必须是 JSON 对象。"})
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    lock_f = open(STATE_PATH + ".lock", "a+")
    try:
        os.chmod(STATE_PATH + ".lock", 0o600)
    except OSError:
        pass
    fcntl.flock(lock_f, fcntl.LOCK_EX)
    s = None
    snapshot = None
    try:
        s = load_state()
        snapshot = copy.deepcopy(s)
        # 经验累计：在 gain_exp 前后差分太绕，改为调用前记录、调用后补记
        before = {uid: (u.get("level", 1), u.get("exp", 0))
                  for uid, u in s["users"].items()}
        result = HANDLERS[cmd](ctx, arg, s)
        for uid, u in s["users"].items():
            lvl0, exp0 = before.get(uid, (1, 0))
            gained = (sum(level_exp_need(l) for l in range(lvl0, u.get("level", 1)))
                      + u.get("exp", 0) - exp0)
            if gained > 0:
                u["exp_total"] = u.get("exp_total", 0) + gained
        save_state(s)
    except (Refuse, Fail) as e:
        # 整单回滚：反向金币流水 + 恢复状态快照
        rb_fail = []
        for name, uid, delta in reversed(TX):
            ok, _msg = adjust(ctx, name, uid, -delta)
            if not ok:
                rb_fail.append(f"{name}({delta:+d})")
        if snapshot is not None:
            save_state(snapshot)
        text = str(e)
        if rb_fail:
            text += f"（注意：金币回滚失败：{'、'.join(rb_fail)}，请主人手动核对！）"
        if isinstance(e, Refuse):
            emit({"ok": True, "text": text})
        emit({"ok": False, "error": text})
    if isinstance(result, dict):
        emit({"ok": True, **result})
    emit({"ok": True, "text": result})


if __name__ == "__main__":
    main()
