#!/usr/bin/env python3
"""捡回4项: 入群欢迎轻量版/群周报/确认回执/稀有目标接力.
CLI: python3 batch4_revive.py <sub> --ctx '<json>' --arg '<参数>'
内部sub(桥调用): welcome_event(arg=members json) / due(到期欢迎+周报+回执提醒认领) / due_ack(arg=ids)
状态 data/batch4_state.json 0600, env BATCH4_STATE/BATCH4_CHATLOG覆盖自测.
"""
import argparse, fcntl, json, os, re, sys, time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH4_STATE") or os.path.join(BASE, "data", "batch4_state.json")
CHATLOG = os.environ.get("BATCH4_CHATLOG") or os.path.join(BASE, "data", "chatlog.jsonl")
ACT_STATE = os.environ.get("BATCH1_STATE_PATH") or os.path.join(BASE, "data", "batch1_act_state.json")
FUN_STATE = os.environ.get("BATCH2_STATE_PATH") or os.path.join(BASE, "data", "batch2", "games_state.json")
TZ = ZoneInfo("Asia/Shanghai")
WELCOME_WINDOW = 60; WELCOME_MAX = 90; REWELCOME_GAP = 86400
RARE_TTL = 2 * 3600; RARE_RATE = 600  # 同人上报间隔

class Fail(Exception): pass

def emit(o): print(json.dumps(o, ensure_ascii=False)); sys.exit(0)
def ok(text, **kw): return {"ok": True, "text": text, **kw}

def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try: st = json.load(open(STATE_PATH, encoding="utf-8"))
        except FileNotFoundError: st = {}
        except Exception: raise Fail("状态文件损坏，已停下没敢覆盖，找主人处理。")
        if not isinstance(st, dict): raise Fail("状态文件格式异常，已停下没敢覆盖。")
        st.setdefault("groups", {})
        # legacy 双前缀群键迁移: tg:tg:123 -> tg:123
        for k in list(st["groups"]):
            parts = k.split(":", 2)
            if len(parts) == 3 and parts[0] == parts[1] and parts[0] in ("tg", "dc", "qq"):
                nk = f"{parts[0]}:{parts[2]}"
                if nk not in st["groups"]:
                    st["groups"][nk] = st["groups"].pop(k)
                    st["groups"][nk]["group_key"] = parts[2]
                else:
                    st["groups"].pop(k)
        r = fn(st)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(st, f, ensure_ascii=False)
        os.chmod(tmp, 0o600); os.replace(tmp, STATE_PATH)
        return r
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)

def norm_ctx(ctx):
    ctx = dict(ctx or {})
    ctx["platform"] = {"telegram": "tg", "discord": "dc", "weixin": "wechat"}.get(
        str(ctx.get("platform", "")).lower(), str(ctx.get("platform", "")).lower())
    ctx["uid"] = str(ctx.get("uid") or ctx.get("name") or "")
    ctx["name"] = str(ctx.get("name") or "群友")[:64]
    ctx["group_key"] = str(ctx.get("group_key") or "")
    for p in ("tg:", "dc:", "qq:"):  # 群键统一剥平台前缀, gkey再拼回
        if ctx["group_key"].startswith(p):
            ctx["group_key"] = ctx["group_key"][len(p):]
            break
    ctx.setdefault("group_kind", "unknown")
    return ctx

def gkey(ctx): return f"{ctx['platform']}:{ctx['group_key']}"
def group(st, ctx):
    # 入群欢迎默认全局关(2026-12-18主人定), 按群 /欢迎 开 才发
    g = st["groups"].setdefault(gkey(ctx), {
        "platform": ctx["platform"], "group_key": ctx["group_key"],
        "group_kind": ctx.get("group_kind", "unknown"),
        "welcome_on": False, "welcome_template": "",
        "weekly_on": False, "weekly_last": "",
        "pending_welcome": None, "welcomed": {}, "rsvp": {},
        "rare_subs": {}, "rare_reports": [], "rare_last_report": {}})
    g.setdefault("welcome_on", False)
    g.setdefault("welcome_template", "")
    g.setdefault("pending_welcome", None)
    g.setdefault("welcomed", {})
    return g
def is_admin(ctx): return bool(ctx.get("is_owner") or ctx.get("from_owner") or ctx.get("is_admin"))
def admin_fail(ctx, what):
    if ja(ctx):
        what = {"群周报开关": "週報のオン/オフ"}.get(what, what)
        if ctx.get("admin_known") is False and not is_admin(ctx):
            return f"{what}はオーナー/管理者のみ変更できます（管理者リストが取れないため、オーナーのみ操作できます）。"
        return f"{what}はオーナー/管理者のみ変更できます。"
    if ctx.get("admin_known") is False and not is_admin(ctx):
        return f"{what}只有主人/管理员能改（这边拿不到管理员名单，只有主人能操作）。"
    return f"{what}只有主人/管理员能改。"
