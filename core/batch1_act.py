#!/usr/bin/env python3
# QQ 锐喵第一批复刻 活动经济+游戏工具模块
# CLI: python3 batch1_act.py <cmd> --ctx '<json>' --arg '<参数>'
# ctx: platform, group_key, group_kind, uid, name, rule_break,
#      mentions[{uid,name,bot,owner}], is_owner, behavior(可选)
# 输出一行JSON {ok,text} / {ok:false,error}
# 状态 data/batch1_act_state.json (0600原子写+flock; env BATCH1_STATE_PATH覆盖供自测)
# 金币 subprocess economy.py adjust --name --uid --delta (协调者实现,余额不足ok:false)
# env BATCH1_DRY_COINS=1 跳过记账; 多人结算逐个adjust,失败回滚,回滚失败明说
# 敌人 data/batch1/enemy_index.json; 材料反查运行时读 data/plugin/*_characters.json
import fcntl, json, os, re, secrets, subprocess, sys
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
if BASE not in sys.path:
	sys.path.insert(0, BASE)
import ja_content as _jac  # 敌人/攒抽 日文映射(2026-12-18)
STATE_PATH = os.environ.get("BATCH1_STATE_PATH") or os.path.join(BASE, "data", "batch1_act_state.json")
ENEMY_PATH = os.environ.get("BATCH1_ENEMY_PATH") or os.path.join(BASE, "data", "batch1", "enemy_index.json")
ECONOMY = os.path.join(BASE, "core", "economy.py")
DRY = os.environ.get("BATCH1_DRY_COINS") == "1" and bool(os.environ.get("BATCH1_STATE_PATH"))  # 生产禁用假账: 须隔离状态路径
TZ = ZoneInfo("Asia/Shanghai")
NOTES = []
THANKS_DAILY = 5
THANKS_COIN = 2
PREDICT_CAP = 500
PREDICT_CAP_RB = 5000
PREDICT_REFUND_DAYS = 7

class Fail(Exception):
	pass

def emit(obj):
	print(json.dumps(obj, ensure_ascii=False))
	sys.exit(0)

def now():
	return datetime.now(TZ)

def today():
	from datetime import timedelta as _td
	return (now() - _td(hours=4)).strftime("%Y-%m-%d")  # 4点日界

def load_state():
	if not os.path.exists(STATE_PATH):
		return {"groups": {}, "users": {}, "thanks": {}}
	try:
		with open(STATE_PATH, encoding="utf-8") as f:
			s = json.load(f)
	except (OSError, json.JSONDecodeError):
		raise Fail("活动模块状态文件损坏，暂时用不了，请联系主人处理。")
	if not isinstance(s, dict):
		raise Fail("活动模块状态文件格式异常，请联系主人处理。")
	for k in ("groups", "users", "thanks"):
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

def prune(s):
	for d in list(s["thanks"]):
		if (now().date() - datetime.strptime(d, "%Y-%m-%d").date()).days > 7:
			del s["thanks"][d]
	for u in s["users"].values():
		for key in ("daily", "tasks_claimed"):
			for d in list(u.get(key, {})):
				if (now().date() - datetime.strptime(d, "%Y-%m-%d").date()).days > 14:
					del u[key][d]

def uid_of(ctx):
	return str(ctx.get("uid") or "").strip() or f"name:{ctx.get('name') or '匿名'}"

def name_of(ctx):
	return str(ctx.get("name") or "匿名").strip()[:64] or "匿名"

def group_of(ctx, s):
	gk = str(ctx.get("group_key") or "").strip()
	if not gk:
		gk = f"{ctx.get('platform') or 'qq'}:private:{uid_of(ctx)}"
	g = s["groups"].setdefault(gk, {})
	for k in ("signup", "giveaway", "predict"):
		g.setdefault(k, None)
	return gk, g

def user_of(s, uid, name):
	u = s["users"].setdefault(uid, {"name": name, "behaviors": {}, "daily": {}, "achievements": [], "tasks_claimed": {}})
	if name:
		u["name"] = name
	return u

def is_creator(ctx, obj):
	return bool(ctx.get("is_owner")) or uid_of(ctx) == obj.get("creator_uid")

def adjust(name, uid, delta, allow_negative=False):
	if delta == 0 or DRY:
		return True, ""
	cmd = [sys.executable, ECONOMY, "adjust", "--name", str(name or "匿名"), "--delta", str(int(delta))]
	if uid and not str(uid).startswith("name:"):
		cmd += ["--uid", str(uid)]
	if allow_negative:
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
	return False, "金币系统无有效返回（adjust可能尚未上线）"

def pay_many(payments):
	done = []
	for name, uid, delta in payments:
		ok, msg = adjust(name, uid, delta)
		if not ok:
			rb_fail = []
			for n2, u2, d2 in reversed(done):
				ok2, _ = adjust(n2, u2, -d2)
				if not ok2:
					rb_fail.append(f"{n2}({d2:+d})")
			note = f"金币结算失败：{name} {delta:+d} 未成功（{msg}），已回滚前面{len(done)}笔。"
			if rb_fail:
				note += f"回滚也失败：{'、'.join(rb_fail)}，请主人手动核对！"
			return False, note
		done.append((name, uid, delta))
	return True, ""

