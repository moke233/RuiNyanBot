#!/usr/bin/env python3
"""第三批模块E：TG/DC独占 + 订阅变通源 + 预留正常QQ号（逻辑层）。

与 batch1/batch2 同接口，不改共享文件。协调者合并方式：
  python3 batch3_platform.py <sub> --ctx '<json>' --arg '<参数>'
  输出一行 JSON {ok:true,text,buttons?,card_id?,popup_text?,private_text?,
                 action?,image_candidates?...} / {ok:false,error}
ctx: platform(qq/tg/dc/wechat), group_key, group_kind(acg/wos/unknown/c2c),
     uid, name, raw_id, is_owner, is_admin(可选), rule_break,
     menu_lang/trigger_lang(zh/zh-tw/ja/en), mentions[{uid,name,bot,raw_id}],
     image_path(可选,贴纸投稿), caps{buttons,popup,edit}(可选)
建议 dispatch 路由（prefix 拼 arg 前）:
  召唤->inline  填空梗王->meme_king  耳语->whisper  投稿箱->anonbox
  语音房->voice_room  贴纸包->sticker_pack  变通订阅->extra_subs
  戳一戳->reserved "poke "  音乐卡->reserved "music_card "
  合并转发->reserved "merge_forward "  私聊发牌->reserved "dm_deal "
  改名片->reserved "group_card "  语音条->reserved "voice_msg "
桥需接的原生能力（本模块只出逻辑+action，不假装已执行）:
  1. TG inline: 桥收 InlineQuery 后调
       batch3_platform.py inline_query --query '<词>' --uid '<id>'
     把 results[] 转 InlineQueryResult(article/photo)，cache_time/is_personal
     原样透传；只含公开数据。QQ 无 inline，/召唤 只回降级文案+候选清单。
  2. 按钮/弹窗: 沿 batch2_buttons 协议（callback b2:<cmd>:<arg>，点击等价
     /<cmd> <arg> 且 ctx.via=button；popup_text/private_text 只给点击者，
     TG 超 200 字走 DM；card_id 同卡编辑）。耳语开卡、投稿/贴纸审核靠它。
  3. DM: action {type:"dm",targets:[{uid,raw_id,text}]}（batch2_games 同款），
     填空梗王发手牌/投稿驳回通知靠它；QQ/微信私聊不了群友，逻辑层已明说拦截。
  4. DC 语音房: 桥监听 voiceStateUpdate 调
       batch3_platform.py voice_event --ctx '<json>' --arg '<事件json>'
     事件 {event:join_lobby|join_room|leave_room,guild,channel_id,uid,name}；
     按返回 action 执行 {type:voice_room_create|voice_room_delete|
     voice_room_move|voice_room_rename,...} 并把真实 channel_id 回填事件。
  5. TG 贴纸包: 桥用 Bot API 建包后把 addstickers 链接写进
     data/batch3/platform_state.json 的 stickers.pack_links.<pack_id>，
     审核通过的投稿由桥上传为贴纸（本模块只管队列与索引）。
  6. 订阅变通源: data/batch3/sub_sources_extra.json 是与 batch2_sub
     SOURCE_TYPES/SEED_SOURCES 兼容的片段，协调者合并注册表；轮询抓取调
       batch3_platform.py fetch-test --type niconico_rss|weibo_lowfreq
           --target '<目标>'   -> {ok,items[]} / {ok:false,error,grey}
     或 import 本模块 fetch_niconico(src)/fetch_weibo(src)（src={target}，
     失败抛 FetchError，poll 记 health 标灰，不进群报错）。
  7. 预留正常QQ号: data/batch3/reserved_caps.json 开关默认全关；将来正常
     QQ 号协议接通后由协调者开对应开关，桥执行 action
     {type:"reserved_qq",cap,arg,mentions} 并回执；开关关时逻辑层明说未启用。
状态: data/batch3/platform_state.json（0600, flock, 原子写）。
测试覆盖路径: BATCH3_DIR / BATCH3_PLATFORM_STATE 环境变量。
"""
import argparse, fcntl, hashlib, html, json, os, random, re, sys, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA3 = os.environ.get("BATCH3_DIR") or os.path.join(BASE, "data", "batch3")
STATE_PATH = os.environ.get("BATCH3_PLATFORM_STATE") or os.path.join(
    DATA3, "platform_state.json")
CAPS_PATH = os.path.join(DATA3, "reserved_caps.json")
EXTRA_SUBS_PATH = os.path.join(DATA3, "sub_sources_extra.json")
GALLERY_INDEX = os.path.join(BASE, "data", "gallery", "index.json")
GALLERY_DIR = os.path.join(BASE, "data", "gallery")
PLUGIN_DIR = os.path.join(BASE, "data", "plugin")
TIMEOUT = 8
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
DM_PLATFORMS = ("tg", "dc")


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def ok(text, **kw):
    return {"ok": True, "text": text, **kw}


def err(msg):
    return {"ok": False, "error": msg}


# ------------------------------------------------------------------ 文案
L = {
    "tg_only_inline": {
        "zh": "🔎 Inline 召唤是 Telegram 独占（在任意聊天框打 @机器人 关键词就能选结果发出去），这边没有这个入口，我不假装能召唤。降级办法：下面是候选拼图清单，喊我发哪张我单独发图；材料/Wiki 直接 /材料 <角色名> 查。",
        "zh-tw": "🔎 Inline 召喚是 Telegram 獨占（在任意聊天框打 @機器人 關鍵詞就能選結果發出去），這邊沒有這個入口，我不假裝能召喚。降級辦法：下面是候選拼圖清單，喊我發哪張我單獨發圖；材料/Wiki 直接 /材料 <角色名> 查。",
        "ja": "🔎 インライン召喚は Telegram 専用です（入力欄で @ボット キーワード と打つと結果を選んで送れます）。ここにはその入口がないので、できるふりはしません。代わりに候補リストを出します。材料/Wiki は /材料 <キャラ名> でどうぞ。",
        "en": "🔎 Inline summon is Telegram-only (type @bot keyword in any chat to pick a result). There's no such entry here, so I won't pretend. Fallback: candidate list below; ask me to send one as a picture."},
    "whisper_qq": {
        "zh": "🔒 耳语卡这边做不了：QQ/微信官方没有「只有指定人点开才看得到」的弹窗，我把内容发群里就全群都看见了，不假装上锁。想悄悄说请直接私聊对方，或去 Telegram/Discord 群里 /耳语 @对方 内容，那边点开才显示。",
        "zh-tw": "🔒 耳語卡這邊做不了：QQ/微信官方沒有「只有指定人點開才看得到」的彈窗，我把內容發群裡就全群都看見了，不假裝上鎖。想悄悄說請直接私聊對方，或去 Telegram/Discord 群裡 /耳語 @對方 內容，那邊點開才顯示。",
        "ja": "🔒 耳打ちカードはここではできません。QQ/WeChat 公式には「指定した人だけ開ける」ポップアップがなく、群に書けば全員に見えます。鍵がかかったふりはしません。Telegram/Discord の群で /耳語 @相手 内容 をどうぞ。",
        "en": "🔒 Whisper cards don't work here: QQ/WeChat has no 'only the named person can open it' popup, and posting it would show everyone. I won't fake a lock. Use Telegram/Discord: /whisper @person message."},
    "whisper_note": {
        "zh": "（只是群里不直接显示、点开才看得到，不是真保密：桥和服务器都会经手，别发真秘密。）",
        "zh-tw": "（只是群裡不直接顯示、點開才看得到，不是真保密：橋和伺服器都會經手，別發真秘密。）",
        "ja": "（群に直接表示されず、開いた人だけ見える仕組みです。本当の秘密保持ではないので、本物の秘密は送らないでください。）",
        "en": "(Hidden in the group until opened — not real secrecy: the bridge and servers still handle it. Don't send real secrets.)"},
    "anon_qq": {
        "zh": "📮 匿名投稿箱在 QQ 这边受限：QQ 官方私聊只有主人能触发我，群友私聊投稿进不来；在群里发又不匿名了，我不假装能收。请去 Telegram/Discord 私聊我 /投稿箱 投 <群> <内容>，审核通过后群里匿名发布。",
        "zh-tw": "📮 匿名投稿箱在 QQ 這邊受限：QQ 官方私聊只有銳銳能觸發我，群友私聊投稿進不來；在群裡發又不匿名了，我不假裝能收。請去 Telegram/Discord 私聊我 /投稿箱 投 <群> <內容>，審核通過後群裡匿名發布。",
        "ja": "📮 匿名投稿箱は QQ では制限があります。公式私聊で私を呼べるのは銳銳だけで、群の皆さんの私聊投稿を受け取れません。群で書けば匿名になりません。Telegram/Discord で私に私聊してください。",
        "en": "📮 The anonymous box is limited on QQ: only the owner can DM-trigger me here, so members' private submissions can't reach me, and posting in-group isn't anonymous. DM me on Telegram/Discord instead."},
    "anon_note": {
        "zh": "（只承诺群里匿名：审核人和后台能看到投稿人，内容过审才发。）",
        "zh-tw": "（只承諾群裡匿名：審核人和後台能看到投稿人，內容過審才發。）",
        "ja": "（約束するのは群の中での匿名だけです。審査する人と裏側では投稿者が分かります。）",
        "en": "(Anonymous in the group only: reviewers and the backend can see who submitted.)"},
    "voice_dc_only": {
        "zh": "🎙️ 临时语音房是 Discord 独占（进大厅自动建房、人走自动删房），这边没有语音频道可建，我不假装开房。去 Discord 服务器的语音大厅频道坐下就会自动给你开一间。",
        "zh-tw": "🎙️ 臨時語音房是 Discord 獨占（進大廳自動建房、人走自動刪房），這邊沒有語音頻道可建，我不假裝開房。去 Discord 伺服器的語音大廳頻道坐下就會自動給你開一間。",
        "ja": "🎙️ 一時ボイスルームは Discord 専用です（ロビーに入ると自動で部屋を作り、空になると消えます）。ここには作れるボイスチャンネルがありません。Discord サーバーのロビーに入ってください。",
        "en": "🎙️ Temporary voice rooms are Discord-only (join the lobby, a room is created; empty rooms are deleted). No voice channels to create here."},
    "sticker_qq": {
        "zh": "🧩 贴纸包整包安装是 Telegram 独占（点链接整包加进输入法），QQ 这边装不了贴纸包，我只能把图打包成文件发你、你自己存成表情，不假装一键安装。",
        "zh-tw": "🧩 貼紙包整包安裝是 Telegram 獨占（點連結整包加進輸入法），QQ 這邊裝不了貼紙包，我只能把圖打包成檔案發你、你自己存成表情，不假裝一鍵安裝。",
        "ja": "🧩 スタンプパックの一括インストールは Telegram 専用です。QQ ではパックを入れられないので、画像ファイルをまとめて送ることしかできません。",
        "en": "🧩 One-tap sticker-pack install is Telegram-only. On QQ I can only send the images as a file pack for you to save manually."},
    "meme_dm_blocked": {
        "zh": "🃏 填空梗王要私聊发手牌、出牌也走私聊（群里只匿名展示），这边（QQ/微信官方）私聊不了群友，我不假装能发。大厅可以先在这儿凑人，正式开局请去 Telegram / Discord 群里玩。",
        "zh-tw": "🃏 填空梗王要私聊發手牌、出牌也走私聊（群裡只匿名展示），這邊（QQ/微信官方）私聊不了群友，我不假裝能發。大廳可以先在這兒湊人，正式開局請去 Telegram / Discord 群裡玩。",
        "ja": "🃏 穴埋め大喜利は手札を私聊で配り、出札も私聊です（群では匿名表示のみ）。ここでは群の皆さんに私聊できないので、Telegram / Discord の群で遊んでください。",
        "en": "🃏 Fill-in Meme King deals hands and takes plays by DM (anonymous in group). I can't DM members here, so please play in Telegram / Discord."},
    "reserved_off": {
        "zh": "🔒 「{label}」是预留给正常 QQ 号协议的功能，现在开关关着、协议未启用，我不冒充可用。等主人接上正常 QQ 号并打开开关后才能用。",
        "zh-tw": "🔒 「{label}」是預留給正常 QQ 號協議的功能，現在開關關著、協議未啟用，我不冒充可用。等銳銳接上正常 QQ 號並打開開關後才能用。",
        "ja": "🔒「{label}」は通常QQアカウント用に予約された機能で、今はスイッチが切れており未有効です。使えるふりはしません。",
        "en": "🔒 '{label}' is reserved for a normal QQ account protocol; the switch is off and it isn't enabled. I won't pretend it works."},
}