def ja(ctx): return ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang") and ctx.get("platform") == "dc")
def ja_rsvp(ctx):
    """确认回执日文判定(2026-12-18): menu_lang/trigger_lang=ja 或 Discord。
    只给 rsvp 用,不改变欢迎/周报既有的 ja() 口径。"""
    return (ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
            and (ctx.get("trigger_lang") == "ja" or ctx.get("platform") == "dc")))

# ---------- 入群欢迎(默认关, 按群开; 自定义模板 {who} 占位) ----------
def welcome_who(ctx, names):
    shown = names[:10]
    extra = len(names) - len(shown)
    if ja(ctx):
        return "、".join(f"@{n} さん" for n in shown) + (f" ほか{extra}名" if extra else "")
    return "、".join(f"@{n}" for n in shown) + (f" 等{extra}位新朋友" if extra else "")

def welcome_text(ctx, names, template=""):
    kind = ctx.get("group_kind", "unknown")
    who = welcome_who(ctx, names)
    if template:
        return template.replace("{who}", who)
    if ja(ctx):
        return (f"🐱 {who}、ようこそ！鋭にゃんです。普通に話しかけてください、"
                f"ホワサバのギフトコードやクマ罠配置も聞けます。\nコマンド一覧は /メニュー からどうぞ。")
    if kind == "wos":
        return (f"🐱 欢迎 {who} 加入！我是锐喵，直接@我说人话就能聊。寒霜启示录和无尽冬日都管："
                f"兑换码、熊坑布局、熔炉材料直接@我问，问的时候带上哪款就行。\n发 /菜单 看全部功能，报名熊坑也在里面。")
    if kind == "acg":
        return (f"🐱 欢迎 {who}！我是锐喵，直接@我说人话就能聊，查原神星铁攻略、面板材料、兑换码都行。\n"
                f"想玩插件发 /菜单，抽闷砖、呆毛比拼、异世界冒险都有。先冒个泡，玩什么游戏？")
    if ctx["platform"] == "wechat":
        return (f"🐱 欢迎 {who}！我是锐喵，直接@我说人话就能聊，兑换码、材料面板、熊坑布局都行。\n发 /菜单 看全部功能。")
    return (f"🐱 欢迎 {who}！我是锐喵，直接@我说人话就能聊，问问题、查攻略、整活都行。\n发 /菜单 看全部功能。")