# ---------- tasks / achievements ----------
BEHAVIOR_ALIASES = {
	"签到": "signin", "signin": "signin", "sign": "signin",
	"打工": "work", "work": "work",
	"玩游戏": "game", "游戏": "game", "game": "game", "小游戏": "game",
	"21点": "game", "blackjack": "game", "轮盘": "game", "russian": "game",
	"俄罗斯轮盘": "game", "抽卡": "game", "gacha": "game", "塔罗": "game",
	"报名": "signup_join", "signup_join": "signup_join", "signup": "signup_join",
	"抽奖": "giveaway_join", "giveaway_join": "giveaway_join", "giveaway": "giveaway_join",
	"感谢": "thanks_give", "thanks_give": "thanks_give", "thanks": "thanks_give",
	"被感谢": "thanks_received", "thanks_received": "thanks_received",
	"预测": "predict_bet", "predict_bet": "predict_bet", "predict": "predict_bet",
	"预测获胜": "predict_win", "predict_win": "predict_win",
	"抽奖中奖": "giveaway_win", "giveaway_win": "giveaway_win",
	"查敌人": "enemy_query", "enemy_query": "enemy_query", "enemy": "enemy_query", "反查": "enemy_query",
	"攒抽": "pullplan", "pullplan": "pullplan", "规划": "pullplan",
}
GAME_BEHAVIORS = {"game", "predict_bet", "giveaway_join", "signup_join"}
SOCIAL_BEHAVIORS = {"signup_join", "giveaway_join", "thanks_give", "predict_bet"}
QUERY_BEHAVIORS = {"enemy_query", "pullplan"}
DAILY_TASKS = [
	("signin", "每日签到", {"signin"}, 1, 20),
	("work", "打工一次", {"work"}, 1, 20),
	("game", "玩一次游戏/活动（预测·抽奖·报名·小游戏）", GAME_BEHAVIORS, 1, 20),
	("thanks", "送出一条小鱼干感谢", {"thanks_give"}, 1, 15),
	("query", "查一次敌人/材料/攒抽规划", QUERY_BEHAVIORS, 1, 10),
]
DAILY_BONUS = 50
ACHIEVEMENTS = [
	("first_signin", "初来乍到", "累计签到1次", {"signin"}, 1, 30),
	("signin_7", "一周全勤", "累计签到7次", {"signin"}, 7, 80),
	("signin_30", "月度劳模", "累计签到30次", {"signin"}, 30, 200),
	("work_10", "打工新星", "累计打工10次", {"work"}, 10, 60),
	("work_50", "打工皇帝", "累计打工50次", {"work"}, 50, 200),
	("game_20", "游戏达人", "累计玩游戏/活动20次", GAME_BEHAVIORS, 20, 100),
	("thanks_give_10", "小鱼干派送员", "累计送出10条感谢", {"thanks_give"}, 10, 60),
	("thanks_give_50", "感谢大使", "累计送出50条感谢", {"thanks_give"}, 50, 200),
	("thanks_recv_10", "人气王", "累计收到10条感谢", {"thanks_received"}, 10, 80),
	("predict_10", "预言家学徒", "累计参与预测10次", {"predict_bet"}, 10, 60),
	("predict_win_1", "初露锋芒", "预测获胜1次", {"predict_win"}, 1, 50),
	("predict_win_5", "神机妙算", "预测获胜5次", {"predict_win"}, 5, 150),
	("giveaway_10", "抽奖常客", "累计报名抽奖10次", {"giveaway_join"}, 10, 60),
	("giveaway_win_1", "欧皇附体", "抽奖中奖1次", {"giveaway_win"}, 1, 100),
	("signup_10", "活动积极分子", "累计报名活动10次", {"signup_join"}, 10, 60),
	("enemy_20", "图鉴收藏家", "累计反查20次", {"enemy_query"}, 20, 60),
	("pullplan_5", "规划大师", "累计攒抽规划5次", {"pullplan"}, 5, 50),
	("social_30", "群聊之星", "累计社交活动30次（报名/抽奖/感谢/预测）", SOCIAL_BEHAVIORS, 30, 120),
]

def _sum_behaviors(counts, behaviors):
	return sum(counts.get(b, 0) for b in behaviors)

def check_rewards(s, uid, name):
	u = user_of(s, uid, name)
	t = today()
	daily = u["daily"].setdefault(t, {})
	claimed = u["tasks_claimed"].setdefault(t, [])
	for tid, title, behaviors, goal, coin in DAILY_TASKS:
		if tid not in claimed and _sum_behaviors(daily, behaviors) >= goal:
			ok, msg = adjust(name, uid, coin)
			if ok:
				claimed.append(tid)
				NOTES.append(f"每日任务「{title}」完成，+{coin}金币")
			else:
				NOTES.append(f"每日任务「{title}」已完成但金币发放失败（{msg}），稍后再查任务可重试")
	if "all" not in claimed and all(tid in claimed for tid, *_ in DAILY_TASKS):
		ok, msg = adjust(name, uid, DAILY_BONUS)
		if ok:
			claimed.append("all")
			NOTES.append(f"今日任务全清，额外+{DAILY_BONUS}金币")
	for aid, title, desc, behaviors, goal, coin in ACHIEVEMENTS:
		if aid not in u["achievements"] and _sum_behaviors(u["behaviors"], behaviors) >= goal:
			ok, msg = adjust(name, uid, coin)
			if ok:
				u["achievements"].append(aid)
				NOTES.append(f"{name} 解锁成就「{title}」（{desc}），+{coin}金币")
			else:
				NOTES.append(f"成就「{title}」已达成但金币发放失败（{msg}），稍后重试")

def record_behavior(s, uid, name, behavior):
	b = BEHAVIOR_ALIASES.get(str(behavior).strip(), str(behavior).strip())
	if not b:
		return
	u = user_of(s, uid, name)
	u["behaviors"][b] = u["behaviors"].get(b, 0) + 1
	d = u["daily"].setdefault(today(), {})
	d[b] = d.get(b, 0) + 1
	check_rewards(s, uid, name)

# ---------- signup ----------
def parse_slots(text):
	slots, bad = [], []
	for tok in re.split(r"[,，、\s]+", text.strip()):
		if not tok:
			continue
		m = re.match(r"^(.+?)(?:[:：xX×*](\d+))?$", tok)
		if not m:
			bad.append(tok)
			continue
		cap = int(m.group(2)) if m.group(2) else 1
		if not (1 <= cap <= 100):
			bad.append(tok)
			continue
		slots.append((m.group(1).strip(), cap))
	return slots, bad

def signup_card(su):
	lines = [f"报名中（发起：{su['creator_name']}）"]
	for slot in su["slots"]:
		names = "、".join(m["name"] for m in slot["members"]) or "（空）"
		lines.append(f"· {slot['name']} {len(slot['members'])}/{slot['cap']}：{names}")
		if slot["waitlist"]:
			lines.append(f" 候补：{'、'.join(m['name'] for m in slot['waitlist'])}")
	lines.append("报名：/报名 槽位名；退出：/退出报名")
	return "\n".join(lines)