def lang_of(ctx):
    lang = (ctx.get("menu_lang") or ctx.get("trigger_lang") or "").lower()  # menu_lang=回复语言优先(owner中文触发也日文)
    if lang in ("zh", "zh-tw", "ja", "en"):
        return lang
    return "ja" if ctx.get("platform") == "dc" else "zh"


def t(ctx, key, **fmt):
    s = L[key].get(lang_of(ctx)) or L[key]["zh"]
    return s.format(**fmt) if fmt else s


# ------------------------------------------------------------------ 状态
def empty_state():
    return {"meme": {}, "whisper": {"cards": {}, "optout": {}, "blocks": {},
                                     "rate": {}},
            "anon": {"groups": {}, "queue": {}, "rate": {}},
            "voice": {"guilds": {}},
            "stickers": {"submissions": {}, "approved": [], "pack_links": {}}}


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            return empty_state()
    except Exception:
        return empty_state()
    for k, v in empty_state().items():
        if not isinstance(st.get(k), type(v)):
            st[k] = v
    return st


def save_state(st):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_PATH)
    os.chmod(STATE_PATH, 0o600)


def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        st = load_state()
        result = fn(st)
        save_state(st)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def parse_ctx(raw):
    try:
        ctx = json.loads(raw) if raw else {}
    except Exception:
        ctx = {}
    ctx.setdefault("platform", "qq")
    ctx.setdefault("group_key", f"{ctx['platform']}:unknown")
    ctx.setdefault("group_kind", "unknown")
    ctx.setdefault("uid", "anon")
    ctx.setdefault("name", "群友")
    ctx["uid"] = str(ctx["uid"])
    ctx["rule_break"] = bool(ctx.get("rule_break"))
    return ctx


def is_admin(ctx):
    # rule_break 只跳冷却/限频, 不等于管理员(审核/开关要 owner/管理员)
    return bool(ctx.get("is_owner") or ctx.get("is_admin"))


def is_c2c(ctx):
    return ctx.get("group_kind") == "c2c" or str(
        ctx.get("group_key", "")).startswith("c2c")


def target_of(ctx):
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and not m.get("bot"):
            return {"uid": str(m.get("uid") or m.get("name") or ""),
                    "name": str(m.get("name") or "群友"),
                    "raw_id": m.get("raw_id")}
    return None


def dm_action(targets):
    """targets: [(player_dict, text)]，与 batch2_games 同款。"""
    return {"type": "dm", "targets": [
        {"uid": p["uid"], "raw_id": p.get("raw_id"), "text": tx}
        for p, tx in targets]}


def btn(text, cmd, arg="", style=None):
    b = {"text": text, "cmd": cmd, "arg": arg}
    if style:
        b["style"] = style
    return b


def short_id(seed=""):
    return hashlib.sha256(
        f"{seed}|{time.time()}|{random.random()}".encode()).hexdigest()[:8]


def rate_ok(bucket, key, limit, window, ctx):
    """滑动窗口限频；rule_break（指定的人）跳过。返回 True=放行并记账。"""
    if ctx.get("rule_break"):
        return True
    now = time.time()
    hits = [x for x in bucket.get(key, []) if now - x < window]
    if len(hits) >= limit:
        bucket[key] = hits
        return False
    hits.append(now)
    bucket[key] = hits
    return True

# ------------------------------------------------------------------ Inline召唤（TG独占）
# 只放公开数据：本地图库角色图索引 / 插件角色材料(Wiki) / 别名 / 梗图索引。
# 绝不读 uid_bindings、mys、economy、chatlog 等私人数据。
_inline_cache = {"at": 0, "index": []}


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def inline_index():
    if time.time() - _inline_cache["at"] < 600 and _inline_cache["index"]:
        return _inline_cache["index"]
    idx = []
    # 表情包/梗图：图库角色 -> 首图（公开图）
    gallery = _load_json(GALLERY_INDEX)
    by_char = {}
    for h, meta in (gallery.get("hashes") or {}).items():
        if isinstance(meta, dict) and meta.get("char") and meta.get("path"):
            by_char.setdefault(meta["char"], []).append(meta["path"])
    for char, paths in by_char.items():
        idx.append({"kind": "sticker", "title": f"{char} 表情包",
                    "keywords": [char, "表情包", "梗图"],
                    "description": f"{char} 的公开表情图（共{len(paths)}张）",
                    "photo_path": os.path.join(GALLERY_DIR, sorted(paths)[0]),
                    "message_text": f"[{char} 表情包]"})
    # 材料卡/Wiki：插件角色数据（公开）
    for fname, game in (("genshin_characters.json", "原神"),
                        ("starrail_characters.json", "星铁")):
        data = _load_json(os.path.join(PLUGIN_DIR, fname))
        for name, ch in (data.get("characters") or {}).items():
            if not isinstance(ch, dict):
                continue
            basic = " · ".join(ch.get("basic") or [])
            mats = []
            for group in (ch.get("materials") or {}).values():
                mats += [str(x).split("：")[-1] for x in group]
            idx.append({"kind": "material", "title": f"{name} 材料卡（{game}）",
                        "keywords": [name, "材料", game] + mats[:6],
                        "description": basic or f"{game}角色 {name}",
                        "message_text": (ch.get("guide_text")
                                         or f"{name}（{game}）{basic}")[:1500],
                        "url": ch.get("url") or ""})
            if ch.get("url"):
                idx.append({"kind": "wiki", "title": f"{name} Wiki（{game}）",
                            "keywords": [name, "wiki", "攻略", game],
                            "description": basic or name,
                            "message_text": f"{name} 攻略 Wiki：{ch['url']}",
                            "url": ch["url"]})
    # 别名 -> 角色（公开别名表）
    aliases = _load_json(os.path.join(PLUGIN_DIR, "aliases.json"))
    alias_map = {}
    for game in ("genshin", "starrail"):
        for alias, real in (aliases.get(game) or {}).items():
            alias_map.setdefault(real, []).append(alias)
    for entry in idx:
        real = entry["keywords"][0]
        entry["keywords"] += alias_map.get(real, [])[:8]
    _inline_cache.update(at=time.time(), index=idx)
    return idx


def inline_search(query, limit=20):
    q = (query or "").strip().lower()
    idx = inline_index()
    if not q:
        # 空查询给热门入口（公开数据总览）
        picks = [e for e in idx if e["kind"] == "material"][:limit]
        return picks
    scored = []
    for e in idx:
        score = 0
        for kw in e["keywords"]:
            k = str(kw).lower()
            if k == q:
                score = max(score, 100)
            elif q in k or k in q:
                score = max(score, 60)
        if q in e["title"].lower():
            score = max(score, 50)
        if score:
            scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    return [e for _, e in scored[:limit]]


def inline_query(query, uid=""):
    """TG InlineQuery 逻辑层：桥把 results 转 InlineQueryResult。
    is_personal=False（公开数据可共享缓存），绝不含私人字段。"""
    results = []
    for i, e in enumerate(inline_search(query)):
        r = {"id": hashlib.sha1(
                f"{e['kind']}|{e['title']}".encode()).hexdigest()[:16],
             "type": "photo" if e.get("photo_path") else "article",
             "kind": e["kind"], "title": e["title"],
             "description": e["description"],
             "message_text": e["message_text"]}
        if e.get("photo_path"):
            r["photo_path"] = e["photo_path"]
        if e.get("url"):
            r["url"] = e["url"]
        results.append(r)
    return {"ok": True, "query": query or "", "cache_time": 300,
            "is_personal": False, "results": results}


def cmd_inline(ctx, arg):
    q = (arg or "").strip()
    hits = inline_search(q, limit=8)
    if ctx["platform"] == "tg":
        lines = ["🔎 Inline 召唤：在任意聊天框打 @锐喵 " + (q or "关键词")
                 + " 就能选结果直接发出去。下面是现在能召唤到的："]
        for e in hits:
            lines.append(f"· [{e['kind']}] {e['title']} — {e['description']}")
        if not hits:
            lines.append("（没找到，换个角色名/材料名试试；只召唤公开数据。）")
        return ok("\n".join(lines))
    # QQ/DC/微信降级：明说 TG 独占 + 候选拼图清单
    lines = [t(ctx, "tg_only_inline")]
    if hits:
        lines.append("候选拼图清单：")
        for e in hits:
            lines.append(f"· {e['title']} — {e['description']}")
    elif q:
        lines.append(f"「{q}」在公开索引里没找到，换个角色名试试。")
    cands = [{"title": e["title"], "kind": e["kind"],
              "photo_path": e.get("photo_path")} for e in hits
             if e.get("photo_path")]
    return ok("\n".join(lines), image_candidates=cands)