def cmd_welcome(ctx, arg):
    arg = (arg or "").strip()
    j = ja(ctx)
    def fn(st):
        g = group(st, ctx)
        tpl = g.get("welcome_template") or ""
        if arg in ("开", "开启", "on"):
            if not is_admin(ctx): raise Fail(admin_fail(ctx, "歓迎のオン/オフ" if j else "欢迎开关"))
            g["welcome_on"] = True
            if j:
                return ok("入室歓迎をオンにしました（このグループのみ）。入室後60秒まとめて1件送ります。"
                          + ("カスタムテンプレートを使います。" if tpl else "デフォルトテンプレートです。/歓迎 テンプレート 文案 でカスタムできます（{who}が新人プレースホルダー）。"))
            return ok("入群欢迎已开（只对本群）：新人入群60秒合并窗口发一条，不审核不私聊。"
                      + ("用的是本群自定义模板。" if tpl else "用默认模板，/欢迎 模板 文案 可自定义（{who}是新人占位）。"))
        if arg in ("关", "关闭", "off"):
            if not is_admin(ctx): raise Fail(admin_fail(ctx, "歓迎のオン/オフ" if j else "欢迎开关"))
            g["welcome_on"] = False; g["pending_welcome"] = None
            return ok("入室歓迎をオフにしました（このグループ）。" if j else "入群欢迎已关（本群）。")
        if arg == "模板" or arg.startswith(("模板 ", "模板\n", "模板：", "模板:")):
            text = arg[2:].lstrip(" \t\r\n：:").strip()
            if not text:
                if j:
                    cur = f"現在のテンプレート：\n{tpl}" if tpl else "現在はデフォルトテンプレートです（未カスタム）。"
                    return ok(f"{cur}\n変更：/歓迎 テンプレート 文案、文案に {{who}} を入れてください"
                              f"（例：/歓迎 テンプレート ようこそ {{who}}！）、\\n で改行；"
                              f"/歓迎 テンプレート 清除 でデフォルトに戻ります。変更は管理者/オーナーのみ、オン/オフは /歓迎 オン|オフ（デフォルトオフ）。")
                cur = f"当前模板：\n{tpl}" if tpl else "当前用默认模板（还没自定义）。"
                return ok(f"{cur}\n改模板：/欢迎 模板 文案，文案里用 {{who}} 占新人位置"
                          f"（如 /欢迎 模板 欢迎 {{who}} 来玩！），\\n 可换行；"
                          f"/欢迎 模板 清除 恢复默认。改模板需主人/管理员，开关是 /欢迎 开|关（默认关）。")
            if text in ("清除", "默认", "重置", "清空", "clear", "reset", "default"):
                if not is_admin(ctx): raise Fail(admin_fail(ctx, "歓迎テンプレート" if j else "欢迎模板"))
                g["welcome_template"] = ""
                return ok("カスタムテンプレートを消してデフォルトに戻しました。/歓迎 プレビュー で確認できます。" if j
                          else "已清除本群自定义欢迎模板，恢复默认模板。/欢迎 预览 看效果。")
            if not is_admin(ctx): raise Fail(admin_fail(ctx, "歓迎テンプレート" if j else "欢迎模板"))
            text = text.replace("\\n", "\n")
            if "{who}" not in text:
                raise Fail("テンプレートには {who} が必要です。例：/歓迎 テンプレート ようこそ {who}！" if j
                           else "模板里要带 {who} 占新人位置，如：/欢迎 模板 欢迎 {who} 来玩！")
            if len(text) > 500:
                raise Fail("テンプレートが長すぎます。500文字以内にしてください。" if j
                           else "欢迎模板太长了，控制在500字以内。")
            g["welcome_template"] = text
            sample = welcome_text(ctx, [ctx["name"]], text)
            if j:
                note = "" if g.get("welcome_on") else "\nこのグループはまだオフです（デフォルトオフ）。/歓迎 オン で入室時に送るようになります。"
                return ok(f"テンプレートを設定しました。プレビュー：\n{sample}{note}")
            note = "" if g.get("welcome_on") else "\n本群欢迎还是关着的（默认关），发 /欢迎 开 后新人入群才发。"
            return ok(f"本群欢迎模板已设好，预览：\n{sample}{note}")
        if arg in ("预览", "模拟", "状态", ""):
            sample = welcome_text(ctx, [ctx["name"]], tpl)
            if j:
                plat_note = {"qq": "QQ公式ボットは入室イベント未確認です。イベントが来て、このグループがオンの時だけ歓迎します。",
                             "tg": "TGはnew_chat_membersの実イベントです。",
                             "dc": "DCはGUILD_MEMBER_ADDの実イベントです（Server Members Intentが必要、失敗時は自動で降格）。",
                             "wechat": "WeChatサブアカウント未ログインのため文案のみです。"}.get(ctx["platform"], "")
                tpl_note = (f"現在のカスタムテンプレート：\n{tpl}\n" if tpl
                            else "現在はデフォルトテンプレートです（/歓迎 テンプレート 文案 でカスタム、{who}が新人プレースホルダー）。\n")
                return ok(f"入室歓迎{'オン' if g.get('welcome_on') else 'オフ'}（デフォルトオフ、グループごとにオン；60秒まとめ、最大90秒、11人以上は先頭10人、24時間以内の再入室は繰り返しません）。{plat_note}\n{tpl_note}プレビュー：\n{sample}")
            plat_note = {"qq": "QQ官方机器人暂未确认有成员入群事件，事件到了会自动欢迎，拿不到不假装。",
                         "tg": "TG走new_chat_members真实事件。",
                         "dc": "DC走GUILD_MEMBER_ADD真实事件（需Server Members Intent，已做失败自动降级）。",
                         "wechat": "微信小号未登录，只预留文案不声称能发。"}.get(ctx["platform"], "")
            tpl_note = (f"当前自定义模板：\n{tpl}\n" if tpl
                        else "当前默认模板（/欢迎 模板 文案 可自定义，{who}是新人占位）。\n")
            return ok(f"入群欢迎{'开' if g.get('welcome_on') else '关'}（默认关、按群开；60秒合并、最多攒90秒、名单>10只列前10、24h内退进不重复）。{plat_note}\n{tpl_note}预览：\n{sample}")
        raise Fail("使い方：/歓迎 プレビュー|オン|オフ|テンプレート 文案（{who}置換）" if j
                   else "用法：/欢迎 预览|开|关|模板 文案（{who}占位）")
    return with_state(fn)