def cmd_signup_create(ctx, arg, s):
	_, g = group_of(ctx, s)
	if g["signup"]:
		raise Fail(f"本群已有活动「{g['signup']['title']}」在报名，先看报名状态，或让发起人关闭报名。")
	arg = (arg or "").strip()
	if not arg:
		raise Fail("用法：/发起报名 标题 槽位1:数量,槽位2:数量（如：/发起报名 熊坑 车头:2,输出:6）")
	if "|" in arg or "｜" in arg:
		title, rest = [p.strip() for p in re.split(r"[|｜]", arg, maxsplit=1)]
	else:
		parts = arg.split(None, 1)
		if len(parts) == 2 and not re.search(r"[:：xX×*]\d+$", parts[0]):
			title, rest = parts[0], parts[1]
		else:
			title, rest = "活动报名", arg
	slots, bad = parse_slots(rest)
	if bad or not slots:
		raise Fail(f"槽位没看懂：{'、'.join(bad) if bad else rest}。用法：/发起报名 熊坑 车头:2,输出:6（槽位名:数量）")
	if len(slots) > 20:
		raise Fail("槽位太多了（最多20个）。")
	names = [n for n, _ in slots]
	if len(set(names))!= len(names):
		raise Fail("槽位名有重复，改一下再发。")
	g["signup"] = {"id": "su" + secrets.token_hex(6), "title": title[:40], "creator_uid": uid_of(ctx), "creator_name": name_of(ctx), "created": now().isoformat(timespec="seconds"), "slots": [{"name": n, "cap": c, "members": [], "waitlist": []} for n, c in slots]}
	return signup_card(g["signup"])

def _find_slot(su, arg):
	arg = (arg or "").strip()
	if not arg:
		if len(su["slots"]) == 1:
			return su["slots"][0]
		raise Fail("报哪个槽位？可选：" + "、".join(f"{x['name']}({len(x['members'])}/{x['cap']})" for x in su["slots"]))
	for slot in su["slots"]:
		if slot["name"] == arg:
			return slot
	hits = [x for x in su["slots"] if arg in x["name"] or x["name"] in arg]
	if len(hits) == 1:
		return hits[0]
	raise Fail(f"没有「{arg}」这个槽位。可选：" + "、".join(x["name"] for x in su["slots"]))

def cmd_signup_join(ctx, arg, s):
	_, g = group_of(ctx, s)
	su = g["signup"]
	if not su:
		raise Fail("本群现在没有报名活动。发起：/发起报名 标题 槽位:数量")
	uid, name = uid_of(ctx), name_of(ctx)
	for slot in su["slots"]:
		if any(m["uid"] == uid for m in slot["members"]):
			raise Fail(f"你已经在「{slot['name']}」里了，想换先退出报名。")
		if any(m["uid"] == uid for m in slot["waitlist"]):
			raise Fail(f"你已经在「{slot['name']}」候补里了，想换先退出报名。")
	slot = _find_slot(su, arg)
	if len(slot["members"]) < slot["cap"]:
		slot["members"].append({"uid": uid, "name": name})
		text = f"{name} 报名「{su['title']}」·{slot['name']} 成功（{len(slot['members'])}/{slot['cap']}）"
	else:
		slot["waitlist"].append({"uid": uid, "name": name})
		text = f"{name}，「{slot['name']}」满员了，你排候补第{len(slot['waitlist'])}位，有人退出会自动递补并点名。"
	recorded = su.setdefault("behavior_recorded", [])
	if uid not in recorded:  # 退出重进不刷成就: 同一活动只记一次
		recorded.append(uid)
		record_behavior(s, uid, name, "signup_join")
	return text

def cmd_signup_leave(ctx, arg, s):
	_, g = group_of(ctx, s)
	su = g["signup"]
	if not su:
		raise Fail("本群现在没有报名活动。")
	uid, name = uid_of(ctx), name_of(ctx)
	for slot in su["slots"]:
		for lst_name in ("members", "waitlist"):
			lst = slot[lst_name]
			hit = [m for m in lst if m["uid"] == uid]
			if hit:
				lst.remove(hit[0])
				text = f"{name} 已退出「{su['title']}」·{slot['name']}" + ("候补" if lst_name == "waitlist" else "")
				if lst_name == "members" and slot["waitlist"]:
					nxt = slot["waitlist"].pop(0)
					slot["members"].append(nxt)
					text += f"\n候补递补：@{nxt['name']} 补进「{slot['name']}」（{len(slot['members'])}/{slot['cap']}），别错过！"
				return text
	raise Fail("你不在当前报名名单里。")

def cmd_signup_list(ctx, arg, s):
	_, g = group_of(ctx, s)
	if not g["signup"]:
		return "本群现在没有报名活动。发起：/发起报名 标题 槽位:数量（如 熊坑 车头:2,输出:6）"
	return signup_card(g["signup"])

def cmd_signup_close(ctx, arg, s):
	_, g = group_of(ctx, s)
	su = g["signup"]
	if not su:
		raise Fail("本群现在没有报名活动。")
	if not is_creator(ctx, su):
		raise Fail(f"只有发起人（{su['creator_name']}）或主人能关闭报名。")
	card = signup_card(su)
	g["signup"] = None
	return f"报名已关闭。最终名单：\n{card}"

# ---------- giveaway ----------
def giveaway_card(gv):
	lines = [f"{gv['prize']}（发起：{gv['creator_name']}）"]
	if gv["pool"]:
		lines.append(f"金币奖池：{gv['pool']}（发起人出资托管）")
	lines.append(f"已报名：{len(gv['participants'])}人")
	if gv.get("winner"):
		lines.append(f"中奖者：{gv['winner']['name']}")
	elif gv["participants"]:
		lines.append("名单：" + "、".join(p["name"] for p in gv["participants"][:30]) + ("…" if len(gv["participants"]) > 30 else ""))
	return "\n".join(lines)

def cmd_giveaway_create(ctx, arg, s):
	_, g = group_of(ctx, s)
	gv = g["giveaway"]
	if gv and not gv.get("winner"):
		raise Fail(f"本群已有抽奖「{gv['prize']}」进行中（{len(gv['participants'])}人报名），先开奖再发起新的。")
	arg = (arg or "").strip()
	if not arg:
		raise Fail("用法：/发起抽奖 奖品 [金币奖池]（如：/发起抽奖 月卡 500，奖池从发起人金币扣）")
	pool = 0
	prize = arg
	m = re.search(r"(\d+)\s*(?:金币|币)?\s*$", arg)
	if m and m.start() > 0:
		pool = int(m.group(1))
		prize = arg[:m.start()].strip().rstrip(",，")
	if not prize:
		raise Fail("奖品名不能为空。用法：/发起抽奖 奖品 [金币奖池]")
	if pool > 100000:
		raise Fail("奖池太大了（最多100000金币）。")
	uid, name = uid_of(ctx), name_of(ctx)
	if pool:
		ok, msg = adjust(name, uid, -pool)
		if not ok:
			raise Fail(f"奖池托管失败，没扣成：{msg}（余额不够就减小奖池）")
	g["giveaway"] = {"prize": prize[:60], "pool": pool, "creator_uid": uid, "creator_name": name, "participants": [], "winner": None, "created": now().isoformat(timespec="seconds")}
	return f"抽奖开始：{prize}" + (f"，金币奖池{pool}（已从{name}托管）" if pool else "") + "\n报名：/参加抽奖（只回人数，不刷屏）；开奖由发起人 /开奖"