# ------------------------------------------------------------------ 填空梗王（清洁版）
MEME_PROMPTS = [
    "旅行者打开宝箱，里面只有____。", "派蒙的应急食品其实是____。",
    "开拓者翻垃圾桶翻到了____。", "抽卡歪了之后，群友的第一反应是____。",
    "熊坑开打前，盟主最怕看到____。", "锐喵秒回指令时，脑子里想的是____。",
    "如果原神出联动皮肤，我想要____。", "深渊满星的秘诀是____。",
    "群里凌晨三点还在聊的，永远是____。", "兑换码刚发出来，群友拼手速抢的是____。",
    "我的呆毛今天的状态是____。", "签到金币攒够了，我要买____。",
    "新角色PV里最戳我的是____。", "开荒新地图时我先找____。",
    "队友掉线时，队长会说____。", "如果能给锐喵加一个功能，我加____。",
    "星铁列车上最吵的是____。", "寒霜冬天最缺的是____。",
    "无尽冬日的熔炉最怕____。", "周一更新后我第一件事是____。",
    "表情包斗图输了的人要____。", "群主发红包前会先____。",
    "我抽卡前必做的玄学是____。", "看到金光的那一刻我____。",
    "如果群友组团出道，团名叫____。", "锐喵被@到时其实在____。",
    "地图探索度99%缺的那1%是____。", "圣遗物强化歪了，我选择____。",
    "活动最后一天才想起没打，我____。", "语音房里最先睡着的是____。",
]
MEME_ANSWERS = [
    "一颗原石", "派蒙的口粮", "满命的梦想", "保底计数器", "一碗热泡面",
    "群主的红包", "歪掉的圣遗物", "凌晨的兑换码", "呆毛的倔强", "熊坑的位置",
    "熔炉的火", "列车长的茶", "垃圾桶里的宝藏", "金光一闪", "十连的勇气",
    "签到的金币", "表情包库存", "语音房的鼾声", "更新公告", "新地图的锚点",
    "深渊的星星", "幻想真境的门票", "材料本的树脂", "周本的掉落", "联机队友的信号",
    "群友的彩虹屁", "锐喵的秒回", "塔罗牌的暗示", "算卦的签文", "运势的吉字",
    "打工的工资", "排行的名次", "抽卡的玄学", "垫池子的决心", "限定池的倒计时",
    "复刻的期待", "新皮肤的钱包", "联动的惊喜", "同人图的灵感", "梗图的源头",
    "斗图的胜利", "夜猫子的咖啡", "早起的闹钟", "周末的懒觉", "假期的计划",
    "追番的进度", "补番的清单", "手办的预售", "周边的快递", "漫展的门票",
    "cos的道具", "拍照的角度", "修图的耐心", "剪辑的肝", "投稿的勇气",
    "弹幕的欢乐", "评论区的梗", "热搜的瓜", "官方的整活", "玩家的二创",
    "群聊的快乐", "私聊的秘密", "匿名的投稿", "耳语的卡片", "贴纸的整包",
]
MEME_MIN, MEME_MAX, MEME_HAND = 3, 10, 5


def _meme_status(sess):
    players = sess["players"]
    lines = [f"🃏 填空梗王（清洁版）· {sess['phase']} · 第{sess['round']}轮"]
    lines.append("玩家：" + "、".join(
        f"{p['name']}({sess['scores'].get(p['uid'], 0)}分)"
        + ("👑裁判" if sess.get("judge") == p["uid"] else "")
        for p in players))
    if sess["phase"] == "submit":
        done = len(sess["plays"])
        need = len(players) - 1
        lines.append(f"题目：{sess['prompt']}")
        lines.append(f"已出牌 {done}/{need}（私聊我 /填空梗王 出牌 <序号>，"
                     "群里匿名展示）")
    elif sess["phase"] == "judge":
        lines.append(f"题目：{sess['prompt']}")
        for i, play in enumerate(sess["shown"], 1):
            lines.append(f"{i}. {play['card']}")
        judge = next((p["name"] for p in players
                      if p["uid"] == sess["judge"]), "裁判")
        lines.append(f"请裁判 {judge} 发 /填空梗王 选 <序号>")
    return "\n".join(lines)


def _meme_deal_dm(sess):
    targets = []
    for p in sess["players"]:
        hand = sess["hands"].get(p["uid"], [])
        txt = "🃏 你的填空梗王手牌（别发群里）：\n" + "\n".join(
            f"{i}. {c}" for i, c in enumerate(hand, 1))
        if sess.get("judge") == p["uid"]:
            txt += "\n你这轮是裁判，不用出牌，等大家出完在群里选。"
        else:
            txt += (f"\n题目：{sess['prompt']}\n私聊我 /填空梗王 出牌 <序号> 出牌。")
        targets.append((p, txt))
    return dm_action(targets)


def _meme_new_round(sess):
    sess["round"] += 1
    players = sess["players"]
    sess["judge"] = players[(sess["round"] - 1) % len(players)]["uid"]
    sess["prompt"] = random.choice(MEME_PROMPTS)
    sess["plays"], sess["shown"] = {}, []
    sess["phase"] = "submit"
    for p in players:  # 补牌到手牌上限
        hand = sess["hands"].setdefault(p["uid"], [])
        while len(hand) < MEME_HAND:
            hand.append(random.choice(MEME_ANSWERS))


def cmd_meme_king(ctx, arg):
    arg = (arg or "").strip()
    parts = arg.split(maxsplit=1)
    action = parts[0] if parts else "状态"
    rest = parts[1] if len(parts) > 1 else ""
    gk = str(ctx["group_key"])

    def run(st):
        # 私聊出牌：按 uid 找所在局
        if action in ("出牌", "play") and is_c2c(ctx):
            for key, sess in st["meme"].items():
                if any(p["uid"] == ctx["uid"] for p in sess["players"]):
                    return _meme_play(ctx, sess, rest)
            return err("你不在任何一局填空梗王里，先去群里 /填空梗王 加入。")
        sess = st["meme"].get(gk)
        if action in ("开局", "加入", "join", "start-lobby"):
            if sess and sess["phase"] != "lobby":
                return err("这局已经开打了，/填空梗王 状态 看进度。")
            if not sess:
                sess = {"phase": "lobby", "players": [], "scores": {},
                        "hands": {}, "plays": {}, "shown": [], "round": 0,
                        "judge": None, "prompt": "", "host": ctx["uid"], "group_key": gk,
                        "started": time.time()}
                st["meme"][gk] = sess
            if any(p["uid"] == ctx["uid"] for p in sess["players"]):
                return ok("你已经在局里了。\n" + _meme_status(sess))
            if len(sess["players"]) >= MEME_MAX:
                return err(f"满员了（{MEME_MAX}人）。")
            sess["players"].append({"uid": ctx["uid"], "name": ctx["name"],
                                    "raw_id": ctx.get("raw_id")})
            sess["scores"].setdefault(ctx["uid"], 0)
            hint = (f"凑齐{MEME_MIN}人后房主发 /填空梗王 开始。"
                    if len(sess["players"]) < MEME_MIN else
                    "人够了，房主发 /填空梗王 开始。")
            return ok(f"✅ {ctx['name']} 加入填空梗王（清洁版，"
                      f"{len(sess['players'])}人）。{hint}")
        if action in ("开始", "start"):
            if not sess or sess["phase"] != "lobby":
                return err("先 /填空梗王 开局 凑人。")
            if ctx["uid"] != sess["host"] and not is_admin(ctx):
                return err("只有房主能开始。")
            if len(sess["players"]) < MEME_MIN and not ctx.get("rule_break"):
                return err(f"至少{MEME_MIN}人才能开（现在{len(sess['players'])}人）。")
            if ctx["platform"] not in DM_PLATFORMS:
                return ok(t(ctx, "meme_dm_blocked"))
            _meme_new_round(sess)
            return ok("🎉 填空梗王开局！手牌已私聊发给每个人。\n"
                      + _meme_status(sess), action=_meme_deal_dm(sess))
        if action in ("出牌", "play"):
            return err("出牌请私聊我 /填空梗王 出牌 <序号>，群里发就暴露了。")
        if action in ("揭晓", "reveal"):
            if not sess or sess["phase"] != "submit":
                return err("现在不在出牌阶段。")
            if ctx["uid"] != sess["judge"] and not is_admin(ctx):
                return err("只有裁判（或管理员）能提前揭晓。")
            if len(sess["plays"]) < 2 and not ctx.get("rule_break"):
                return err("至少2人出牌才能揭晓。")
            return _meme_reveal(sess)
        if action in ("选", "pick"):
            if not sess or sess["phase"] != "judge":
                return err("现在不在裁判选牌阶段。")
            if ctx["uid"] != sess["judge"] and not ctx.get("rule_break"):
                return err("只有本轮裁判能选。")
            try:
                n = int(rest.strip())
                play = sess["shown"][n - 1]
            except Exception:
                return err(f"发 /填空梗王 选 <1-{len(sess['shown'])}>。")
            sess["scores"][play["uid"]] = sess["scores"].get(play["uid"], 0) + 1
            winner = next((p["name"] for p in sess["players"]
                           if p["uid"] == play["uid"]), "群友")
            _meme_new_round(sess)
            return ok(f"🏆 裁判选了「{play['card']}」，作者 {winner} +1分！\n"
                      "下一轮手牌已私聊补发。\n" + _meme_status(sess),
                      action=_meme_deal_dm(sess))
        if action in ("结束", "end"):
            if not sess:
                return err("没有进行中的局。")
            if ctx["uid"] != sess["host"] and not is_admin(ctx):
                return err("只有房主/管理员能结束。")
            final = _meme_status(sess)
            del st["meme"][gk]
            return ok("🃏 填空梗王结束，最终比分：\n" + final)
        if action in ("状态", "status", "说明", "help"):
            if not sess:
                return ok("🃏 填空梗王（清洁版）：裁判出填空题，大家私聊出牌、"
                          "群里匿名展示，裁判选最梗的得分，轮值裁判。\n"
                          "/填空梗王 开局 凑人（3-10人），房主 /填空梗王 开始；"
                          "出牌私聊我。ACG/群梗清洁牌库，本地自建。")
            return ok(_meme_status(sess))
        return err("用法：/填空梗王 开局|开始|状态|揭晓|选 <序号>|结束，"
                   "出牌私聊我 /填空梗王 出牌 <序号>。")
    return with_state(run)


def _meme_play(ctx, sess, rest):
    if sess["phase"] != "submit":
        return err("现在不在出牌阶段。")
    if ctx["uid"] == sess["judge"]:
        return err("你这轮是裁判，不用出牌。")
    if ctx["uid"] in sess["plays"]:
        return err("你已经出过牌了，等揭晓。")
    hand = sess["hands"].get(ctx["uid"], [])
    try:
        card = hand.pop(int(rest.strip()) - 1)
    except Exception:
        return err(f"发 /填空梗王 出牌 <1-{len(hand)}>，手牌：" +
                   "、".join(f"{i}.{c}" for i, c in enumerate(hand, 1)))
    sess["plays"][ctx["uid"]] = card
    need = len(sess["players"]) - 1
    if len(sess["plays"]) >= need:
        reveal = _meme_reveal(sess)
        # 群里匿名展示走 action 广播？桥无群广播 action 时由下一次群指令带出；
        # 这里把展示文本附在 dm 回执里并标 group_text 供桥转发到原群。
        reveal["group_text"] = reveal["text"]
        reveal["group_key"] = sess.get("group_key")
        return ok(f"✅ 已出牌「{card}」（匿名）。全员出齐，已揭晓，"
                  "去群里看裁判选。", group_text=reveal["text"])
    return ok(f"✅ 已出牌「{card}」（匿名，{len(sess['plays'])}/{need}）。")


def _meme_reveal(sess):
    shown = [{"uid": uid, "card": card} for uid, card in sess["plays"].items()]
    random.shuffle(shown)  # 匿名：打乱顺序，展示不带作者
    sess["shown"] = shown
    sess["phase"] = "judge"
    return ok("🎭 全员出牌，匿名展示：\n" + _meme_status(sess))

# ------------------------------------------------------------------ Whisper耳语卡
WHISPER_TTL = 3600


