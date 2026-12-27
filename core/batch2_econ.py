#!/usr/bin/env python3
# QQ 锐喵第二批模块B: 收集博弈 + 经济深化
# CLI: python3 batch2_econ.py <sub> --ctx '<json>' --arg '<参数>'
# ctx: platform,group_key,group_kind,uid,name,rule_break,is_owner,
#      is_admin?(可选),raw_id?,mentions[{uid,name,bot,owner,raw_id}],
#      prev_speakers[{uid,name,bot,owner,raw_id}]
# 输出一行JSON {ok,text,image_path?,action?{type:mute/unmute,...},...}
#   spawn_check 额外 {spawn:bool} 供桥在聊天消息时调用(默认关,每群单独开)
# 状态 data/batch2/econ_state.json (0600+flock+原子写)
# 金币一律 subprocess economy.py adjust; 托管交割失败回滚,回滚失败明说并留 stuck 记录待重试
# 行动力: 调模块A batch2_core.py spend_ap --ctx .. --arg '<点数> <用途>'
#   返回 {ok,text,ap_left}; 文件不存在/调用失败时降级本地每日限次(10点/天),
#   输出 JSON 带 ap_mode=fallback_daily 标记(协调者合并时对齐,不要另建池)
# 产出型奖励(钓鱼卖鱼/收集奖金/抢劫 loot/好感里程碑)走周递减上限;
#   玩家间转移(市场/决斗/红包/转账/彩票奖池)不递减。rule_break 跳过一切上限。
# 自测 env: BATCH2_ECON_STATE_PATH / BATCH2_ECONOMY_PATH / BATCH2_CORE_PATH
#   BATCH2_GALLERY_PATH / BATCH2_NOW(epoch) / BATCH2_RNG_SEED / BATCH2_SPAWN_P
import fcntl, json, os, random, re, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH2_ECON_STATE_PATH") or os.path.join(BASE, "data", "batch2", "econ_state.json")
ECONOMY = os.environ.get("BATCH2_ECONOMY_PATH") or os.path.join(BASE, "core", "economy.py")
CORE = os.environ.get("BATCH2_CORE_PATH") or os.path.join(BASE, "core", "batch2_core.py")
GALLERY = os.environ.get("BATCH2_GALLERY_PATH") or os.path.join(BASE, "data", "gallery")
TZ = ZoneInfo("Asia/Shanghai")

AP_FALLBACK_DAILY = 10          # 降级: 每日行动力点数上限
WEEK_TIER1, WEEK_TIER2, WEEK_HARD = 1000, 2000, 4000  # 周产出递减: 全额/半额/四分之一/封顶
SPAWN_HOURLY_CAP, SPAWN_COOLDOWN, SPAWN_TTL = 3, 600, 180
ROLL_DAILY, ROLL_CLAIM_TTL, ROLL_GRAB_AFTER = 5, 90, 20
DUEL_MIN, DUEL_MAX, DUEL_DAILY = 10, 500, 5
ROB_DAILY, ROB_CAP = 3, 200
HEIST_DAILY, HEIST_CAP, HEIST_WINDOW = 2, 1000, 180
REDPACKET_MAX, REDPACKET_PARTS_MAX = 5000, 50
TRANSFER_MAX, TRANSFER_DAILY_TOTAL = 2000, 5000
LOTTERY_PRICE, LOTTERY_DAILY = 20, 10
MARRY_DAILY = 3
FEE_RATE = 0.05                 # 市场/决斗手续费(金币回收)

SHOP = {
    "萌新徽章": {"price": 100, "kind": "title", "desc": "装饰称号「萌新徽章」"},
    "夜猫子": {"price": 300, "kind": "title", "desc": "装饰称号「夜猫子」"},
    "欧皇": {"price": 500, "kind": "title", "desc": "装饰称号「欧皇」"},
    "群宠": {"price": 800, "kind": "title", "desc": "装饰称号「群宠」"},
    "幸运符": {"price": 150, "kind": "item", "desc": "使用后下一次决斗胜率+10%/钓鱼稀有率提升"},
    "鱼饵": {"price": 50, "kind": "item", "desc": "钓鱼时自动消耗,稀有鱼概率提升"},
    "越狱工具": {"price": 200, "kind": "item", "desc": "越狱时自动消耗,成功率+25%"},
    "护身符": {"price": 100, "kind": "item", "desc": "被抢劫时自动消耗,对方成功率-15%"},
    "红包封面": {"price": 80, "kind": "item", "desc": "装饰:发红包时带专属封面文案"},
    "盲盒": {"price": 200, "kind": "blindbox", "desc": "随机开出道具/称号/金币"},
    "护砖符": {"price": 200, "kind": "item", "desc": "24小时内挡一次偷闷砖/抢闷砖（挡下后失效）"},
}
FISH = [  # (名字, 权重, 售价, 稀有度)
    ("小鲫鱼", 30, 15, "普通"), ("草鱼", 22, 25, "普通"), ("鲤鱼", 16, 40, "普通"),
    ("鲈鱼", 12, 70, "稀有"), ("锦鲤", 7, 150, "稀有"), ("金龙鱼", 4, 300, "史诗"),
    ("河豚", 4, 90, "稀有"), ("破靴子", 3, 1, "垃圾"), ("藏宝图碎片", 1.5, 500, "传说"),
    ("传说之鱼·鲲", 0.5, 1000, "传说"),
]
AFFECTION_LEVELS = [(0, "初识"), (50, "熟悉"), (150, "亲近"), (300, "信赖"), (600, "羁绊"), (1000, "家人")]

class Fail(Exception):
    pass

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)

def now_ts():
    v = os.environ.get("BATCH2_NOW")
    return float(v) if v else time.time()

def now_dt():
    return datetime.fromtimestamp(now_ts(), TZ)

def today():
    return (now_dt() - timedelta(hours=4)).strftime("%Y-%m-%d")  # 游戏日界凌晨4点

def week_key():
    d = now_dt().date()
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"

RNG = random.Random()
def rng(s):
    seed = os.environ.get("BATCH2_RNG_SEED")
    if seed is not None:
        s["rng_counter"] = s.get("rng_counter", 0) + 1
        return random.Random(f"{seed}:{s['rng_counter']}")
    return RNG

# ---------------------------------------------------------------- state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {"groups": {}, "users": {}, "seq": 0, "stamps_activities": {}, "notices": {}}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, json.JSONDecodeError):
        raise Fail("经济深化模块状态文件损坏，暂时用不了，请联系主人处理。")
    if not isinstance(s, dict):
        raise Fail("经济深化模块状态文件格式异常，请联系主人处理。")
    for k, v in (("groups", {}), ("users", {}), ("stamps_activities", {}), ("notices", {})):
        if not isinstance(s.get(k), dict):
            s[k] = v
    s.setdefault("seq", 0)
    return s

def save_state(s):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, STATE_PATH)
    try:
        os.chmod(STATE_PATH, 0o600)
    except OSError:
        pass

def uid_of(ctx):
    return str(ctx.get("uid") or "").strip() or f"name:{ctx.get('name') or '匿名'}"

def name_of(ctx):
    return str(ctx.get("name") or "匿名").strip()[:64] or "匿名"

def rb(ctx):
    return bool(ctx.get("rule_break"))

def _is_ja(ctx):
    """日文判定: menu_lang(回复语言)=ja; 无显式语言时才看 trigger/Discord 默认。"""
    return (ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
            and (ctx.get("trigger_lang") == "ja" or ctx.get("platform") == "dc")))

def _ja_coin_msg(msg):
    """金币系统中文错误/结算失败文案 -> 日文(只给已全译指令用)。"""
    msg = str(msg or "")
    m = re.search(r"金币结算失败：(.+?) ([+-]\d+) 未成功（(.+)），已回滚前面(\d+)笔。(?:回滚也失败：(.+)，请主人手动核对！)?", msg)
    if m:
        out = (f"コイン精算に失敗しました：{m.group(1)} {m.group(2)} が成功せず"
               f"（{_ja_coin_msg(m.group(3))}）、前の{m.group(4)}件はロールバックしました。")
        if m.group(5):
            out += f"ロールバックも失敗しました：{m.group(5)}。管理者に手動確認をお願いしてください！"
        return out
    m = re.search(r"余额不足：你有 (\d+) 金币，需要 (\d+)", msg)
    if m:
        return f"残高不足：所持{m.group(1)}コイン、必要{m.group(2)}コイン。サインインやバイトで貯めてください。"
    if "暂时没响应" in msg or "暂时无法" in msg or "调用失败" in msg or "无有效返回" in msg:
        return "コインシステムが一時的に応答していません。後で再試行してください。"
    if "金币" in msg or "经济系统" in msg:
        return "コインシステムでエラーが発生しました。後で再試行してください。"
    return msg

_JAIL_REASON_JA = {
    "抢劫失败被抓": "強盗に失敗して捕まった",
    "抢劫失败没钱交罚款": "強盗に失敗し、罰金を払えなかった",
    "抢劫被报警抓获": "強盗を通報されて捕まった",
    "团伙劫案失败被抓": "集団強盗に失敗して捕まった",
    "劫狱失败被抓": "脱獄の手助けに失敗して捕まった",
}

def is_admin(ctx):
    caps = ctx.get("caps") or {}
    return bool(ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("admin")
                or ctx.get("role") in ("admin", "owner", "administrator")
                or caps.get("is_admin") or caps.get("admin"))

def group_key(ctx):
    gk = str(ctx.get("group_key") or "").strip()
    return gk or f"{ctx.get('platform') or 'qq'}:private:{uid_of(ctx)}"

def group_of(ctx, s):
    gk = group_key(ctx)
    g = s["groups"].setdefault(gk, {})
    g.setdefault("spawn_enabled", False)
    g.setdefault("spawn_hour", {})
    g.setdefault("spawn_last", 0)
    g.setdefault("spawn_active", None)
    g.setdefault("roll_active", None)
    for k in ("market", "duels", "heists", "redpackets", "proposals", "rob_records"):
        g.setdefault(k, [])
    g.setdefault("lottery", None)
    return gk, g

def user_of(s, uid, name=None, raw_id=None):
    u = s["users"].setdefault(uid, {})
    if name:
        u["name"] = name
    if raw_id:
        u["raw_id"] = raw_id
    u.setdefault("name", name or "群友")
    for k in ("collection", "items", "fish", "daily", "groups"):
        u.setdefault(k, {})
    for k in ("wishlist", "titles", "fish_dex", "stamps", "coupons", "perks"):
        u.setdefault(k, [])
    u.setdefault("affection", 0)
    u.setdefault("week_earn", {})
    u.setdefault("played", False)
    u.setdefault("no_rob", False)
    u.setdefault("jail", None)
    u.setdefault("spouse", None)
    return u

def next_id(s, prefix):
    s["seq"] = s.get("seq", 0) + 1
    return f"{prefix}{s['seq']}"

def notice(s, gk, text):
    s["notices"].setdefault(gk, []).append(text)