def cmd_giveaway_join(ctx, arg, s):
	_, g = group_of(ctx, s)
	gv = g["giveaway"]
	if not gv or gv.get("winner"):
		raise Fail("本群现在没有进行中的抽奖。发起：/发起抽奖 奖品 [金币奖池]")
	uid, name = uid_of(ctx), name_of(ctx)
	if uid == gv["creator_uid"]:
		raise Fail("发起人就不用报名啦，等大家来抽。")
	if any(p["uid"] == uid for p in gv["participants"]):
		return f"{name} 已经报过名了（当前{len(gv['participants'])}人）。"
	gv["participants"].append({"uid": uid, "name": name})
	record_behavior(s, uid, name, "giveaway_join")
	return f"报名成功，当前{len(gv['participants'])}人参与「{gv['prize']}」抽奖。"

def _draw(ctx, s, reroll):
	_, g = group_of(ctx, s)
	gv = g["giveaway"]
	if not gv:
		raise Fail("本群现在没有抽奖。")
	if not is_creator(ctx, gv):
		raise Fail(f"只有发起人（{gv['creator_name']}）或主人能开奖/重抽。")
	if reroll and not gv.get("winner"):
		raise Fail("还没开过奖，先 /开奖。")
	if not reroll and gv.get("winner"):
		raise Fail(f"已经开过奖了，中奖者{gv['winner']['name']}。要重抽用 /重抽。")
	people = gv["participants"]
	if reroll and len(people) > 1:
		people = [p for p in people if p["uid"]!= gv["winner"]["uid"]]
	if not people:
		raise Fail("还没有人报名，没法开奖。")
	winner = secrets.choice(people)
	payments = []
	if gv["pool"]:
		if reroll and gv["winner"]["uid"]!= winner["uid"]:
			payments.append((gv["winner"]["name"], gv["winner"]["uid"], -gv["pool"]))
			payments.append((winner["name"], winner["uid"], gv["pool"]))
		elif not reroll:
			payments.append((winner["name"], winner["uid"], gv["pool"]))
	if payments:
		ok, msg = pay_many(payments)
		if not ok:
			raise Fail(msg + "抽奖状态未变更。" + ("（重抽需先收回原中奖者奖池，对方金币不够就收不回）" if reroll else ""))
	old = gv.get("winner")
	gv["winner"] = winner
	record_behavior(s, winner["uid"], winner["name"], "giveaway_win")
	text = f"{'重抽' if reroll else '开奖'}！「{gv['prize']}」中奖者：@{winner['name']}（{len(gv['participants'])}人参与）"
	if reroll and old and old["uid"]!= winner["uid"]:
		text += f"\n原中奖者{old['name']}的奖池已收回转给新中奖者。"
	if gv["pool"]:
		text += f"\n金币奖池{gv['pool']}已发到中奖者账上。"
	return text

def cmd_giveaway_list(ctx, arg, s):
	_, g = group_of(ctx, s)
	if not g["giveaway"]:
		return "本群现在没有抽奖。发起：/发起抽奖 奖品 [金币奖池]"
	return giveaway_card(g["giveaway"])

# ---------- thanks ----------
def _thanks_today(s):
	return s["thanks"].setdefault(today(), {"given": {}, "received": {}})

def cmd_thanks_give(ctx, arg, s):
	arg = (arg or "").strip()
	mentions = [m for m in (ctx.get("mentions") or []) if not m.get("bot")]
	uid, name = uid_of(ctx), name_of(ctx)
	if mentions:
		t = mentions[0]
		t_uid = str(t.get("uid") or "").strip() or f"name:{t.get('name')}"
		t_name = str(t.get("name") or "群友").strip()
		reason = re.sub(r"@\S+", "", arg).strip(" ：:，,")
	else:
		m = re.match(r"@(\S+)\s*(.*)$", arg, re.S)
		if not m:
			raise Fail("用法：/感谢 @群友 理由（如：/感谢 @小明 帮忙打熊坑）")
		t_name, reason = m.group(1), m.group(2).strip()
		t_uid = f"name:{t_name}"
	if t_uid == uid or t_name == name:
		raise Fail("不能给自己送小鱼干，夸夸别人吧。")
	if len(reason) < 2:
		raise Fail("必须写理由哦：/感谢 @群友 理由（说清谢什么）")
	th = _thanks_today(s)
	mine = th["given"].setdefault(uid, {"name": name, "used": 0})
	if mine["used"] >= THANKS_DAILY:
		raise Fail(f"今天的{THANKS_DAILY}个小鱼干已经送完啦，明天额度刷新（过期作废、不累积）。")
	mine["used"] += 1
	mine["name"] = name
	recv = th["received"].setdefault(t_uid, {"name": t_name, "count": 0, "reasons": []})
	recv["count"] += 1
	recv["name"] = t_name
	recv["reasons"].append({"from": name, "reason": reason[:60]})
	ok, msg = adjust(t_name, t_uid, THANKS_COIN)
	coin_note = f"（对方+{THANKS_COIN}金币）" if ok else f"（金币奖励发放失败：{msg}，小鱼干照常送达）"
	record_behavior(s, uid, name, "thanks_give")
	record_behavior(s, t_uid, t_name, "thanks_received")
	return f"{name} 送给 @{t_name} 一条小鱼干：{reason[:60]}{coin_note}\n今日剩余额度：{THANKS_DAILY - mine['used']}/{THANKS_DAILY}"

def cmd_thanks_list(ctx, arg, s):
	th = _thanks_today(s)
	uid = uid_of(ctx)
	used = th["given"].get(uid, {}).get("used", 0)
	lines = [f"今日小鱼干（每人每天{THANKS_DAILY}个，过期作废；收到一条+{THANKS_COIN}金币）", f"你今日已送{used}个，剩余{THANKS_DAILY - used}个；收到{th['received'].get(uid, {}).get('count', 0)}条。"]
	rank = sorted(th["received"].values(), key=lambda x: -x["count"])[:10]
	if rank:
		lines.append("今日收到榜：")
		for i, r in enumerate(rank, 1):
			last = r["reasons"][-1] if r["reasons"] else {}
			lines.append(f"{i}. {r['name']} ×{r['count']}" + (f"（最新：{last.get('from','')}「{last.get('reason','')}」）" if last else ""))
	else:
		lines.append("今天还没人收到小鱼干，来送第一条：/感谢 @群友 理由")
	return "\n".join(lines)