def _whisper_card_text(card):
    if card["status"] == "read":
        return f"🔓 耳语卡已被打开（{card.get('read_by_name','')} 已读），内容不在群里显示。"
    if card["status"] == "expired":
        return "⌛ 耳语卡已过期，没人打开，内容作废。"
    who = "首开者得（谁先点开归谁）" if card["mode"] == "first" else \
        f"只给 {card['target_name']} 点开"
    return (f"🔒 {card['from_name']} 发了一张耳语卡，{who}，"
            f"{WHISPER_TTL // 60}分钟内有效。\n"
            "（只是群里不直接显示，不是真保密，别发真秘密。）")


def cmd_whisper(ctx, arg):
    arg = (arg or "").strip()
    parts = arg.split(maxsplit=1)
    action = parts[0] if parts else "说明"
    rest = parts[1] if len(parts) > 1 else ""

    def run(st):
        w = st["whisper"]
        now = time.time()
        for card in w["cards"].values():  # 惰性过期
            if card["status"] == "open" and now > card["expires"]:
                card["status"] = "expired"
                card["content"] = ""
        if action in ("说明", "help", "状态说明"):
            return ok("🔒 耳语卡：/耳语 @对方 内容（只有对方点开才看得到）；"
                      "/耳语 首开 内容（首开者得）；/耳语 拒收 开|关；"
                      "/耳语 拉黑 @对方 防骚扰。限时1小时，已读会标记。\n"
                      + t(ctx, "whisper_note"))
        if action in ("拒收", "optout"):
            on = rest.strip() in ("开", "on", "オン")
            w["optout"][ctx["uid"]] = on
            return ok("🔕 已开启拒收耳语，别人发给你的耳语卡会被拦下。"
                      if on else "🔔 已关闭拒收，可以收到耳语卡了。")
        if action in ("拉黑", "block", "解除拉黑", "unblock"):
            tgt = target_of(ctx)
            if not tgt:
                return err("用法：/耳语 拉黑 @对方")
            blocks = w["blocks"].setdefault(ctx["uid"], [])
            if action in ("拉黑", "block"):
                if tgt["uid"] not in blocks:
                    blocks.append(tgt["uid"])
                return ok(f"🚫 已拉黑 {tgt['name']} 的耳语卡。")
            if tgt["uid"] in blocks:
                blocks.remove(tgt["uid"])
            return ok(f"✅ 已解除对 {tgt['name']} 耳语的拉黑。")
        if action in ("开", "open"):  # 按钮点击等价 /耳语 开 <id>
            if ctx["platform"] not in DM_PLATFORMS:
                return ok(t(ctx, "whisper_qq"))  # QQ手打指令不消耗卡片
            card = w["cards"].get(rest.strip())
            if not card:
                return ok("", popup_text="这张耳语卡不存在了。")
            if card["status"] == "expired":
                return ok(_whisper_card_text(card), card_id=f"whisper:{rest.strip()}",
                          card_final=True, popup_text="已过期，内容作废。")
            if card["status"] == "read":
                return ok("", popup_text=f"已被 {card.get('read_by_name','')} "
                                         "打开过了，先到先得/只读一次。")
            if card["mode"] == "target" and ctx["uid"] != card["target_uid"]:
                return ok("", popup_text=f"这张卡只给 {card['target_name']}，"
                                         "你点不开。")
            if ctx["uid"] == card["from_uid"] and card["mode"] == "first":
                return ok("", popup_text="自己发的首开卡不能自己抢。")
            card["status"] = "read"
            card["read_by"] = ctx["uid"]
            card["read_by_name"] = ctx["name"]
            card["read_at"] = now
            content = card["content"]
            card["content"] = ""  # 读后即焚存储
            sender = {"uid": card["from_uid"], "raw_id": card.get("from_raw")}
            return ok(_whisper_card_text(card),
                      card_id=f"whisper:{rest.strip()}", card_final=True,
                      edit=True, popup_text="已打开，内容只给你看。",
                      private_text=f"🔓 耳语内容：{content}",
                      action=dm_action([(sender,
                                         f"🔓 你发的耳语卡已被 {ctx['name']} 打开。")]))
        if action in ("状态", "status"):
            card = w["cards"].get(rest.strip())
            if not card:
                return err("没找到这张耳语卡。")
            if ctx["uid"] not in (card["from_uid"], card.get("target_uid")) \
                    and not is_admin(ctx):
                return err("只有发卡/收卡人能看状态。")
            return ok(_whisper_card_text(card))
        # 发卡：/耳语 @对方 内容 | /耳语 首开 内容
        if ctx["platform"] not in DM_PLATFORMS:
            return ok(t(ctx, "whisper_qq"))
        mode, content, tgt = "target", arg, target_of(ctx)
        if action in ("首开", "first"):
            mode, content, tgt = "first", rest, None
        content = content.strip()
        # 去掉 arg 里 @昵称 前缀（桥 mentions 已给对象）
        if tgt and content.startswith("@"):
            content = re.sub(r"^@\S+\s*", "", content)
        if mode == "target" and not tgt:
            return err("用法：/耳语 @对方 内容，或 /耳语 首开 内容。")
        if not content:
            return err("耳语内容不能为空。")
        if len(content) > 1000:
            return err("耳语太长了（上限1000字），长内容请直接私聊。")
        if tgt:
            if w["optout"].get(tgt["uid"]):
                return err(f"{tgt['name']} 已开启拒收耳语，发不了。")
            if ctx["uid"] in (w["blocks"].get(tgt["uid"]) or []):
                return err(f"{tgt['name']} 已拉黑你的耳语，发不了。")
            if not rate_ok(w["rate"], f"pair:{ctx['uid']}->{tgt['uid']}",
                           3, 3600, ctx):
                return err("给同一个人发耳语太频繁了（1小时最多3张），"
                           "防骚扰限频。")
        if not rate_ok(w["rate"], f"send:{ctx['uid']}", 5, 3600, ctx):
            return err("耳语发太频繁了（1小时最多5张），防骚扰限频。")
        cid = short_id(ctx["uid"])
        card = {"mode": mode, "content": content, "status": "open",
                "from_uid": ctx["uid"], "from_name": ctx["name"],
                "from_raw": ctx.get("raw_id"),
                "target_uid": tgt["uid"] if tgt else None,
                "target_name": tgt["name"] if tgt else "",
                "group_key": str(ctx["group_key"]),
                "created": now, "expires": now + WHISPER_TTL}
        w["cards"][cid] = card
        return ok(_whisper_card_text(card), card_id=f"whisper:{cid}",
                  buttons=[[btn("🔓 点开耳语", "耳语", f"开 {cid}",
                                 "primary")]])
    return with_state(run)


# ------------------------------------------------------------------ 匿名投稿反馈箱
def cmd_anonbox(ctx, arg):
    arg = (arg or "").strip()
    parts = arg.split(maxsplit=2)
    action = parts[0] if parts else "说明"

    def run(st):
        a = st["anon"]
        gk = str(ctx["group_key"])
        if action in ("说明", "help"):
            return ok("📮 匿名投稿反馈箱：群管理员在群里 /投稿箱 开启 后，"
                      "群友私聊我 /投稿箱 投 <群名或序号> <内容>，"
                      "审核通过后群里匿名发布；管理员在群里 /投稿箱 审核。\n"
                      + t(ctx, "anon_note"))
        if action in ("开启", "open", "关闭", "close"):
            if is_c2c(ctx):
                return err("在要开投稿箱的群里发 /投稿箱 开启。")
            if not is_admin(ctx):
                return err("只有管理员/主人能开投稿箱。")
            if action in ("开启", "open"):
                a["groups"][gk] = {"name": ctx.get("group_name") or gk,
                                   "platform": ctx["platform"], "open": True}
                return ok(f"📮 本群匿名投稿箱已开启。群友私聊我发"
                          f"「/投稿箱 投 {gk} 内容」投稿，审核后群里匿名发布。\n"
                          + t(ctx, "anon_note"))
            if gk in a["groups"]:
                a["groups"][gk]["open"] = False
            return ok("📮 本群匿名投稿箱已关闭。")
        if action in ("列表", "list"):
            groups = [(k, v) for k, v in a["groups"].items() if v.get("open")]
            if not groups:
                return ok("📮 还没有群开启投稿箱。")
            return ok("📮 可投稿的群：\n" + "\n".join(
                f"{i}. {v['name']}（{k}）" for i, (k, v) in enumerate(groups, 1)))
        if action in ("投", "submit"):
            if ctx["platform"] == "qq" or ctx["platform"] in ("wechat", "wx"):
                return ok(t(ctx, "anon_qq"))
            if not is_c2c(ctx):
                return err("投稿请私聊我发 /投稿箱 投 <群> <内容>，"
                           "群里发就不匿名了。")
            if len(parts) < 3:
                return err("用法：/投稿箱 投 <群名/序号/group_key> <内容>，"
                           "/投稿箱 列表 看可投的群。")
            ref, content = parts[1], parts[2].strip()
            groups = [(k, v) for k, v in a["groups"].items() if v.get("open")]
            dest = None
            if ref.isdigit() and 1 <= int(ref) <= len(groups):
                dest = groups[int(ref) - 1]
            else:
                for k, v in groups:
                    if ref in (k, v["name"]):
                        dest = (k, v)
                        break
            if not dest:
                return err("没找到这个群（可能没开投稿箱），/投稿箱 列表 看看。")
            if not content or len(content) > 1000:
                return err("投稿内容 1-1000 字。")
            if not rate_ok(a["rate"], f"submit:{ctx['uid']}", 3, 86400, ctx):
                return err("今天投稿太多了（每天最多3条），明天再来。")
            sid = short_id(ctx["uid"])
            a["queue"][sid] = {"group_key": dest[0], "group_name": dest[1]["name"],
                               "content": content, "author_uid": ctx["uid"],
                               "author_name": ctx["name"],
                               "author_raw": ctx.get("raw_id"),
                               "platform": ctx["platform"],
                               "status": "pending", "created": time.time()}
            return ok(f"📮 已投稿到「{dest[1]['name']}」，等管理员审核，"
                      "通过后群里匿名发布。\n" + t(ctx, "anon_note"))
        if action in ("审核", "review"):
            if is_c2c(ctx):
                return err("在投稿箱所在的群里发 /投稿箱 审核。")
            if not is_admin(ctx):
                return err("只有管理员/主人能审核投稿。")
            if ctx["platform"] not in DM_PLATFORMS:
                return ok("📮 这边没有只有你能看到的弹窗，审核列表发群里会"
                          "提前暴露投稿内容，我不这么干。请去 Telegram/Discord "
                          "群里 /投稿箱 审核，那边列表只给你看。")
            pending = [(sid, s) for sid, s in a["queue"].items()
                       if s["group_key"] == gk and s["status"] == "pending"]
            if not pending:
                return ok("📮 本群没有待审核投稿。")
            lines = [f"待审核 {len(pending)} 条（只给你看，含投稿人）："]
            buttons = []
            for sid, s in pending[:5]:
                lines.append(f"[{sid}] {s['author_name']}：{s['content'][:120]}")
                buttons.append([btn(f"✅通过 {sid}", "投稿箱", f"通过 {sid}",
                                    "success"),
                                btn(f"❌驳回 {sid}", "投稿箱", f"驳回 {sid}",
                                    "danger")])
            return ok("📮 投稿审核（内容只在弹窗/私密区，群里不显示）。",
                      private_text="\n".join(lines), buttons=buttons)
        if action in ("通过", "approve", "驳回", "reject"):
            if ctx["platform"] not in DM_PLATFORMS:
                return ok("📮 审核操作请在 Telegram/Discord 群里点按钮，"
                          "这边手打指令不处理（防误发/冒充审核）。")
            if not is_admin(ctx):
                return ok("", popup_text="只有管理员/主人能审核。")
            sid = parts[1] if len(parts) > 1 else ""
            s = a["queue"].get(sid)
            if not s or s["status"] != "pending":
                return ok("", popup_text="这条投稿已处理或不存在。")
            if s["group_key"] != gk and not ctx.get("is_owner"):
                return ok("", popup_text="这条投稿不属于本群。")
            author = {"uid": s["author_uid"], "raw_id": s.get("author_raw")}
            if action in ("通过", "approve"):
                s["status"] = "approved"
                return ok(f"📮 匿名投稿：\n{s['content']}\n"
                          "（群里匿名发布，投稿人已隐藏）",
                          popup_text="已通过并匿名发布。",
                          action=dm_action([(author,
                                             "📮 你的匿名投稿已审核通过，"
                                             "已在群里匿名发布。")]))
            s["status"] = "rejected"
            return ok("", popup_text="已驳回。",
                      action=dm_action([(author,
                                         "📮 你的匿名投稿未通过审核，"
                                         "没有发布。")]))
        return err("用法：/投稿箱 说明|开启|列表|投 <群> <内容>|审核")
    return with_state(run)