def cmd_welcome_event(ctx, arg):
    """桥内部: arg=json [{uid,name}] 新成员. 只攒名单不直接发."""
    try: members = json.loads(arg or "[]")
    except Exception: members = []
    now = time.time()
    def fn(st):
        g = group(st, ctx)
        if not g.get("welcome_on"): return ok("", queued=0)  # 默认关, 按群开
        fresh = []
        for m in members:
            uid, name = str(m.get("uid") or m.get("name") or ""), str(m.get("name") or "新朋友")[:64]
            if not uid or m.get("bot"): continue
            if now - float(g["welcomed"].get(uid, 0)) < REWELCOME_GAP: continue
            fresh.append({"uid": uid, "name": name})
        if not fresh: return ok("", queued=0)
        p = g["pending_welcome"]
        if not p:
            p = g["pending_welcome"] = {"members": [], "first_at": now,
                                        "deadline": now + WELCOME_WINDOW}
        seen = {m["uid"] for m in p["members"]}
        for m in fresh:
            if m["uid"] not in seen: p["members"].append(m)
        # 持续进人: 截止顺延但封顶 first+90
        p["deadline"] = min(max(p["deadline"], now + 15), p["first_at"] + WELCOME_MAX)
        return ok("", queued=len(p["members"]))
    return with_state(fn)

# ---------- 群周报 ----------
STOP = set("的了是我在有和就不人都一上也到说要去你会着没有看好自己这他她它吗吧啊呢哦嗯哈与及或但而被把让给从对为以之于中下里后前时个们那哪什么怎么这个那个可以不是就是还有已经因为所以如果虽然但是然后".split())
def weekly_report(ctx):
    now = time.time(); since = now - 7 * 86400
    msgs = []
    if ctx["platform"] == "qq":
        try:
            for line in open(CHATLOG, encoding="utf-8", errors="ignore"):
                try: r = json.loads(line)
                except Exception: continue
                if r.get("via") != "qq-group-context": continue
                if str(r.get("group_openid")) != ctx["group_key"]: continue
                if float(r.get("at", 0)) < since: continue
                t = re.sub(r"<[^>]+>", "", str(r.get("text") or "")).strip()
                if t and not t.startswith("/"): msgs.append((str(r.get("sender_name") or "群友"), t))
        except OSError: pass
    agg_note = ""
    if not msgs and ctx["platform"] in ("tg", "dc"):
        try:
            fun = json.load(open(FUN_STATE, encoding="utf-8"))
            stats = fun.get("fun_stats") or {}
            agg = {}
            for k in (gkey(ctx), f"{ctx['platform']}:{ctx['platform']}:{ctx['group_key']}",
                      ctx["group_key"]):
                if stats.get(k):
                    agg = stats[k]; break
            speakers = agg.get("speakers") or {}
            if speakers:
                top = sorted(((r.get("name", "群友"), r.get("count", 0))
                              for r in speakers.values() if isinstance(r, dict)),
                             key=lambda x: -x[1])[:5]
                wc = Counter()
                for r in speakers.values():
                    if isinstance(r, dict):
                        wc.update(r.get("words") or {})
                tw = [w for w, _ in wc.most_common(8)]
                head = "📊 今週のまとめ" if ja(ctx) else "📊 本周群周报"
                return (f"{head}（公開メッセージ集計、原文は保存していません）\n"
                        f"活発メンバー：{'、'.join(f'{n}({c})' for n, c in top)}\n"
                        f"よく出た言葉：{'、'.join(tw) if tw else '—'}") if ja(ctx) else (
                        f"{head}（公开消息聚合统计，不存原文所以没有金句引用）\n"
                        f"活跃群友：{'、'.join(f'{n}({c}条)' for n, c in top)}\n"
                        f"高频词：{'、'.join(tw) if tw else '—'}")
        except Exception: pass
        agg_note = "本平台群记录聚合还在积累，"
    if len(msgs) < 10:
        return ("📊 今週は静かでした。無理にまとめません。" if ja(ctx)
                else f"📊 本周群里比较安静（{agg_note}公开消息{len(msgs)}条），不硬凑周报啦。")
    speakers = Counter(n for n, _ in msgs)
    words = Counter()
    for _, t in msgs:
        for w in re.findall(r"[\u4e00-\u9fa5]{2,4}|[A-Za-z]{3,}", t):
            if w not in STOP: words[w] += 1
    # 金句: 真实记录里被复读/较长且含感叹的, 不编造
    texts = Counter(t for _, t in msgs if 6 <= len(t) <= 60)
    quotes = []
    for t, c in texts.most_common(20):
        if c >= 2 or "！" in t or "!" in t:
            who = next(n for n, x in msgs if x == t)
            quotes.append(f"「{t}」——{who}")
        if len(quotes) >= 3: break
    top = speakers.most_common(5)
    lines = [f"📊 本周群周报（公开消息{len(msgs)}条、{len(speakers)}位群友发言）",
             "活跃群友：" + "、".join(f"{n}({c}条)" for n, c in top),
             "高频词：" + ("、".join(w for w, _ in words.most_common(8)) or "—")]
    if quotes: lines.append("本周金句（真实记录）：\n" + "\n".join(quotes))
    lines.append("只汇总批准群公开话题，已退出统计的人不算；/群周报 关 可停（主人/管理员）。")
    return "\n".join(lines)