# ---------- predict ----------
def predict_card(pr):
	pool = sum(b["amount"] for b in pr["bets"])
	lines = [f"{pr['title']}（发起：{pr['creator_name']}，{'已锁盘' if pr['closed'] else '下注中'}）", f"总奖池：{pool}金币（只娱乐币，单人上限{pr['cap']}，指定的人按更高上限）"]
	for opt in pr["options"]:
		bets = [b for b in pr["bets"] if b["option"] == opt]
		amt = sum(b["amount"] for b in bets)
		odds = f"，赔率约{pool / amt:.2f}" if amt and pool else ""
		lines.append(f"· {opt}：{amt}金币 / {len(bets)}人{odds}")
	return "\n".join(lines)

def cmd_predict_create(ctx, arg, s):
	_, g = group_of(ctx, s)
	if g["predict"]:
		raise Fail(f"本群已有预测「{g['predict']['title']}」未结算，先看预测状态。")
	arg = (arg or "").strip()
	m = re.match(r"^(.*?)[\s：:]+(\S+(?:[/｜|]\S+)+)$", arg)
	if not m:
		raise Fail("用法：/发起预测 题目 选项A/选项B（如：/发起预测 今晚熊坑几点开 8点/9点）")
	title = m.group(1).strip()
	options = [o.strip() for o in re.split(r"[/｜|]", m.group(2)) if o.strip()]
	if not title or not (2 <= len(options) <= 6) or len(set(options))!= len(options):
		raise Fail("题目不能为空，选项要2-6个且不重复：/发起预测 题目 选项A/选项B")
	g["predict"] = {"title": title[:60], "options": options, "bets": [], "closed": False, "cap": PREDICT_CAP, "creator_uid": uid_of(ctx), "creator_name": name_of(ctx), "created": now().isoformat(timespec="seconds")}
	return predict_card(g["predict"]) + "\n下注：/下注 选项 金额"

def _match_option(pr, text):
	text = (text or "").strip()
	for o in pr["options"]:
		if o == text:
			return o
	hits = [o for o in pr["options"] if text and (text in o or o in text)]
	return hits[0] if len(hits) == 1 else None

def cmd_predict_bet(ctx, arg, s):
	_, g = group_of(ctx, s)
	pr = g["predict"]
	if not pr:
		raise Fail("本群现在没有预测。发起：/发起预测 题目 选项A/选项B")
	if pr["closed"]:
		raise Fail("已经锁盘了，不能再下注。")
	arg = (arg or "").strip()
	m = re.match(r"^(\S+)\s+(\d+)$", arg) or re.match(r"^(\d+)\s+(\S+)$", arg)
	if not m:
		raise Fail("用法：/下注 选项 金额（如：/下注 8点 100）")
	if m.group(1).isdigit():
		amount, opt_text = int(m.group(1)), m.group(2)
	else:
		opt_text, amount = m.group(1), int(m.group(2))
	opt = _match_option(pr, opt_text)
	if not opt:
		raise Fail(f"没有「{opt_text}」这个选项。可选：" + "/".join(pr["options"]))
	if amount <= 0:
		raise Fail("金额要大于0。")
	uid, name = uid_of(ctx), name_of(ctx)
	mine = sum(b["amount"] for b in pr["bets"] if b["uid"] == uid)
	cap = PREDICT_CAP_RB if ctx.get("rule_break") else pr["cap"]  # cap按下注者本人, 不按发起人
	if mine + amount > cap:
		raise Fail(f"单人上限{cap}金币，你已投入{mine}，最多再下{cap - mine}。")
	ok, msg = adjust(name, uid, -amount, allow_negative=bool(ctx.get("rule_break")))
	if not ok:
		raise Fail(f"下注扣币失败，没下成：{msg}")
	pr["bets"].append({"uid": uid, "name": name, "option": opt, "amount": amount})
	record_behavior(s, uid, name, "predict_bet")
	pool = sum(b["amount"] for b in pr["bets"])
	return f"{name} 下注「{opt}」{amount}金币（个人累计{mine + amount}，总池{pool}）。"

def cmd_predict_close(ctx, arg, s):
	_, g = group_of(ctx, s)
	pr = g["predict"]
	if not pr:
		raise Fail("本群现在没有预测。")
	if not is_creator(ctx, pr):
		raise Fail(f"只有发起人（{pr['creator_name']}）或主人能锁盘。")
	pr["closed"] = True
	return "已锁盘，不能再下注。\n" + predict_card(pr)

def cmd_predict_settle(ctx, arg, s):
	_, g = group_of(ctx, s)
	pr = g["predict"]
	if not pr:
		raise Fail("本群现在没有预测。")
	if not is_creator(ctx, pr):
		raise Fail(f"只有发起人（{pr['creator_name']}）或主人能结算。")
	win = _match_option(pr, arg or "")
	if not win:
		raise Fail("用法：/结算预测 获胜选项。可选：" + "/".join(pr["options"]))
	pool = sum(b["amount"] for b in pr["bets"])
	winners = [b for b in pr["bets"] if b["option"] == win]
	if not winners:
		payments = [(b["name"], b["uid"], b["amount"]) for b in pr["bets"]]
		if payments:
			ok, msg = pay_many(payments)
			if not ok:
				raise Fail(msg + "预测未结算，请重试。")
		g["predict"] = None
		return f"预测「{pr['title']}」结果：{win}，但没人押中，{pool}金币已全额退回下注者。"
	win_total = sum(b["amount"] for b in winners)
	payouts = {}
	for b in winners:
		v = payouts.setdefault(b["uid"], {"name": b["name"], "stake": 0, "pay": 0})
		v["stake"] += b["amount"]
	for v in payouts.values():
		v["pay"] = pool * v["stake"] // win_total
	remain = pool - sum(v["pay"] for v in payouts.values())
	for v in sorted(payouts.values(), key=lambda x: -x["stake"]):
		if remain <= 0:
			break
		v["pay"] += 1
		remain -= 1
	payments = [(v["name"], uid, v["pay"]) for uid, v in payouts.items() if v["pay"] > 0]
	ok, msg = pay_many(payments)
	if not ok:
		raise Fail(msg + "预测未结算，请重试。")
	g["predict"] = None
	for uid, v in payouts.items():
		record_behavior(s, uid, v["name"], "predict_win")
	detail = "、".join(f"{v['name']} 押{v['stake']}得{v['pay']}" for v in sorted(payouts.values(), key=lambda x: -x["pay"]))
	return f"预测「{pr['title']}」结算：获胜选项「{win}」，总池{pool}金币按投入比例瓜分。\n{detail}"