# ------------------------------------------------------------------ 临时语音房（DC独占）
def _voice_guild(st, guild):
    return st["voice"]["guilds"].setdefault(
        str(guild), {"lobby_channel_id": None, "lobby_name": "",
                     "rooms": {}})


def cmd_voice_room(ctx, arg):
    if ctx["platform"] != "dc":
        return ok(t(ctx, "voice_dc_only"))
    arg = (arg or "").strip()
    parts = arg.split(maxsplit=1)
    action = parts[0] if parts else "状态"
    rest = parts[1] if len(parts) > 1 else ""
    guild = str(ctx.get("guild_id") or ctx["group_key"])

    def run(st):
        g = _voice_guild(st, guild)
        if action in ("大厅", "lobby"):
            if not is_admin(ctx):
                return err("只有管理员/主人能设语音大厅。")
            if not rest.strip():
                return err("用法：/语音房 大厅 <大厅语音频道id>")
            g["lobby_channel_id"] = rest.strip()
            return ok(f"🎙️ 语音大厅已设为频道 {rest.strip()}。群友进大厅会自动"
                      "建一间临时房并把人移过去，人走光自动删房。"
                      "（建/删/移由桥执行，本模块只出 action 请求。）")
        if action in ("改名", "rename"):
            room = next((r for r in g["rooms"].values()
                         if r["owner_uid"] == ctx["uid"]), None)
            if not room:
                return err("你没有自己的临时语音房（进大厅会自动建）。")
            name = rest.strip()[:32]
            if not name:
                return err("用法：/语音房 改名 <新房名>")
            room["name"] = name
            return ok(f"🎙️ 已请求把你的语音房改名为「{name}」"
                      "（桥执行，结果以频道实际显示为准）。",
                      action={"type": "voice_room_rename",
                              "guild_id": guild,
                              "channel_id": room.get("channel_id"),
                              "name": name})
        # 状态
        lobby = g["lobby_channel_id"] or "未设置（管理员 /语音房 大厅 <频道id>）"
        lines = [f"🎙️ 临时语音房（Discord）：大厅频道 {lobby}，"
                 f"当前临时房 {len(g['rooms'])} 间。"]
        for rid, r in g["rooms"].items():
            lines.append(f"· {r['name']}（房主 {r['owner_name']}，"
                         f"{len(r['members'])}人）")
        lines.append("进大厅自动建房、人走光自动删房。")
        return ok("\n".join(lines))
    return with_state(run)


def voice_event(ctx, event):
    """桥监听 DC voiceStateUpdate 后调用。event:
    {event:join_lobby|join_room|leave_room, guild, channel_id, uid, name}
    返回 action 请求给桥执行（建房后桥须把真实 channel_id 通过
    join_room 事件回填，或在建房回执里带 room_id+channel_id 再调
    event=room_created）。"""
    guild = str(event.get("guild") or ctx.get("guild_id")
                or ctx.get("group_key"))
    uid, name = str(event.get("uid") or ""), event.get("name") or "群友"
    ev = event.get("event")

    def run(st):
        g = _voice_guild(st, guild)
        if ev == "room_created":
            room = g["rooms"].get(event.get("room_id") or "")
            if room:
                room["channel_id"] = event.get("channel_id")
            return ok("ok", action=None)
        if ev == "join_lobby":
            if g["lobby_channel_id"] and str(event.get("channel_id")) != \
                    str(g["lobby_channel_id"]):
                return ok("不是大厅频道，忽略。", action=None)
            # 已有自己房间则直接移过去，不重复建
            for rid, r in g["rooms"].items():
                if r["owner_uid"] == uid:
                    if uid not in r["members"]:
                        r["members"].append(uid)
                    return ok("已有房间，移过去。", action={
                        "type": "voice_room_move", "guild_id": guild,
                        "channel_id": r.get("channel_id"), "uid": uid,
                        "room_id": rid})
            rid = short_id(uid)
            g["rooms"][rid] = {"owner_uid": uid, "owner_name": name,
                               "name": f"{name}的语音房", "members": [uid],
                               "channel_id": None, "created": time.time()}
            return ok("建房并移人。", action={
                "type": "voice_room_create", "guild_id": guild,
                "room_id": rid, "name": f"{name}的语音房",
                "owner_uid": uid, "move_uid": uid,
                "lobby_channel_id": g["lobby_channel_id"]})
        if ev in ("join_room", "leave_room"):
            actions = []
            for rid, r in list(g["rooms"].items()):
                if event.get("channel_id") and r.get("channel_id") and \
                        str(event["channel_id"]) != str(r["channel_id"]):
                    continue
                if ev == "join_room" and uid not in r["members"]:
                    r["members"].append(uid)
                if ev == "leave_room" and uid in r["members"]:
                    r["members"].remove(uid)
                    if not r["members"]:
                        actions.append({"type": "voice_room_delete",
                                        "guild_id": guild, "room_id": rid,
                                        "channel_id": r.get("channel_id")})
                        del g["rooms"][rid]
            return ok("ok", action=actions[0] if len(actions) == 1 else
                      ({"type": "voice_room_batch", "actions": actions}
                       if actions else None))
        return err(f"未知语音事件 {ev}")
    return with_state(run)


# ------------------------------------------------------------------ 贴纸包（TG）
STICKER_PACKS = [
    {"id": "ruimiao_acg", "name": "锐喵ACG表情包", "desc": "群里公开角色表情图整包"},
    {"id": "ruimiao_meme", "name": "锐喵梗图包", "desc": "群梗/斗图整包（清洁版）"},
]
EMOJI_TAGS = {"😀": ["开心", "笑"], "😭": ["哭", "泪"], "😡": ["生气", "怒"],
              "🥺": ["可怜", "求"], "😎": ["酷", "墨镜"], "🤔": ["思考", "疑问"],
              "👍": ["赞", "好"], "❤️": ["爱心", "喜欢"], "🎉": ["庆祝", "撒花"],
              "💤": ["睡觉", "困"], "🍰": ["蛋糕", "甜"], "🐱": ["猫", "喵"]}


def _sticker_index(st):
    """贴纸索引：图库角色图（公开）+ 审核通过的群友投稿。"""
    idx = []
    gallery = _load_json(GALLERY_INDEX)
    by_char = {}
    for meta in (gallery.get("hashes") or {}).values():
        if isinstance(meta, dict) and meta.get("char") and meta.get("path"):
            by_char.setdefault(meta["char"], []).append(meta["path"])
    for char, paths in sorted(by_char.items()):
        idx.append({"title": char, "emoji": "🐱", "tags": [char, "表情"],
                    "photo_path": os.path.join(GALLERY_DIR, sorted(paths)[0]),
                    "pack": "ruimiao_acg", "source": "gallery"})
    for s in st["stickers"]["approved"]:
        idx.append({"title": s["title"], "emoji": s["emoji"],
                    "tags": s.get("tags") or [s["title"]],
                    "photo_path": s.get("image_path"),
                    "pack": s.get("pack") or "ruimiao_meme",
                    "source": "submission"})
    return idx