def cmd_weekly(ctx, arg):
    arg = (arg or "").strip()
    if arg in ("开", "开启", "on", "关", "关闭", "off"):
        if not is_admin(ctx): raise Fail(admin_fail(ctx, "群周报开关"))
        def fn(st):
            g = group(st, ctx); g["weekly_on"] = arg in ("开", "开启", "on")
            return ok("群周报已开：每周一上午发一条（默认关是为低吵，按群开）。" if g["weekly_on"]
                      else "群周报已关。")
        return with_state(fn)
    if arg in ("状态", ""):
        def fn(st):
            g = group(st, ctx)
            return ok(f"群周报{'开（每周一上午一条）' if g['weekly_on'] else '关（默认关低吵）'}。"
                      f"/群周报 预览 先看本周长啥样，开/关需主人/管理员。")
        return with_state(fn)
    if arg in ("预览", "生成", "本周"):
        return ok(weekly_report(ctx))
    raise Fail("用法：/群周报 预览|状态|开|关")

# ---------- 确认回执 ----------
def current_signup(ctx):
    try: act = json.load(open(ACT_STATE, encoding="utf-8"))
    except Exception: return None
    # batch1_act group key格式: 平台:群 (与gkey一致优先, 兜底纯group_key)
    groups = act.get("groups") or {}
    for k in (ctx["group_key"], gkey(ctx)):
        g = groups.get(k)
        if isinstance(g, dict) and g.get("signup"): return g["signup"]
    for k, g in groups.items():
        if isinstance(g, dict) and g.get("signup") and k.endswith(":" + ctx["group_key"]):
            return g["signup"]
    return None

def signup_members(su):
    out = []
    for slot in su.get("slots", []):
        for m in slot.get("members", []): out.append((str(m.get("uid")), m.get("name"), slot.get("name")))
    return out