def cmd_predict_refund(ctx, arg, s):
	_, g = group_of(ctx, s)
	pr = g["predict"]
	if not pr:
		raise Fail("本群现在没有预测。")
	age_days = (now() - datetime.fromisoformat(pr["created"])).days
	if not is_creator(ctx, pr) and age_days < PREDICT_REFUND_DAYS:
		raise Fail(f"只有发起人（{pr['creator_name']}）/主人能退款；超时{PREDICT_REFUND_DAYS}天未结算后任何人可退（已{age_days}天）。")
	pool = sum(b["amount"] for b in pr["bets"])
	payments = [(b["name"], b["uid"], b["amount"]) for b in pr["bets"]]
	if payments:
		ok, msg = pay_many(payments)
		if not ok:
			raise Fail(msg + "预测未退款，请重试。")
	g["predict"] = None
	return f"预测「{pr['title']}」已取消，{pool}金币全额退回{len(payments)}笔下注。"

def cmd_predict_list(ctx, arg, s):
	_, g = group_of(ctx, s)
	if not g["predict"]:
		return "本群现在没有预测。发起：/发起预测 题目 选项A/选项B"
	return predict_card(g["predict"])

# ---------- tasks list / achievements ----------
def cmd_tasks_report(ctx, arg, s):
	behavior = (arg or "").strip() or str(ctx.get("behavior") or "").strip()
	if not behavior:
		raise Fail("用法：tasks_report 行为名（签到/打工/玩游戏/报名/抽奖/感谢/预测/查敌人/攒抽等）")
	uid, name = uid_of(ctx), name_of(ctx)
	record_behavior(s, uid, name, behavior)
	u = user_of(s, uid, name)
	b = BEHAVIOR_ALIASES.get(behavior, behavior)
	return f"已记录{name}的行为「{behavior}」（累计{u['behaviors'].get(b, 0)}次）。"

def cmd_tasks_list(ctx, arg, s):
	uid, name = uid_of(ctx), name_of(ctx)
	check_rewards(s, uid, name)
	u = user_of(s, uid, name)
	daily = u["daily"].get(today(), {})
	claimed = u["tasks_claimed"].get(today(), [])
	lines = [f"{name} 的今日任务（完成自动发金币）"]
	for tid, title, behaviors, goal, coin in DAILY_TASKS:
		cur = min(_sum_behaviors(daily, behaviors), goal)
		mark = "已完成" if tid in claimed else ("可领" if cur >= goal else "未完成")
		lines.append(f"[{mark}] {title} {cur}/{goal}（+{coin}金币）")
	lines.append(f"[{'已完成' if 'all' in claimed else '未完成'}] 今日全清额外+{DAILY_BONUS}金币")
	lines.append("注：签到/打工/小游戏/报名/抽奖/感谢/预测/反查/攒抽都会自动计入。")
	return "\n".join(lines)

def cmd_achievements(ctx, arg, s):
	uid, name = uid_of(ctx), name_of(ctx)
	check_rewards(s, uid, name)
	u = user_of(s, uid, name)
	lines = [f"{name} 的成就墙（{len(u['achievements'])}/{len(ACHIEVEMENTS)}，解锁自动发金币）"]
	for aid, title, desc, behaviors, goal, coin in ACHIEVEMENTS:
		cur = _sum_behaviors(u["behaviors"], behaviors)
		if aid in u["achievements"]:
			lines.append(f"[已解锁]「{title}」{desc}（+{coin}已发）")
		else:
			lines.append(f"[未解锁]「{title}」{desc} {min(cur, goal)}/{goal}（+{coin}金币）")
	return "\n".join(lines)

# ---------- enemy / reverse index ----------
def _load_enemy_index():
	try:
		with open(ENEMY_PATH, encoding="utf-8") as f:
			return json.load(f)
	except (OSError, json.JSONDecodeError):
		return {"enemies": [], "furnace": [], "note": ""}

def _material_index():
	idx = {}
	chars = {}
	for fname, game in (("genshin_characters.json", "原神"), ("starrail_characters.json", "星铁")):
		path = os.path.join(BASE, "data", "plugin", fname)
		try:
			with open(path, encoding="utf-8") as f:
				data = json.load(f)
		except (OSError, json.JSONDecodeError):
			continue
		for cname, c in (data.get("characters") or {}).items():
			mats = []
			for vals in (c.get("materials") or {}).values():
				for v in vals or []:
					mat = re.split(r"[:：]", str(v))[-1].strip()
					if mat:
						mats.append(mat)
						idx.setdefault(mat, []).append((game, cname))
			chars[cname] = (game, mats)
	return idx, chars