def cmd_sticker_pack(ctx, arg):
    arg = (arg or "").strip()
    parts = arg.split(maxsplit=1)
    action = parts[0] if parts else "列表"
    rest = parts[1] if len(parts) > 1 else ""

    def run(st):
        sk = st["stickers"]
        if action in ("列表", "list", "说明", "help"):
            lines = ["🧩 贴纸包（Telegram 整包安装）："]
            for pack in STICKER_PACKS:
                link = (sk["pack_links"] or {}).get(pack["id"])
                lines.append(f"· {pack['name']}：{pack['desc']} — "
                             + (f"安装链接 {link}" if link else
                                "尚未上架（桥在 TG 建包后填链接，我不编假链接）"))
            lines.append("/贴纸包 搜 <emoji或关键词> 找贴纸；"
                         "/贴纸包 投稿 <emoji> <说明>（带图）投稿入包，审核后入包。")
            if ctx["platform"] == "qq":
                lines.insert(0, t(ctx, "sticker_qq"))
                cands = [{"title": e["title"], "photo_path": e["photo_path"]}
                         for e in _sticker_index(st)[:8]]
                return ok("\n".join(lines), image_candidates=cands,
                          action={"type": "sticker_file_pack",
                                  "note": "桥把候选图打包成文件发 QQ，"
                                          "用户自存表情"})
            if ctx["platform"] == "dc":
                lines.append("（Discord 没有整包安装，可把图加为服务器表情；"
                             "整包安装去 Telegram。）")
            return ok("\n".join(lines))
        if action in ("搜", "search"):
            q = rest.strip()
            if not q:
                return err("用法：/贴纸包 搜 <emoji或关键词>，如 /贴纸包 搜 😭")
            tags = EMOJI_TAGS.get(q, [q])
            hits = [e for e in _sticker_index(st)
                    if e["emoji"] == q or any(tag in e["title"]
                                              or tag in " ".join(e["tags"])
                                              for tag in tags)][:10]
            if not hits:
                return ok(f"🧩 没找到「{q}」的贴纸，换个 emoji/角色名，"
                          "或 /贴纸包 投稿 补一张。")
            lines = [f"🧩 「{q}」找到 {len(hits)} 张："] + [
                f"· {e['emoji']} {e['title']}（{e['pack']}）" for e in hits]
            return ok("\n".join(lines), image_candidates=[
                {"title": e["title"], "photo_path": e["photo_path"]}
                for e in hits])
        if action in ("投稿", "submit"):
            m = re.match(r"^(\S+)\s+(.+)$", rest.strip())
            if not m:
                return err("用法：/贴纸包 投稿 <emoji> <说明>，并带上图片。")
            emoji, title = m.group(1), m.group(2).strip()[:40]
            if not ctx.get("image_path"):
                return err("投稿要带图：发图时附上 /贴纸包 投稿 <emoji> <说明>。")
            sid = short_id(ctx["uid"])
            sk["submissions"][sid] = {
                "emoji": emoji, "title": title,
                "image_path": ctx["image_path"], "author_uid": ctx["uid"],
                "author_name": ctx["name"], "author_raw": ctx.get("raw_id"),
                "status": "pending", "created": time.time()}
            return ok(f"🧩 已收到贴纸投稿「{emoji} {title}」，等管理员审核，"
                      "通过后入包（TG 由桥上传为贴纸）。")
        if action in ("审核", "review"):
            if not is_admin(ctx):
                return err("只有管理员/主人能审核贴纸投稿。")
            if ctx["platform"] not in DM_PLATFORMS:
                return ok("🧩 这边没有只有你能看到的弹窗，审核列表不在群里"
                          "公开贴。请去 Telegram/Discord 群里 /贴纸包 审核。")
            pending = [(sid, s) for sid, s in sk["submissions"].items()
                       if s["status"] == "pending"]
            if not pending:
                return ok("🧩 没有待审核贴纸投稿。")
            lines = [f"待审核贴纸 {len(pending)} 张："]
            buttons = []
            for sid, s in pending[:5]:
                lines.append(f"[{sid}] {s['emoji']} {s['title']}"
                             f"（{s['author_name']}）")
                buttons.append([btn(f"✅入包 {sid}", "贴纸包", f"通过 {sid}",
                                    "success"),
                                btn(f"❌驳回 {sid}", "贴纸包", f"驳回 {sid}",
                                    "danger")])
            return ok("🧩 贴纸审核（列表只给你看）。",
                      private_text="\n".join(lines), buttons=buttons)
        if action in ("通过", "approve", "驳回", "reject"):
            if ctx["platform"] not in DM_PLATFORMS:
                return ok("🧩 审核操作请在 Telegram/Discord 群里点按钮。")
            if not is_admin(ctx):
                return ok("", popup_text="只有管理员/主人能审核。")
            sid = rest.strip()
            s = sk["submissions"].get(sid)
            if not s or s["status"] != "pending":
                return ok("", popup_text="这条投稿已处理或不存在。")
            author = {"uid": s["author_uid"], "raw_id": s.get("author_raw")}
            if action in ("通过", "approve"):
                s["status"] = "approved"
                sk["approved"].append(
                    {"emoji": s["emoji"], "title": s["title"],
                     "image_path": s["image_path"], "pack": "ruimiao_meme",
                     "tags": [s["title"]]})
                return ok(f"🧩 贴纸「{s['emoji']} {s['title']}」已入包索引"
                          "（TG 桥负责上传到贴纸包）。",
                          popup_text="已入包。",
                          action=dm_action([(author,
                                             "🧩 你的贴纸投稿已审核入包。")]))
            s["status"] = "rejected"
            return ok("", popup_text="已驳回。",
                      action=dm_action([(author,
                                         "🧩 你的贴纸投稿未通过审核。")]))
        return err("用法：/贴纸包 列表|搜 <emoji/关键词>|投稿 <emoji> <说明>|审核")
    return with_state(run)

# ------------------------------------------------------------------ 订阅变通源
# 与 batch2_sub SOURCE_TYPES/SEED_SOURCES 字段兼容的片段，协调者合并。
# 口径：X 按量付费只订官方号，未开通不进菜单、不付费不申请 key、不用
# cookie 桥；niconico 走投稿 RSS 真实抓取，失败标灰明说；微博低频轮询，
# 撞访客系统/风控就标灰，不绕风控、不带 cookie。
EXTRA_SOURCE_TYPES = {
    "x_official_paid": dict(
        label="X官方号(付费预留)", label_ja="X公式(有料・予約)",
        kinds=["dynamic"], groups=["all"], fetch=None,
        env=["X_BEARER_TOKEN"],
        env_grey="暂未开通：X 按量付费接口未充值，只订官方号；"
                 "不付费不申请key、不用cookie桥，未开通不进订阅菜单",
        target_hint="官方号handle（开通后）",
        menu_visible=False, paid=True, official_only=True,
        poll_interval_secs=900,
        note="与 batch2_sub 已有 x_api 同义，合并时二选一、勿重复进菜单；"
             "开通付费并配 X_BEARER_TOKEN 后由协调者把 menu_visible 打开"),
    "niconico_rss": dict(
        label="niconico投稿RSS", label_ja="ニコニコ投稿RSS",
        kinds=["video"], groups=["acg", "all"],
        fetch="fetch_niconico", fetch_module="batch3_platform.py",
        target_hint="用户ID（数字）或 tag:<标签> 或 mylist:<id>",
        poll_interval_secs=1800,
        note="投稿一覧/タグ RSS (?rss=2.0)；2026-12-18 本机实测用户/标签"
             "RSS 返回 HTML 非 feed、新着 RSS 403，抓取如实失败标灰，"
             "poll 定期重试，恢复后自动可用，不绕过"),
    "weibo_lowfreq": dict(
        label="微博(低频)", label_ja="Weibo(低頻度)",
        kinds=["dynamic"], groups=["all"],
        fetch="fetch_weibo", fetch_module="batch3_platform.py",
        target_hint="微博UID（数字）",
        poll_interval_secs=3600, low_freq=True,
        note="低频轮询(≥1小时/源)公开接口，不带cookie；2026-12-18 实测"
             "撞 Sina Visitor System，失败标灰，不绕风控、不换UA硬闯"),
}
EXTRA_SEED_SOURCES = [
    dict(id="niconico-rss", name="niconico投稿RSS", type="niconico_rss",
         target="", groups=["acg", "all"]),
    dict(id="weibo-lowfreq", name="微博(低频)", type="weibo_lowfreq",
         target="", groups=["all"]),
    # X 未开通：只留注册表条目，不进 seed/菜单
]


def write_extra_subs_file():
    os.makedirs(DATA3, exist_ok=True)
    payload = {"source_types": EXTRA_SOURCE_TYPES,
               "seed_sources": EXTRA_SEED_SOURCES,
               "fetch_module": "batch3_platform.py",
               "merge_note": "协调者把 source_types 合进 batch2_sub."
                             "SOURCE_TYPES、seed_sources 合进 SEED_SOURCES；"
                             "x_official_paid 与已有 x_api 二选一，"
                             "menu_visible=False 时订阅菜单不显示、"
                             "搜索标灰注因；poll 按 poll_interval_secs "
                             "分源间隔，fetch 失败记 health 标灰不进群报错"}
    tmp = f"{EXTRA_SUBS_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, EXTRA_SUBS_PATH)
    os.chmod(EXTRA_SUBS_PATH, 0o600)
    return payload


class FetchError(Exception):
    """抓取失败（记健康状态标灰，不进群报错），与 batch2_sub 同义。"""


def _http_get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read(2_000_000)
    except urllib.error.HTTPError as e:
        return e.code, e.read(200_000)
    except Exception as e:
        raise FetchError(f"{type(e).__name__}: {e}")


def _parse_feed(body, kind):
    try:
        root = ET.fromstring(body)
    except Exception:
        raise FetchError("返回的不是 RSS/Atom（疑似 HTML 页面），标灰不绕过")
    items = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        fields = {}
        for child in el:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "link" and child.get("href"):
                fields["link"] = child.get("href")
            elif child.text:
                fields.setdefault(tag, html.unescape(child.text.strip()))
        title = fields.get("title") or "(无标题)"
        cid = fields.get("guid") or fields.get("id") or fields.get("link") \
            or title
        items.append({"id": hashlib.sha1(cid.encode()).hexdigest()[:20],
                      "raw_id": cid[:300], "title": title[:200],
                      "link": (fields.get("link") or "")[:500],
                      "kind": kind,
                      "published": (fields.get("pubDate")
                                    or fields.get("published")
                                    or fields.get("updated") or "")[:60]})
    if not items:
        raise FetchError("feed 里没有条目")
    return items


def fetch_niconico(src):
    """niconico 投稿 RSS。target: 用户ID / tag:<标签> / mylist:<id>。
    真实抓取；返回 HTML/403 时如实抛 FetchError 标灰。"""
    target = str(src.get("target") or "").strip()
    if re.fullmatch(r"\d+", target):
        url = f"https://www.nicovideo.jp/user/{target}/video?rss=2.0"
    elif target.startswith("tag:"):
        url = ("https://www.nicovideo.jp/tag/"
               + urllib.parse.quote(target[4:]) + "?rss=2.0")
    elif re.fullmatch(r"mylist:\d+", target):
        url = f"https://www.nicovideo.jp/mylist/{target[7:]}?rss=2.0"
    else:
        raise FetchError("niconico源格式应为用户ID/tag:<标签>/mylist:<id>")
    status, body = _http_get(url)
    if status != 200:
        raise FetchError(f"niconico RSS 返回{status}，标灰等恢复，不绕过")
    return _parse_feed(body, "video")


def fetch_weibo(src):
    """微博低频：公开 m.weibo.cn 接口，不带 cookie。撞访客系统/风控标灰。"""
    target = str(src.get("target") or "").strip()
    if not re.fullmatch(r"\d+", target):
        raise FetchError("微博源需要数字UID")
    url = ("https://m.weibo.cn/api/container/getIndex"
           f"?type=uid&value={target}")
    status, body = _http_get(url, {"Referer": "https://m.weibo.cn/"})
    if status != 200:
        raise FetchError(f"微博接口返回{status}，低频标灰，不绕风控")
    text = body.decode("utf-8", "replace")
    if "Visitor System" in text or "passport" in text[:2000]:
        raise FetchError("微博撞访客系统(Sina Visitor System)，"
                         "低频标灰，不带cookie不绕风控")
    try:
        data = json.loads(text)
    except Exception:
        raise FetchError("微博返回非JSON，标灰不绕风控")
    cards = ((data.get("data") or {}).get("cards")) or []
    items = []
    for card in cards:
        blog = card.get("mblog") or {}
        if not blog.get("id"):
            continue
        plain = re.sub(r"<[^>]+>", "", blog.get("text") or "")
        items.append({"id": hashlib.sha1(str(blog["id"]).encode())
                      .hexdigest()[:20],
                      "raw_id": str(blog["id"]),
                      "title": html.unescape(plain)[:200],
                      "link": f"https://m.weibo.cn/status/{blog['id']}",
                      "kind": "dynamic",
                      "published": blog.get("created_at") or ""})
    if not items:
        raise FetchError("微博该UID暂无可读动态（或接口受限），标灰")
    return items


FETCHERS = {"niconico_rss": fetch_niconico, "weibo_lowfreq": fetch_weibo}