# ---------------------------------------------------------------- coins / AP
def _run_json(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"调用失败（{e}）"
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            return json.loads(line), ""
        except json.JSONDecodeError:
            continue
    return None, "无有效返回"

def adjust(name, uid, delta, allow_negative=False, strict_balance=False):
    """economy.py adjust; 返回 (ok, msg, balance|None)"""
    if delta == 0:
        return True, "", None
    cmd = [sys.executable, ECONOMY, "adjust", "--name", str(name or "匿名"), "--delta", str(int(delta))]
    if uid and not str(uid).startswith("name:"):
        cmd += ["--uid", str(uid)]
    if allow_negative:
        cmd.append("--allow-negative")
    if strict_balance:
        # 转账转出按真实余额查, 整活债豁免不放行(2026-12-21)
        cmd.append("--strict-balance")
    o, err = _run_json(cmd)
    if o is None:
        return False, f"金币系统{err}", None
    if o.get("ok"):
        return True, str(o.get("text") or ""), o.get("balance")
    return False, str(o.get("error") or o.get("text") or "金币操作失败（可能余额不足）"), o.get("balance")

def balance_of(name, uid):
    cmd = [sys.executable, ECONOMY, "balance", "--name", str(name or "匿名")]
    if uid and not str(uid).startswith("name:"):
        cmd += ["--uid", str(uid)]
    o, _ = _run_json(cmd)
    if o and o.get("ok") and isinstance(o.get("balance"), int):
        return o["balance"]
    return None

def pay_many(payments, allow_negative_uids=(), strict_uids=()):
    """payments=[(name,uid,delta)]; 逐个 adjust,失败逆序回滚。返回 (ok,msg)"""
    done = []
    for name, uid, delta in payments:
        ok, msg, _ = adjust(name, uid, delta, allow_negative=uid in allow_negative_uids,
                            strict_balance=uid in strict_uids)
        if not ok:
            rb_fail = []
            for n2, u2, d2 in reversed(done):
                ok2, _, _ = adjust(n2, u2, -d2, allow_negative=True)
                if not ok2:
                    rb_fail.append(f"{n2}({d2:+d})")
            note = f"金币结算失败：{name} {delta:+d} 未成功（{msg}），已回滚前面{len(done)}笔。"
            if rb_fail:
                note += f"回滚也失败：{'、'.join(rb_fail)}，请主人手动核对！"
            return False, note
        done.append((name, uid, delta))
    return True, ""

AP_MODE = {"mode": None}  # 本次调用实际走的行动力模式,写进输出 JSON

def spend_ap(s, ctx, points, purpose):
    """返回 (ok,msg,ap_left)。优先 batch2_core spend_ap,缺失/故障降级每日限次。"""
    # rule_break也走core记账(不受上限拦截在core内), 口径一致
    if os.path.exists(CORE):
        o, err = _run_json([sys.executable, CORE, "spend_ap", "--ctx",
                            json.dumps(ctx, ensure_ascii=False),
                            "--arg", f"{points} {purpose}"])
        if o is not None and o.get("ok"):
            AP_MODE["mode"] = "core"
            return True, str(o.get("text") or ""), o.get("ap_left")
        if o is not None and not o.get("ok") and ("ap_left" in o or o.get("text")):
            # 真正的行动力拒绝(带 ap_left/text); 未知命令等接口未对齐的错误不算拒绝
            AP_MODE["mode"] = "core"
            return False, str(o.get("text") or o.get("error") or "行动力不足。"), o.get("ap_left")
        # core 在但 spend_ap 接口未对齐/调用故障: 降级每日限次,不卡死玩法
    AP_MODE["mode"] = "core_error"
    return False, "行动力系统暂时没响应，这次没扣点，稍后再试。", None

def refund_ap(s, ctx, points):
    """退款走core refund_ap, 不再只退本地fallback池。"""
    try:
        _run_json([sys.executable, CORE, "refund_ap", "--ctx",
                   json.dumps(ctx, ensure_ascii=False), "--arg", str(points)])
    except Exception:
        pass

# ---------------------------------------------------------------- limits / diminishing
def daily_count(u, key):
    return u["daily"].get(today(), {}).get(key, 0)

def daily_inc(u, key, n=1):
    d = u["daily"].setdefault(today(), {})
    d[key] = d.get(key, 0) + n
    return d[key]

def limit_hit(ctx, u, key, limit):
    return (not rb(ctx)) and daily_count(u, key) >= limit

def diminished(s, ctx, uid, amount):
    """周产出递减后的实际发放额(只算不记账)。"""
    if rb(ctx) or amount <= 0:
        return amount
    u = user_of(s, uid)
    earned = u["week_earn"].get(week_key(), 0)
    if earned >= WEEK_HARD:
        return 0
    paid, remain, cur = 0, amount, earned
    for cap, rate in ((WEEK_TIER1, 1.0), (WEEK_TIER2, 0.5), (WEEK_HARD, 0.25)):
        if remain <= 0 or cur >= cap:
            continue
        # cap是实发档位: 本档还能实发 cap-cur, 需消耗 gross=(cap-cur)/rate
        seg = min(remain, int((cap - cur) / rate) + 1)
        got = min(cap - cur, int(seg * rate))
        paid += got; remain -= seg; cur += got
    return min(paid, WEEK_HARD - earned)

def record_earn(s, uid, paid):
    if paid > 0:
        u = user_of(s, uid)
        wk = week_key()
        u["week_earn"] = {wk: u["week_earn"].get(wk, 0) + paid}

def mint(s, ctx, uid, name, amount, source):
    """系统产出发放(递减)。返回 (paid, note)。adjust 失败 paid=0。"""
    paid = diminished(s, ctx, uid, amount)
    if paid <= 0:
        return 0, "（本周产出已达上限，这次没发金币）" if amount > 0 else ""
    ok, msg, _ = adjust(name, uid, paid)
    if not ok:
        return 0, f"（金币发放失败：{msg}）"
    record_earn(s, uid, paid)
    note = f"（{source}应得{amount}，本周产出递减实发{paid}）" if paid < amount else ""
    return paid, note

def gain_affection(s, ctx, pts):
    u = user_of(s, uid_of(ctx), name_of(ctx))
    if not rb(ctx):
        pts = min(pts, max(0, 15 - daily_count(u, "aff_gain")))
        if pts <= 0:
            return ""
    daily_inc(u, "aff_gain", pts)
    old = u["affection"]
    u["affection"] = old + pts
    notes = []
    for need, label in AFFECTION_LEVELS:
        if old < need <= u["affection"] and need > 0:
            title = f"好感·{label}"
            if title not in u["titles"]:
                u["titles"].append(title)
            paid, note = mint(s, ctx, uid_of(ctx), name_of(ctx), need // 2, "好感里程碑")
            notes.append(f"💗 好感达到「{label}」，解锁称号「{title}」" + (f"，奖励{paid}金币{note}" if paid else note))
    return "\n".join(notes)

def affection_label(u):
    label = AFFECTION_LEVELS[0][1]
    for need, lab in AFFECTION_LEVELS:
        if u["affection"] >= need:
            label = lab
    return label

# ---------------------------------------------------------------- gallery / collection
_GALLERY_CACHE = None
def gallery_chars():
    global _GALLERY_CACHE
    if _GALLERY_CACHE is not None:
        return _GALLERY_CACHE
    out = {}
    if os.path.isdir(GALLERY):
        for d in sorted(os.listdir(GALLERY)):
            if d in ("涩图", "色图", "美图", "index", "随机图", "二次元") or d.startswith((".", "_")):
                continue  # 通用图池/索引目录不是收集角色
            dd = os.path.join(GALLERY, d)
            if os.path.isdir(dd):
                imgs = [os.path.join(dd, f) for f in sorted(os.listdir(dd))
                        if f.lower().endswith((".jpg", ".png", ".webp"))]
                if imgs:
                    out[d] = imgs
    _GALLERY_CACHE = out
    return out

def resolve_char(text):
    text = (text or "").strip()
    chars = gallery_chars()
    if text in chars:
        return text
    hits = [c for c in chars if text and (text in c or c in text)]
    return hits[0] if len(hits) == 1 else (hits[0] if hits else None)

def char_rarity(char):
    n = len(gallery_chars().get(char, []))
    return ("SSR", 50) if n <= 2 else (("SR", 30) if n <= 4 else ("R", 20))

def pick_char(s):
    chars = gallery_chars()
    if not chars:
        return None, None
    r = rng(s)
    char = r.choice(sorted(chars))
    return char, r.choice(chars[char])

def wishlist_hint(s, gk, char):
    names = [u.get("name", "群友") for u in s["users"].values()
             if char in u.get("wishlist", []) and gk in u.get("groups", {})]
    return f"\n💌 心愿单提醒：{'、'.join(names[:5])}，你心愿的「{char}」出现了！" if names else ""

def add_card(u, char):
    u["collection"][char] = u["collection"].get(char, 0) + 1

def remove_card(u, char):
    if u["collection"].get(char, 0) <= 0:
        return False
    u["collection"][char] -= 1
    if u["collection"][char] <= 0:
        del u["collection"][char]
    return True

# ---------------------------------------------------------------- misc helpers
def mention_target(ctx):
    for m in ctx.get("mentions") or []:
        if not m.get("bot") and str(m.get("uid") or "") != uid_of(ctx):
            return {"uid": str(m.get("uid") or f"name:{m.get('name') or '群友'}"),
                    "name": str(m.get("name") or "群友")[:64],
                    "raw_id": m.get("raw_id"), "owner": bool(m.get("owner"))}
    return None

def parse_int(text, default=None):
    m = re.search(r"-?\d+", text or "")
    return int(m.group(0)) if m else default

def jail_left(u):
    j = u.get("jail")
    if not j:
        return 0
    left = int(j.get("until", 0) - now_ts())
    if left <= 0:
        u["jail"] = None
        return 0
    return left

def jail_block(ctx, s, ja=False):
    """产出/博弈类指令在监狱里不能玩(rule_break 跳过)。返回提示或 None。
    ja=True 只给已全译指令用,默认中文文案不变。"""
    if rb(ctx):
        return None
    u = user_of(s, uid_of(ctx), name_of(ctx))
    left = jail_left(u)
    if left:
        if ja:
            reason = _JAIL_REASON_JA.get(u['jail'].get('reason', ''), '')
            return (f"⛓️ まだ刑務所の中です（{reason}）、残り{left//60}分{left%60}秒。"
                    f"/刑務所 状態 で確認してください。")
        return f"⛓️ 你还在监狱里（{u['jail'].get('reason','')}），还剩{left//60}分{left%60}秒。/监狱 越狱 或 /监狱 保释。"
    return None

def jail_user(s, uid, name, minutes, reason, raw_id=None):
    u = user_of(s, uid, name, raw_id)
    u["jail"] = {"until": now_ts() + minutes * 60, "reason": reason, "since": now_ts()}
    action = None
    rid = raw_id or u.get("raw_id")
    if rid:
        # 只给 action,禁言文案分层由 dispatch 按平台/权限处理
        action = {"type": "mute", "target_raw_id": rid, "target_uid": uid,
                  "target_name": name, "secs": min(minutes * 60, 180)}
    return action

def release_user(s, uid, name):
    u = user_of(s, uid, name)
    u["jail"] = None
    if u.get("raw_id"):
        return {"type": "unmute", "target_raw_id": u["raw_id"], "target_uid": uid,
                "target_name": name, "secs": 0}
    return None

def fmt_left(secs, ja=False):
    secs = max(0, int(secs))
    if secs >= 3600:
        return f"{secs//3600}時間{(secs%3600)//60}分" if ja else f"{secs//3600}小时{(secs%3600)//60}分"
    return f"{secs//60}分{secs%60}秒"

def prune(s):
    cutoff = (now_dt().date() - timedelta(days=14)).strftime("%Y-%m-%d")
    for u in s["users"].values():
        for d in list(u.get("daily", {})):
            if d < cutoff:
                del u["daily"][d]
    for g in s["groups"].values():
        for h in list(g.get("spawn_hour", {})):
            if h < now_dt().strftime("%Y-%m-%d-%H"):
                del g["spawn_hour"][h]
        g["rob_records"] = [r for r in g.get("rob_records", []) if now_ts() - r.get("ts", 0) < 3600]

# ---------------------------------------------------------------- 收集: 刷新抢抓/roll/心愿单/图鉴
COLLECT_HELP = ("🃏 收集玩法：\n"
    "/收集 状态 看刷新开关与图鉴进度\n"
    "/收集 开|关 随机刷新抢抓（默认关，仅主人/管理员可开关，每小时最多3次）\n"
    "/收集 抓 抢抓刷新出现的角色卡（耗1行动力）\n"
    f"/收集 roll 每日{ROLL_DAILY}次抽卡，{ROLL_CLAIM_TTL}秒内 /收集 认领，{ROLL_GRAB_AFTER}秒后别人可 /收集 抢roll\n"
    "/收集 心愿单 加|删 <角色> / /收集 心愿单 列表（出现时提醒）\n"
    "/收集 图鉴 看已收集角色")

def _spawn_announce(s, gk, g):
    a = g["spawn_active"]
    rarity, _ = char_rarity(a["char"])
    return {"ok": True, "spawn": True, "char": a["char"], "image_path": a["image"],
            "text": (f"✨ 野生的「{a['char']}」出现了！（{rarity}）{SPAWN_TTL//60}分钟内 /收集 抓 先到先得！"
                     + wishlist_hint(s, gk, a["char"]))}

def cmd_spawn_check(ctx, arg, s):
    """桥在聊天消息时调用: 返回是否刷新+图。默认关; 每小时上限; 冷却; 概率。"""
    gk, g = group_of(ctx, s)
    if ctx.get("group_kind") == "c2c" or not g["spawn_enabled"]:
        return {"ok": True, "spawn": False}
    a = g.get("spawn_active")
    if a and a.get("expires", 0) > now_ts():
        return {"ok": True, "spawn": False}
    g["spawn_active"] = None
    hour = now_dt().strftime("%Y-%m-%d-%H")
    if g["spawn_hour"].get(hour, 0) >= SPAWN_HOURLY_CAP:
        return {"ok": True, "spawn": False}
    force = "force" in (arg or "") and (ctx.get("is_owner") or rb(ctx))
    if not force:
        if now_ts() - g.get("spawn_last", 0) < SPAWN_COOLDOWN:
            return {"ok": True, "spawn": False}
        p = float(os.environ.get("BATCH2_SPAWN_P", "0.06"))
        if rng(s).random() >= p:
            return {"ok": True, "spawn": False}
    char, img = pick_char(s)
    if not char:
        return {"ok": True, "spawn": False}
    g["spawn_active"] = {"char": char, "image": img, "expires": now_ts() + SPAWN_TTL}
    g["spawn_last"] = now_ts()
    g["spawn_hour"][hour] = g["spawn_hour"].get(hour, 0) + 1
    return _spawn_announce(s, gk, g)

def _claim_card(ctx, s, char, source):
    u = user_of(s, uid_of(ctx), name_of(ctx))
    add_card(u, char)
    rarity, bonus = char_rarity(char)
    paid, note = mint(s, ctx, uid_of(ctx), name_of(ctx), bonus, "收集奖金")
    aff = gain_affection(s, ctx, 1)
    text = f"🎉 {name_of(ctx)} {source}「{char}」（{rarity}）！图鉴 {len(u['collection'])}/{len(gallery_chars())} 种"
    if paid:
        text += f"，奖金+{paid}金币"
    text += note
    if aff:
        text += "\n" + aff
    return text

def cmd_collect(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("", "帮助", "help"):
        return COLLECT_HELP
    if head in ("开", "开启", "on", "关", "关闭", "off"):
        if not is_admin(ctx):
            return "随机刷新开关只能由主人或群管理员操作，普通群友不能开/关。"
        g["spawn_enabled"] = head in ("开", "开启", "on")
        return (f"✨ 本群随机刷新抢抓已{'开启（聊天时随机出现角色卡，每小时最多3次，/收集 抓 抢）' if g['spawn_enabled'] else '关闭'}。")
    if head == "状态":
        a = g.get("spawn_active")
        cur = f"当前有「{a['char']}」可抓，还剩{fmt_left(a['expires']-now_ts())}。" if a and a["expires"] > now_ts() else "当前没有待抓的刷新。"
        roll = g.get("roll_active")
        cur += f"\n当前 roll：「{roll['char']}」（{roll['name']}），还剩{fmt_left(roll['expires']-now_ts())}。" if roll and roll["expires"] > now_ts() else ""
        return (f"🃏 随机刷新：{'开' if g['spawn_enabled'] else '关（默认关，主人/管理员 /收集 开）'}；{cur}\n"
                f"你的图鉴 {len(u['collection'])}/{len(gallery_chars())} 种，共{sum(u['collection'].values())}张；"
                f"今日 roll {daily_count(u,'roll')}/{ROLL_DAILY} 次。")
    if head == "抓":
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        a = g.get("spawn_active")
        if not a or a["expires"] <= now_ts():
            g["spawn_active"] = None
            return "现在没有刷新的角色可抓，等它自己出现吧（刷新需先由主人/管理员 /收集 开）。"
        if rest and resolve_char(rest) != a["char"]:
            return f"现在刷的是「{a['char']}」，不是「{rest}」，/收集 抓 直接抓就行。"
        ok, msg, _ = spend_ap(s, ctx, 1, "抢抓")
        if not ok:
            return msg
        char, img = a["char"], a["image"]
        g["spawn_active"] = None
        return {"ok": True, "text": _claim_card(ctx, s, char, "抢抓到了"), "image_path": img}
    if head in ("roll", "抽卡收集", "抽"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        roll = g.get("roll_active")
        if roll and roll["expires"] > now_ts() and not roll.get("claimed"):
            return f"群里还有一张「{roll['char']}」没认领（{roll['name']} roll 的，还剩{fmt_left(roll['expires']-now_ts())}），等它过期或被抢走再 roll。"
        if limit_hit(ctx, u, "roll", ROLL_DAILY):
            return f"你今天 roll 满{ROLL_DAILY}次了，明天再来。心愿单里的角色刷新时也会提醒你。"
        ok, msg, _ = spend_ap(s, ctx, 1, "roll")
        if not ok:
            return msg
        daily_inc(u, "roll")
        char, img = pick_char(s)
        if not char:
            refund_ap(s, ctx, 1)
            return "图库里还没有角色图，roll 不出来。"
        g["roll_active"] = {"char": char, "image": img, "uid": uid_of(ctx), "name": name_of(ctx),
                            "ts": now_ts(), "expires": now_ts() + ROLL_CLAIM_TTL, "claimed": False}
        rarity, _ = char_rarity(char)
        return {"ok": True, "image_path": img,
                "text": (f"🎲 {name_of(ctx)} roll 到了「{char}」（{rarity}）！{ROLL_CLAIM_TTL}秒内 /收集 认领；"
                         f"{ROLL_GRAB_AFTER}秒后没认领别人可 /收集 抢roll。今日已 roll {daily_count(u,'roll')}/{ROLL_DAILY}。"
                         + wishlist_hint(s, gk, char))}
    if head in ("认领", "抢roll", "抢"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        roll = g.get("roll_active")
        if not roll or roll["expires"] <= now_ts() or roll.get("claimed"):
            g["roll_active"] = None
            return "现在没有可认领的 roll，先 /收集 roll 一张吧。"
        mine = roll["uid"] == uid_of(ctx)
        if head == "认领" and not mine:
            return f"这是 {roll['name']} roll 的「{roll['char']}」，本人先认领；{ROLL_GRAB_AFTER}秒后没认领你可用 /收集 抢roll。"
        if head in ("抢roll", "抢") and not mine and now_ts() - roll["ts"] < ROLL_GRAB_AFTER and not rb(ctx):
            return f"还差{int(ROLL_GRAB_AFTER-(now_ts()-roll['ts']))}秒才能抢roll，先给 {roll['name']} 认领的机会。"
        char, img = roll["char"], roll["image"]
        g["roll_active"] = None
        return {"ok": True, "image_path": img,
                "text": _claim_card(ctx, s, char, "认领了" if mine else f"抢roll 抢到了（原 roll 者 {roll['name']}）")}
    if head == "心愿单":
        sub = rest.split(None, 1)
        act = sub[0] if sub else "列表"
        target = sub[1].strip() if len(sub) > 1 else ""
        if act in ("加", "添加", "add"):
            char = resolve_char(target)
            if not char:
                return f"图库里没有「{target}」，心愿单只能加图库已有的角色。"
            if char in u["wishlist"]:
                return f"「{char}」已经在你的心愿单里了。"
            if len(u["wishlist"]) >= 10 and not rb(ctx):
                return "心愿单最多10个，先删一个再加。"
            u["wishlist"].append(char)
            return f"💌 已把「{char}」加入心愿单，刷新/roll 出现时会提醒你。"
        if act in ("删", "删除", "del", "remove"):
            char = resolve_char(target) or target
            if char not in u["wishlist"]:
                return f"心愿单里没有「{target}」。"
            u["wishlist"].remove(char)
            return f"已把「{char}」移出心愿单。"
        return "💌 你的心愿单：" + ("、".join(u["wishlist"]) if u["wishlist"] else "空的，/收集 心愿单 加 芙宁娜 试试")
    if head in ("图鉴", "我的收集", "收集"):
        if not u["collection"]:
            return "你的图鉴还是空的，/收集 roll 或等刷新 /收集 抓 来收集第一张。"
        items = sorted(u["collection"].items(), key=lambda kv: -kv[1])
        lines = [f"🃏 {name_of(ctx)} 的图鉴 {len(items)}/{len(gallery_chars())} 种，共{sum(u['collection'].values())}张"]
        lines.append("、".join(f"{c}×{n}" if n > 1 else c for c, n in items[:40]))
        if len(items) > 40:
            lines.append(f"…还有{len(items)-40}种")
        return "\n".join(lines)
    return COLLECT_HELP

# ---------------------------------------------------------------- 市场/拍卖(托管交割)
MARKET_HELP = ("🏪 玩家市场（机器人托管交割，防骗；成交收5%手续费）：\n"
    "/市场 列表 看在售\n"
    "/市场 挂单 <角色> <价格> 一口价卖一张收集卡\n"
    "/市场 拍卖 <角色> <起拍价> [分钟] 竞价拍卖（默认30分钟）\n"
    "/市场 买 <编号> 一口价买下\n"
    "/市场 竞价 <编号> <金额> 出价（托管，被超价自动退回）\n"
    "/市场 结算 <编号> 拍卖到期后成交\n"
    "/市场 取消 <编号> 撤回自己的挂单（有人竞价的拍卖不能取消）")
MARKET_HELP_JA = ("🏪 プレイヤーマーケット（ボットが預かって受け渡すので詐欺防止。成約時に手数料5%）：\n"
    "/マーケット リスト 出品中を見る\n"
    "/マーケット 出品 <キャラ> <価格> 収集カード1枚を即決価格で売る\n"
    "/マーケット オークション <キャラ> <開始価格> [分] 競り（デフォルト30分）\n"
    "/マーケット 購入 <番号> 即決価格で買う\n"
    "/マーケット 入札 <番号> <金額> 入札する（預かり金方式、超えられたら自動返金）\n"
    "/マーケット 精算 <番号> オークション終了後に成約させる\n"
    "/マーケット キャンセル <番号> 自分の出品を取り下げる（入札のあるオークションは取り下げ不可）")
# 日文角色名别名(与 dispatch 既有口径一致,只补已核对的)
MARKET_CHAR_JA = {"フリーナ": "芙宁娜"}
_MARKET_CHAR_JA_REV = {v: k for k, v in MARKET_CHAR_JA.items()}
def _char_disp(char, ja=False):
    """市场角色名显示:日文模式下已核对日文名的用日文名,其余保留原名(专名)。"""
    return _MARKET_CHAR_JA_REV.get(char, char) if ja else char

def _listing_text(l, ja=False):
    if ja:
        if l["kind"] == "auction":
            cur = (f"現在価格{l['current_bid']}（{l['high_name']}）" if l.get("high_bidder")
                   else f"開始価格{l['price']}、まだ入札なし")
            return f"[{l['id']}] オークション「{_char_disp(l['char'], ja=True)}」{cur}、出品者{l['seller_name']}、残り{fmt_left(l['expires']-now_ts(), ja=True)}"
        return f"[{l['id']}]「{_char_disp(l['char'], ja=True)}」即決価格{l['price']}コイン、出品者{l['seller_name']}"
    if l["kind"] == "auction":
        cur = f"当前价{l['current_bid']}（{l['high_name']}）" if l.get("high_bidder") else f"起拍{l['price']}，暂无出价"
        return f"[{l['id']}] 拍卖「{l['char']}」{cur}，卖家{l['seller_name']}，还剩{fmt_left(l['expires']-now_ts())}"
    return f"[{l['id']}] 「{l['char']}」一口价{l['price']}金币，卖家{l['seller_name']}"

def _find_listing(g, lid):
    for l in g["market"]:
        if l["id"] == lid:
            return l
    return None

def _settle_auction(ctx, s, gk, g, l, ja=False):
    """拍卖成交/流拍。返回文本; 交割失败保留记录待重试。"""
    seller = user_of(s, l["seller_uid"], l["seller_name"])
    if not l.get("high_bidder"):
        add_card(seller, l["char"])
        g["market"].remove(l)
        if ja:
            return f"🔨 オークション[{l['id']}]「{_char_disp(l['char'], ja=True)}」は入札なしで不成立、カードは出品者 {l['seller_name']} に戻りました。"
        return f"🔨 拍卖[{l['id']}]「{l['char']}」流拍，卡已退回卖家 {l['seller_name']}。"
    fee = int(l["current_bid"] * FEE_RATE)
    ok, msg, _ = adjust(l["seller_name"], l["seller_uid"], l["current_bid"] - fee)
    if not ok:
        l["status"] = "stuck"
        save_state(s)
        if ja:
            return (f"🔨 オークション[{l['id']}]は成約しましたが、出品者への支払いに失敗しました（{_ja_coin_msg(msg)}）。"
                    f"預かりコインは私が持っています。後で /マーケット 精算 {l['id']} で再試行してください。なくなりません。")
        return f"🔨 拍卖[{l['id']}]成交但给卖家打款失败（{msg}），托管金币还在我这，稍后 /市场 结算 {l['id']} 重试，不会丢。"
    winner = user_of(s, l["high_bidder"], l["high_name"])
    add_card(winner, l["char"])
    g["market"].remove(l)
    if ja:
        return (f"🔨 オークション成約：[{l['id']}]「{_char_disp(l['char'], ja=True)}」{l['current_bid']}コイン、{l['high_name']}さんが落札、"
                f"出品者 {l['seller_name']} の受取は{l['current_bid']-fee}（手数料{fee}）。")
    return (f"🔨 拍卖成交：[{l['id']}]「{l['char']}」{l['current_bid']}金币，{l['high_name']} 拍得，"
            f"卖家 {l['seller_name']} 实收{l['current_bid']-fee}（手续费{fee}）。")

def cmd_market(ctx, arg, s):
    ja = _is_ja(ctx)
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else ""
    # 日文子指令归一(直调子模块时也认;dispatch 已映射时无影响)
    head = {"リスト": "列表", "出品": "挂单", "オークション": "拍卖", "購入": "买",
            "入札": "竞价", "精算": "结算", "キャンセル": "取消",
            "ヘルプ": "帮助"}.get(head, head)
    if head in ("", "帮助", "help"):
        return MARKET_HELP_JA if ja else MARKET_HELP
    if head in ("列表", "list"):
        live = [l for l in g["market"] if l.get("status") != "stuck"]
        stuck = [l for l in g["market"] if l.get("status") == "stuck"]
        if ja:
            lines = ["🏪 出品中："] + ([_listing_text(l, ja=True) for l in live]
                    or ["現在出品はありません。/マーケット 出品 <キャラ> <価格> でカードを売れます"])
            if stuck:
                lines.append("精算の再試行待ち：" + "、".join(l["id"] for l in stuck))
            return "\n".join(lines)
        lines = ["🏪 在售：" ] + ([_listing_text(l) for l in live] or ["暂无挂单，/市场 挂单 <角色> <价格> 来卖卡"])
        if stuck:
            lines.append("待重试结算：" + "、".join(l["id"] for l in stuck))
        return "\n".join(lines)
    if head in ("挂单", "拍卖"):
        blocked = jail_block(ctx, s, ja=ja)
        if blocked:
            return blocked
        if len(parts) < 3:
            if ja:
                return (f"使い方：/マーケット {'出品' if head == '挂单' else 'オークション'} <キャラ> "
                        f"<{'価格' if head == '挂单' else '開始価格'}>" + (" [分]" if head == "拍卖" else ""))
            return f"用法：/市场 {head} <角色> <{'价格' if head=='挂单' else '起拍价'}>" + (" [分钟]" if head == "拍卖" else "")
        char = resolve_char(MARKET_CHAR_JA.get(parts[1], parts[1]))
        price = parse_int(parts[2])
        if not char or u["collection"].get(char, 0) <= 0:
            if ja:
                return f"「{parts[1]}」の収集カードを持っていないので売れません。まず /コレクション roll で集めてください。"
            return f"你没有「{parts[1]}」的收集卡，卖不了。先 /收集 roll 收集。"
        if price is None or price < 1 or (price > 100000 and not rb(ctx)):
            return "価格は1-100000コインの範囲にしてください。" if ja else "价格要在1-100000金币之间。"
        if limit_hit(ctx, u, "market_list", 10):
            return "本日の出品が多すぎます（上限10）。明日また出品してください。" if ja else "你今天挂单太多了（上限10），明天再挂。"
        daily_inc(u, "market_list")
        remove_card(u, char)  # 卡进托管
        lid = next_id(s, "M")
        minutes = parse_int(parts[3], 30) if len(parts) > 3 else 30
        minutes = max(1, min(minutes or 30, 1440))
        l = {"id": lid, "kind": "auction" if head == "拍卖" else "fixed", "char": char,
             "price": price, "current_bid": 0, "high_bidder": None, "high_name": None,
             "seller_uid": uid_of(ctx), "seller_name": name_of(ctx),
             "expires": now_ts() + minutes * 60 if head == "拍卖" else now_ts() + 7 * 86400,
             "status": "live"}
        g["market"].append(l)
        save_state(s)  # 托管落盘
        if ja:
            return f"🏪 {'オークション出品' if head == '拍卖' else '出品'}しました：{_listing_text(l, ja=True)}（カードは私が預かっています。成約したら自動で受け渡します）"
        return f"🏪 已{'拍卖' if head=='拍卖' else '挂单'}：{_listing_text(l)}（卡已托管在我这，成交自动交割）"
    if head == "买":
        blocked = jail_block(ctx, s, ja=ja)
        if blocked:
            return blocked
        l = _find_listing(g, parts[1] if len(parts) > 1 else "")
        if not l or l["kind"] != "fixed":
            if ja:
                return "その即決価格の出品が見つかりません。/マーケット リスト で番号を見てください。オークションは /マーケット 入札 です。"
            return "没找到这个一口价挂单，/市场 列表 看编号。拍卖要用 /市场 竞价。"
        if l["seller_uid"] == uid_of(ctx):
            return "自分の出品は買えません。/マーケット キャンセル で取り下げられます。" if ja else "不能买自己的挂单，/市场 取消 可撤回。"
        fee = int(l["price"] * FEE_RATE)
        # 市场买卡等于把金币转给卖家, 按真实余额查, 整活债豁免不放行(2026-12-21)
        ok, msg = pay_many([(name_of(ctx), uid_of(ctx), -l["price"]),
                            (l["seller_name"], l["seller_uid"], l["price"] - fee)],
                           allow_negative_uids=(uid_of(ctx),) if rb(ctx) else (),
                           strict_uids=() if rb(ctx) else (uid_of(ctx),))
        if not ok:
            if ja:
                return f"購入に失敗しました。ロールバック済みで課金されていません：{_ja_coin_msg(msg)}"
            return f"购买失败，已回滚没扣钱：{msg}"
        add_card(u, l["char"])
        g["market"].remove(l)
        if ja:
            return f"🏪 成約：{name_of(ctx)}さんが{l['price']}コインで「{_char_disp(l['char'], ja=True)}」を買いました（出品者 {l['seller_name']} の受取は{l['price']-fee}）。"
        return f"🏪 成交：{name_of(ctx)} 花{l['price']}金币买下「{l['char']}」（卖家 {l['seller_name']} 实收{l['price']-fee}）。"
    if head in ("竞价", "出价"):
        blocked = jail_block(ctx, s, ja=ja)
        if blocked:
            return blocked
        l = _find_listing(g, parts[1] if len(parts) > 1 else "")
        bid = parse_int(parts[2]) if len(parts) > 2 else None
        if not l or l["kind"] != "auction":
            return "そのオークションが見つかりません。/マーケット リスト で番号を見てください。" if ja else "没找到这个拍卖，/市场 列表 看编号。"
        if l["expires"] <= now_ts():
            if ja:
                return f"オークション[{l['id']}]は終了しました。/マーケット 精算 {l['id']} で成約させてください。"
            return f"拍卖[{l['id']}]已到期，/市场 结算 {l['id']} 成交。"
        if l["seller_uid"] == uid_of(ctx):
            return "自分のオークションには入札できません。" if ja else "不能给自己的拍卖出价。"
        floor = max(l["price"], l["current_bid"] + 1)
        if bid is None or bid < floor:
            if ja:
                return f"入札は少なくとも{floor}コイン必要です（現在価格{l['current_bid'] or l['price']}）。"
            return f"出价至少{floor}金币（当前价{l['current_bid'] or l['price']}）。"
        if l.get("high_bidder") == uid_of(ctx):
            return "すでに最高入札者です。自分で価格を吊り上げる必要はありません。" if ja else "你已经是最高出价了，不用自己抬自己。"
        # 竞价托管成交后金币归卖家, 按真实余额查, 整活债豁免不放行(2026-12-21)
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -bid, allow_negative=rb(ctx),
                            strict_balance=not rb(ctx))
        if not ok:
            if ja:
                return f"入札の預かりに失敗しました。課金されていません：{_ja_coin_msg(msg)}"
            return f"竞价托管失败，没扣钱：{msg}"
        save_state(s)
        if l.get("high_bidder"):
            ok2, msg2, _ = adjust(l["high_name"], l["high_bidder"], l["current_bid"])
            if not ok2:
                # 退不掉上一位: 回滚本次出价,保持原最高价
                adjust(name_of(ctx), uid_of(ctx), bid, allow_negative=True)
                if ja:
                    return (f"入札に失敗しました：前の入札者への返金が成功しませんでした（{_ja_coin_msg(msg2)}）。"
                            f"あなたの{bid}コインは返金済みで、オークションは元の価格のままです。")
                return f"竞价失败：上一位出价者退款没成功（{msg2}），你的{bid}金币已退回，拍卖保持原价。"
        l["current_bid"], l["high_bidder"], l["high_name"] = bid, uid_of(ctx), name_of(ctx)
        save_state(s)
        if ja:
            return (f"🔨 {name_of(ctx)}さんが[{l['id']}]「{_char_disp(l['char'], ja=True)}」に{bid}コインで入札しました"
                    f"（預かり済み、超えられたら自動返金）、残り{fmt_left(l['expires']-now_ts(), ja=True)}。")
        return f"🔨 {name_of(ctx)} 对[{l['id']}]「{l['char']}」出价{bid}金币（已托管，被超价自动退回），还剩{fmt_left(l['expires']-now_ts())}。"
    if head == "结算":
        l = _find_listing(g, parts[1] if len(parts) > 1 else "")
        if not l or l["kind"] != "auction":
            return "そのオークションが見つかりません。" if ja else "没找到这个拍卖。"
        if l["expires"] > now_ts() and l.get("status") != "stuck" and not rb(ctx):
            if ja:
                return f"オークションはまだ終わっていません。残り{fmt_left(l['expires']-now_ts(), ja=True)}。"
            return f"拍卖还没到期，还剩{fmt_left(l['expires']-now_ts())}。"
        return _settle_auction(ctx, s, gk, g, l, ja=ja)
    if head in ("取消", "撤回"):
        l = _find_listing(g, parts[1] if len(parts) > 1 else "")
        if not l:
            return "その出品が見つかりません。" if ja else "没找到这个挂单。"
        if l["seller_uid"] != uid_of(ctx) and not ctx.get("is_owner"):
            return "取り下げられるのは自分の出品だけです。" if ja else "只能取消自己的挂单。"
        if l["kind"] == "auction" and l.get("high_bidder"):
            return "すでに入札の預かりがあるので取り下げられません。終了後に /マーケット 精算 してください。" if ja else "已经有人竞价托管了，不能取消，等到期 /市场 结算。"
        add_card(user_of(s, l["seller_uid"], l["seller_name"]), l["char"])
        g["market"].remove(l)
        if ja:
            return f"[{l['id']}]「{_char_disp(l['char'], ja=True)}」を取り下げました。カードは出品者に戻りました。"
        return f"已取消[{l['id']}]「{l['char']}」，卡退回卖家。"
    return MARKET_HELP_JA if ja else MARKET_HELP

# ---------------------------------------------------------------- 1v1 决斗
DUEL_HELP = (f"⚔️ 1v1决斗（双方确认等额押注托管，胜者拿走奖池扣5%手续费，每日上限{DUEL_DAILY}场）：\n"
    f"/决斗 @群友 <金额{DUEL_MIN}-{DUEL_MAX}> 发起挑战（先托管你的押注）\n"
    "/决斗 接受 [编号] 应战并托管等额押注，立即判定\n"
    "/决斗 拒绝 [编号] 拒绝挑战（押注退回挑战者）\n"
    "/决斗 列表 / /决斗 取消 撤回自己的挑战")

def _find_duel(g, did, uid=None, role=None):
    for d in g["duels"]:
        if d.get("status") not in ("pending", "stuck"):
            continue
        if did and d["id"] != did:
            continue
        if role == "target" and d["target_uid"] != uid:
            continue
        if role == "challenger" and d["challenger_uid"] != uid:
            continue
        return d
    return None

def _refund_duel(s, g, d, why):
    ok, msg, _ = adjust(d["challenger_name"], d["challenger_uid"], d["amount"], allow_negative=True)
    if not ok:
        d["status"] = "stuck"
        save_state(s)
        return f"决斗[{d['id']}]{why}，但押注{d['amount']}退回失败（{msg}），托管还在我这，稍后 /决斗 取消 {d['id']} 重试。"
    g["duels"].remove(d)
    return f"决斗[{d['id']}]{why}，押注{d['amount']}金币已退回 {d['challenger_name']}。"

def cmd_duel(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else ""
    if head in ("列表", "list"):
        live = [d for d in g["duels"] if d.get("status") in ("pending", "stuck")]
        if not live:
            return "现在没有待应战的决斗，/决斗 @群友 100 来一场。"
        return "⚔️ 待应战决斗：\n" + "\n".join(
            f"[{d['id']}] {d['challenger_name']} 挑战 {d['target_name']}，押注{d['amount']}，还剩{fmt_left(d['expires']-now_ts())}" for d in live)
    if head in ("接受", "应战"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        d = _find_duel(g, parts[1] if len(parts) > 1 else None, uid_of(ctx), "target")
        if not d:
            return "没有等你应战的决斗，/决斗 列表 看看。"
        if d["expires"] <= now_ts():
            return _refund_duel(s, g, d, "已过期")
        if limit_hit(ctx, u, "duel", DUEL_DAILY):
            return f"你今天决斗满{DUEL_DAILY}场了，明天再战（这场可 /决斗 拒绝）。"
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -d["amount"], allow_negative=rb(ctx))
        if not ok:
            return f"应战托管失败，没扣钱：{msg}（挑战还留着，攒够钱再接受或拒绝）"
        daily_inc(u, "duel")
        save_state(s)
        r = rng(s)
        p = 0.5
        challenger = user_of(s, d["challenger_uid"], d["challenger_name"])
        if challenger.pop("buff_luck", False):
            p += 0.10
        if u.pop("buff_luck", False):
            p -= 0.10
        challenger_wins = r.random() < p
        winner = (d["challenger_name"], d["challenger_uid"]) if challenger_wins else (name_of(ctx), uid_of(ctx))
        loser_name = name_of(ctx) if challenger_wins else d["challenger_name"]
        pot = d["amount"] * 2
        fee = int(pot * FEE_RATE)
        ok, msg, _ = adjust(winner[0], winner[1], pot - fee)
        if not ok:
            # 发奖失败: 退双方押注
            ok_r, msg_r = pay_many([(d["challenger_name"], d["challenger_uid"], d["amount"]),
                                    (name_of(ctx), uid_of(ctx), d["amount"])])
            if ok_r:
                g["duels"].remove(d)
                return f"⚔️ 决斗判定完成但发奖失败（{msg}），双方押注已全额退回，这场作废。"
            d["status"] = "stuck"
            d["stuck_pot"] = pot - fee
            d["stuck_winner"] = winner
            save_state(s)
            return f"⚔️ 发奖和退款都失败（{msg_r}），奖池托管在我这，请主人核对决斗[{d['id']}]。"
        g["duels"].remove(d)
        aff = gain_affection(s, ctx, 1)
        return (f"⚔️ 决斗结果：{d['challenger_name']} VS {name_of(ctx)}，押注各{d['amount']}。\n"
                f"🏆 {winner[0]} 获胜，拿走{pot-fee}金币（手续费{fee}）；{loser_name} 输掉{d['amount']}。"
                + ("\n" + aff if aff else ""))
    if head in ("拒绝", "取消"):
        role = "target" if head == "拒绝" else "challenger"
        d = _find_duel(g, parts[1] if len(parts) > 1 else None, uid_of(ctx), role)
        if not d and ctx.get("is_owner") and len(parts) > 1:
            d = _find_duel(g, parts[1])
        if not d:
            return f"没有可{head}的决斗。"
        if d.get("status") == "stuck" and d.get("stuck_winner"):
            w = d["stuck_winner"]
            ok, msg, _ = adjust(w[0], w[1], d["stuck_pot"])
            if ok:
                g["duels"].remove(d)
                return f"决斗[{d['id']}]奖池{d['stuck_pot']}已补发给 {w[0]}。"
            return f"补发仍失败（{msg}），托管还在，请主人核对。"
        return _refund_duel(s, g, d, "被拒绝" if head == "拒绝" else "已取消")
    # 发起: /决斗 @群友 金额
    target = mention_target(ctx)
    amount = parse_int(arg)
    if not target or amount is None:
        return DUEL_HELP
    blocked = jail_block(ctx, s)
    if blocked:
        return blocked
    if not rb(ctx) and not (DUEL_MIN <= amount <= DUEL_MAX):
        return f"押注要在{DUEL_MIN}-{DUEL_MAX}金币之间。"
    if amount <= 0:
        return "押注得是正数。"
    if limit_hit(ctx, u, "duel", DUEL_DAILY):
        return f"你今天决斗满{DUEL_DAILY}场了，明天再战。"
    if _find_duel(g, None, target["uid"], "target"):
        return f"{target['name']} 已经有一场待应战的决斗了，等他处理完再挑战。"
    ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -amount, allow_negative=rb(ctx))
    if not ok:
        return f"挑战托管失败，没扣钱：{msg}"
    daily_inc(u, "duel")
    did = next_id(s, "D")
    g["duels"].append({"id": did, "challenger_uid": uid_of(ctx), "challenger_name": name_of(ctx),
                       "target_uid": target["uid"], "target_name": target["name"],
                       "amount": amount, "expires": now_ts() + 300, "status": "pending"})
    save_state(s)
    return (f"⚔️ {name_of(ctx)} 向 {target['name']} 发起决斗[{did}]，押注{amount}金币已托管。"
            f"{target['name']} 5分钟内 /决斗 接受 {did} 应战（等额托管），或 /决斗 拒绝 {did}。")

# ---------------------------------------------------------------- 抢劫/团伙/监狱
ROB_HELP = (f"🦹 抢劫（耗2行动力，每日{ROB_DAILY}次，单次最多抢{ROB_CAP}，失败可能罚款进监狱）：\n"
    "/抢劫 @群友 单人抢劫\n"
    "/抢劫 免战 开|关|状态 免战开关（开了不能被抢，也不能抢别人）\n"
    "/抢劫 报警 被抢后10分钟内报警反制；团伙劫案进行中被抢目标也可报警\n"
    f"/抢劫 团伙 @群友 [金额] 发起团伙劫案（{HEIST_WINDOW//60}分钟内群友 /抢劫 加入 凑成功率，最多5人）\n"
    "/抢劫 加入 加入进行中的团伙劫案\n"
    "/抢劫 结算 团伙劫案到期结算\n"
    "/监狱 状态|越狱|劫狱 @群友|保释 [ @群友 ]")

def _rob_fail_penalty(ctx, s, uid, name, raw_id, r):
    """失败惩罚: 罚款或进监狱。返回 (text, action|None)"""
    bal = balance_of(name, uid)
    if r.random() < 0.4:
        action = jail_user(s, uid, name, 15, "抢劫失败被抓", raw_id)
        return f"{name} 被当场抓获，进监狱15分钟（/监狱 越狱 或保释）。", action
    fine = 50
    if bal is not None and (bal >= fine or bal < -20000):  # 整活债豁免(2026-12-21)也能交罚款
        ok, _, _ = adjust(name, uid, -fine)
        if ok:
            return f"{name} 逃跑时掉了{fine}金币罚款。", None
    action = jail_user(s, uid, name, 10, "抢劫失败没钱交罚款", raw_id)
    return f"{name} 没钱交罚款，进监狱10分钟。", action

def cmd_rob(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else ""
    if head in ("帮助", "help") or (head == "" and not mention_target(ctx)):
        return ROB_HELP
    if head == "免战":
        sub = parts[1] if len(parts) > 1 else "状态"
        if sub in ("开", "开启", "on"):
            u["no_rob"] = True
            return "🛡️ 免战已开：别人抢不了你，你也不能抢别人。/抢劫 免战 关 解除。"
        if sub in ("关", "关闭", "off"):
            u["no_rob"] = False
            return "🛡️ 免战已关：可以抢劫，也可能被抢。"
        return f"🛡️ 你的免战状态：{'开（不能被抢，也不能抢别人）' if u['no_rob'] else '关'}。/抢劫 免战 开|关 切换。"
    if head == "报警":
        # 团伙劫案进行中: 目标报警降低成功率
        for h in g["heists"]:
            if h.get("status") == "open" and h["target_uid"] == uid_of(ctx) and h["expires"] > now_ts():
                if h.get("alarmed"):
                    return "你已经报过警了，警察在路上了。"
                h["alarmed"] = True
                return "🚨 报警成功！警察赶来，团伙劫案成功率大降，劫匪们自求多福。"
        rec = None
        for r0 in reversed(g["rob_records"]):
            if r0["target_uid"] == uid_of(ctx) and not r0.get("alarmed") and now_ts() - r0["ts"] < 600:
                rec = r0
                break
        if not rec:
            return "最近10分钟没人抢你，报警没用。"
        rec["alarmed"] = True
        r = rng(s)
        if r.random() < 0.5:
            robber = user_of(s, rec["robber_uid"], rec["robber_name"])
            bal = balance_of(rec["robber_name"], rec["robber_uid"]) or 0
            back = max(0, min(bal, rec["amount"] + 50))
            ok, msg = (True, "") if back == 0 else pay_many(
                [(rec["robber_name"], rec["robber_uid"], -back),
                 (name_of(ctx), uid_of(ctx), back)])
            action = jail_user(s, rec["robber_uid"], rec["robber_name"], 15, "抢劫被报警抓获", robber.get("raw_id"))
            text = f"🚨 警察抓获 {rec['robber_name']}！追回{back}金币（含罚款）还给你，他进监狱15分钟。"
            if not ok:
                text = f"🚨 警察抓获 {rec['robber_name']} 并送进监狱15分钟，但追赃失败：{msg}"
            return {"ok": True, "text": text, "action": action} if action else text
        return f"🚨 报警了，但 {rec['robber_name']} 跑得太快，警察没抓到。这次认栽吧。"
    if head == "团伙":
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        target = mention_target(ctx)
        if not target:
            return "用法：/抢劫 团伙 @群友 [金额]，发起后群友 /抢劫 加入。"
        if u["no_rob"] and not rb(ctx):
            return "你开着免战，不能抢别人。先 /抢劫 免战 关。"
        tv = user_of(s, target["uid"], target["name"], target.get("raw_id"))
        if tv["no_rob"] and not rb(ctx):
            return f"{target['name']} 开着免战，抢不了。"
        if any(h.get("status") == "open" and h["expires"] > now_ts() for h in g["heists"]):
            return "群里已经有一场团伙劫案在招募了，先 /抢劫 加入 或等它结算。"
        if limit_hit(ctx, u, "heist", HEIST_DAILY):
            return f"你今天团伙劫案满{HEIST_DAILY}次了。"
        ok, msg, _ = spend_ap(s, ctx, 2, "团伙劫案")
        if not ok:
            return msg
        daily_inc(u, "heist")
        cap = parse_int(arg, 500) or 500
        cap = max(50, min(cap, HEIST_CAP))
        hid = next_id(s, "H")
        g["heists"].append({"id": hid, "target_uid": target["uid"], "target_name": target["name"],
                            "members": [{"uid": uid_of(ctx), "name": name_of(ctx), "raw_id": ctx.get("raw_id")}],
                            "cap": cap, "expires": now_ts() + HEIST_WINDOW, "alarmed": False, "status": "open"})
        return (f"🦹 团伙劫案[{hid}]：{name_of(ctx)} 盯上了 {target['name']} 的金库（最多抢{cap}）！"
                f"{HEIST_WINDOW//60}分钟内 /抢劫 加入 凑人（人越多成功率越高，最多5人，耗1行动力）；"
                f"{target['name']} 可 /抢劫 报警 反制。到期 /抢劫 结算。")
    if head == "加入":
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        h = next((x for x in g["heists"] if x.get("status") == "open" and x["expires"] > now_ts()), None)
        if not h:
            return "现在没有招募中的团伙劫案。"
        if h["target_uid"] == uid_of(ctx):
            return "你是被抢的目标，不能加入劫匪团伙。/抢劫 报警 反制吧。"
        if any(m["uid"] == uid_of(ctx) for m in h["members"]):
            return "你已经在团伙里了。"
        if len(h["members"]) >= 5:
            return "团伙满员了（5人）。"
        if u["no_rob"] and not rb(ctx):
            return "你开着免战，不能参与抢劫。"
        if limit_hit(ctx, u, "heist", HEIST_DAILY):
            return f"你今天团伙劫案满{HEIST_DAILY}次了。"
        ok, msg, _ = spend_ap(s, ctx, 1, "加入团伙")
        if not ok:
            return msg
        daily_inc(u, "heist")
        h["members"].append({"uid": uid_of(ctx), "name": name_of(ctx), "raw_id": ctx.get("raw_id")})
        prob = min(75, 30 + 15 * len(h["members"])) - (25 if h.get("alarmed") else 0)
        return f"🦹 {name_of(ctx)} 加入团伙（{len(h['members'])}人），当前成功率约{max(prob,5)}%。还剩{fmt_left(h['expires']-now_ts())}，到期 /抢劫 结算。"
    if head == "结算":
        h = next((x for x in g["heists"] if x.get("status") == "open"), None)
        if not h:
            return "没有待结算的团伙劫案。"
        if h["expires"] > now_ts() and not rb(ctx):
            return f"劫案还在招募，还剩{fmt_left(h['expires']-now_ts())}，到期再结算。"
        if len(h["members"]) < 2:
            g["heists"].remove(h)
            return f"团伙劫案[{h['id']}]只有1个人，单枪匹马取消了，不扣不罚。"
        r = rng(s)
        prob = (min(75, 30 + 15 * len(h["members"])) - (25 if h.get("alarmed") else 0)) / 100
        names = "、".join(m["name"] for m in h["members"])
        if "settle_roll" not in h:
            h["settle_roll"] = r.random()
            h["settle_fates"] = [r.random() < 0.3 for _ in h["members"]]
            save_state(s)  # 结果先落盘, 分赃失败重试不重掷
        if h["settle_roll"] < max(prob, 0.05):
            bal = balance_of(h["target_name"], h["target_uid"]) or 0
            loot = min(h["cap"], int(bal * 0.3))
            if loot < len(h["members"]):
                g["heists"].remove(h)
                return f"🦹 团伙劫案得手了，但 {h['target_name']} 金库几乎是空的（余额{bal}），白忙一场。"
            share = loot // len(h["members"])
            payments = [(h["target_name"], h["target_uid"], -share * len(h["members"]))]
            paid_shares = []
            for m in h["members"]:
                # 每人份额按各自周产出递减; 递减掉的部分留在受害者那(少扣)
                fake_ctx = dict(ctx, uid=m["uid"], name=m["name"],
                                rule_break=rb(ctx) and m["uid"] == uid_of(ctx))
                paid = diminished(s, fake_ctx, m["uid"], share)
                paid_shares.append(paid)
            total = sum(paid_shares)
            payments = [(h["target_name"], h["target_uid"], -total)] + \
                       [(m["name"], m["uid"], p) for m, p in zip(h["members"], paid_shares)]
            ok, msg = pay_many(payments)
            if not ok:
                return f"🦹 团伙劫案得手但分赃失败，已回滚，记录保留可 /抢劫 结算 重试（不重掷）：{msg}"
            g["heists"].remove(h)
            for m, p in zip(h["members"], paid_shares):
                record_earn(s, m["uid"], p)
            detail = "、".join(f"{m['name']}+{p}" for m, p in zip(h["members"], paid_shares))
            return f"🦹 团伙劫案成功！{names} 从 {h['target_name']} 处抢走{total}金币分赃：{detail}。"
        g["heists"].remove(h)
        lines = [f"🦹 团伙劫案失败！{names} 被 {h['target_name']} 的防线击退。"]
        action = None
        for m, caught in zip(h["members"], h.get("settle_fates") or []):
            if caught:
                a = jail_user(s, m["uid"], m["name"], 15, "团伙劫案失败被抓", m.get("raw_id"))
                lines.append(f"{m['name']} 被抓进监狱15分钟。")
                action = action or a
            else:
                ok, _, _ = adjust(m["name"], m["uid"], -30)
                lines.append(f"{m['name']} 交罚款30金币。" if ok else f"{m['name']} 没钱交罚款，溜了。")
        return {"ok": True, "text": "\n".join(lines), "action": action} if action else "\n".join(lines)
    # 单人抢劫: /抢劫 @群友
    target = mention_target(ctx)
    if not target:
        return ROB_HELP
    blocked = jail_block(ctx, s)
    if blocked:
        return blocked
    if u["no_rob"] and not rb(ctx):
        return "你开着免战，不能抢别人。先 /抢劫 免战 关。"
    tv = user_of(s, target["uid"], target["name"], target.get("raw_id"))
    if tv["no_rob"] and not rb(ctx):
        return f"{target['name']} 开着免战，抢不了。"
    if target.get("owner") and not rb(ctx):
        return "抢主人？想都别想。"
    if limit_hit(ctx, u, "rob", ROB_DAILY):
        return f"你今天抢劫满{ROB_DAILY}次了，收手吧。"
    last = u.get("rob_last", {})
    if not rb(ctx) and now_ts() - last.get(target["uid"], 0) < 3600:
        return f"你刚抢过 {target['name']}，1小时内别逮着同一个人薅。"
    bal = balance_of(target["name"], target["uid"])
    if bal is not None and bal < 50 and not rb(ctx):
        return f"{target['name']} 余额只有{bal}，穷得叮当响，放过他吧。"
    ok, msg, _ = spend_ap(s, ctx, 2, "抢劫")
    if not ok:
        return msg
    daily_inc(u, "rob")
    u.setdefault("rob_last", {})[target["uid"]] = now_ts()
    r = rng(s)
    prob = 0.45
    if tv["items"].get("护身符", 0) > 0:
        prob -= 0.15
        tv["items"]["护身符"] -= 1
        if tv["items"]["护身符"] <= 0:
            del tv["items"]["护身符"]
        shield_note = "（护身符生效，成功率降低并已消耗）"
    else:
        shield_note = ""
    if r.random() < prob:
        loot_raw = min(ROB_CAP, int((bal or 200) * r.uniform(0.1, 0.3)))
        loot = diminished(s, ctx, uid_of(ctx), loot_raw)
        if loot <= 0:
            return f"🦹 你抢到了 {target['name']}，但本周产出已达上限，这次没拿到金币。{shield_note}"
        ok, msg = pay_many([(target["name"], target["uid"], -loot),
                            (name_of(ctx), uid_of(ctx), loot)],
                           allow_negative_uids=(target["uid"],) if rb(ctx) else ())
        if not ok:
            refund_ap(s, ctx, 2)
            return f"抢劫得手但转账失败，已回滚：{msg}"
        record_earn(s, uid_of(ctx), loot)
        g["rob_records"].append({"robber_uid": uid_of(ctx), "robber_name": name_of(ctx),
                                 "target_uid": target["uid"], "target_name": target["name"],
                                 "amount": loot, "ts": now_ts(), "alarmed": False})
        return (f"🦹 {name_of(ctx)} 抢劫 {target['name']} 成功，抢走{loot}金币！{shield_note}"
                f"{target['name']} 可在10分钟内 /抢劫 报警 反制。")
    text, action = _rob_fail_penalty(ctx, s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"), r)
    out = f"🦹 {name_of(ctx)} 抢劫 {target['name']} 失败！{shield_note}{text}"
    return {"ok": True, "text": out, "action": action} if action else out

JAIL_HELP = ("⛓️ 监狱：抢劫失败可能进监狱，期间不能玩产出/博弈类指令。\n"
    "/监狱 状态 看自己/群友刑期\n"
    "/监狱 越狱 耗1行动力尝试越狱（每日3次，越狱工具+25%成功率）\n"
    "/监狱 劫狱 @群友 耗1行动力救人（每日2次，失败自己也进去）\n"
    "/监狱 保释 [ @群友 ] 花200金币保释出狱")

def cmd_jail(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "状态"
    if head in ("状态", "status"):
        target = mention_target(ctx)
        who = user_of(s, target["uid"], target["name"]) if target else u
        who_name = target["name"] if target else name_of(ctx)
        left = jail_left(who)
        if left:
            return f"⛓️ {who_name} 在监狱里（{who['jail'].get('reason','')}），还剩{fmt_left(left)}。/监狱 保释 花200金币出来。"
        return f"⛓️ {who_name} 不在监狱里，自由身。"
    if head == "越狱":
        left = jail_left(u)
        if not left:
            return "你不在监狱里，越什么狱。"
        if limit_hit(ctx, u, "jailbreak", 3):
            return "你今天越狱尝试满3次了，老实等刑满或保释吧。"
        ok, msg, _ = spend_ap(s, ctx, 1, "越狱")
        if not ok:
            return msg
        daily_inc(u, "jailbreak")
        prob = 0.35
        tool_note = ""
        if u["items"].get("越狱工具", 0) > 0:
            u["items"]["越狱工具"] -= 1
            if u["items"]["越狱工具"] <= 0:
                del u["items"]["越狱工具"]
            prob += 0.25
            tool_note = "（用了越狱工具）"
        if rng(s).random() < prob:
            action = release_user(s, uid_of(ctx), name_of(ctx))
            text = f"⛓️ {name_of(ctx)} 越狱成功{tool_note}，重获自由！"
            return {"ok": True, "text": text, "action": action} if action else text
        u["jail"]["until"] += 300
        return f"⛓️ 越狱失败{tool_note}，被加刑5分钟，还剩{fmt_left(jail_left(u))}。"
    if head == "劫狱":
        target = mention_target(ctx)
        if not target:
            return "用法：/监狱 劫狱 @群友"
        if jail_left(u) and not rb(ctx):
            return "你自己还在监狱里，先想办法出去再救人。"
        tv = user_of(s, target["uid"], target["name"], target.get("raw_id"))
        if not jail_left(tv):
            return f"{target['name']} 不在监狱里，不用劫。"
        if limit_hit(ctx, u, "rescue", 2):
            return "你今天劫狱满2次了。"
        ok, msg, _ = spend_ap(s, ctx, 1, "劫狱")
        if not ok:
            return msg
        daily_inc(u, "rescue")
        if rng(s).random() < 0.4:
            action = release_user(s, target["uid"], target["name"])
            text = f"⛓️ {name_of(ctx)} 劫狱成功，把 {target['name']} 救出来了！"
            return {"ok": True, "text": text, "action": action} if action else text
        action = jail_user(s, uid_of(ctx), name_of(ctx), 10, "劫狱失败被抓", ctx.get("raw_id"))
        text = f"⛓️ 劫狱失败，{name_of(ctx)} 自己也被抓进监狱10分钟，{target['name']} 还在里面。"
        return {"ok": True, "text": text, "action": action} if action else text
    if head == "保释":
        target = mention_target(ctx)
        who_uid, who_name = (target["uid"], target["name"]) if target else (uid_of(ctx), name_of(ctx))
        who = user_of(s, who_uid, who_name)
        if not jail_left(who):
            return f"{who_name} 不在监狱里，不用保释。"
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -200, allow_negative=rb(ctx))
        if not ok:
            return f"保释金200金币没付成：{msg}"
        action = release_user(s, who_uid, who_name)
        text = f"⛓️ {name_of(ctx)} 花200金币保释 {who_name} 出狱。"
        return {"ok": True, "text": text, "action": action} if action else text
    return JAIL_HELP

# ---------------------------------------------------------------- 红包
REDPACKET_HELP = ("🧧 红包：\n"
    f"/红包 发 <总额> <份数> [平均] 发红包（默认拼手气，总额≤{REDPACKET_MAX}，份数≤{REDPACKET_PARTS_MAX}，托管）\n"
    "/红包 抢 抢最新红包（不能抢自己的）\n"
    "/红包 列表 看未抢完的红包\n"
    "24小时没抢完自动退回发送者，抢完发汇总。")

def cmd_redpacket(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else ""
    if head in ("", "帮助", "help"):
        return REDPACKET_HELP
    if head in ("发", "send"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        total = parse_int(parts[1]) if len(parts) > 1 else None
        count = parse_int(parts[2]) if len(parts) > 2 else None
        mode = "average" if "平均" in (arg or "") else "lucky"
        if total is None or count is None:
            return "用法：/红包 发 <总额> <份数> [平均]，比如 /红包 发 200 5"
        if not rb(ctx) and not (10 <= total <= REDPACKET_MAX and 1 <= count <= REDPACKET_PARTS_MAX):
            return f"总额10-{REDPACKET_MAX}、份数1-{REDPACKET_PARTS_MAX}。"
        if total < count:
            return "每份至少1金币，总额不能小于份数。"
        if limit_hit(ctx, u, "redpacket_send", 5):
            return "你今天发红包满5个了。"
        # 红包托管等价转出, 走strict按真实余额查, 整活债豁免不放行(2026-12-21)
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -total, allow_negative=rb(ctx), strict_balance=not rb(ctx))
        if not ok:
            return f"红包托管失败，没扣钱：{msg}"
        daily_inc(u, "redpacket_send")
        rid = next_id(s, "R")
        g["redpackets"].append({"id": rid, "sender_uid": uid_of(ctx), "sender_name": name_of(ctx),
                                "total": total, "remaining": total, "parts": count, "left": count,
                                "mode": mode, "grabbed": [], "expires": now_ts() + 86400, "status": "open"})
        save_state(s)
        cover = "（专属封面）" if u["items"].get("红包封面", 0) > 0 else ""
        return f"🧧 {name_of(ctx)} 发了红包[{rid}]{cover}：{total}金币{count}份（{'平均分' if mode=='average' else '拼手气'}），/红包 抢 先到先得！"
    if head in ("抢", "grab"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        rp = None
        want = parts[1] if len(parts) > 1 else None
        for x in reversed(g["redpackets"]):
            if x.get("status") == "open" and x["left"] > 0 and x.get("expires", 0) > now_ts() and (not want or x["id"] == want):
                rp = x
                break
        if not rp:
            return "现在没有可抢的红包，/红包 发 一个吧。"
        if rp["sender_uid"] == uid_of(ctx) and not rb(ctx):
            return "不能抢自己的红包。"
        if any(gr["uid"] == uid_of(ctx) for gr in rp["grabbed"]):
            return "这个红包你已经抢过了。"
        if limit_hit(ctx, u, "redpacket_grab", 20):
            return "你今天抢红包满20次了。"
        r = rng(s)
        if rp["left"] == 1:
            amt = rp["remaining"]
        elif rp["mode"] == "average":
            amt = rp["remaining"] // rp["left"]
        else:
            hi = min(rp["remaining"] - rp["left"] + 1, max(1, 2 * rp["remaining"] // rp["left"]))
            amt = r.randint(1, max(1, hi))
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), amt)
        if not ok:
            return f"抢到了{amt}但入账失败（{msg}），红包还在，再 /红包 抢 一次。"
        daily_inc(u, "redpacket_grab")
        rp["remaining"] -= amt
        rp["left"] -= 1
        rp["grabbed"].append({"uid": uid_of(ctx), "name": name_of(ctx), "amt": amt})
        if rp["left"] <= 0:
            rp["status"] = "done"
            best = max(rp["grabbed"], key=lambda x: x["amt"])
            detail = "、".join(f"{gr['name']}{gr['amt']}" for gr in rp["grabbed"])
            return (f"🧧 {name_of(ctx)} 抢到{amt}金币，红包[{rp['id']}]抢完了！\n"
                    f"汇总（{rp['sender_name']} 发{rp['total']}金币{rp['parts']}份）：{detail}。手气王：{best['name']}（{best['amt']}）👑")
        return f"🧧 {name_of(ctx)} 抢到{amt}金币，红包[{rp['id']}]还剩{rp['left']}份。"
    if head in ("列表", "list"):
        live = [x for x in g["redpackets"] if x.get("status") == "open" and x["left"] > 0 and x.get("expires", 0) > now_ts()]
        if not live:
            return "现在没有未抢完的红包。"
        return "🧧 未抢完红包：\n" + "\n".join(
            f"[{x['id']}] {x['sender_name']} 发{x['total']}金币，还剩{x['left']}/{x['parts']}份" for x in live)
    return REDPACKET_HELP

# ---------------------------------------------------------------- 转账/赠送(确认防误转)
TRANSFER_HELP = (f"💸 转账赠送（都要二次确认防误转，单次≤{TRANSFER_MAX}，每日转出≤{TRANSFER_DAILY_TOTAL}）：\n"
    "/转账 @群友 <金额> 发起转账，再 /转账 确认 执行\n"
    "/转账 赠送 @群友 <道具名|角色名> 赠送道具或收集卡，再 /转账 确认\n"
    "/转账 取消 取消待确认的操作")

def cmd_transfer(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else ""
    if head in ("确认", "confirm"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        p = u.get("pending_transfer")
        if not p or p["expires"] <= now_ts():
            u["pending_transfer"] = None
            return "没有待确认的转账，先 /转账 @群友 金额 发起。"
        if p["kind"] == "coin":
            if not rb(ctx) and daily_count(u, "transfer_out") + p["amount"] > TRANSFER_DAILY_TOTAL:
                return f"超过每日转出上限{TRANSFER_DAILY_TOTAL}金币，这笔还没执行（待确认保留到过期，/转账 取消 可放弃）。"
            ok, msg = pay_many([(name_of(ctx), uid_of(ctx), -p["amount"]),
                                (p["to_name"], p["to_uid"], p["amount"])],
                               allow_negative_uids=(uid_of(ctx),) if rb(ctx) else (),
                               strict_uids=() if rb(ctx) else (uid_of(ctx),))
            if not ok:
                return f"转账失败，已回滚没扣钱，待确认保留可重试：{msg}"
            u["pending_transfer"] = None
            daily_inc(u, "transfer_out", p["amount"])
            return f"💸 转账成功：{name_of(ctx)} → {p['to_name']} {p['amount']}金币。"
        # item / char
        to = user_of(s, p["to_uid"], p["to_name"])
        if p["kind"] == "item":
            if u["items"].get(p["item"], 0) <= 0:
                return f"你已经没有「{p['item']}」了，赠送没执行（待确认保留到过期）。"
            u["pending_transfer"] = None
            u["items"][p["item"]] -= 1
            if u["items"][p["item"]] <= 0:
                del u["items"][p["item"]]
            to["items"][p["item"]] = to["items"].get(p["item"], 0) + 1
            return f"🎁 赠送成功：{name_of(ctx)} 把「{p['item']}」送给了 {p['to_name']}。"
        if u["collection"].get(p["item"], 0) <= 0:
            return f"你已经没有「{p['item']}」收集卡了，赠送没执行（待确认保留到过期）。"
        u["pending_transfer"] = None
        remove_card(u, p["item"])
        add_card(to, p["item"])
        return f"🎁 赠送成功：{name_of(ctx)} 把收集卡「{p['item']}」送给了 {p['to_name']}。"
    if head in ("取消", "cancel"):
        if u.get("pending_transfer"):
            u["pending_transfer"] = None
            return "已取消待确认的转账/赠送，没扣任何东西。"
        return "没有待确认的转账。"
    if head == "赠送":
        target = mention_target(ctx)
        item = parts[-1] if len(parts) > 1 else ""
        if not target or not item or item == "赠送":
            return "用法：/转账 赠送 @群友 <道具名|角色名>"
        if item in u["items"] and u["items"][item] > 0:
            kind = "item"
        else:
            char = resolve_char(item)
            if char and u["collection"].get(char, 0) > 0:
                kind, item = "char", char
            else:
                return f"你没有「{item}」道具或收集卡，赠送不了。/库存 看看你有什么。"
        u["pending_transfer"] = {"kind": kind, "item": item, "to_uid": target["uid"],
                                 "to_name": target["name"], "expires": now_ts() + 120}
        return (f"🎁 确认赠送？{name_of(ctx)} → {target['name']}「{item}」。"
                f"2分钟内 /转账 确认 执行，/转账 取消 放弃。")
    target = mention_target(ctx)
    amount = parse_int(arg)
    if not target or amount is None:
        return TRANSFER_HELP
    if amount <= 0 or (amount > TRANSFER_MAX and not rb(ctx)):
        return f"金额要在1-{TRANSFER_MAX}金币之间。"
    bal = balance_of(name_of(ctx), uid_of(ctx))
    if bal is not None and bal < amount and not rb(ctx):
        return f"余额不足：你有{bal}金币，转不了{amount}。"
    u["pending_transfer"] = {"kind": "coin", "amount": amount, "to_uid": target["uid"],
                             "to_name": target["name"], "expires": now_ts() + 120}
    return (f"💸 确认转账？{name_of(ctx)} → {target['name']} {amount}金币。"
            f"2分钟内 /转账 确认 执行，/转账 取消 放弃。")

# ---------------------------------------------------------------- 商店/库存
SHOP_HELP = ("🛒 商店（只卖装饰称号和娱乐道具，不卖管理权/特权）：\n"
    "/商店 列表 看商品\n/商店 买 <商品名> 购买\n"
    "/商店 库存 看自己的道具/称号\n/商店 装备 <称号> 装备装饰称号\n"
    "/商店 使用 幸运符 下一次决斗/钓鱼生效")

def cmd_shop(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("列表", "list", ""):
        lines = ["🛒 商店（装饰/娱乐，不卖管理权）："]
        for name, it in SHOP.items():
            owned = "（已拥有）" if (it["kind"] == "title" and name in u["titles"]) else ""
            lines.append(f"· {name} {it['price']}金币 — {it['desc']}{owned}")
        lines.append("/商店 买 <商品名> 购买，/库存 看自己的东西。")
        return "\n".join(lines)
    if head in ("买", "购买", "buy"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        it = SHOP.get(rest)
        if not it:
            return f"商店里没有「{rest}」，/商店 列表 看商品。"
        if it["kind"] == "title" and rest in u["titles"]:
            return f"你已经有称号「{rest}」了，不用重复买。"
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -it["price"], allow_negative=rb(ctx))
        if not ok:
            return f"购买失败，没扣钱：{msg}"
        if it["kind"] == "title":
            u["titles"].append(rest)
            return f"🛒 买下称号「{rest}」（{it['price']}金币），/商店 装备 {rest} 装备上。"
        if it["kind"] == "blindbox":
            r = rng(s)
            roll = r.random()
            if roll < 0.45:
                item = r.choice([k for k, v in SHOP.items() if v["kind"] == "item"])
                u["items"][item] = u["items"].get(item, 0) + 1
                return f"🎁 盲盒开出道具「{item}」！/库存 查看。"
            if roll < 0.65:
                titles = [k for k, v in SHOP.items() if v["kind"] == "title" and k not in u["titles"]]
                if titles:
                    t = r.choice(titles)
                    u["titles"].append(t)
                    return f"🎁 盲盒开出称号「{t}」！"
            coins = r.choice([50, 100, 150, 300])
            paid, note = mint(s, ctx, uid_of(ctx), name_of(ctx), coins, "盲盒")
            return f"🎁 盲盒开出{paid}金币！{note}"
        u["items"][rest] = u["items"].get(rest, 0) + 1
        if rest == "护砖符":
            charges = [c for c in u.get("brick_guard_charges", []) if c > now_ts()]
            charges.append(now_ts() + 86400)
            u["brick_guard_charges"] = charges
            u["items"][rest] = len(charges)
            return f"🛒 买下「护砖符」×1（{it['price']}金币），24小时内挡一次偷/抢闷砖，现有{len(charges)}枚生效中。/我的闷砖 可看。"
        return f"🛒 买下「{rest}」×1（{it['price']}金币），现有{u['items'][rest]}个。"
    if head in ("库存", "inventory"):
        return _inventory_text(ctx, s, u)
    if head == "装备":
        temp = u.get("temp_title") or {}
        if rest in u["titles"]:
            u["equipped_title"] = rest
            return f"🏷️ 已装备称号「{rest}」。"
        if temp.get("title") == rest and temp.get("until", 0) > now_ts():
            u["equipped_title"] = rest
            return f"🏷️ 已装备限时称号「{rest}」（到{datetime.fromtimestamp(temp['until'], TZ).strftime('%m-%d')}）。"
        return f"你没有称号「{rest}」，/商店 列表 看看，或 /库存 查已有称号。"
    if head == "使用":
        if rest != "幸运符":
            return "只有幸运符需要手动使用（鱼饵/越狱工具/护身符自动消耗）。/商店 使用 幸运符"
        if u["items"].get("幸运符", 0) <= 0:
            return "你没有幸运符，/商店 买 幸运符。"
        u["items"]["幸运符"] -= 1
        if u["items"]["幸运符"] <= 0:
            del u["items"]["幸运符"]
        u["buff_luck"] = True
        return "🍀 幸运符生效：下一次决斗胜率+10%，或钓鱼稀有率提升（先用到的算）。"
    return SHOP_HELP

def _inventory_text(ctx, s, u):
    bal = balance_of(name_of(ctx), uid_of(ctx))
    lines = [f"🎒 {name_of(ctx)} 的库存" + (f"（金币{bal}）" if bal is not None else "")]
    title = u.get("equipped_title")
    lines.append(f"称号：{('「'+title+'」') if title else '未装备'}"
                 + (f"；拥有：{'、'.join(u['titles'])}" if u["titles"] else ""))
    lines.append("道具：" + ("、".join(f"{k}×{v}" for k, v in u["items"].items()) if u["items"] else "无"))
    lines.append(f"收集卡：{len(u['collection'])}种共{sum(u['collection'].values())}张（/收集 图鉴）")
    lines.append(f"鱼：{sum(u['fish'].values())}条，图鉴{len(u['fish_dex'])}/{len(FISH)}种（/钓鱼 图鉴）")
    lines.append(f"好感：{u['affection']}（{affection_label(u)}）；集章：{len(u['stamps'])}枚；券：{'、'.join(u['coupons']) if u['coupons'] else '无'}")
    if u.get("spouse"):
        lines.append(f"配偶：{u['spouse']['name']}")
    if jail_left(u):
        lines.append(f"⛓️ 监狱中，还剩{fmt_left(jail_left(u))}")
    if u["no_rob"]:
        lines.append("🛡️ 免战开启中")
    return "\n".join(lines)

def cmd_inventory(ctx, arg, s):
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    return _inventory_text(ctx, s, u)

# ---------------------------------------------------------------- 彩票
LOTTERY_HELP = (f"🎟️ 彩票（每注{LOTTERY_PRICE}金币，每日最多{LOTTERY_DAILY}注，每天21:00开奖）：\n"
    "/彩票 买 <三位号> 买指定号码，如 /彩票 买 888\n"
    "/彩票 买 机选 [注数] 机选\n"
    "/彩票 状态 看奖池和自己的票\n"
    "/彩票 开奖 到期开奖（奖池滚动：没人中头奖奖池累积到下一期）")

def _lottery_round(g):
    lot = g.get("lottery")
    if not lot:
        lot = {"round": 1, "pool": 200, "tickets": [], "pending_payouts": [],
               "draw_at": _next_draw(), "last_result": None}
        g["lottery"] = lot
    # 系统每日注资保底100金币(2026-12-18审计待定), 按游戏日幂等防重复
    if lot.get("funded_date") != today():
        lot["funded_date"] = today()
        lot["pool"] = lot.get("pool", 0) + 100
    return lot

def _next_draw():
    d = now_dt().replace(hour=21, minute=0, second=0, microsecond=0)
    if now_dt() >= d:
        d += timedelta(days=1)
    return d.timestamp()

def _lottery_draw(ctx, s, gk, g, lot):
    r = rng(s)
    win = f"{r.randint(0, 999):03d}"
    exact = [t for t in lot["tickets"] if t["num"] == win]
    consolation = [t for t in lot["tickets"] if t["num"] != win and t["num"][-2:] == win[-2:]]
    pool = lot["pool"]
    payouts = []
    if exact:
        share = int(pool * 0.9) // len(exact)
        payouts += [(t["name"], t["uid"], share, "头奖") for t in exact]
    consolation_amt = 50
    for t in consolation:
        if sum(p[2] for p in payouts) + consolation_amt <= pool:
            payouts.append((t["name"], t["uid"], consolation_amt, "安慰奖"))
    paid_total, failed = 0, []
    for name, uid, amt, kind in payouts:
        ok, msg, _ = adjust(name, uid, amt)
        if ok:
            paid_total += amt
        else:
            failed.append({"name": name, "uid": uid, "amt": amt, "kind": kind})
    lot["pending_payouts"] = (lot.get("pending_payouts") or []) + failed
    rollover = pool - paid_total - sum(f["amt"] for f in failed)
    result = (f"🎟️ 彩票第{lot['round']}期开奖：中奖号码 {win}！奖池{pool}金币。\n"
              + (f"头奖：{'、'.join(t['name'] for t in exact)}，每人{int(pool*0.9)//len(exact)}金币。\n" if exact
                 else "头奖无人中，奖池滚动到下一期。\n")
              + (f"安慰奖（末两位对上）：{'、'.join(t['name'] for t in consolation)}，每人{consolation_amt}金币。\n" if consolation else "")
              + f"下一期奖池{max(rollover, 200)}金币，/彩票 买 机选 来一注。")
    if failed:
        result += f"\n⚠️ {len(failed)}笔奖金发放失败已记录，稍后 /彩票 开奖 重试补发。"
    lot["last_result"] = result
    lot["round"] += 1
    lot["pool"] = max(rollover, 200)
    lot["tickets"] = []
    lot["draw_at"] = _next_draw()
    save_state(s)
    return result

def cmd_lottery(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    lot = _lottery_round(g)
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "状态"
    # 到期自动开奖(有票才开,没票顺延)
    if lot["draw_at"] <= now_ts() and lot["tickets"] and head != "开奖":
        notice(s, gk, _lottery_draw(ctx, s, gk, g, lot))
        lot = g["lottery"]
    elif lot["draw_at"] <= now_ts() and not lot["tickets"]:
        lot["draw_at"] = _next_draw()
    if head in ("买", "buy"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        nums = []
        if len(parts) > 1 and re.fullmatch(r"\d{3}", parts[1]):
            nums = [parts[1]]
        elif len(parts) > 1 and parts[1] in ("机选", "随机"):
            n = parse_int(parts[2], 1) if len(parts) > 2 else 1
            n = max(1, min(n or 1, LOTTERY_DAILY))
            r = rng(s)
            nums = [f"{r.randint(0, 999):03d}" for _ in range(n)]
        else:
            return "用法：/彩票 买 <三位号> 或 /彩票 买 机选 [注数]"
        if not rb(ctx) and daily_count(u, "lottery") + len(nums) > LOTTERY_DAILY:
            return f"每日最多{LOTTERY_DAILY}注，你今天已买{daily_count(u,'lottery')}注。"
        cost = LOTTERY_PRICE * len(nums)
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), -cost, allow_negative=rb(ctx))
        if not ok:
            return f"买彩票失败，没扣钱：{msg}"
        daily_inc(u, "lottery", len(nums))
        for num in nums:
            lot["tickets"].append({"uid": uid_of(ctx), "name": name_of(ctx), "num": num})
        lot["pool"] += int(cost * 0.8)
        save_state(s)
        return (f"🎟️ {name_of(ctx)} 买了{len(nums)}注：{'、'.join(nums)}（花{cost}金币）。"
                f"奖池{lot['pool']}金币，{datetime.fromtimestamp(lot['draw_at'], TZ).strftime('%m-%d %H:%M')}开奖。")
    if head in ("开奖", "draw"):
        if lot.get("pending_payouts"):
            still = []
            for p in lot["pending_payouts"]:
                ok, _, _ = adjust(p["name"], p["uid"], p["amt"])
                if not ok:
                    still.append(p)
            lot["pending_payouts"] = still
            if still:
                return f"🎟️ 仍有{len(still)}笔奖金发不出去，请主人核对。"
            if lot["draw_at"] > now_ts() or not lot["tickets"]:
                return "🎟️ 上期未发奖金已全部补发。"
            return "🎟️ 上期未发奖金已全部补发。\n" + _lottery_draw(ctx, s, gk, g, lot)
        force = "强制" in (arg or "") and (ctx.get("is_owner") or rb(ctx))
        if lot["draw_at"] > now_ts() and not force:
            return f"还没到开奖时间（{datetime.fromtimestamp(lot['draw_at'], TZ).strftime('%m-%d %H:%M')}），奖池{lot['pool']}金币，已售{len(lot['tickets'])}注。"
        if not lot["tickets"] and not force:
            lot["draw_at"] = _next_draw()
            return "这期没人买票，奖池滚动顺延到下一期。"
        return _lottery_draw(ctx, s, gk, g, lot)
    if head in ("状态", "status", ""):
        mine = [t["num"] for t in lot["tickets"] if t["uid"] == uid_of(ctx)]
        text = (f"🎟️ 彩票第{lot['round']}期：奖池{lot['pool']}金币，已售{len(lot['tickets'])}注，"
                f"{datetime.fromtimestamp(lot['draw_at'], TZ).strftime('%m-%d %H:%M')}开奖。\n"
                f"你的票：{'、'.join(mine) if mine else '无，/彩票 买 机选 来一注'}")
        if lot.get("last_result"):
            text += "\n上期结果：" + lot["last_result"].split("\n")[0]
        return text
    return LOTTERY_HELP

# ---------------------------------------------------------------- 钓鱼
FISHING_HELP = ("🎣 钓鱼（耗1行动力）：\n"
    "/钓鱼 抛竿钓鱼（鱼饵自动消耗提升稀有率）\n"
    "/钓鱼 图鉴 看钓过的鱼种\n"
    "/钓鱼 卖鱼 [鱼名] 卖掉鱼换金币（不写鱼名卖全部，产出走周递减）\n"
    "/钓鱼 鱼篓 看当前存鱼")

def cmd_fishing(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("图鉴", "dex"):
        lines = [f"🎣 {name_of(ctx)} 的钓鱼图鉴 {len(u['fish_dex'])}/{len(FISH)}"]
        for name, w, price, rarity in FISH:
            lines.append(f"{'✅' if name in u['fish_dex'] else '⬜'} {name}（{rarity}，售价{price}）")
        return "\n".join(lines)
    if head in ("鱼篓", "库存"):
        if not u["fish"]:
            return "鱼篓是空的，/钓鱼 钓一条。"
        total = sum(next(f[2] for f in FISH if f[0] == n) * c for n, c in u["fish"].items())
        return "🎣 鱼篓：" + "、".join(f"{n}×{c}" for n, c in u["fish"].items()) + f"\n全卖约{total}金币（/钓鱼 卖鱼）。"
    if head in ("卖鱼", "卖"):
        if not u["fish"]:
            return "鱼篓是空的，没鱼可卖。/钓鱼 先钓。"
        if rest:
            if rest not in u["fish"]:
                return f"鱼篓里没有「{rest}」。"
            sell = {rest: u["fish"][rest]}
        else:
            sell = dict(u["fish"])
        value = sum(next(f[2] for f in FISH if f[0] == n) * c for n, c in sell.items())
        paid = diminished(s, ctx, uid_of(ctx), value)
        if paid <= 0:
            return "本周产出已达上限，鱼先留着下周再卖吧。"
        ok, msg, _ = adjust(name_of(ctx), uid_of(ctx), paid)
        if not ok:
            return f"卖鱼入账失败，鱼还在篓里：{msg}"
        record_earn(s, uid_of(ctx), paid)
        for n in sell:
            del u["fish"][n]
        detail = "、".join(f"{n}×{c}" for n, c in sell.items())
        note = f"（应得{value}，周递减实发{paid}）" if paid < value else ""
        return f"🎣 卖掉{detail}，收入{paid}金币{note}。"
    if head in ("", "抛竿", "钓", "钓鱼"):
        blocked = jail_block(ctx, s)
        if blocked:
            return blocked
        ok, msg, left = spend_ap(s, ctx, 1, "钓鱼")
        if not ok:
            return msg
        r = rng(s)
        weights = [f[1] for f in FISH]
        boost_note = ""
        if u["items"].get("鱼饵", 0) > 0:
            u["items"]["鱼饵"] -= 1
            if u["items"]["鱼饵"] <= 0:
                del u["items"]["鱼饵"]
            weights = [w * (2.0 if f[3] in ("稀有", "史诗", "传说") else 1.0) for w, f in zip(weights, FISH)]
            boost_note = "（用了鱼饵）"
        if u.pop("buff_luck", False):
            weights = [w * (2.0 if f[3] in ("史诗", "传说") else 1.0) for w, f in zip(weights, FISH)]
            boost_note += "（幸运符生效）"
        fish = r.choices(FISH, weights=weights)[0]
        name, _, price, rarity = fish
        u["fish"][name] = u["fish"].get(name, 0) + 1
        new_dex = name not in u["fish_dex"]
        if new_dex:
            u["fish_dex"].append(name)
        aff = gain_affection(s, ctx, 1)
        text = (f"🎣 {name_of(ctx)} 钓到了「{name}」（{rarity}，售价{price}）{boost_note}"
                + ("，图鉴新解锁！" if new_dex else "")
                + f"\n鱼篓共{sum(u['fish'].values())}条，/钓鱼 卖鱼 换金币。")
        if aff:
            text += "\n" + aff
        return text
    return FISHING_HELP

# ---------------------------------------------------------------- 结婚/群老婆
MARRY_HELP = ("💍 结婚/群老婆（只抽近期发言且玩过的人，不@潜水党；对方可拒绝）：\n"
    f"/结婚 群老婆 随机抽一位近期活跃群友求婚（每日{MARRY_DAILY}次）\n"
    "/结婚 求婚 @群友 直接求婚\n"
    "/结婚 接受|拒绝 处理收到的求婚\n"
    "/结婚 状态 看婚姻状态\n"
    "/结婚 离婚 提出离婚（再 /结婚 离婚 确认 生效）")

def cmd_marry(ctx, arg, s):
    gk, g = group_of(ctx, s)
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "状态"
    if head in ("状态", "status", ""):
        if u.get("spouse"):
            days = max(0, int((now_ts() - u["spouse"].get("since", now_ts())) // 86400))
            return f"💍 {name_of(ctx)} 的配偶是 {u['spouse']['name']}，结婚{days}天了。"
        pend = [p for p in g["proposals"] if p["to_uid"] == uid_of(ctx) and p["expires"] > now_ts()]
        if pend:
            return f"💍 你还没结婚。{pend[-1]['from_name']} 正在向你求婚，/结婚 接受 或 /结婚 拒绝。"
        return "💍 你还没结婚，/结婚 群老婆 抽一位，或 /结婚 求婚 @群友。"
    if head in ("接受", "拒绝"):
        pend = [p for p in g["proposals"] if p["to_uid"] == uid_of(ctx) and p["expires"] > now_ts()]
        if not pend:
            return "没有等你处理的求婚。"
        p = pend[-1]
        g["proposals"].remove(p)
        proposer = user_of(s, p["from_uid"], p["from_name"])
        if head == "拒绝":
            return f"💔 {name_of(ctx)} 拒绝了 {p['from_name']} 的求婚。缘分未到，再接再厉。"
        if u.get("spouse") or proposer.get("spouse"):
            return "有一方已经结婚了，这桩婚事作罢。"
        since = now_ts()
        u["spouse"] = {"uid": p["from_uid"], "name": p["from_name"], "since": since}
        proposer["spouse"] = {"uid": uid_of(ctx), "name": name_of(ctx), "since": since}
        aff = gain_affection(s, ctx, 3)
        return f"💍🎉 {p['from_name']} 和 {name_of(ctx)} 结婚啦！祝百年好合。" + ("\n" + aff if aff else "")
    if head == "离婚":
        if not u.get("spouse"):
            return "你还没结婚，离什么婚。"
        if len(parts) > 1 and parts[1] == "确认":
            if not u.get("pending_divorce") or u["pending_divorce"] <= now_ts():
                u["pending_divorce"] = None
                return "先 /结婚 离婚 提出，2分钟内再 /结婚 离婚 确认，不能直接确认。"
            spouse = user_of(s, u["spouse"]["uid"], u["spouse"]["name"])
            spouse_name = u["spouse"]["name"]
            if spouse.get("spouse") and spouse["spouse"]["uid"] == uid_of(ctx):
                spouse["spouse"] = None
            u["spouse"] = None
            u["pending_divorce"] = None
            return f"💔 {name_of(ctx)} 和 {spouse_name} 离婚了，各自安好。"
        u["pending_divorce"] = now_ts() + 120
        return f"确认要和 {u['spouse']['name']} 离婚？2分钟内 /结婚 离婚 确认 生效，不确认就当没说。"
    if head in ("群老婆", "抽老婆", "求婚"):
        if u.get("spouse"):
            return f"你已经和 {u['spouse']['name']} 结婚了，先 /结婚 离婚 才能再求婚。"
        if any(p["from_uid"] == uid_of(ctx) and p["expires"] > now_ts() for p in g["proposals"]):
            return "你已经有一桩求婚在等回复了，先等对方 /结婚 接受 或拒绝。"
        if head == "求婚":
            target = mention_target(ctx)
            if not target:
                return "用法：/结婚 求婚 @群友"
        else:
            if limit_hit(ctx, u, "marry_draw", MARRY_DAILY):
                return f"你今天抽群老婆满{MARRY_DAILY}次了，明天再抽。"
            # 只抽近期发言(prev_speakers)且玩过本模块的人,不@潜水党
            pool = []
            for p in ctx.get("prev_speakers") or []:
                puid = str(p.get("uid") or "")
                if not puid or puid == uid_of(ctx) or p.get("bot"):
                    continue
                pu = s["users"].get(puid)
                if pu and pu.get("played") and not pu.get("spouse"):
                    pool.append({"uid": puid, "name": str(p.get("name") or pu.get("name") or "群友")[:64],
                                 "raw_id": p.get("raw_id")})
            if not pool:
                return "近期发言的群友里还没有玩过这个玩法且单身的人，抽不到。先让大家玩起来，或 /结婚 求婚 @群友 直接求。"
            daily_inc(u, "marry_draw")
            target = rng(s).choice(pool)
        tv = user_of(s, target["uid"], target["name"], target.get("raw_id"))
        if tv.get("spouse"):
            return f"{target['name']} 已经结婚了（配偶 {tv['spouse']['name']}），换个人吧。"
        pid = next_id(s, "W")
        g["proposals"].append({"id": pid, "from_uid": uid_of(ctx), "from_name": name_of(ctx),
                               "to_uid": target["uid"], "to_name": target["name"],
                               "expires": now_ts() + 600})
        kind = "抽中群老婆" if head != "求婚" else "求婚"
        return (f"💍 {name_of(ctx)} {kind}：{target['name']}！{target['name']} 10分钟内 "
                f"/结婚 接受 就成亲，/结婚 拒绝 就婉拒（不回复自动过期）。")
    return MARRY_HELP

# ---------------------------------------------------------------- 好感度
def cmd_affection(ctx, arg, s):
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split()
    head = parts[0] if parts else ""
    if head in ("互动", "摸头", "聊天"):
        if limit_hit(ctx, u, "aff_interact", 3):
            return f"今天已经和我互动3次啦，好感{u['affection']}（{affection_label(u)}），明天再来。"
        daily_inc(u, "aff_interact")
        pts = rng(s).randint(2, 5)
        if not rb(ctx):
            pts = min(pts, max(0, 15 - daily_count(u, "aff_gain")))
        if pts <= 0:
            return f"今天好感已经涨满15点了，好感{u['affection']}（{affection_label(u)}），明天再来。"
        old = u["affection"]
        u["affection"] = old + pts
        daily_inc(u, "aff_gain", pts)
        notes = []
        for need, label in AFFECTION_LEVELS:
            if old < need <= u["affection"] and need > 0:
                title = f"好感·{label}"
                if title not in u["titles"]:
                    u["titles"].append(title)
                paid, note = mint(s, ctx, uid_of(ctx), name_of(ctx), need // 2, "好感里程碑")
                notes.append(f"💗 好感达到「{label}」，解锁称号「{title}」" + (f"，奖励{paid}金币{note}" if paid else note))
        lines = [f"💗 和锐喵互动，好感+{pts}，现在{u['affection']}（{affection_label(u)}）。"]
        nxt = next(((need, lab) for need, lab in AFFECTION_LEVELS if u["affection"] < need), None)
        if nxt:
            lines.append(f"距离「{nxt[1]}」还差{nxt[0]-u['affection']}点。钓鱼/收集/决斗也会涨好感。")
        lines += notes
        return "\n".join(lines)
    nxt = next(((need, lab) for need, lab in AFFECTION_LEVELS if u["affection"] < need), None)
    return (f"💗 {name_of(ctx)} 与锐喵的好感：{u['affection']}（{affection_label(u)}）"
            + (f"，距离「{nxt[1]}」还差{nxt[0]-u['affection']}点。" if nxt else "，已经最高了。")
            + "\n/好感 互动 每日3次涨好感，钓鱼/收集/决斗/结婚也会涨；里程碑解锁称号和金币。")

# ---------------------------------------------------------------- 集章券
STAMPS_HELP = ("🎫 集章券（跨活动盖章，集满5枚不同活动章换券）：\n"
    "/集章 列表 看可盖章的活动\n"
    "/集章 创建 <活动名> 创建活动（仅主人/管理员）\n"
    "/集章 盖章 <活动名> 盖章（同一活动只能盖一次，防刷）\n"
    "/集章 查看 看自己的章和券\n"
    "/集章 兑换 <券名> 用券（称号试用/点歌优先/免排队）")

def cmd_stamps(ctx, arg, s):
    u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "查看"
    rest = parts[1].strip() if len(parts) > 1 else ""
    acts = s["stamps_activities"]
    if head in ("列表", "list"):
        if not acts:
            return "还没有集章活动，主人/管理员 /集章 创建 <活动名> 开一个。"
        return "🎫 集章活动：\n" + "\n".join(
            f"· {name}{'（已盖）' if name in u['stamps'] else ''}" for name in acts)
    if head == "创建":
        if not is_admin(ctx):
            return "创建集章活动只能由主人或群管理员操作。"
        if not rest or len(rest) > 30:
            return "用法：/集章 创建 <活动名>（30字内）"
        if rest in acts:
            return f"活动「{rest}」已经有了。"
        acts[rest] = {"creator": name_of(ctx), "ts": now_ts()}
        return f"🎫 集章活动「{rest}」创建成功，群友 /集章 盖章 {rest} 盖章。"
    if head in ("盖章", "stamp"):
        if rest not in acts:
            return f"没有活动「{rest}」，/集章 列表 看可盖的。"
        if rest in u["stamps"]:
            return f"「{rest}」你已经盖过章了，同一活动只能盖一次。"
        u["stamps"].append(rest)
        text = f"🎫 盖章成功：「{rest}」，你已集{len(u['stamps'])}枚章。"
        if len(u["stamps"]) % 5 == 0:
            u["coupons"].append("集章券")
            text += f"\n🎉 集满{len(u['stamps'])}枚，获得「集章券」×1！/集章 兑换 称号试用|点歌优先|免排队 使用。"
        return text
    if head in ("兑换", "用券"):
        if "集章券" not in u["coupons"]:
            return "你没有集章券，集满5枚不同活动章可得一张。"
        if rest not in ("称号试用", "点歌优先", "免排队"):
            return "用法：/集章 兑换 称号试用|点歌优先|免排队"
        u["coupons"].remove("集章券")
        if rest == "称号试用":
            u["temp_title"] = {"title": "集章达人", "until": now_ts() + 7 * 86400}
            u["equipped_title"] = "集章达人"
            return "🎫 已兑换称号试用：限时称号「集章达人」7天，已自动装备。"
        u["perks"].append({"perk": rest, "ts": now_ts(), "used": False})
        return f"🎫 已兑换「{rest}」权益一次，已记录，下次{rest}时出示即可（一人一券，不催用）。"
    if head in ("查看", "我的", ""):
        return (f"🎫 {name_of(ctx)} 的集章：{len(u['stamps'])}枚"
                + (f"（{'、'.join(u['stamps'])}）" if u["stamps"] else "")
                + f"\n券：{'、'.join(u['coupons']) if u['coupons'] else '无'}"
                + f"\n距离下一张券还差{5 - len(u['stamps']) % 5}枚章。")
    return STAMPS_HELP

# ---------------------------------------------------------------- 过期清理(当前群,托管退款/结算)
def cleanup(ctx, s):
    gk, g = group_of(ctx, s)
    now = now_ts()
    # 决斗过期退款
    for d in list(g["duels"]):
        if d.get("status") == "pending" and d["expires"] <= now:
            notice(s, gk, _refund_duel(s, g, d, "已过期"))
    # 红包过期退回剩余
    for rp in list(g["redpackets"]):
        if rp.get("status") == "open" and rp["expires"] <= now:
            if rp["remaining"] > 0:
                ok, msg, _ = adjust(rp["sender_name"], rp["sender_uid"], rp["remaining"], allow_negative=True)
                if ok:
                    notice(s, gk, f"🧧 红包[{rp['id']}]过期未抢完，剩余{rp['remaining']}金币已退回 {rp['sender_name']}。")
                    rp["status"] = "expired"
                else:
                    notice(s, gk, f"🧧 红包[{rp['id']}]过期退款失败（{msg}），托管还在，稍后重试。")
                    rp["expires"] = now + 3600
            else:
                rp["status"] = "expired"
    # 拍卖过期自动结算(只播成交/流拍一条)
    for l in list(g["market"]):
        if l["kind"] == "auction" and l.get("status") == "live" and l["expires"] <= now:
            notice(s, gk, _settle_auction(ctx, s, gk, g, l, ja=_is_ja(ctx)))
        elif l["kind"] == "fixed" and l["expires"] <= now:
            add_card(user_of(s, l["seller_uid"], l["seller_name"]), l["char"])
            g["market"].remove(l)
            if _is_ja(ctx):
                notice(s, gk, f"🏪 出品[{l['id']}]「{_char_disp(l['char'], ja=True)}」は期限切れで取り下げられ、カードは出品者 {l['seller_name']} に戻りました。")
            else:
                notice(s, gk, f"🏪 挂单[{l['id']}]「{l['char']}」过期下架，卡退回卖家 {l['seller_name']}。")
    # 求婚/roll/刷新过期静默清理
    g["proposals"] = [p for p in g["proposals"] if p["expires"] > now]
    if g.get("roll_active") and g["roll_active"]["expires"] <= now:
        g["roll_active"] = None
    if g.get("spawn_active") and g["spawn_active"]["expires"] <= now:
        g["spawn_active"] = None

HANDLERS = {
    "spawn_check": cmd_spawn_check,
    "collect": cmd_collect,
    "market": cmd_market,
    "duel": cmd_duel,
    "rob": cmd_rob,
    "jail": cmd_jail,
    "redpacket": cmd_redpacket,
    "transfer": cmd_transfer,
    "shop": cmd_shop,
    "inventory": cmd_inventory,
    "lottery": cmd_lottery,
    "fishing": cmd_fishing,
    "marry": cmd_marry,
    "affection": cmd_affection,
    "stamps": cmd_stamps,
}

def main():
    argv = sys.argv[1:]
    if not argv or argv[0] not in HANDLERS:
        emit({"ok": False, "error": "未知命令。可用：" + "/".join(HANDLERS)})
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
    try:
        s = load_state()
        prune(s)
        gk, g = group_of(ctx, s)
        if cmd != "spawn_check":
            u = user_of(s, uid_of(ctx), name_of(ctx), ctx.get("raw_id"))
            u["played"] = True
            u["groups"][gk] = now_ts()
            cleanup(ctx, s)
        result = HANDLERS[cmd](ctx, arg, s)
        save_state(s)
    except Fail as e:
        if s is not None:
            save_state(s)
        emit({"ok": False, "error": str(e)})
    if isinstance(result, str):
        result = {"ok": True, "text": result}
    if cmd != "spawn_check" and s is not None:
        notes = s["notices"].pop(group_key(ctx), [])
        if notes:
            # notices 已在 save 前? 这里补存一次清掉队列
            save_state(s)
            result = dict(result)
            result["text"] = "\n".join(notes) + ("\n" + result["text"] if result.get("text") else "")
    if AP_MODE.get("mode"):
        result = dict(result)
        result["ap_mode"] = AP_MODE["mode"]
    emit(result)

if __name__ == "__main__":
    main()