def cmd_rsvp(ctx, arg):
    arg = (arg or "").strip()
    j = ja_rsvp(ctx)
    # 日文子指令归一(直调子模块时也认;dispatch 已映射时无影响)
    arg = {"状態": "状态", "リスト": "列表", "確認": "确认", "出席": "确认",
           "参加": "参加", "欠席": "请假", "キャンセル": "请假",
           "リマインド": "提醒", "催促": "提醒"}.get(arg, arg)
    su = current_signup(ctx)
    if arg in ("", "状态", "列表"):
        if not su:
            if j:
                return ok("このグループには現在申込イベントがありません。まず /申込 作成 タイトル 枠:人数 で作成し、申込後に /出欠確認 が使えます。")
            return ok("本群现在没有报名活动。先 /发起报名 标题 槽位:数量，报名后可用 /确认回执。")
        def fn(st):
            g = group(st, ctx); r = g["rsvp"].get(su.get("id") or su["title"], g["rsvp"].get(su["title"], {}))
            conf = r.get("confirmed", {})
            mem = signup_members(su)
            if j:
                lines = [f"📋「{su['title']}」出欠確認（{len(conf)}/{len(mem)}人確認済み）"]
                for uid, name, slot in mem:
                    lines.append(f"{'✅' if uid in conf else '⏳'} {name}（{slot}）")
                lines.append("申込者は /出欠確認 確認 で出席を確定、来られない場合は /出欠確認 欠席（自動で繰り上げ）してください。")
                return ok("\n".join(lines))
            lines = [f"📋「{su['title']}」确认回执（{len(conf)}/{len(mem)}已确认）"]
            for uid, name, slot in mem:
                lines.append(f"{'✅' if uid in conf else '⏳'} {name}（{slot}）")
            lines.append("已报名的人发 /确认回执 确认 到场；来不了发 /确认回执 请假（自动递补候补）。")
            return ok("\n".join(lines))
        return with_state(fn)
    if arg in ("提醒", "催", "催确认"):
        if not su:
            return ok("このグループには現在申込イベントがないので、リマインドする相手がいません。" if j
                      else "本群现在没有报名活动，没人可提醒。")
        def fn(st):
            g = group(st, ctx); r = g["rsvp"].setdefault(su.get("id") or su["title"], g["rsvp"].pop(su["title"], {"confirmed": {}, "reminded": 0}) if su.get("id") else {"confirmed": {}, "reminded": 0})
            if r.get("reminded", 0) >= 2:
                if j:
                    return ok(f"「{su['title']}」はすでに2回リマインド済みです。これ以上催促しません（最大2回）。")
                return ok(f"「{su['title']}」已经提醒过2次了，不再催了（最多两次）。")
            pending = [name for uid, name, _ in signup_members(su) if uid not in r["confirmed"]]
            if not pending:
                if j:
                    return ok(f"「{su['title']}」は全員確認済みです。リマインドは不要です。")
                return ok(f"「{su['title']}」全员已确认，不用提醒。")
            r["reminded"] = r.get("reminded", 0) + 1
            if j:
                return ok(f"📋「{su['title']}」まだ確認していない人：{'、'.join('@'+n for n in pending)}\n"
                          f"出席する場合は /出欠確認 確認、来られない場合は /出欠確認 欠席 してください。（{r['reminded']}/2回目のリマインド、申込者だけに送ります）")
            return ok(f"📋「{su['title']}」还没确认的：{'、'.join('@'+n for n in pending)}\n"
                      f"到场发 /确认回执 确认，来不了发 /确认回执 请假。（第{r['reminded']}/2次提醒，只提醒已报名的人）")
        return with_state(fn)
    if arg in ("确认", "到", "准时到", "参加"):
        if not su:
            return ok("このグループには現在申込イベントがありません。" if j
                      else "本群现在没有报名活动。")
        if ctx["uid"] not in [u for u, _, _ in signup_members(su)]:
            if j:
                return ok("申込者リストにいないので、確認は不要です。参加したい場合は先に /申込 <枠名> してください。")
            return ok("你不在报名名单里，不用确认。想参加先 /报名 槽位名。")
        def fn(st):
            g = group(st, ctx); r = g["rsvp"].setdefault(su.get("id") or su["title"], g["rsvp"].pop(su["title"], {"confirmed": {}, "reminded": 0}) if su.get("id") else {"confirmed": {}, "reminded": 0})
            r["confirmed"][ctx["uid"]] = ctx["name"]
            if j:
                return ok(f"✅ {ctx['name']}さんが「{su['title']}」への出席を確定しました。確定後はリマインドしません。")
            return ok(f"✅ {ctx['name']} 已确认参加「{su['title']}」，确认后不再提醒你。")
        return with_state(fn)
    if arg in ("请假", "来不了", "退出"):
        if not su:
            return ok("このグループには現在申込イベントがありません。" if j
                      else "本群现在没有报名活动。")
        # 复用报名退出+候补递补: 直接调batch1_act
        import subprocess
        try:
            act_ctx = dict(ctx)
            if ctx["platform"] in ("tg", "dc"):
                act_ctx["group_key"] = f"{ctx['platform']}:{ctx['group_key']}"
            out = subprocess.run(["python3", os.path.join(BASE, "core", "batch1_act.py"), "signup_leave",
                                  "--ctx", json.dumps(act_ctx, ensure_ascii=False), "--arg", ""],
                                 capture_output=True, text=True, timeout=30)
            r = json.loads(out.stdout.strip().split("\n")[-1])
        except Exception:
            r = {"ok": False, "error": "请假暂时没响应，稍后再试。"}
        if r.get("ok"):
            def fn(st):
                g = group(st, ctx); rr = g["rsvp"].get(su.get("id") or su["title"]) or g["rsvp"].get(su["title"])
                if rr: rr["confirmed"].pop(ctx["uid"], None)
                if j:
                    # batch1_act 返回中文固定格式,解析后转日文(标题/枠名/人名是用户内容,保留)
                    text = str(r.get("text") or "")
                    lines = ["📋 欠席を登録しました。"]
                    m = re.match(r"(.+?) 已退出「(.+?)」·(.+?)(候补)?(?:\n|$)", text)
                    if m:
                        lines.append(f"{m.group(1)}さんが「{m.group(2)}」・{m.group(3)}"
                                     + ("（キャンセル待ち）" if m.group(4) else "") + "を辞退しました。")
                    m2 = re.search(r"候补递补：@(.+?) 补进「(.+?)」（(\d+)/(\d+)），别错过！", text)
                    if m2:
                        lines.append(f"繰り上げ：@{m2.group(1)}さんが「{m2.group(2)}」に入りました（{m2.group(3)}/{m2.group(4)}）。お見逃しなく！")
                    return ok("\n".join(lines))
                return ok("📋 请假已登记。\n" + r["text"])
            return with_state(fn)
        if j:
            err_text = str(r.get("error") or "")
            if "不在当前报名名单" in err_text:
                return ok("現在の申込者リストにいません。")
            if "没有报名活动" in err_text:
                return ok("このグループには現在申込イベントがありません。")
            return ok("欠席の登録に失敗しました。後で再試行してください。")
        return ok(r.get("error") or "请假没成功。")
    if j:
        raise Fail("使い方：/出欠確認 状態|確認|欠席|リマインド")
    raise Fail("用法：/确认回执 状态|确认|请假|提醒")