def cmd_enemy(ctx, arg, s):
	ja = _jac.is_ja(ctx)
	q = (arg or "").strip()
	if ja and q:
		for ja_name in sorted(_jac.ENEMY_JA_REVERSE, key=len, reverse=True):
			q = q.replace(ja_name, _jac.ENEMY_JA_REVERSE[ja_name])
		q = _jac.normalize_char_arg(q).replace("溶鉱炉", "熔炉")
		for zh_term, ja_term in _jac.TERM_JA.items():
			if ja_term == q and ja_term != zh_term:
				q = zh_term
				break
	if not q:
		raise Fail("使い方：/敵 敵名/素材名/溶鉱炉レベル（例：/敵 無相の雷、/敵 夜泊石、/敵 溶鉱炉30、/敵 FC3）" if ja else "用法：/反查 敌人名/材料名/熔炉等级（如：/反查 无相之雷、/反查 夜泊石、/反查 熔炉30、/反查 FC3）")
	data = _load_enemy_index()
	sections = []
	if "熔炉" in q or re.match(r"^FC\s*\d+$", q, re.I):
		fm = re.search(r"(FC\s*\d+|\d{1,2})", q, re.I)
		if fm:
			lv = fm.group(1).upper().replace(" ", "")
			num = int(re.search(r"\d+", lv).group())
			is_fc = lv.startswith("FC")
			for row in data.get("furnace", []):
				rng = row["level"].upper()
				lo = re.match(r"(FC)?(\d+)", rng)
				hi = re.search(r"-(?:FC)?(\d+)$", rng)
				if bool(lo.group(1))!= is_fc:
					continue
				lo_n = int(lo.group(2))
				hi_n = int(hi.group(1)) if hi else lo_n
				if lo_n <= num <= hi_n:
					if ja and row["level"] in _jac.FURNACE_JA:
						unlock, fnote = _jac.FURNACE_JA[row["level"]]
						sections.append(f"溶鉱炉{lv}（{row['level']}帯）：{unlock}\n注：ホワサバの常識表、{fnote}。ゲーム内の建築ツリーを優先してください。")
					else:
						sections.append(f"熔炉{lv}（{row['level']}档）：{row['unlock']}\n注：寒霜常识表，{row.get('note', '估算')}，以游戏内建筑树为准。")
					break
			if sections:
				record_behavior(s, uid_of(ctx), name_of(ctx), "enemy_query")
				return "\n".join(sections)
	enemies = data.get("enemies", [])
	exact = [e for e in enemies if e["name"] == q or q in e.get("aliases", [])]
	fuzzy = exact or [e for e in enemies if q in e["name"] or e["name"] in q or any(q in a or a in q for a in e.get("aliases", []))]
	for e in fuzzy[:3]:
		if ja and e["name"] in _jac.ENEMY_JA:
			jn, jw, jm, jd, jt = _jac.ENEMY_JA[e["name"]]
			sections.append(f"{jn}\n弱点/耐性：{jw}\n仕様：{jm}\nドロップ：{jd}\nヒント：{jt}")
		elif ja:
			sections.append(f"{e['name']}\n弱点/耐性：{e['weakness']}\n仕様：{e['mechanic']}\nドロップ：{e['drops']}\nヒント：{e['tips']}")
		else:
			sections.append(f"{e['name']}\n弱点/抗性：{e['weakness']}\n机制：{e['mechanic']}\n掉落：{e['drops']}\n小贴士：{e['tips']}")
	drop_hits = [e for e in enemies if q in str(e.get("drops") or "") and e not in fuzzy]
	for e in drop_hits[:3]:
		if ja:
			jn = _jac.ENEMY_JA.get(e["name"], (e["name"],))[0]
			jd = _jac.ENEMY_JA[e["name"]][3] if e["name"] in _jac.ENEMY_JA else e["drops"]
			sections.append(f"「{_jac.term_ja(q)}」をドロップする敵：{jn}（ドロップ：{jd}）")
		else:
			sections.append(f"掉落「{q}」的敌人：{e['name']}（掉落：{e['drops']}）")
	mat_idx, chars = _material_index()
	if q in chars:
		game, mats = chars[q]
		if ja:
			sections.append(f"{_jac.char_ja(q)} の育成素材：" + "、".join(_jac.term_ja(m) for m in mats))
		else:
			sections.append(f"{q} 培养材料：" + "、".join(mats))
	mat_hits = [(m, v) for m, v in mat_idx.items() if q in m or m in q]
	mat_hits.sort(key=lambda x: (x[0]!= q, len(x[0])))
	for mat, users in mat_hits[:3]:
		by_game = {}
		for game, cname in users:
			by_game.setdefault(game, []).append(cname)
		if ja:
			game_ja = {"原神": "原神", "星铁": "スターレイル"}
			desc = "；".join(f"{game_ja.get(g, g)}：{'、'.join(_jac.char_ja(c) for c in sorted(set(cs))[:20])}" for g, cs in by_game.items())
			sections.append(f"素材「{_jac.term_ja(mat)}」を使うキャラ：{desc}")
		else:
			desc = "；".join(f"{g}：{'、'.join(sorted(set(cs))[:20])}" for g, cs in by_game.items())
			sections.append(f"材料「{mat}」用到的角色：{desc}")
	if sections:
		record_behavior(s, uid_of(ctx), name_of(ctx), "enemy_query")
		if ja:
			return "\n\n".join(sections) + f"\n（{_jac.ENEMY_NOTE_JA}）"
		return "\n\n".join(sections) + f"\n（{data.get('note', '本地整理，可能过时')}）"
	if ja:
		return (f"調べましたが、ローカル索引（敵{len(enemies)}件＋原神/スターレイルのキャラ素材＋溶鉱炉表）に"
			f"「{_jac.term_ja(q)}」はありませんでした。\n別の名前で試すか（敵の正式名/素材名/溶鉱炉レベル）、"
			"@鋭にゃん でWikiを調べさせてください。ローカルにも追加します。")
	return f"查过了，本地索引（敌人{len(enemies)}条+原神/星铁角色材料+熔炉表）里没有「{q}」。\n换个名字试试（敌人全名/材料名/熔炉等级），或 @锐喵 查 Wiki，我再帮你补进本地。"

# ---------- pullplan ----------
# 估算口径(保守): 日常60/天, 月卡90/天, 周常摊, 活动/版本福利摊(版本约42天保守约3000货币)
# 160货币=1抽; 硬保底约90, 大保底最坏约180; 未公布卡池不预测
PULL_RATES = {
	"原神": {"daily": 60, "card": 90, "weekly": 35, "event": 70, "currency": "原石"},
	"星铁": {"daily": 60, "card": 90, "weekly": 50, "event": 70, "currency": "星琼"},
}