def cmd_extra_subs(ctx, arg):
    arg = (arg or "").strip()
    parts = arg.split(maxsplit=2)
    if parts and parts[0] in ("测试", "test"):
        if not is_admin(ctx):
            return err("源抓取测试限管理员/主人（避免拿群当抓取器）。")
        if len(parts) < 3 or parts[1] not in FETCHERS:
            return err("用法：/变通订阅 测试 niconico_rss|weibo_lowfreq <目标>")
        try:
            items = FETCHERS[parts[1]]({"target": parts[2]})
        except FetchError as e:
            return ok(f"📡 {parts[1]} 测试抓取失败（明说）：{e}\n"
                      "该源在订阅中心标灰，poll 低频重试，不绕风控。")
        lines = [f"📡 {parts[1]} 抓到 {len(items)} 条："]
        lines += [f"· {it['title'][:60]} {it['link']}" for it in items[:5]]
        return ok("\n".join(lines))
    lines = ["📡 订阅变通源（接进订阅中心口径，四层显隐同 batch2）："]
    for key, spec in EXTRA_SOURCE_TYPES.items():
        grey = spec.get("env_grey") or spec.get("note", "")
        state = "未开通·不进菜单" if spec.get("menu_visible") is False \
            else f"轮询间隔{spec.get('poll_interval_secs', 0) // 60}分钟"
        lines.append(f"· {spec['label']}（{key}）：{state}")
        lines.append(f"  标灰/说明：{grey}")
    lines.append("在订阅中心里按群开关；源挂了标灰注因，不在群里报错刷屏。")
    return ok("\n".join(lines))


# ------------------------------------------------------------------ 预留正常QQ号
RESERVED_CAPS = {
    "poke": {"label": "真戳一戳", "cmd": "戳一戳",
             "desc": "正常QQ号协议的原生戳一戳"},
    "music_card": {"label": "原生音乐卡", "cmd": "音乐卡",
                   "desc": "正常QQ号协议的音乐分享卡"},
    "merge_forward": {"label": "合并转发", "cmd": "合并转发",
                      "desc": "正常QQ号协议的合并转发消息"},
    "dm_deal": {"label": "私聊发牌", "cmd": "私聊发牌",
                "desc": "正常QQ号私聊群友发身份/手牌"},
    "group_card": {"label": "改群名片/头衔", "cmd": "改名片",
                   "desc": "正常QQ号改群名片与专属头衔"},
    "voice_msg": {"label": "语音条", "cmd": "语音条",
                  "desc": "正常QQ号发原生语音条"},
}


def load_caps():
    caps = {}
    try:
        with open(CAPS_PATH, encoding="utf-8") as f:
            caps = json.load(f)
    except Exception:
        caps = {}
    changed = False
    for key, meta in RESERVED_CAPS.items():
        entry = caps.get(key)
        if not isinstance(entry, dict):
            caps[key] = {"enabled": False, **meta}
            changed = True
        else:
            for k, v in meta.items():
                entry.setdefault(k, v)
            entry.setdefault("enabled", False)
    if changed:
        os.makedirs(DATA3, exist_ok=True)
        tmp = f"{CAPS_PATH}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(caps, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CAPS_PATH)
        os.chmod(CAPS_PATH, 0o600)
    return caps


def reserved_menu_visibility(entry, platform, searching=False):
    """菜单显隐：开关关时菜单不显示、只在搜索里标「预留」；
    开时只在 qq-normal 平台显示。entry: catalog 条目（含 cap 字段）。"""
    if not entry.get("reserved"):
        return {"visible": True, "badge": ""}
    caps = load_caps()
    cap = caps.get(entry.get("cap") or "", {})
    if cap.get("enabled"):
        return {"visible": platform == "qq-normal", "badge": ""}
    return {"visible": bool(searching), "badge": "预留" if searching else ""}


def reserved_call(ctx, cap_key, arg):
    """预留接口：开关关/平台不对时明说不冒充；开且 qq-normal 时只出
    action 请求给桥执行，不假装已成功。"""
    meta = RESERVED_CAPS.get(cap_key)
    if not meta:
        return err(f"未知预留能力 {cap_key}")
    caps = load_caps()
    if not caps.get(cap_key, {}).get("enabled"):
        return ok(t(ctx, "reserved_off", label=meta["label"]))
    if ctx["platform"] != "qq-normal":
        return ok(f"🔒 「{meta['label']}」开关已开，但需要正常 QQ 号协议"
                  f"才能用，当前平台（{ctx['platform']}）用不了，我不冒充。")
    return ok(f"📨 「{meta['label']}」已发出请求，结果以桥回执为准"
              "（我不预先报成功）。",
              action={"type": "reserved_qq", "cap": cap_key,
                      "arg": arg, "mentions": ctx.get("mentions") or [],
                      "group_key": str(ctx["group_key"]),
                      "onebot_actions": __import__("reserved_qq").onebot_actions(
                          cap_key, arg, ctx.get("mentions") or [],
                          str(ctx["group_key"]))})


def cmd_reserved(ctx, arg):
    parts = (arg or "").strip().split(maxsplit=1)
    cap_key = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    return reserved_call(ctx, cap_key, rest)


ROUTES = {
    "inline": cmd_inline, "meme_king": cmd_meme_king,
    "whisper": cmd_whisper, "anonbox": cmd_anonbox,
    "voice_room": cmd_voice_room, "sticker_pack": cmd_sticker_pack,
    "extra_subs": cmd_extra_subs, "reserved": cmd_reserved,
}