# ---------- 稀有目标接力 ----------
def cmd_rare(ctx, arg):
    arg = (arg or "").strip()
    now = time.time()
    if arg in ("订阅", "关注", "加入"):
        def fn(st):
            g = group(st, ctx); g["rare_subs"][ctx["uid"]] = ctx["name"]
            return ok(f"🎯 {ctx['name']} 已订阅本群稀有目标接力（当前{len(g['rare_subs'])}人）。"
                      f"有人上报只推订阅者，夜间静默攒摘要。/稀有目标 退订 取消。")
        return with_state(fn)
    if arg in ("退订", "取消", "退出"):
        def fn(st):
            g = group(st, ctx); g["rare_subs"].pop(ctx["uid"], None)
            return ok(f"{ctx['name']} 已退订稀有目标接力。")
        return with_state(fn)
    if arg in ("", "状态", "列表"):
        def fn(st):
            g = group(st, ctx)
            live = [r for r in g["rare_reports"] if r["expires"] > now and not r.get("closed")]
            lines = [f"🎯 稀有目标接力（订阅{len(g['rare_subs'])}人，你{'已订阅' if ctx['uid'] in g['rare_subs'] else '未订阅'}）"]
            if live:
                for r in live:
                    left = int((r["expires"] - now) / 60)
                    lines.append(f"· #{r['id']} {r['desc']}（{r['by']}上报，{left}分钟后过期，/稀有目标 接手 {r['id']}）")
            else:
                lines.append("当前没有未过期的稀有目标。")
            lines.append("订阅：/稀有目标 订阅；上报：/稀有目标 上报 描述坐标；接手：/稀有目标 接手 编号")
            return ok("\n".join(lines))
        return with_state(fn)
    m = re.match(r"^(上报|发现)\s+(.+)$", arg)
    if m:
        desc = m.group(2).strip()[:120]
        def fn(st):
            g = group(st, ctx)
            if now - float(g["rare_last_report"].get(ctx["uid"], 0)) < RARE_RATE:
                return ok("上报太频繁了，10分钟后再报（防刷）。")
            for r in g["rare_reports"]:
                if r["desc"] == desc and r["expires"] > now and not r.get("closed"):
                    return ok(f"这个目标已经有人报过了（#{r['id']}），不重复播报。")
            g["rare_last_report"][ctx["uid"]] = now
            st["rare_seq"] = int(st.get("rare_seq", 0)) + 1
            rid = f"{int(now) % 100000:05d}{st['rare_seq'] % 1000:03d}"
            g["rare_reports"] = [r for r in g["rare_reports"] if r["expires"] > now][-20:]
            night = datetime.now(TZ).hour >= 23 or datetime.now(TZ).hour < 8
            g["rare_reports"].append({"id": rid, "desc": desc, "by": ctx["name"],
                                      "at": now, "expires": now + RARE_TTL, "closed": False,
                                      "night_digest": night})
            subs = [n for u, n in g["rare_subs"].items() if u != ctx["uid"]]
            if night:
                return ok(f"🎯 已登记稀有目标 #{rid}：{desc}（2小时后过期）。夜间静默，不@人，订阅者发 /稀有目标 查看。")
            at = " ".join("@" + n for n in subs[:10])
            return ok(f"🎯 稀有目标 #{rid}：{desc}（{ctx['name']}上报，2小时后过期）"
                      + (f"\n{at} 谁接手发 /稀有目标 接手 {rid}" if at else "\n暂无订阅者，/稀有目标 订阅 后下次会@你。"))
        return with_state(fn)
    m = re.match(r"^(接手|接力|我来)\s*(\S+)?$", arg)
    if m:
        def fn(st):
            g = group(st, ctx)
            live = [r for r in g["rare_reports"] if r["expires"] > now and not r.get("closed")]
            target = next((r for r in live if r["id"] == m.group(2)), live[-1] if live and not m.group(2) else None)
            if not target: return ok("没有可接手的未过期目标。")
            target["closed"] = True; target["taken_by"] = ctx["name"]
            return ok(f"🎯 #{target['id']}「{target['desc']}」已由 {ctx['name']} 接手，接力关闭，不再播报。")
        return with_state(fn)
    raise Fail("用法：/稀有目标 订阅|上报 描述|接手 编号|退订")