def cmd_pullplan(ctx, arg, s):
	ja = _jac.is_ja(ctx)
	arg = (arg or "").strip()
	usage = ("使い方：/ガチャ貯蓄 原神 所持16000 月パスあり 目標60日\n"
		"スターレイル 所持80回 月パスなし 目標30日 通常天井 カウント40回 星軌専用チケット10 のようにも書けます\n"
		"ゲーム、現在の資源、目標日数が必要です。月パス/天井/カウント未記入は月パスなし/確定天井/0回で計算します。"
		if ja else
		"用法：/攒抽 原神 现有16000粉球 月卡有 目标60天 保底大\n也可写：星铁 现有80抽 月卡无 30天后 保底小 已垫40抽 专票10\n需要说清：游戏、现有资源、目标天数；月卡/保底/已垫不写按无月卡/大保底/0垫估算。")
	if not arg:
		raise Fail(usage)
	if "原神" in arg or "粉球" in arg or "原石" in arg or "紡がれた運命" in arg:
		game = "原神"
	elif "星铁" in arg or "星琼" in arg or "专票" in arg or "スターレイル" in arg or "星玉" in arg or "星軌" in arg:
		game = "星铁"
	else:
		game = None
	days_m = re.search(r"(\d{1,3})\s*[天日]", arg)
	days = int(days_m.group(1)) if days_m else None
	cur_pulls, cur_desc, cur_desc_ja = None, "", ""
	m_pull = re.search(r"(?:现有|所持)\s*(\d+)\s*[抽回]", arg)
	m_cur = re.search(r"(?:现有|所持)\s*(\d+)", arg)
	if m_pull:
		cur_pulls = float(m_pull.group(1))
		cur_desc = f"现有{cur_pulls:.0f}抽"
		cur_desc_ja = f"所持{cur_pulls:.0f}回分"
	elif m_cur and game:
		cur = int(m_cur.group(1))
		cur_pulls = cur / 160
		cur_desc = f"现有{cur}{PULL_RATES[game]['currency']}≈{cur_pulls:.1f}抽"
		cur_desc_ja = f"所持{cur}{'原石' if game == '原神' else '星玉'}≈{cur_pulls:.1f}回分"
	if not game or days is None or cur_pulls is None:
		raise Fail(("入力が足りないので、適当に計算しません。\n" if ja else "参数不全，我先不乱算。\n") + usage)
	if days > 365:
		raise Fail("目標日数が遠すぎます（最大365日）。遠い先のイベント量は見込めません。" if ja else "目标天数太远了（最多365天），远期活动量没法估。")
	has_card = bool(re.search(r"月卡\s*(有|开|买了|续)|月パス\s*(あり|有)", arg)) and not re.search(r"月卡\s*(无|没|不)|月パス\s*(なし|無)", arg)
	big = not re.search(r"保底\s*小|小保底|通常天井", arg)
	guarantee = 180 if big else 90
	pad_m = re.search(r"(?:已垫|垫了|垫|天井カウント|カウント)\s*(\d{1,3})", arg)
	pad = int(pad_m.group(1)) if pad_m else 0
	ticket_m = re.search(r"(?:纠缠之缘|星轨专票|专票|紡がれた運命|星軌専用チケット)\s*(\d+)", arg)
	tickets = int(ticket_m.group(1)) if ticket_m else 0
	r = PULL_RATES[game]
	per_day = r["daily"] + r["weekly"] + r["event"] + (r["card"] if has_card else 0)
	gained = per_day * days / 160
	total = cur_pulls + tickets + gained
	need = guarantee - pad
	record_behavior(s, uid_of(ctx), name_of(ctx), "pullplan")
	if ja:
		currency_ja = "原石" if game == "原神" else "星玉"
		lines = [f"目標{days}日後、{'確定天井' if big else '通常天井'}ベース",
			f"{cur_desc_ja}" + (f" + チケット{tickets}回分" if tickets else "") + f"、現在の天井カウント{pad}回、天井まであと{need}回",
			f"収入見込み：デイリー{r['daily']}/日 + 週間分{r['weekly']}/日 + イベント分{r['event']}/日" + (f" + 月パス{r['card']}/日" if has_card else "（月パスなし）") + f" = {per_day}{currency_ja}/日 ≈ {per_day / 160:.2f}回/日",
			f"{days}日で約{gained:.1f}回分貯まり、目標日には合計約{total:.1f}回分（天井カウントは含まない）"]
		if total >= need:
			lines.append(f"足ります：天井分より約{total - need:.1f}回多いです（最悪ケース計算。早めに出ればもっと残ります）。")
		else:
			short = need - total
			lines.append(f"あと約{short:.1f}回（約{short * 160:.0f}{currency_ja}）足りません。このペースだとあと約{short * 160 / per_day:.0f}日貯めるか、イベント/パックで補う必要があります。")
		lines.append("注：保守的な見込みです（イベント量はバージョン期間で按分、実際はバージョンの配布次第）。未発表のガチャは予測しません。キャラ/時期は公式発表を優先してください。")
		return "\n".join(lines)
	lines = [f"目标{days}天后，{'大保底' if big else '小保底'}口径", f"{cur_desc}" + (f" + 票{tickets}抽" if tickets else "") + f"，已垫{pad}抽，距保底还需{need}抽", f"估算收入：日常{r['daily']}/天 + 周常摊{r['weekly']}/天 + 活动摊{r['event']}/天" + (f" + 月卡{r['card']}/天" if has_card else "（无月卡）") + f" = {per_day}{r['currency']}/天 ≈ {per_day / 160:.2f}抽/天", f"{days}天约再攒{gained:.1f}抽，到目标日共约{total:.1f}抽（不含已垫进度）"]
	if total >= need:
		lines.append(f"够了：比保底需求多约{total - need:.1f}抽（最坏情况口径，提前出金还能剩更多）。")
	else:
		short = need - total
		lines.append(f"还差约{short:.1f}抽（约{short * 160:.0f}{r['currency']}），按这个速度还要多攒约{short * 160 / per_day:.0f}天，或靠活动/礼包补。")
	lines.append("注：以上是保守估算口径（活动量按版本摊算，实际看版本福利）；未公布的卡池我不当千里眼，角色/时间以官方公布为准。")
	return "\n".join(lines)

# ---------- main ----------
HANDLERS = {
	"signup_create": cmd_signup_create, "signup_join": cmd_signup_join,
	"signup_leave": cmd_signup_leave, "signup_list": cmd_signup_list, "signup_close": cmd_signup_close,
	"giveaway_create": cmd_giveaway_create, "giveaway_join": cmd_giveaway_join,
	"giveaway_draw": lambda c, a, s: _draw(c, s, False),
	"giveaway_reroll": lambda c, a, s: _draw(c, s, True),
	"giveaway_list": cmd_giveaway_list,
	"thanks_give": cmd_thanks_give, "thanks_list": cmd_thanks_list,
	"predict_create": cmd_predict_create, "predict_bet": cmd_predict_bet,
	"predict_close": cmd_predict_close, "predict_settle": cmd_predict_settle,
	"predict_refund": cmd_predict_refund, "predict_list": cmd_predict_list,
	"tasks_list": cmd_tasks_list, "tasks_report": cmd_tasks_report, "achievements": cmd_achievements,
	"enemy": cmd_enemy, "pullplan": cmd_pullplan,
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
	fcntl.flock(lock_f, fcntl.LOCK_EX)
	s = None
	try:
		s = load_state()
		prune(s)
		if ctx.get("behavior") and cmd!= "tasks_report":
			record_behavior(s, uid_of(ctx), name_of(ctx), ctx["behavior"])
		text = HANDLERS[cmd](ctx, arg, s)
		save_state(s)
	except Fail as e:
		if s is not None:
			save_state(s)
		emit({"ok": False, "error": str(e)})
	if NOTES:
		notes = ([_jac.translate_reward_note(n) for n in NOTES]
			if cmd in ("enemy", "pullplan") and _jac.is_ja(ctx) else NOTES)
		text = text + "\n" + "\n".join(notes)
	emit({"ok": True, "text": text})

if __name__ == "__main__":
	main()