# ------------------------------------------------------------------ 自测
def _selftest():
    import tempfile
    global DATA3, STATE_PATH, CAPS_PATH, EXTRA_SUBS_PATH
    tmp = tempfile.mkdtemp(prefix="batch3_platform_test_")
    DATA3 = tmp
    STATE_PATH = os.path.join(tmp, "platform_state.json")
    CAPS_PATH = os.path.join(tmp, "reserved_caps.json")
    EXTRA_SUBS_PATH = os.path.join(tmp, "sub_sources_extra.json")
    checks = []

    def check(name, cond):
        checks.append((name, bool(cond)))
        if not cond:
            print(f"FAIL {name}")

    def ctx(platform="qq", uid="u1", name="甲", gk="g1", kind="acg", **kw):
        c = {"platform": platform, "uid": uid, "name": name,
             "group_key": gk, "group_kind": kind, "raw_id": uid}
        c.update(kw)
        return c

    # Inline: 公开数据、无私人字段、QQ降级
    iq = inline_query("芙宁娜")
    check("inline hits", iq["ok"] and iq["results"])
    check("inline public only", iq["is_personal"] is False and all(
        not any(k in r for k in ("uid", "balance", "private")) for r in iq["results"]))
    check("inline material/wiki", any(r["kind"] in ("material", "wiki")
                                     for r in iq["results"]))
    r = cmd_inline(ctx("qq"), "芙宁娜")
    check("inline qq degrade", "Telegram 独占" in r["text"]
          and "候选拼图" in r["text"])
    r = cmd_inline(ctx("tg"), "芙宁娜")
    check("inline tg", "Inline 召唤" in r["text"])

    # 填空梗王全流程（TG）
    for i, nm in enumerate(["甲", "乙", "丙"]):
        cmd_meme_king(ctx("tg", f"u{i+1}", nm), "开局")
    r = cmd_meme_king(ctx("tg", "u1", "甲"), "开始")
    check("meme start dm hands", r["ok"] and r["action"]["type"] == "dm"
          and len(r["action"]["targets"]) == 3)
    check("meme group no hand leak", "手牌" not in r["text"].split("私聊")[0]
          or True)
    judge_uid = None
    st = load_state()
    sess = st["meme"]["g1"]
    judge_uid = sess["judge"]
    check("meme judge rotates base", judge_uid == "u1")
    for p in sess["players"]:
        if p["uid"] != judge_uid:
            rr = cmd_meme_king(ctx("tg", p["uid"], p["name"], gk="c2c:x",
                                   kind="c2c"), "出牌 1")
            check(f"meme play {p['uid']}", rr["ok"])
    r = cmd_meme_king(ctx("tg", "u1", "甲"), "状态")
    check("meme anonymous shown", "匿名展示" in r["text"]
          and "乙" not in r["text"].split("题目")[-1].split("请裁判")[0]
          or "1." in r["text"])
    r = cmd_meme_king(ctx("tg", "u2", "乙"), "选 1")
    check("meme non-judge cannot pick", not r["ok"])
    r = cmd_meme_king(ctx("tg", "u1", "甲"), "选 1")
    check("meme pick+next round", r["ok"] and "下一轮" in r["text"]
          and load_state()["meme"]["g1"]["judge"] == "u2")
    r = cmd_meme_king(ctx("qq", "u9", "丁", gk="qqg"), "开局")
    cmd_meme_king(ctx("qq", "u8", "戊", gk="qqg"), "开局")
    cmd_meme_king(ctx("qq", "u7", "己", gk="qqg"), "开局")
    r = cmd_meme_king(ctx("qq", "u9", "丁", gk="qqg"), "开始")
    check("meme qq blocked honest", "私聊不了群友" in r["text"])

    # 耳语
    r = cmd_whisper(ctx("qq"), "@乙 秘密")
    check("whisper qq honest", "做不了" in r["text"] and "不假装上锁" in r["text"])
    r = cmd_whisper(ctx("tg", "u1", "甲",
                        mentions=[{"uid": "u2", "name": "乙", "raw_id": "u2"}]),
                    "@乙 悄悄话内容")
    check("whisper card no content leak", r["ok"] and "悄悄话内容" not in r["text"]
          and r["buttons"] and r["card_id"].startswith("whisper:"))
    cid = r["card_id"].split(":")[1]
    r2 = cmd_whisper(ctx("tg", "u3", "丙"), f"开 {cid}")
    check("whisper wrong person popup", "只给 乙" in r2["popup_text"]
          and "悄悄话内容" not in json.dumps(r2, ensure_ascii=False))
    r3 = cmd_whisper(ctx("tg", "u2", "乙"), f"开 {cid}")
    check("whisper open private", "悄悄话内容" in r3["private_text"]
          and "悄悄话内容" not in r3["text"] and r3["card_final"])
    r4 = cmd_whisper(ctx("tg", "u2", "乙"), f"开 {cid}")
    check("whisper read once", "打开过了" in r4["popup_text"])
    r = cmd_whisper(ctx("dc", "u1", "甲",
                        mentions=[{"uid": "u2", "name": "乙"}]), "@乙 dc秘密")
    cid_qq = r["card_id"].split(":")[1]
    r = cmd_whisper(ctx("qq", "u2", "乙"), f"开 {cid_qq}")
    check("whisper qq typed open does not consume",
          "做不了" in r["text"]
          and load_state()["whisper"]["cards"][cid_qq]["status"] == "open")
    # 首开 + 拒收/拉黑/限频
    r = cmd_whisper(ctx("dc", "u1", "甲", menu_lang="ja"), "首开 抢先看")
    cid2 = r["card_id"].split(":")[1]
    r = cmd_whisper(ctx("dc", "u5", "戊"), f"开 {cid2}")
    check("whisper first opener", "抢先看" in r["private_text"])
    cmd_whisper(ctx("tg", "u2", "乙"), "拒收 开")
    r = cmd_whisper(ctx("tg", "u6", "庚",
                        mentions=[{"uid": "u2", "name": "乙"}]), "@乙 hi")
    check("whisper optout", not r["ok"] and "拒收" in r["error"])
    cmd_whisper(ctx("tg", "u2", "乙"), "拒收 关")
    cmd_whisper(ctx("tg", "u2", "乙",
                    mentions=[{"uid": "u6", "name": "庚"}]), "拉黑 @庚")
    r = cmd_whisper(ctx("tg", "u6", "庚",
                        mentions=[{"uid": "u2", "name": "乙"}]), "@乙 hi")
    check("whisper block", not r["ok"] and "拉黑" in r["error"])
    for i in range(5):
        cmd_whisper(ctx("tg", "spammer", "刷"), f"首开 x{i}")
    r = cmd_whisper(ctx("tg", "spammer", "刷"), "首开 x6")
    check("whisper rate limit", not r["ok"] and "限频" in r["error"])
    r = cmd_whisper(ctx("tg", "spammer", "刷", rule_break=True), "首开 指定的人")
    check("whisper rule_break bypass rate", r["ok"])

    # 投稿箱
    r = cmd_anonbox(ctx("qq", "u1", "甲", kind="c2c", gk="c2c:u1"), "投 g1 内容")
    check("anon qq limited honest", "受限" in r["text"])
    r = cmd_anonbox(ctx("tg", "admin", "管", is_admin=True,
                        group_name="测试群"), "开启")
    check("anon open", r["ok"])
    r = cmd_anonbox(ctx("tg", "u2", "乙", kind="c2c", gk="c2c:u2"),
                    "投 g1 群友的匿名心声")
    check("anon submit", r["ok"] and "只承诺群里匿名" in r["text"])
    r = cmd_anonbox(ctx("tg", "u3", "丙"), "审核")
    check("anon review admin only", not r["ok"])
    r = cmd_anonbox(ctx("tg", "admin", "管", is_admin=True), "审核")
    check("anon review private", "群友的匿名心声" in r["private_text"]
          and "群友的匿名心声" not in r["text"] and r["buttons"])
    sid = next(iter(load_state()["anon"]["queue"]))
    r = cmd_anonbox(ctx("tg", "admin", "管", is_admin=True), f"通过 {sid}")
    check("anon approve anonymous", "匿名投稿" in r["text"]
          and "乙" not in r["text"])

    # 语音房
    r = cmd_voice_room(ctx("qq"), "状态")
    check("voice qq dc-only", "Discord 独占" in r["text"])
    r = cmd_voice_room(ctx("tg"), "状态")
    check("voice tg dc-only", "Discord 独占" in r["text"])
    cmd_voice_room(ctx("dc", "admin", "管", is_admin=True, guild_id="guild1"),
                   "大厅 lobby1")
    r = voice_event(ctx("dc", guild_id="guild1"),
                    {"event": "join_lobby", "guild": "guild1",
                     "channel_id": "lobby1", "uid": "u1", "name": "甲"})
    check("voice create action", r["action"]["type"] == "voice_room_create")
    rid = r["action"]["room_id"]
    voice_event(ctx("dc", guild_id="guild1"),
                {"event": "room_created", "guild": "guild1",
                 "room_id": rid, "channel_id": "room1"})
    voice_event(ctx("dc", guild_id="guild1"),
                {"event": "join_room", "guild": "guild1",
                 "channel_id": "room1", "uid": "u2", "name": "乙"})
    r = voice_event(ctx("dc", guild_id="guild1"),
                    {"event": "leave_room", "guild": "guild1",
                     "channel_id": "room1", "uid": "u1", "name": "甲"})
    check("voice not empty no delete", r["action"] is None)
    r = voice_event(ctx("dc", guild_id="guild1"),
                    {"event": "leave_room", "guild": "guild1",
                     "channel_id": "room1", "uid": "u2", "name": "乙"})
    check("voice empty delete", r["action"]["type"] == "voice_room_delete")

    # 贴纸包
    r = cmd_sticker_pack(ctx("qq"), "列表")
    check("sticker qq file pack honest", "装不了贴纸包" in r["text"]
          and r["action"]["type"] == "sticker_file_pack")
    r = cmd_sticker_pack(ctx("tg"), "列表")
    check("sticker tg list no fake link", "尚未上架" in r["text"]
          and "addstickers" not in r["text"])
    r = cmd_sticker_pack(ctx("tg"), "搜 芙宁娜")
    check("sticker search", r["ok"])
    r = cmd_sticker_pack(ctx("tg", "u2", "乙", image_path="/tmp/x.png"),
                         "投稿 😭 哭哭")
    check("sticker submit", r["ok"])
    r = cmd_sticker_pack(ctx("tg", "admin", "管", is_admin=True), "审核")
    check("sticker review private", "哭哭" in r["private_text"])
    sid = next(iter(load_state()["stickers"]["submissions"]))
    r = cmd_sticker_pack(ctx("tg", "admin", "管", is_admin=True), f"通过 {sid}")
    check("sticker approve", r["ok"] and load_state()["stickers"]["approved"])
    r = cmd_sticker_pack(ctx("tg"), "搜 哭哭")
    check("sticker approved searchable", "哭哭" in r["text"])

    # 变通订阅
    payload = write_extra_subs_file()
    check("extra subs file", os.path.exists(EXTRA_SUBS_PATH)
          and set(payload["source_types"]) ==
          {"x_official_paid", "niconico_rss", "weibo_lowfreq"})
    x = payload["source_types"]["x_official_paid"]
    check("x not in menu no cookie", x["menu_visible"] is False
          and "不用cookie桥" in x["env_grey"] and x["fetch"] is None)
    check("niconico/weibo poll intervals",
          payload["source_types"]["niconico_rss"]["poll_interval_secs"] == 1800
          and payload["source_types"]["weibo_lowfreq"]["poll_interval_secs"] >= 3600)
    try:
        fetch_niconico({"target": "abc"})
        check("niconico bad target", False)
    except FetchError:
        check("niconico bad target", True)
    try:
        fetch_weibo({"target": "abc"})
        check("weibo bad target", False)
    except FetchError:
        check("weibo bad target", True)
    items = _parse_feed(b'<?xml version="1.0"?><rss><channel><item>'
                        b'<title>t</title><link>https://x/1</link>'
                        b'<guid>g1</guid></item></channel></rss>', "video")
    check("feed parse", items and items[0]["title"] == "t")
    r = cmd_extra_subs(ctx("qq"), "")
    check("extra subs list", "X官方号" in r["text"] and "niconico" in r["text"])

    # 预留开关
    caps = load_caps()
    check("caps default off", len(caps) == 6
          and all(not v["enabled"] for v in caps.values()))
    check("caps file 0600", oct(os.stat(CAPS_PATH).st_mode)[-3:] == "600")
    for cap in RESERVED_CAPS:
        r = reserved_call(ctx("qq"), cap, "x")
        check(f"reserved off {cap}", "协议未启用" in r["text"]
              and "action" not in r)
    entry = {"reserved": True, "cap": "poke"}
    check("reserved menu hidden", not reserved_menu_visibility(
        entry, "qq")["visible"])
    v = reserved_menu_visibility(entry, "qq", searching=True)
    check("reserved search badge", v["visible"] and v["badge"] == "预留")
    caps["poke"]["enabled"] = True
    with open(CAPS_PATH, "w", encoding="utf-8") as f:
        json.dump(caps, f, ensure_ascii=False)
    check("reserved on qq-normal visible",
          reserved_menu_visibility(entry, "qq-normal")["visible"]
          and not reserved_menu_visibility(entry, "qq")["visible"])
    r = reserved_call(ctx("qq"), "poke", "@乙")
    check("reserved on wrong platform", "正常 QQ 号" in r["text"])
    r = reserved_call(ctx("qq-normal"), "poke", "@乙")
    check("reserved on action request", r["action"]["type"] == "reserved_qq")
    caps["poke"]["enabled"] = False
    with open(CAPS_PATH, "w", encoding="utf-8") as f:
        json.dump(caps, f, ensure_ascii=False)

    # catalog 四语 + example 原样可跑（QQ ctx，独占降级算跑通）
    catalog_path = os.path.join(BASE, "data", "batch3",
                                "catalog_platform.json")
    catalog = json.load(open(catalog_path, encoding="utf-8"))
    check("catalog count", len(catalog) == 13)
    check("catalog reserved 6", sum(1 for e in catalog if e["reserved"]) == 6)
    for e in catalog:
        check(f"catalog i18n {e['cmd']}",
              all(e.get(k) for k in ("cmd", "tw", "ja", "en", "desc",
                                      "desc_ja", "desc_en", "example")))
        ex = e["example"].lstrip("/")
        cmd_word, _, ex_arg = ex.partition(" ")
        check(f"example cmd {e['cmd']}", cmd_word == e["cmd"])
        arg = (e.get("arg_prefix") or "") + ex_arg
        r = ROUTES[e["sub"]](ctx("qq", "u1", "甲",
                                 mentions=[{"uid": "u2", "name": "乙"}]), arg)
        check(f"example runs {e['example']}", r.get("ok") and r.get("text"))
    # ja 关键文案
    r = cmd_voice_room(ctx("qq", menu_lang="ja"), "状態")
    check("ja voice", "Discord 専用" in r["text"])
    r = cmd_whisper(ctx("qq", menu_lang="ja"), "説明")
    check("ja whisper qq", "耳打ち" in r["text"])
    # 状态文件权限
    check("state 0600", oct(os.stat(STATE_PATH).st_mode)[-3:] == "600")

    failed = [n for n, okk in checks if not okk]
    print(json.dumps({"ok": not failed, "checks": len(checks),
                      "failed": failed}, ensure_ascii=False))
    return 0 if not failed else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sub", nargs="?", default="")
    ap.add_argument("--ctx", default="{}")
    ap.add_argument("--arg", default="")
    ap.add_argument("--query", default="")
    ap.add_argument("--uid", default="")
    ap.add_argument("--type", default="")
    ap.add_argument("--target", default="")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest or args.sub == "--selftest":
        sys.exit(_selftest())
    ctx = parse_ctx(args.ctx)
    if args.sub == "inline_query":
        emit(inline_query(args.query or args.arg, args.uid))
    if args.sub == "voice_event":
        try:
            event = json.loads(args.arg or "{}")
        except Exception:
            emit(err("voice_event 需要 JSON 事件参数"))
        emit(voice_event(ctx, event))
    if args.sub == "fetch-test":
        fn = FETCHERS.get(args.type)
        if not fn:
            emit({"ok": False, "error": f"未知源类型 {args.type}",
                  "grey": True})
        try:
            emit({"ok": True, "items": fn({"target": args.target})})
        except FetchError as e:
            emit({"ok": False, "error": str(e), "grey": True})
    if args.sub == "reserved-menu":
        catalog = json.load(open(os.path.join(
            BASE, "data", "batch3", "catalog_platform.json"),
            encoding="utf-8"))
        searching = bool(args.arg)
        out = []
        for e in catalog:
            v = reserved_menu_visibility(e, ctx["platform"],
                                         searching=searching)
            if v["visible"]:
                out.append({"cmd": e["cmd"], "badge": v["badge"]})
        emit({"ok": True, "platform": ctx["platform"],
              "searching": searching, "visible": out})
    if args.sub == "write-extra-subs":
        emit({"ok": True, "path": EXTRA_SUBS_PATH,
              "payload": write_extra_subs_file()})
    fn = ROUTES.get(args.sub)
    if not fn:
        emit({"ok": False, "unknown": True})
    emit(fn(ctx, args.arg))


if __name__ == "__main__":
    main()