# ---------- due认领(桥轮询): claim落盘, ack才清, 失败同id重现 ----------
def cmd_due(ctx, arg):
    now = time.time(); dt = datetime.now(TZ)
    week = dt.strftime("%G-W%V")
    def fn(st):
        pending = st.setdefault("pending_due", {})
        for k, g in st["groups"].items():
            if g["platform"] != ctx["platform"]: continue
            c = {"platform": g["platform"], "group_key": g["group_key"],
                 "group_kind": g.get("group_kind", "unknown"), "uid": "", "name": "锐喵"}
            p = g.get("pending_welcome")
            if p and not g.get("welcome_on"):
                g["pending_welcome"] = None  # 已关就丢弃待发欢迎
                p = None
            if p and p["members"] and now >= p["deadline"]:
                eid = f"welcome:{k}:{int(p['first_at'])}"
                if eid not in pending:
                    pending[eid] = {"id": eid, "platform": g["platform"],
                        "group_key": g["group_key"], "kind": "welcome",
                        "members": p["members"], "group": k,
                        "text": welcome_text(c, [m["name"] for m in p["members"]], g.get("welcome_template") or ""),
                        "claimed_at": now}
                g["pending_welcome"] = None
            if g.get("weekly_on") and dt.weekday() == 0 and 9 <= dt.hour < 12 and g.get("weekly_last") != week:
                eid = f"weekly:{k}:{week}"
                if eid not in pending:
                    pending[eid] = {"id": eid, "platform": g["platform"],
                        "group_key": g["group_key"], "kind": "weekly",
                        "week": week, "group": k,
                        "text": weekly_report(c), "claimed_at": now}
            # 稀有目标夜间摘要: 早上8-12补推昨夜未摘要的上报
            if 8 <= dt.hour < 12:
                night_reps = [r for r in g.get("rare_reports", [])
                              if r.get("night_digest") and not r.get("digest_sent")
                              and now - r.get("at", 0) < 16 * 3600]
                if night_reps:
                    eid = f"rare_digest:{k}:{dt:%Y-%m-%d}"
                    if eid not in pending:
                        lines = ["🎯 昨夜稀有目标摘要（夜间静默没@人）："] + [
                            f"· #{r['id']} {r['desc']}（{r['by']}上报"
                            + ("，已过期" if r["expires"] <= now else "，还没过期") + "）"
                            for r in night_reps]
                        pending[eid] = {"id": eid, "platform": g["platform"],
                            "group_key": g["group_key"], "kind": "rare_digest",
                            "report_ids": [r["id"] for r in night_reps], "group": k,
                            "text": "\n".join(lines), "claimed_at": now}
        out = []
        for eid, e in list(pending.items()):
            if e.get("platform") != ctx["platform"]:
                continue
            if now - e.get("claimed_at", now) > 7 * 86400:
                pending.pop(eid, None)  # 超一周未ack放弃, 防僵尸
                continue
            if e.get("kind") == "welcome":
                gg = st["groups"].get(e.get("group") or "")
                if gg is not None and not gg.get("welcome_on"):
                    pending.pop(eid, None)  # 认领后被关掉就不发
                    continue
            out.append({"id": eid, "platform": e["platform"],
                        "group_key": e["group_key"], "text": e["text"]})
        return {"ok": True, "due": out}
    return with_state(fn)

def cmd_due_ack(ctx, arg):
    ids = (arg or "").split()
    def fn(st):
        pending = st.setdefault("pending_due", {})
        done = 0
        for eid in ids:
            e = pending.pop(eid, None)
            if not e:
                continue
            done += 1
            g = st["groups"].get(e.get("group") or "")
            if not g:
                continue
            if e.get("kind") == "welcome":
                for m in e.get("members", []):
                    g["welcomed"][m["uid"]] = time.time()
            elif e.get("kind") == "weekly":
                g["weekly_last"] = e.get("week", "")
            elif e.get("kind") == "rare_digest":
                for r in g.get("rare_reports", []):
                    if r["id"] in e.get("report_ids", []):
                        r["digest_sent"] = True
        return {"ok": True, "acked": done}
    return with_state(fn)

CMDS = {"welcome": cmd_welcome, "welcome_event": cmd_welcome_event,
        "weekly": cmd_weekly, "rsvp": cmd_rsvp, "rare": cmd_rare, "due": cmd_due, "due_ack": cmd_due_ack}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("sub")
    ap.add_argument("--ctx", default="{}"); ap.add_argument("--arg", default="")
    a = ap.parse_args()
    try: ctx = norm_ctx(json.loads(a.ctx))
    except Exception: ctx = norm_ctx({})
    fn = CMDS.get(a.sub)
    if not fn: emit({"ok": False, "error": f"未知子命令 {a.sub}"})
    try: emit(fn(ctx, a.arg))
    except Fail as e: emit({"ok": False, "error": str(e)})
    except Exception as e: emit({"ok": False, "error": f"功能暂时没响应（{type(e).__name__}），稍后再试。"})

if __name__ == "__main__":
    main()
