#!/usr/bin/env python3
"""Batch-1 foundation for QQ 锐喵: menu catalog + group lexicon + style profiles.

Pure local, no network, no credentials. Coordinator calls:
  python3 batch1_foundation.py <cmd> --ctx '<json>' --arg '<参数>'
Output: exactly one line of JSON, {ok:true, text, ...} or {ok:false, error}.
User-facing refusals/usage hints are ok:true with text to send as-is;
ok:false is reserved for internal errors / unknown commands.

ctx: platform(qq/tg/dc), group_key, group_kind(acg/wos/unknown/c2c), uid,
name, rule_break, is_owner, mentions[{uid,name}], balance/streak (opt),
trigger_lang("zh"/"zh-tw"/"ja"/"en"), menu_lang(group default lang;
c2c follows trigger_lang),
explicit_style_uid / imitate_uid (opt, style_inject priority).

cmds: menu / lexicon_list / lexicon_add / lexicon_candidates /
lexicon_approve / lexicon_reject / lexicon_del / lexicon_extract /
style_on / style_off / style_status / imitate / group_style / style_inject

State (0600, atomic, flock): data/batch1/menu_catalog.json (read-only),
data/batch1_lexicon.json, data/batch1_style.json. Chatlog read-only.
Env overrides (tests): BATCH1_CHATLOG, BATCH1_LEXICON_PATH,
BATCH1_STYLE_PATH, BATCH1_MENU_CATALOG.
"""
import argparse
import collections
import fcntl
import json
import os
import random
import re
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.environ.get("BATCH1_MENU_CATALOG") or os.path.join(
    BASE_DIR, "data", "batch1", "menu_catalog.json")
if not os.path.exists(CATALOG_PATH):  # 公开仓布局: core/ 下脚本, 目录在仓根 data/
    _alt = os.path.join(os.path.dirname(BASE_DIR), "data", "batch1",
                        "menu_catalog.json")
    if os.path.exists(_alt):
        CATALOG_PATH = _alt
LEXICON_PATH = os.environ.get("BATCH1_LEXICON_PATH") or os.path.join(
    BASE_DIR, "data", "batch1_lexicon.json")
STYLE_PATH = os.environ.get("BATCH1_STYLE_PATH") or os.path.join(
    BASE_DIR, "data", "batch1_style.json")
CHATLOG_PATH = os.environ.get("BATCH1_CHATLOG") or os.path.join(
    BASE_DIR, "data", "chatlog.jsonl")

CATEGORIES = ["AI助手", "创作", "游戏", "整活", "经济", "收集", "查询", "活动", "攻略", "寒霜", "订阅", "群功能", "群管", "平台独占"]  # 巡检2026-12-24并入订阅, 不再单独分类
CATEGORY_LABEL = {"攻略": "米哈游", "寒霜": "寒霜/无尽"}  # 分类显示名(2026-12-24改, 与/攻略指令分开; 内部key仍攻略)
CATEGORY_ALIASES = {
    "AI": "AI助手", "ai": "AI助手", "ai助手": "AI助手", "AIアシスタント": "AI助手", "aiアシスタント": "AI助手",
    "攻略(原神星铁)": "攻略", "攻略（原神星铁）": "攻略", "攻略（原神/星铁）": "攻略",
    "攻略": "攻略", "原神": "攻略", "星铁": "攻略", "星鐵": "攻略",
    "原神/星铁": "攻略", "原神／星铁": "攻略", "原神/星鐵": "攻略",
    "原神星铁": "攻略", "米哈游": "攻略", "米哈遊": "攻略", "绝区零": "攻略", "絕區零": "攻略", "崩坏三": "攻略", "崩壞三": "攻略", "崩三": "攻略", "zzz": "攻略", "bh3": "攻略", "mihoyo": "攻略", "スターレイル": "攻略",
    "genshin": "攻略", "starrail": "攻略", "star rail": "攻略", "无尽": "寒霜", "无尽冬日": "寒霜",
    "寒霜启示录": "寒霜", "wos": "寒霜",
    "巡检": "订阅", "巡檢": "订阅", "巡回": "订阅", "watch": "订阅",  # 旧分类名指引到订阅(巡检条目已全专属, 群里不露)
    "創作": "创作", "クリエイティブ": "创作", "creation": "创作", "create": "创作",
}
JA_CATEGORY = {"AI助手": "AIアシスタント", "创作": "クリエイティブ", "游戏": "ゲーム", "经济": "経済", "收集": "コレクション",
               "查询": "調べもの", "整活": "ネタ", "活动": "イベント",
               "攻略": "miHoYo", "寒霜": "ホワサバ",
               "订阅": "購読", "群功能": "グループ機能", "群管": "モデレーション", "平台独占": "プラットフォーム限定"}
# 三级菜单(2026-12-18锐锐定): 只拆长分类, 短分类保持二级
# 菜单重构(2026-12-22): 文案创作独立成「创作」(指令入口; AI助手是能力说明,
# 两者不重复: 想直接用指令进创作, 想看能聊什么进AI助手); 互动整活拆
# 闷砖/呆毛/互动关系; 词云/发言榜归群功能。旧子分类名走 SUB_ALIASES 指引。
SUBCATEGORIES = {
    "创作": ["音乐", "语音", "图像视频", "处理工具"],
    "游戏": ["小游戏", "棋牌长局", "异世界", "派对", "博弈"],
    "整活": ["运势占卜", "文案", "闷砖", "呆毛", "互动关系", "工具"],
    "活动": ["报名抽奖", "群活动"],
}
JA_SUB = {"小游戏": "ミニゲーム", "棋牌长局": "ボードゲーム", "异世界": "異世界",
          "派对": "パーティー", "博弈": "賭け", "运势占卜": "占い",
          "文案": "ネタ文", "音乐": "音楽", "语音": "ボイス", "图像视频": "画像・動画", "处理工具": "処理ツール", "音乐语音": "音楽・ボイス",
          "闷砖": "レンガ", "呆毛": "アホ毛", "互动关系": "インタラクション",
          "工具": "ツール",
          "报名抽奖": "申込・抽選", "群活动": "グループイベント"}
EN_SUB = {"小游戏": "Minigames", "棋牌长局": "Board", "异世界": "Isekai",
          "派对": "Party", "博弈": "Betting", "运势占卜": "Fortune",
          "文案": "Writing", "音乐": "Music", "语音": "Voice", "图像视频": "Image & Video", "处理工具": "Processing", "音乐语音": "Music & Voice",
          "闷砖": "Brick", "呆毛": "Ahoge", "互动关系": "Interactive",
          "工具": "Tools",
          "报名抽奖": "Signup", "群活动": "Group Events"}
TW_SUB = {"小游戏": "小遊戲", "棋牌长局": "棋牌長局", "异世界": "異世界",
          "派对": "派對", "博弈": "博弈", "运势占卜": "運勢占卜",
          "文案": "文案", "音乐": "音樂", "语音": "語音", "图像视频": "圖像視頻", "处理工具": "處理工具", "音乐语音": "音樂語音",
          "闷砖": "悶磚", "呆毛": "呆毛", "互动关系": "互動關係",
          "工具": "工具",
          "报名抽奖": "報名抽獎", "群活动": "群活動"}
# 子分类别名 -> (分类, 子分类); 含与真指令同名的(异世界/群活动/占い/fortune),
# 那些只在 /菜单 后生效, 直达不抢真指令(dispatch侧控制)
SUB_ALIASES = {}
for _cat, _subs in SUBCATEGORIES.items():
    for _sub in _subs:
        for _name in (_sub, JA_SUB[_sub], EN_SUB[_sub].lower(), TW_SUB[_sub]):
            SUB_ALIASES[_name] = (_cat, _sub)
SUB_ALIASES.update({
    "棋牌": ("游戏", "棋牌长局"), "长局": ("游戏", "棋牌长局"),
    "minigames": ("游戏", "小游戏"), "board": ("游戏", "棋牌长局"),
    "isekai": ("游戏", "异世界"), "party": ("游戏", "派对"),
    "betting": ("游戏", "博弈"), "fortune": ("整活", "运势占卜"),
    "writing": ("整活", "文案"), "brick": ("整活", "闷砖"),
    "ahoge": ("整活", "呆毛"),
    "interactive": ("整活", "互动关系"), "tools": ("整活", "工具"),
    # 旧子分类名指引(2026-12-22重构): 不报错, 直达新位置
    "文案创作": ("整活", "文案"), "文案創作": ("整活", "文案"),
    "互动整活": ("整活", "互动关系"), "互動整活": ("整活", "互动关系"),
    "creative": ("整活", "文案"),
    "音乐语音": ("创作", "音乐"), "音樂語音": ("创作", "音乐"),
    "音楽・ボイス": ("创作", "音乐"), "music-voice": ("创作", "音乐"),
    "图片表情": ("创作", "图像视频"), "圖片表情": ("创作", "图像视频"),
    "images": ("创作", "图像视频"), "image-video": ("创作", "图像视频"),
    "画像・動画": ("创作", "图像视频"), "圖像視頻": ("创作", "图像视频"),
    "processing": ("创作", "处理工具"), "処理ツール": ("创作", "处理工具"),
    "處理工具": ("创作", "处理工具"),
    "raffle": ("活动", "报名抽奖"), "group-events": ("活动", "群活动"),
})
# 可直达的子分类名(不与真指令同名): 显示层给 /棋牌 式提示用
SUB_DIRECT_SAFE = {"小游戏", "棋牌长局", "棋牌", "派对", "博弈", "运势占卜",
                   "文案", "音乐", "语音", "图像视频", "处理工具", "音乐语音", "互动关系",
                   "文案创作", "图片表情", "互动整活", "工具", "报名抽奖",
                   "ミニゲーム", "ボードゲーム", "パーティー", "賭け", "ネタ文",
                   "音楽", "ボイス", "画像・動画", "処理ツール", "音楽・ボイス",
                   "インタラクション", "ツール", "申込・抽選",
                   "グループイベント", "minigames", "board", "isekai", "party",
                   "betting", "writing", "music", "voice", "music-voice", "image-video", "processing",
                   "interactive", "tools",
                   "raffle", "group-events", "小遊戲", "棋牌長局", "派對",
                   "運勢占卜", "音樂語音", "圖像視頻", "互動關係",
                   "文案創作", "圖片表情", "互動整活", "報名抽獎", "音樂", "語音", "處理工具"}


def sub_label(sub, lang):
    if lang == "ja":
        return JA_SUB.get(sub, sub)
    if lang == "en":
        return EN_SUB.get(sub, sub)
    if lang == "zh-tw":
        return TW_SUB.get(sub, sub)
    return sub


def resolve_sub(name):
    """子分类名/别名 -> (分类, 子分类) 或 None"""
    if not name:
        return None
    return SUB_ALIASES.get(name) or SUB_ALIASES.get(name.lower())


DC_BILINGUAL_HINT = "※コマンドは日本語でも中国語でも使えます（例：/メニュー ＝ /菜单）"
LEXICON_KINDS = ["黑话", "称呼规范", "别名", "禁忌"]
STYLE_MIN_SAMPLES = 20


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        emit({"ok": False, "error": f"参数错误：{message}"})


def load_json(path, default):
    if not os.path.exists(path):
        return json.loads(json.dumps(default))
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        emit({"ok": False, "error": f"状态文件损坏：{os.path.basename(path)}，请联系主人处理。"})
    if not isinstance(data, dict):
        emit({"ok": False, "error": f"状态文件格式异常：{os.path.basename(path)}。"})
    return data


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def locked(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path + ".lock", "a+")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def load_catalog():
    try:
        with open(CATALOG_PATH, encoding="utf-8") as f:
            catalog = json.load(f)
    except (OSError, json.JSONDecodeError):
        emit({"ok": False, "error": "菜单目录文件缺失或损坏（data/batch1/menu_catalog.json）。"})
    return catalog if isinstance(catalog, list) else []


def read_chatlog():
    rows = []
    paths = [CHATLOG_PATH]
    if not os.environ.get("BATCH1_CHATLOG"):
        paths += [os.path.join(BASE_DIR, "..", "telegram-bridge", "data", "chatlog.jsonl"),
                  os.path.join(BASE_DIR, "..", "discord-bridge", "data", "chatlog.jsonl")]
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except OSError:
            pass
    return rows


def row_group_id(row):
    for k in ("group_openid", "chat_id", "channel_id", "group_key"):
        if row.get(k) is not None:
            return str(row[k]).removeprefix("tg:").removeprefix("dc:")
    return None

def is_public_group_row(row):
    return (row.get("role") == "user" and bool(row_group_id(row))
            and "group" in str(row.get("via", "")))


# ---------------------------------------------------------------------- menu
EN_CATEGORY = {"AI助手": "AI Assistant", "创作": "Creation", "游戏": "Games", "经济": "Economy", "收集": "Collection",
               "查询": "Lookup", "整活": "Fun", "活动": "Events",
               "攻略": "miHoYo", "寒霜": "Whiteout",
               "订阅": "Subscribe", "群功能": "Group", "群管": "Moderation", "平台独占": "Platform"}
TW_CATEGORY = {"AI助手": "AI助手", "创作": "創作", "游戏": "遊戲", "经济": "經濟", "收集": "收集",
               "查询": "查詢", "整活": "整活", "活动": "活動",
               "攻略": "米哈遊", "寒霜": "寒霜/無盡",
               "订阅": "訂閱", "群功能": "群功能", "群管": "群管", "平台独占": "平台獨佔"}
LANGS = ("zh", "zh-tw", "ja", "en")


# AI助手分类(2026-12-18锐锐定): 菜单不局限于复刻插件指令, 锐喵本身能做的也列。
# 这些不是斜杠指令, 是 @说人话就能做的事, 所以不进 catalog(免得被当假指令触发),
# 只在菜单渲染层特殊处理。文案口径: 包括但不限于, 没写的也可以@问。
AI_CAPABILITIES = [
    {"zh": ("聊天答疑", "直接@我聊、问问题，看得懂上下文"),
     "ja": ("雑談・質問", "@して普通に話しかけて。文脈も読んで返します"),
     "en": ("Chat & Q&A", "Just @ me and talk; I follow the context"),
     "zh-tw": ("聊天答疑", "直接@我聊、問問題，看得懂上下文")},
    {"zh": ("查攻略", "查{games}攻略、配队、材料和活动"),
     "ja": ("攻略調べ", "{games}の攻略・編成・素材・イベント調べ"),
     "en": ("Game guides", "Guides, teams, materials and events for {games}"),
     "zh-tw": ("查攻略", "查{games}攻略、配隊、材料和活動")},
    {"zh": ("翻译润色", "翻译、润色、写文案和标题"),
     "ja": ("翻訳・推敲", "翻訳、文章の推敲、コピーやタイトル作成"),
     "en": ("Translate & polish", "Translation, polishing, copy and titles"),
     "zh-tw": ("翻譯潤色", "翻譯、潤色、寫文案和標題")},
    {"zh": ("生图", "/生图 按描述生成图片，也可@我自由发挥（慢一点，好了另发）"),
     "ja": ("画像生成", "/画像生成 で画像を作る、@で自由に頼んでもOK（少し遅いので、できたら別送）"),
     "en": ("Image gen", "/image-gen to generate images, or @ me to improvise (a bit slow, sent when ready)"),
     "zh-tw": ("生圖", "/生圖 按描述生成圖片，也可@我自由發揮（慢一點，好了另發）")},
    {"zh": ("生视频", "/生视频 生成短视频，也可@我自由发挥（慢一点，好了另发）"),
     "ja": ("動画生成", "/動画生成 で短い動画を作る、@で自由に頼んでもOK（少し遅いので、できたら別送）"),
     "en": ("Video gen", "/video to generate a short video, or @ me to improvise (a bit slow, sent when ready)"),
     "zh-tw": ("生視頻", "/生視頻 生成短視頻，也可@我自由發揮（慢一點，好了另發）")},
    {"zh": ("改图", "引用图片@我说怎么改，按要求修改（慢一点，好了另发）"),
     "ja": ("画像編集", "画像を引用して@で直し方を教えて（少し遅いので、できたら別送）"),
     "en": ("Image edit", "Quote an image and @ me with how to change it (a bit slow, sent when ready)"),
     "zh-tw": ("改圖", "引用圖片@我說怎麼改，按要求修改（慢一點，好了另發）")},
    {"zh": ("看图", "发图@我，认图、读字、讲讲图里有什么"),
     "ja": ("画像を見る", "画像を送って@して。中身や文字を読みます"),
     "en": ("Look at images", "Send an image and @ me; I read and describe it"),
     "zh-tw": ("看圖", "發圖@我，認圖、讀字、講講圖裡有什麼")},
    {"zh": ("搜图", "/搜图 以图搜图找出处，/搜番 找番剧出处（带图发）"),
     "ja": ("画像検索", "/画像検索 で元画像探し、/アニメ検索 でアニメの出所探し（画像付きで）"),
     "en": ("Image search", "/sauce to find an image source, /anime-search for anime scenes (attach image)"),
     "zh-tw": ("搜圖", "/搜圖 以圖搜圖找出處，/搜番 找番劇出處（帶圖發）")},
    {"zh": ("代码助手", "写代码、看报错、改脚本（只写不执行）"),
     "ja": ("コード補助", "コード作成・エラー確認・スクリプト修正（書くだけ、実行はしません）"),
     "en": ("Code help", "Write code, read errors, fix scripts (write-only, no execution)"),
     "zh-tw": ("程式助手", "寫程式、看報錯、改腳本（只寫不執行）")},
    {"zh": ("总结", "长文、聊天记录、链接内容提炼重点"),
     "ja": ("要約", "長文・チャット履歴・リンク内容の要点まとめ"),
     "en": ("Summarize", "Key points from long text, chat logs or links"),
     "zh-tw": ("總結", "長文、聊天記錄、連結內容提煉重點")},
    {"zh": ("语音转文字", "发语音@我，转成文字"),
     "ja": ("音声文字起こし", "ボイスを送って@して、文字にします"),
     "en": ("Voice to text", "Send a voice message and @ me to transcribe"),
     "zh-tw": ("語音轉文字", "發語音@我，轉成文字")},
    {"zh": ("联网查实时", "查最新消息、活动、价格等实时信息"),
     "ja": ("リアルタイム検索", "最新ニュース・イベント・価格など今の情報を調べます"),
     "en": ("Live web lookup", "Latest news, events, prices and other live info"),
     "zh-tw": ("聯網查即時", "查最新消息、活動、價格等即時資訊")},
    {"zh": ("比价", "商品比价、看看值不值得买"),
     "ja": ("価格比較", "商品の価格比較、買う価値があるか確認"),
     "en": ("Price comparison", "Compare prices and whether it's worth buying"),
     "zh-tw": ("比價", "商品比價、看看值不值得買")},
    {"zh": ("行程", "旅行/出行规划、路线和清单"),
     "ja": ("旅程・予定", "旅行や外出の計画、ルートと持ち物リスト"),
     "en": ("Trip planning", "Travel plans, routes and checklists"),
     "zh-tw": ("行程", "旅行/出行規劃、路線和清單")},
    {"zh": ("表格文档", "做表格、文档、清单，整理数据"),
     "ja": ("表・文書作成", "表、文書、リスト作成とデータ整理"),
     "en": ("Tables & docs", "Make tables, documents, lists; organize data"),
     "zh-tw": ("表格文件", "做表格、文件、清單，整理資料")},
    {"zh": ("提醒", "到点提醒、日程安排"),
     "ja": ("リマインダー", "時間になったらお知らせ、予定の管理"),
     "en": ("Reminders", "Timed reminders and scheduling"),
     "zh-tw": ("提醒", "到點提醒、日程安排")},
    {"zh": ("梗图", "做梗图、表情包文案和配图；群友头像/梗图发我存好，画他唱他能对上"),
     "ja": ("ネタ画像", "ネタ画像、スタンプ文案と画像作成；メンバーのアイコン/ネタ画像を預かれば描く・歌うときに合わせられる"),
     "en": ("Meme images", "Memes, sticker captions and matching images; send me a member's avatar/meme to store and I'll match it when drawing/singing about them"),
     "zh-tw": ("梗圖", "做梗圖、表情包文案和配圖；群友頭像/梗圖發我存好，畫他唱他能對上")},
    {"zh": ("配音", "朗读文字、帮想配音文案"),
     "ja": ("読み上げ・音声", "文章の読み上げ、音声用原稿の相談"),
     "en": ("Voiceover", "Read text aloud, help with voiceover scripts"),
     "zh-tw": ("配音", "朗讀文字、幫想配音文案")},
]


def ai_games(ctx, lang):
    """查攻略的游戏名按群裁剪: acg原神星铁 / wos寒霜无尽 / mixed等都写。"""
    kind = ctx.get("group_kind") or "unknown"
    table = {
        "zh": {"acg": "原神/星铁/绝区零/崩坏三", "wos": "寒霜/无尽",
               "all": "原神/星铁/绝区零/崩坏三/寒霜/无尽"},
        "ja": {"acg": "原神/スターレイル/ゼンゼロ/崩壊3rd", "wos": "ホワサバ",
               "all": "原神/スターレイル/ゼンゼロ/崩壊3rd/ホワサバ"},
        "en": {"acg": "Genshin/Star Rail/ZZZ/Honkai Impact 3rd", "wos": "Whiteout Survival",
               "all": "Genshin/Star Rail/ZZZ/Honkai Impact 3rd/Whiteout Survival"},
        "zh-tw": {"acg": "原神/星鐵/絕區零/崩壞三", "wos": "寒霜/無盡",
                  "all": "原神/星鐵/絕區零/崩壞三/寒霜/無盡"},
    }
    row = table.get(lang) or table["zh"]
    return row.get(kind) or row["all"]


def ai_capability_lines(ctx, lang):
    games = ai_games(ctx, lang)
    lines = []
    for cap in AI_CAPABILITIES:
        title, desc = cap.get(lang) or cap["zh"]
        lines.append((title, desc.format(games=games)))
    return lines



def menu_lang(ctx):
    """Menu body language: menu_lang wins; dc defaults ja; c2c follows trigger."""
    lang = ctx.get("menu_lang")
    if lang in LANGS:
        return lang
    if (ctx.get("group_kind") or "") == "c2c" and \
            ctx.get("trigger_lang") in LANGS:
        return ctx["trigger_lang"]
    if ctx.get("platform") == "dc":
        return "ja"
    return "zh"


def multilingual_hint(ctx, lang):
    """One entry hint line when trigger language differs from menu language."""
    trigger = ctx.get("trigger_lang")
    if trigger not in LANGS or trigger == lang:
        return None
    if lang == "zh-tw":
        return "※指令繁體/簡體/日本語/English都能用（例：/菜單 ＝ /菜单 ＝ /メニュー ＝ /menu）"
    if lang == "zh" and trigger == "zh-tw":
        return "※指令简体/繁體/日本語/English都能用（例：/菜单 ＝ /菜單 ＝ /メニュー ＝ /menu）"
    if lang == "ja" and trigger == "zh":
        return DC_BILINGUAL_HINT
    if lang == "ja":
        return "※コマンドは日本語・中文・Englishどれでも使えます（例：/メニュー ＝ /菜单 ＝ /menu）"
    if lang == "zh":
        return "※指令中文/日本語/English都能用（例：/菜单 ＝ /メニュー ＝ /menu）"
    return "※Commands work in English / 中文 / 日本語 (e.g. /menu = /菜单 = /メニュー)"


def entry_visible(entry, ctx, include_reserved=False, explicit=False):
    if entry.get("hidden"):
        return False  # 隐藏指令: 能触发/转发, 不进菜单与搜索(与音乐菜单重复的唱歌编曲)
    # 权限条目: 只对 owner/rule_break 信任名单展示, 搜索也不露(唱歌2026-12-22已对所有人开放)
    if entry.get("perm") == "owner_or_trusted" and not (
            ctx.get("is_owner") or ctx.get("rule_break")):
        return False
    # 巡检三项全专属: 只私聊+指定的人露, 群菜单/搜索不出现
    # 群设置(群类型/推码): 管理员可见, 普通人不露(2026-12-24)
    if entry.get("perm") == "admin" and not (
            ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break")):
        return False
    if entry.get("perm") == "owner_private" and not (
            (ctx.get("group_kind") or "") == "c2c"
            and (ctx.get("is_owner") or ctx.get("rule_break"))):
        return False
    if entry.get("reserved") and not include_reserved:
        return False
    platform = ctx.get("platform") or "qq"
    if platform not in (entry.get("platforms") or []):
        # Reserved (qq-normal) entries surface only in search, marked 预留.
        if not (include_reserved and entry.get("reserved")):
            return False
    kind = ctx.get("group_kind") or "unknown"
    if kind == "c2c":
        return True
    groups = entry.get("groups") or ["all"]
    if "opt-in" in groups:
        # 小众选装: 本群任一小众项开启才进菜单
        try:
            tools = load_json(os.environ.get("BATCH3_TOOLS_STATE") or os.path.join(
                BASE_DIR, "data", "batch3", "tools_state.json"), {})
            switches = ((tools.get("niche") or {}).get("groups") or {}).get(
                str(ctx.get("group_key") or ""), {})
            return any(switches.values())
        except Exception:
            return False
    # mixed兼顾群同时算acg+wos两边, 两类都露(2026-12-24补)
    # explicit=用户明确点了分类/搜索: 跨游戏系也露(菜单主页面仍裁剪)
    if explicit and ("acg" in groups or "wos" in groups):
        return True
    return "all" in groups or kind in groups or (
        kind == "mixed" and ("acg" in groups or "wos" in groups))


def in_category(entry, cat):
    return entry.get("category") == cat or cat in (entry.get("also_categories") or [])


def visible_categories(ctx, catalog):
    kind = ctx.get("group_kind") or "unknown"
    cats = []
    for cat in CATEGORIES:
        if kind == "acg" and cat == "寒霜":
            continue
        if kind == "wos" and cat == "攻略":
            continue
        if kind == "unknown" and cat in ("攻略", "寒霜"):
            continue
        if cat == "AI助手":
            cats.append(cat)
            continue
        if any(in_category(e, cat) and entry_visible(e, ctx) for e in catalog):
            cats.append(cat)
    return cats


def cmd_display(entry, lang):
    if lang == "ja" and entry.get("ja"):
        disp = "/" + entry["ja"]
    elif lang == "en" and entry.get("en"):
        disp = "/" + entry["en"]
    elif lang == "zh-tw" and entry.get("tw"):
        disp = "/" + entry["tw"]
    else:
        disp = "/" + entry["cmd"]
    # 唱歌/编曲菜单行带图标(2026-12-22锐锐看过样子): 🎤 /唱歌　…
    if entry.get("icon"):
        disp = entry["icon"] + " " + disp
    return disp


def cat_label(cat, lang):
    if lang == "ja":
        return JA_CATEGORY.get(cat, cat)
    if lang == "en":
        return EN_CATEGORY.get(cat, cat)
    if lang == "zh-tw":
        return TW_CATEGORY.get(cat, cat)
    return CATEGORY_LABEL.get(cat, cat)


# 菜单说明按群裁剪(2026-12-24锐锐指出露馅): 跨游戏系条目在单系群
# 只写本系口径, mixed/私聊写全, unknown不写游戏名。key=cmd,
# 内层 key=(lang, kind类): acg/wos/generic(unknown)/full(mixed/c2c)。
DESC_BY_KIND = {
    "兑换码": {
        ("zh", "acg"): "查当前可用兑换码（米哈游四款，可带游戏名）",
        ("zh", "wos"): "查当前可用兑换码（寒霜/无尽，可带游戏名）",
        ("zh", "generic"): "查当前可用兑换码（可带游戏名）",
        ("zh-tw", "acg"): "查目前可用兌換碼（米哈遊四款，可帶遊戲名）",
        ("zh-tw", "wos"): "查目前可用兌換碼（寒霜/無盡，可帶遊戲名）",
        ("zh-tw", "generic"): "查目前可用兌換碼（可帶遊戲名）",
        ("zh-tw", "full"): "查目前可用兌換碼（米哈遊四款/寒霜/無盡，按群對應，可帶遊戲名）",
        ("ja", "acg"): "使えるギフトコードを確認（miHoYo4作）",
        ("ja", "wos"): "使えるギフトコードを確認（ホワサバ等）",
        ("ja", "generic"): "使えるギフトコードを確認",
        ("en", "acg"): "Check current redeem codes (4 miHoYo games)",
        ("en", "wos"): "Check current redeem codes (WOS/WJDR)",
        ("en", "generic"): "Check current redeem codes",
    },
    "自动兑换": {
        ("zh", "acg"): "查/加自动兑换登记（米哈游四款邮箱登记cookie；通知可跟随/私信/固定）",
        ("zh", "wos"): "查/加自动兑换登记（寒霜/无尽按群分；通知可跟随/私信/固定）",
        ("zh", "generic"): "查/加自动兑换登记（通知可跟随/私信/固定）",
        ("zh-tw", "acg"): "查/加自動兌換登記（米哈遊四款信箱登記cookie；通知可跟隨/私訊/固定）",
        ("zh-tw", "wos"): "查/加自動兌換登記（寒霜/無盡按群分；通知可跟隨/私訊/固定）",
        ("zh-tw", "generic"): "查/加自動兌換登記（通知可跟隨/私訊/固定）",
        ("zh-tw", "full"): "查/加自動兌換登記（米哈遊四款信箱登記cookie、寒霜/無盡按群分；通知可跟隨/私訊/固定）",
        ("ja", "acg"): "自動交換の登録確認・追加（miHoYo4作、通知は追従/DM/固定）",
        ("ja", "wos"): "自動交換の登録確認・追加（ホワサバ等、通知は追従/DM/固定）",
        ("en", "acg"): "Auto-redeem registration (4 miHoYo games; notify follow/DM/fixed)",
        ("en", "wos"): "Auto-redeem registration (WOS/WJDR; notify follow/DM/fixed)",
        ("en", "generic"): "Auto-redeem registration (notify follow/DM/fixed)",
    },
    "活动日历": {
        ("zh", "acg"): "群内自设活动时间与开始前提醒（各群自排，不硬编码官方时间）",
        ("zh", "generic"): "群内自设活动时间与开始前提醒（各群自排，不硬编码官方时间）",
        ("zh-tw", "acg"): "群內自設活動時間與開始前提醒（各群自排，不硬編碼官方時間）",
        ("zh-tw", "wos"): "群內自設活動時間與開始前提醒（寒霜各盟自排，不硬編碼官方時間）",
        ("zh-tw", "generic"): "群內自設活動時間與開始前提醒（各群自排，不硬編碼官方時間）",
        ("zh-tw", "full"): "群內自設活動時間與開始前提醒（寒霜各盟自排，不硬編碼官方時間）",
    },
    "周常看板": {
        ("zh", "acg"): "个人周常清单勾选日周重置，群友自报汇总不排名（活动时间不硬编码）",
        ("zh", "generic"): "个人周常清单勾选日周重置，群友自报汇总不排名（活动时间不硬编码）",
    },
    "提醒": {
        ("zh", "acg"): "自然语言提醒：明晚八点提醒我上线",
        ("zh", "generic"): "自然语言提醒：明晚八点提醒我上线",
        ("zh-tw", "acg"): "自然語言提醒：明晚八點提醒我上線",
        ("zh-tw", "wos"): "自然語言提醒：明晚八點提醒我打熊坑",
        ("zh-tw", "generic"): "自然語言提醒：明晚八點提醒我上線",
        ("zh-tw", "full"): "自然語言提醒：明晚八點提醒我打熊坑",
    },
}
EXAMPLE_BY_KIND = {
    "活动日历": {("zh", "acg"): "/活动日历 加 深渊 12-20 21:00",
                 ("zh", "generic"): "/活动日历 加 活动 12-20 21:00",
                 ("ja", "acg"): "/イベントカレンダー 追加 深境螺旋 12-20 21:00",
                 ("ja", "generic"): "/イベントカレンダー 追加 イベント 12-20 21:00"},
    "提醒": {("zh", "acg"): "/提醒 明晚八点上线",
             ("zh", "generic"): "/提醒 明晚八点上线",
             ("ja", "acg"): "/リマインダー 明日20時にログイン",
             ("ja", "generic"): "/リマインダー 明日20時にログイン"},
}


def _kind_class(ctx):
    kind = (ctx or {}).get("group_kind") or "unknown"
    if kind in ("acg", "wos"):
        return kind
    if kind in ("mixed", "c2c"):
        return "full"
    return "generic"


def entry_desc(entry, lang, ctx=None):
    over = DESC_BY_KIND.get(entry.get("cmd"), {}).get((lang, _kind_class(ctx)))
    if over:
        return over
    if lang == "ja":
        return entry.get("desc_ja") or entry.get("desc", "")
    if lang == "en":
        return entry.get("desc_en") or entry.get("desc", "")
    if lang == "zh-tw":
        return entry.get("desc_tw") or entry.get("desc", "")
    return entry.get("desc", "")


def entry_example(entry, lang, ctx=None):
    # 有该语言的专用示例就用它(参数也本地化); 没有才退回中文示例换指令名,
    # 保证示例原样能触发, 不拿没实测过的译法充数。
    over = EXAMPLE_BY_KIND.get(entry.get("cmd"), {}).get((lang, _kind_class(ctx)))
    if over:
        return over
    localized = entry.get({"ja": "example_ja", "en": "example_en",
                           "zh-tw": "example_tw"}.get(lang, ""), "")
    if localized:
        return localized
    example = entry.get("example", "")
    alias = entry.get("ja") if lang == "ja" else entry.get("en") if lang == "en" else entry.get("tw") if lang == "zh-tw" else ""
    if alias and example.startswith("/" + entry["cmd"]):
        example = "/" + alias + example[len(entry["cmd"]) + 1:]
    return example


def hot_line(ctx, catalog, lang):
    kind = ctx.get("group_kind") or "unknown"
    hot = ["签到", "兑换码", "熊坑" if kind == "wos" else "面板",
           "运势", "抽闷砖", "涩图"]
    by_cmd = {e["cmd"]: e for e in catalog}
    disp = [cmd_display(by_cmd[c], lang) for c in hot
            if c in by_cmd and entry_visible(by_cmd[c], ctx)]
    label = {"ja": "🔥 人気：", "en": "🔥 Popular: ", "zh-tw": "🔥 熱門："}.get(lang, "🔥 热门：")
    return label + " ".join(disp)


def status_line(ctx, lang):
    if ctx.get("balance") is None:
        return None
    if lang == "ja":
        s = f"💰 残高 {ctx['balance']} コイン"
        if ctx.get("streak") is not None:
            s += f" · 連続サインイン {ctx['streak']} 日"
        return s
    if lang == "en":
        s = f"💰 Balance {ctx['balance']} coins"
        if ctx.get("streak") is not None:
            s += f" · {ctx['streak']}-day sign-in streak"
        return s
    if lang == "zh-tw":
        s = f"💰 餘額 {ctx['balance']} 金幣"
        if ctx.get("streak") is not None:
            s += f" · 連續簽到 {ctx['streak']} 天"
        return s
    s = f"💰 余额 {ctx['balance']} 金币"
    if ctx.get("streak") is not None:
        s += f" · 连签 {ctx['streak']} 天"
    return s


MENU_INTRO = {
    "zh": ("🦊 锐喵菜单",
           "不用背指令：直接 @ 我说人话就行，问问题、整活、吐槽都可以，"
           "我看得懂上下文。下面的指令只是快捷方式，秒回用的，"
           "不用像跟原始机器人说话那样一板一眼。",
           "看某类详情：直接 /游戏 这样发，或 /菜单 <分类>　搜指令：/菜单 搜 <关键词>　指令也支持 Yunzai 的 # 前缀，如 #签到 #面板"),
    "ja": ("🦊 锐喵メニュー",
           "コマンドを覚えなくても大丈夫。@して普通に話しかけてくれれば、"
           "質問もネタもツッコミも文脈を読んで返します。"
           "コマンドは速く返すためのショートカットです。",
           "詳しくは /メニュー <カテゴリ>、検索は /メニュー 探す <キーワード>"),
    "zh-tw": ("🦊 銳喵菜單",
           "不用背指令：直接 @ 我說人話就行，問問題、整活、吐槽都可以，"
           "我看得懂上下文。下面的指令只是快捷方式，秒回用的，"
           "不用像跟原始機器人說話那樣一板一眼。",
           "看某類詳情：/菜單 <分類>　搜指令：/菜單 搜 <關鍵字>　指令也支持 Yunzai 的 # 前綴，如 #簽到 #面板"),
    "en": ("🦊 RuiNyan Menu",
           "No need to memorize commands: just @ me and talk normally — "
           "ask questions, joke around, vent; I follow the context. "
           "Commands below are just shortcuts for instant replies.",
           "Details: /menu <category>   Search: /menu search <keyword>"),
}

MENU_INTRO_VARIANTS = {
    "zh": [
        "直接@我说话就行啦，查攻略、整活、吐槽都行，指令只是偷懒用的快捷键~",
        "不用背指令哦，@我把话说清楚，我就懂啦",
        "别被这一长串菜单吓到，直接@我聊就行，指令是给懒得打字的人准备的",
        "菜单看着多，其实直接@我说人话最快，指令只是快捷方式",
        "记不住指令没关系，@我问就行，我又不是只认斜杠",
        "我不是只会认指令的机器人哦，直接@我说人话，我听得懂",
        "指令背不下来不怪你，@我聊聊，说不定比翻菜单还快",
        "斜杠是快捷键，不是暗号，直接@我说话一样行",
        "菜单长不是我的错，功能多嘛。直接@我聊，不用全看完",
        "有事直接@我，没事也可以@我整活，指令只是顺手用的",
    ],
    "zh-tw": [
        "直接@我說話就行啦，查攻略、整活、吐槽都行，指令只是偷懶用的快捷鍵~",
        "不用背指令哦，@我把話說清楚，我就懂啦",
        "別被這一長串菜單嚇到，直接@我聊就行，指令是給懶得打字的人準備的",
        "菜單看著多，其實直接@我說人話最快，指令只是快捷方式",
        "記不住指令沒關係，@我問就行，我又不是只認斜槓",
        "我不是只會認指令的機器人哦，直接@我說人話，我聽得懂",
        "指令背不下來不怪你，@我聊聊，說不定比翻菜單還快",
        "斜槓是快捷鍵，不是暗號，直接@我說話一樣行",
        "菜單長不是我的錯，功能多嘛。直接@我聊，不用全看完",
        "有事直接@我，沒事也可以@我整活，指令只是順手用的",
    ],
    "ja": [
        "@して話しかけてくれれば大丈夫、攻略もネタもツッコミもOK。コマンドは楽するためのショートカットだよ〜",
        "コマンド覚えなくていいよ、@して普通に言ってくれれば分かるから",
        "長いメニューにびっくりしないで、@して話すのが一番早い。コマンドは打つのが面倒な人用",
        "メニューは多いけど、@して普通に話すのが最速。コマンドはショートカット",
        "コマンド忘れても大丈夫、@して聞いて。スラッシュしか分からないわけじゃないよ",
        "コマンドしか分からないロボットじゃないよ、@して普通に話して、ちゃんと分かるから",
        "コマンド覚えられなくても責めないよ、@して話そう、メニュー探すより早いかも",
        "スラッシュはショートカットで合言葉じゃないよ、@して話すだけでも大丈夫",
        "メニューが長いのは機能が多いから。@して話せば全部読まなくていいよ",
        "用事があれば@して、なくても@して遊ぼう。コマンドはついでに使うもの",
    ],
    "en": [
        "just @ me and talk, guides, jokes, venting all fine. commands are just lazy shortcuts~",
        "no need to memorize commands, @ me and say it plainly, I get it",
        "dont let the long menu scare you, just @ me. commands are for people too lazy to type",
        "menu looks huge but @-ing me and talking is fastest, commands are just shortcuts",
        "cant remember commands? just @ me and ask, I dont only understand slashes",
        "Im not a robot that only understands commands, @ me and talk normally, I get it",
        "not your fault if you cant memorize these, @ me and chat, might be faster than scrolling",
        "slash is a shortcut not a secret code, @ me and talk works too",
        "menu is long because theres a lot of stuff. just @ me, no need to read it all",
        "got something? @ me. got nothing? @ me anyway. commands are just handy extras",
    ],
}

MUTE_NOTE = {
    "zh": "⚠️ 禁言类玩法（敲闷砖/天选之人/我要自闭）需要管理员权限，这个群还没给，其他功能正常；群主/管理给了权限就能玩。",
    "zh-tw": "⚠️ 禁言類玩法（敲悶磚/天選之人/我要自閉）需要管理員權限，這個群還沒給，其他功能正常；群主/管理給了權限就能玩。",
    "ja": "⚠️ ミュート系の遊び（レンガ/天選の人/自閉）は管理者権限が必要です。このサーバーではまだ付与されていないため、他の機能は通常通り使えます。権限をもらえれば遊べます。",
    "en": "⚠️ Mute-based games (brick / chosen one / self-mute) need admin permission, which I don't have in this group yet. Everything else works; granting admin enables them.",
}
MUTE_MARK = {"zh": "（⚠️需管理员权限）", "zh-tw": "（⚠️需管理員權限）",
             "ja": "（⚠️管理者権限が必要）", "en": " (⚠️ admin required)"}


def mute_unavailable(ctx):
    caps = ctx.get("caps") or {}
    return caps.get("mute") is False


def entry_lines(entry, lang, extra="", ctx=None):
    """菜单行排版(2026-12-23审计): 描述以指令名开头的不重复念一遍;
    长描述换行缩进, 短描述同行, 免得音乐/查询这类长菜单挤成一团。"""
    desc = entry_desc(entry, lang, ctx)
    for name in (entry.get("cmd"), entry.get("ja"), entry.get("en"), entry.get("tw")):
        if name and desc.startswith(name):
            rest = desc[len(name):].lstrip()
            if rest[:1] in ("：", ":"):
                desc = rest[1:].lstrip()
            break
    cmd = cmd_display(entry, lang)
    if len(desc) > 34:
        return [cmd, f"　{desc}{extra}"]
    return [f"{cmd}　{desc}{extra}"]


def menu_main(ctx, catalog):
    lang = menu_lang(ctx)
    title, intro, footer = MENU_INTRO[lang]
    intro = random.choice(MENU_INTRO_VARIANTS.get(lang) or [intro])
    lines = []
    hint = multilingual_hint(ctx, lang)
    if hint:
        lines.append(hint)
    lines.append(title)
    lines.append(intro)
    st = status_line(ctx, lang)
    if st:
        lines.append(st)
    lines.append(hot_line(ctx, catalog, lang))
    for cat in visible_categories(ctx, catalog):
        if cat == "AI助手":
            preview = "/".join(t for t, _ in ai_capability_lines(ctx, lang)[:4])
            note = {"ja": "（以下は一例）", "en": " (including but not limited to)",
                    "zh-tw": "（包括但不限於）"}.get(lang, "（包括但不限于）")
            tail = {"ja": " … @して普通に話しかけて",
                    "en": " … just @ me and talk",
                    "zh-tw": " … @我說人話就行"}.get(lang, " … @我说人话就行")
            sep = ": " if lang == "en" else "："
            lines.append(f"📂 {cat_label(cat, lang)}{note}{sep}{preview}{tail}")
            continue
        entries = [e for e in catalog
                   if in_category(e, cat) and entry_visible(e, ctx)]
        if cat in SUBCATEGORIES:
            subs = [s for s in SUBCATEGORIES[cat]
                    if any(e.get("subcategory") == s for e in entries)]
            preview = "/".join(sub_label(s, lang) for s in subs)
            if lang == "en":
                lines.append(f"📂 {cat_label(cat, lang)} ({len(entries)}): {preview}")
            else:
                lines.append(f"📂 {cat_label(cat, lang)}（{len(entries)}）：{preview}")
            continue
        examples = " ".join(cmd_display(e, lang) for e in entries[:4])
        if lang == "en":
            lines.append(f"📂 {cat_label(cat, lang)} ({len(entries)}): {examples} …")
        else:
            lines.append(f"📂 {cat_label(cat, lang)}（{len(entries)}）：{examples} …")
    # 专属功能预览行(2026-12-19怼人模板化): 只对指定的人私聊展示,
    # 群菜单/普通人私聊不出现。/专属功能 进子菜单。
    if (ctx.get("group_kind") or "") == "c2c" and (
            ctx.get("is_owner") or ctx.get("rule_break")):
        # 夺舍只给主人本人 (2026-12-20): 鼻毛版不露 /夺舍
        if ctx.get("from_owner") and (ctx.get("platform") or "qq") == "qq":
            lines.append("专属功能：/怼人设置 /夺舍 /生成设置 /音源设置 /显示模式")
        else:
            lines.append("专属功能：/怼人设置 /生成设置 /音源设置 /显示模式")
    lines.append(footer)
    return "\n".join(lines)


def menu_category(ctx, catalog, cat):
    lang = menu_lang(ctx)
    kind = ctx.get("group_kind") or "unknown"
    # 明确点分类直达跨游戏系也显示; 主菜单仍按群裁剪
    if cat in ("攻略", "寒霜"):
        ctx = {**ctx, "group_kind": "acg" if cat == "攻略" else "wos"}
    entries = [e for e in catalog
               if in_category(e, cat) and entry_visible(e, ctx, explicit=True)]
    lines = []
    hint = multilingual_hint(ctx, lang)
    if hint:
        lines.append(hint)
    if cat == "AI助手":
        lines.append(f"📂 {cat_label(cat, lang)}")
        lines.append({
            "ja": "以下はできることの一例で、これだけじゃありません。コマンドを覚えなくても、@して普通に話しかけてくれれば大丈夫です：",
            "en": "Below is only part of what I can do, including but not limited to these. No commands to memorize — just @ me and talk:",
            "zh-tw": "下面只是我能做的一部分，包括但不限於這些。直接@我說人話就行，不用背指令：",
        }.get(lang, "下面只是我能做的一部分，包括但不限于这些。直接@我说人话就行，不用背指令："))
        lines.append({
            "ja": "※ここは「できること」の説明。歌・絵・動画などのコマンド入口は「クリエイティブ」カテゴリにあります。",
            "en": "Note: this page explains what I can do. Command shortcuts for songs, images and video live under Creation.",
            "zh-tw": "※這裡是能力說明；唱歌、生圖、生視頻等指令入口在「創作」分類。",
        }.get(lang, "※这里是能力说明；唱歌、生图、生视频等指令入口在「创作」分类。"))
        for title, desc in ai_capability_lines(ctx, lang):
            lines.append(f"• {title}　{desc}")
        lines.append({
            "ja": "ここに書いてないことも@して聞いてみて。できることはやるし、できないことは正直に言います。",
            "en": "Not listed here? @ me and ask anyway. If I can do it I will; if not, I'll say so plainly.",
            "zh-tw": "想到的沒寫在這裡也可以@我問，能做就做，做不了會直說。",
        }.get(lang, "想到的没写在这里也可以@我问，能做就做，做不了会直说。"))
        return "\n".join(lines)
    if not entries:
        avail = visible_categories(ctx, catalog)
        names = "、".join(cat_label(c, lang) for c in avail) if lang != "en" \
            else ", ".join(cat_label(c, lang) for c in avail)
        lines.append({
            "ja": f"そのカテゴリはこの場所では使えません。使えるのは：{names}",
            "en": f"That category isn't shown here. Available: {names}",
        }.get(lang, f"这个群不露「{cat_label(cat, lang)}」类。能看的分类：{names}"))
        return "\n".join(lines)
    if cat in SUBCATEGORIES:
        lines.append({"ja": f"📂 {cat_label(cat, lang)}・カテゴリを選んでください",
                      "en": f"📂 {cat_label(cat, lang)} — pick a subcategory",
                      "zh-tw": f"📂 {cat_label(cat, lang)}・選一類"}.get(
                          lang, f"📂 {cat_label(cat, lang)}・选一类"))
        for sub in SUBCATEGORIES[cat]:
            sub_entries = [e for e in entries if e.get("subcategory") == sub]
            if not sub_entries:
                continue
            examples = " ".join(cmd_display(e, lang) for e in sub_entries[:3])
            direct = sub_label(sub, lang)
            # 子分类名只出现一次(2026-12-23): 能直达的写 /音乐（9）,
            # 不再「音乐（9）/音乐」重复; 不能直达的只写名字。
            head = f"/{direct}" if direct in SUB_DIRECT_SAFE else direct
            if lang == "en":
                lines.append(f"📁 {head} ({len(sub_entries)}): {examples} …")
            else:
                lines.append(f"📁 {head}（{len(sub_entries)}）：{examples} …")
        lines.append({"ja": "詳しくは上の /コマンド を直接送るか、/メニュー <カテゴリ> <サブカテゴリ>",
                      "en": "Send the /command above directly, or /menu <category> <subcategory>",
                      "zh-tw": "直接發上面的 /指令，或 /菜單 <分類> <子分類>"}.get(
                          lang, "直接发上面的 /指令，或 /菜单 <分类> <子分类>"))
        return "\n".join(lines)
    lines.append(f"📂 {cat_label(cat, lang)}")
    # 同类型指令只留一个示例: 寒霜玩家系列留/玩家查询, 联盟留/联盟查询, 州排行榜留示例
    example_cmds = {"玩家查询", "联盟查询", "区排行榜"} if cat == "寒霜" else set()
    ex_label = {"ja": "例", "en": "e.g."}.get(lang, "例")
    for e in entries:
        extra = ""
        if e.get("cmd") in example_cmds:
            ex = entry_example(e, lang, ctx)
            extra = f" ({ex_label}: {ex})" if lang == "en" else f"（{ex_label}：{ex}）"
        lines.extend(entry_lines(e, lang, extra, ctx))
    # 预留功能单独标灰分组(2026-12-22重构): 默认关, 正常QQ号才有,
    # 不和可用指令混排; 搜索里同样带预留标注。
    reserved = [e for e in catalog if in_category(e, cat)
                and e.get("reserved") and entry_visible(e, ctx, include_reserved=True)]
    if reserved:
        lines.append({
            "ja": "🌫 予約（デフォルトOFF・通常QQアカウント用）",
            "en": "🌫 Reserved (off by default, normal QQ account only)",
            "zh-tw": "🌫 預留（默認關，正常QQ號才有）",
        }.get(lang, "🌫 预留（默认关，正常QQ号才有）"))
        for e in reserved:
            lines.extend("🌫 " + ln if i == 0 else ln
                         for i, ln in enumerate(entry_lines(e, lang, ctx=ctx)))
    return "\n".join(lines)


def menu_subcategory(ctx, catalog, cat, sub):
    lang = menu_lang(ctx)
    entries = [e for e in catalog
               if e.get("category") == cat and e.get("subcategory") == sub
               and entry_visible(e, ctx, explicit=True)]
    lines = []
    hint = multilingual_hint(ctx, lang)
    if hint:
        lines.append(hint)
    if not entries:
        lines.append({"ja": "そのサブカテゴリはこの場所では使えません。",
                      "en": "That subcategory isn't shown here."}.get(
                          lang, f"这个群不露「{sub}」类。"))
        return "\n".join(lines)
    lines.append(f"📂 {cat_label(cat, lang)}・{sub_label(sub, lang)}")
    for e in entries:
        lines.extend(entry_lines(e, lang, ctx=ctx))
    return "\n".join(lines)


def menu_search(ctx, catalog, keyword):
    lang = menu_lang(ctx)
    kw = keyword.strip().lower()
    lines = []
    hint = multilingual_hint(ctx, lang)
    if hint:
        lines.append(hint)
    if not kw:
        lines.append({
            "ja": "検索キーワードを入れてください：/メニュー 探す レンガ",
            "en": "Give me a keyword: /menu search brick",
        }.get(lang, "搜什么？用法：/菜单 搜 砖"))
        return "\n".join(lines)
    hits = []
    for e in catalog:
        haystack = " ".join([e.get("cmd", ""), e.get("ja", ""), e.get("en", ""), e.get("tw", ""),
                             e.get("category", ""), e.get("subcategory", ""), e.get("desc", ""),
                             e.get("desc_ja", ""), e.get("desc_en", "")]
                            + (e.get("aliases") or [])).lower()
        if kw in haystack and entry_visible(e, ctx, include_reserved=True, explicit=True):
            hits.append(e)
    ai_hits = [(t, d) for t, d in ai_capability_lines(ctx, lang)
               if kw in (t + d).lower() or kw in ("ai", "ai助手", "aiアシスタント")]
    if not hits and not ai_hits:
        lines.append({
            "ja": f"「{keyword}」に合うコマンドは見つかりませんでした。普通に@して聞いても大丈夫です。",
            "en": f"No command matches \"{keyword}\". You can also just @ me and ask.",
        }.get(lang, f"没搜到跟「{keyword}」相关的指令。也可以直接 @ 我说人话问。"))
        return "\n".join(lines)
    lines.append({
        "ja": f"🔍 「{keyword}」の検索結果：",
        "en": f"🔍 Results for \"{keyword}\":",
    }.get(lang, f"🔍 搜「{keyword}」的结果："))
    ex_label = {"ja": "例", "en": "e.g."}.get(lang, "例")
    for title, desc in ai_hits[:5]:
        note = {"ja": "（AIアシスタント、@して普通に話しかけて）",
                "en": " (AI Assistant — just @ me and talk)",
                "zh-tw": "（AI助手，直接@我說人話）"}.get(
                    lang, "（AI助手，直接@我说人话）")
        lines.append(f"• {title}　{desc}{note}")
    for e in hits[:15]:
        note = ""
        if e.get("reserved"):
            note = {"ja": "（予約：通常QQアカウント用）",
                    "en": " (reserved: normal QQ account only)"}.get(
                        lang, "（预留：正常QQ号才有）")
        extra = (f" ({ex_label}: {entry_example(e, lang, ctx)}){note}"
                 if lang == "en" else
                 f"（{ex_label}：{entry_example(e, lang, ctx)}）{note}")
        lines.extend(entry_lines(e, lang, extra, ctx))
    return "\n".join(lines)


def cmd_menu(ctx, arg):
    catalog = load_catalog()
    arg = (arg or "").strip()
    if not arg:
        emit({"ok": True, "text": menu_main(ctx, catalog)})
    parts = arg.split(None, 1)
    if parts[0] in ("搜", "搜索", "搜尋", "探す", "検索", "search"):
        emit({"ok": True, "text": menu_search(ctx, catalog,
                                              parts[1] if len(parts) > 1 else "")})
    # 三级: /菜单 游戏 棋牌 或 /菜单 棋牌
    _parts = arg.split()
    if len(_parts) >= 2:
        _sub = resolve_sub(_parts[1])
        if _sub:
            emit({"ok": True, "text": menu_subcategory(ctx, catalog, _sub[0], _sub[1])})
    _sub = resolve_sub(arg)
    if _sub:
        emit({"ok": True, "text": menu_subcategory(ctx, catalog, _sub[0], _sub[1])})
    cat = CATEGORY_ALIASES.get(arg, arg)
    for zh, ja_name in JA_CATEGORY.items():
        if arg == ja_name or arg == ja_name.split("（")[0]:
            cat = zh
    for zh, tw_name in TW_CATEGORY.items():
        if arg == tw_name or arg == tw_name.split("（")[0]:
            cat = zh
    for zh, en_name in EN_CATEGORY.items():
        if arg.lower() == en_name.lower() or \
                arg.lower() == en_name.split(" (")[0].lower():
            cat = zh
    if cat in CATEGORIES:
        emit({"ok": True, "text": menu_category(ctx, catalog, cat)})
    emit({"ok": True, "text": menu_search(ctx, catalog, arg)})


# ------------------------------------------------------------------- lexicon
def load_lexicon():
    state = load_json(LEXICON_PATH, {"version": 1, "groups": {}})
    state.setdefault("version", 1)
    state.setdefault("groups", {})
    return state


def lexicon_group(state, ctx):
    key = str(ctx.get("group_key") or "c2c")
    group = state["groups"].setdefault(
        key, {"entries": [], "candidates": [], "next_candidate_id": 1})
    group.setdefault("entries", [])
    group.setdefault("candidates", [])
    group.setdefault("next_candidate_id", 1)
    return group


def builtin_lexicon(ctx):
    """Preset 称呼规范/禁忌 per group kind; computed, never stored/deletable."""
    kind = ctx.get("group_kind") or "unknown"
    entries = []
    if kind in ("acg", "c2c"):
        entries.append({"term": "旅行者", "definition": "原神玩家的称呼",
                        "kind": "称呼规范", "builtin": True})
        entries.append({"term": "开拓者", "definition": "星铁玩家的称呼",
                        "kind": "称呼规范", "builtin": True})
    if kind in ("wos", "c2c"):
        entries.append({"term": "领主", "definition": "无尽冬日/寒霜启示录玩家的称呼",
                        "kind": "称呼规范", "builtin": True})
    entries.append({"term": "区号称呼人",
                    "definition": "禁忌：不用区号数字称呼人，叫昵称或领主",
                    "kind": "禁忌", "builtin": True})
    entries.append({"term": "私人备注",
                    "definition": "禁忌：私人备注不进词条库、不在群里透露",
                    "kind": "禁忌", "builtin": True})
    return entries


def can_manage(ctx):
    return bool(ctx.get("is_owner"))  # 词条审批/群风格回归owner, rule_break不等于管理员


def parse_lexicon_add(arg):
    text = (arg or "").strip()
    kind = "黑话"
    for k in LEXICON_KINDS:
        if text.startswith(k + " ") or text.startswith(k + "：") or text.startswith(k + ":"):
            kind = k
            text = text[len(k):].lstrip(" ：:")
            break
    m = re.match(r"^(\S+?)\s*[=：:]\s*(.+)$", text, re.S)
    if m:
        return kind, m.group(1).strip(), m.group(2).strip()
    parts = text.split(None, 1)
    if len(parts) == 2:
        return kind, parts[0].strip(), parts[1].strip()
    return None, None, None


def cmd_lexicon_list(ctx, arg):
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    builtins = builtin_lexicon(ctx)
    lines = ["📖 本群词条库"]
    for kind in LEXICON_KINDS:
        items = [e for e in builtins if e["kind"] == kind] + \
                [e for e in group["entries"] if e.get("kind", "黑话") == kind]
        if not items:
            continue
        lines.append(f"【{kind}】")
        for e in items:
            mark = "（预置）" if e.get("builtin") else ""
            lines.append(f"· {e['term']}：{e.get('definition', '')}{mark}")
    if not group["entries"]:
        lines.append("群里自建词条还空着。加词条：/词条 加 <词> <释义>；"
                     "普通群友加的先进候选，锐锐批了才进库。")
    emit({"ok": True, "text": "\n".join(lines),
          "entries": group["entries"], "builtins": builtins})


def cmd_lexicon_add(ctx, arg):
    kind, term, definition = parse_lexicon_add(arg)
    if not term or not definition:
        emit({"ok": True, "text": "用法：/词条 加 <词条> <释义>，也可以 "
                                  "/词条 加 黑话 <词条> <释义>（种类：黑话/称呼规范/别名/禁忌）"})
    if len(term) > 30 or len(definition) > 200:
        emit({"ok": True, "text": "词条太长啦：词条≤30字、释义≤200字。"})
    if any(b["term"] == term for b in builtin_lexicon(ctx)):
        emit({"ok": True, "text": f"「{term}」是预置规范，不能改。"})
    _lock = locked(LEXICON_PATH)
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    existing = next((e for e in group["entries"] if e["term"] == term), None)
    if can_manage(ctx):
        entry = {"term": term, "definition": definition, "kind": kind,
                 "source": "direct", "added_by": str(ctx.get("uid") or ""),
                 "added_by_name": ctx.get("name") or "", "at": int(time.time())}
        if existing:
            existing.update(entry)
            save_json(LEXICON_PATH, state)
            emit({"ok": True, "text": f"📖 词条「{term}」已更新：{definition}"})
        group["entries"].append(entry)
        save_json(LEXICON_PATH, state)
        emit({"ok": True, "text": f"📖 词条「{term}」已进库：{definition}"})
    dup = next((c for c in group["candidates"]
                if c["term"] == term and c.get("status") == "pending"), None)
    if dup:
        dup["count"] = dup.get("count", 1) + 1
        save_json(LEXICON_PATH, state)
        emit({"ok": True, "text": f"📖 「{term}」已经在候选里了（#{dup['id']}），支持数 +1，等锐锐批。"})
    cand = {"id": group["next_candidate_id"], "term": term,
            "definition": definition, "kind": kind, "source": "member",
            "status": "pending", "count": 1,
            "proposed_by": str(ctx.get("uid") or ""),
            "proposed_by_name": ctx.get("name") or "", "at": int(time.time())}
    group["next_candidate_id"] += 1
    group["candidates"].append(cand)
    save_json(LEXICON_PATH, state)
    emit({"ok": True, "text": f"📖 「{term}」已进候选（#{cand['id']}），锐锐批了才进库。"})


def pending_candidates(group):
    return [c for c in group["candidates"] if c.get("status") == "pending"]


def cmd_lexicon_candidates(ctx, arg):
    if not can_manage(ctx):
        emit({"ok": True, "text": "候选词条只有锐锐能看能批。"})
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    pending = pending_candidates(group)
    if not pending:
        emit({"ok": True, "text": "📖 候选队列是空的。", "candidates": []})
    lines = ["📖 待批候选词条："]
    for c in pending:
        who = c.get("proposed_by_name") or c.get("source", "")
        lines.append(f"#{c['id']} 【{c.get('kind', '黑话')}】{c['term']}："
                     f"{c.get('definition') or '（待补释义）'}"
                     f"（{who} 提，支持 {c.get('count', 1)}）")
    lines.append("批：/词条 批 <编号> [释义]　拒：/词条 拒 <编号>")
    emit({"ok": True, "text": "\n".join(lines), "candidates": pending})


def _find_candidate(group, arg):
    parts = (arg or "").strip().split(None, 1)
    if not parts or not parts[0].lstrip("#").isdigit():
        return None, ""
    cid = int(parts[0].lstrip("#"))
    cand = next((c for c in group["candidates"]
                 if c["id"] == cid and c.get("status") == "pending"), None)
    return cand, (parts[1].strip() if len(parts) > 1 else "")


def cmd_lexicon_approve(ctx, arg):
    if not can_manage(ctx):
        emit({"ok": True, "text": "批词条只有锐锐能来。"})
    _lock = locked(LEXICON_PATH)
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    cand, extra_def = _find_candidate(group, arg)
    if not cand:
        emit({"ok": True, "text": "没找到这个待批编号，看 /词条 候选。"})
    definition = extra_def or cand.get("definition") or ""
    if not definition:
        emit({"ok": True, "text": f"#{cand['id']}「{cand['term']}」还没释义，"
                                  f"批的时候带上：/词条 批 {cand['id']} <释义>"})
    cand["status"] = "approved"
    cand["definition"] = definition
    entry = {"term": cand["term"], "definition": definition,
             "kind": cand.get("kind", "黑话"), "source": cand.get("source", "member"),
             "added_by": cand.get("proposed_by", ""),
             "added_by_name": cand.get("proposed_by_name", ""),
             "approved_by": str(ctx.get("uid") or ""), "at": int(time.time())}
    existing = next((e for e in group["entries"] if e["term"] == cand["term"]), None)
    if existing:
        existing.update(entry)
    else:
        group["entries"].append(entry)
    save_json(LEXICON_PATH, state)
    emit({"ok": True, "text": f"📖 已批 #{cand['id']}，词条「{cand['term']}」进库：{definition}"})


def cmd_lexicon_reject(ctx, arg):
    if not can_manage(ctx):
        emit({"ok": True, "text": "拒词条只有锐锐能来。"})
    _lock = locked(LEXICON_PATH)
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    cand, _ = _find_candidate(group, arg)
    if not cand:
        emit({"ok": True, "text": "没找到这个待批编号，看 /词条 候选。"})
    cand["status"] = "rejected"
    save_json(LEXICON_PATH, state)
    emit({"ok": True, "text": f"📖 已拒 #{cand['id']}「{cand['term']}」"})


def cmd_lexicon_del(ctx, arg):
    term = (arg or "").strip()
    if not term:
        emit({"ok": True, "text": "用法：/词条 删 <词条>"})
    if any(b["term"] == term for b in builtin_lexicon(ctx)):
        emit({"ok": True, "text": f"「{term}」是预置规范，删不掉。"})
    _lock = locked(LEXICON_PATH)
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    existing = next((e for e in group["entries"] if e["term"] == term), None)
    if not existing:
        emit({"ok": True, "text": f"词条库里没有「{term}」。"})
    if not can_manage(ctx) and existing.get("added_by") != str(ctx.get("uid") or ""):
        emit({"ok": True, "text": "只能删自己加的词条，其他的找锐锐。"})
    group["entries"] = [e for e in group["entries"] if e["term"] != term]
    save_json(LEXICON_PATH, state)
    emit({"ok": True, "text": f"📖 词条「{term}」已删除（回滚完成）。"})


STOPWORDS = set(
    "的了是我你他她它我们你们他们这那有没不也都就还很到在和与及或但而如果因为所以"
    "什么怎么为什么可以没有这个那个一个一下一起真的觉得知道现在时候已经还是不是"
    "就是这样那样的话吗呢吧啊哦嗯哈呀啦嘛捏么什怎哪谁几多少上下里外前后左右"
    "今天明天昨天晚上早上中午下午东西事情问题地方样子感觉应该需要想要喜欢"
    "谢谢感谢麻烦请问看看听听说说想想试试玩玩哈哈笑死无语离谱绝了不会不能不要"
    "不用还有也是群友大家各位朋友兄弟姐妹老师大佬萌新新人老哥老姐哥哥姐姐")
STOPWORDS |= {"http", "https", "www", "com", "the", "and", "you", "for", "this", "that"}


def tokenize_terms(text, max_n=3):
    """Candidate terms from one message: CJK 2-3 grams + ascii words."""
    terms = set()
    text = re.sub(r"https?://\S+", " ", text)
    for run in re.findall(r"[一-鿿]{2,}", text):
        for n in range(2, max_n + 1):
            for i in range(len(run) - n + 1):
                terms.add(run[i:i + n])
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_]{1,19}", text):
        terms.add(word)
    return terms


def extract_candidates(rows, group_key, known_terms):
    msgs = [r for r in rows if is_public_group_row(r)
            and str(r.get("group_openid")) == str(group_key)]
    counts = collections.Counter()
    senders = collections.defaultdict(set)
    for r in msgs:
        text = str(r.get("text") or "")
        if text.strip().startswith("/"):
            continue
        for term in tokenize_terms(text):
            if term in STOPWORDS or term in known_terms:
                continue
            if term[0] in "的了是就在和也都还把被让给对从这那有没不" or \
                    term[-1] in "的了是就在和也都还把被让给对从这那":
                continue
            counts[term] += 1
            if r.get("sender_name"):
                senders[term].add(r["sender_name"])
    threshold = 3 if len(msgs) > 50 else 2
    # Group slang should come from at least two mouths (when sender known),
    # otherwise one chatty member floods the candidate queue.
    ranked = sorted(((t, c) for t, c in counts.items() if c >= threshold
                     and (not senders[t] or len(senders[t]) >= 2)),
                    key=lambda x: (-x[1], -len(x[0]), x[0]))
    selected = []
    for term, count in ranked:
        if any(term in sel and count <= sel_count + 1
               for sel, sel_count in selected):
            continue
        selected.append((term, count))
        if len(selected) >= 20:
            break
    return selected, len(msgs)


def cmd_lexicon_extract(ctx, arg):
    _lock = locked(LEXICON_PATH)
    state = load_lexicon()
    group = lexicon_group(state, ctx)
    known = {e["term"] for e in group["entries"]} | \
            {b["term"] for b in builtin_lexicon(ctx)} | \
            {c["term"] for c in pending_candidates(group)}
    selected, msg_count = extract_candidates(read_chatlog(),
                                             ctx.get("group_key"), known)
    if not selected:
        emit({"ok": True, "text": f"📖 翻了本群 {msg_count} 条公开记录，没挖到够频次的新词候选。"})
    added = []
    for term, count in selected:
        cand = {"id": group["next_candidate_id"], "term": term, "definition": "",
                "kind": "黑话", "source": "extract", "status": "pending",
                "count": count, "proposed_by": "", "proposed_by_name": "自动提取",
                "at": int(time.time())}
        group["next_candidate_id"] += 1
        group["candidates"].append(cand)
        added.append(cand)
    save_json(LEXICON_PATH, state)
    lines = [f"📖 从本群 {msg_count} 条公开记录里挖到 {len(added)} 个高频候选"
             "（只进候选，不自动进库）："]
    for c in added:
        lines.append(f"#{c['id']} {c['term']}（出现 {c['count']} 条）")
    lines.append("锐锐批的时候补释义：/词条 批 <编号> <释义>")
    emit({"ok": True, "text": "\n".join(lines), "candidates": added})


# --------------------------------------------------------------------- style
def load_style():
    state = load_json(STYLE_PATH, {"version": 1, "profiles": {}, "group_styles": {}})
    state.setdefault("version", 1)
    state.setdefault("profiles", {})
    state.setdefault("group_styles", {})
    # 2x2 reserved cells: 学单人→用整群 / 学整群→用单人 (no entry point yet;
    # profiles carry source_type/scope_type so those cells can be added later).
    state.setdefault("matrix_reserved",
                     {"person_to_group": None, "group_to_person": None})
    return state


def row_sender_matches(row, uid, name):
    # 只按稳定uid匹配, 昵称可冒充不作样本依据
    for field in ("sender_uid", "uid"):
        if row.get(field) is not None and str(row[field]) == str(uid):
            return "uid"
    return None


def usable_text(row):
    text = str(row.get("text") or "").strip()
    if len(text) < 2 or text.startswith("/") or re.fullmatch(r"https?://\S+", text):
        return None
    return text


def person_samples(rows, ctx):
    uid, name = str(ctx.get("uid") or ""), ctx.get("name") or ""
    group_key = ctx.get("group_key")
    samples, basis = [], None
    for r in rows:
        if not is_public_group_row(r):
            continue
        if group_key and row_group_id(r) != str(group_key).removeprefix("tg:").removeprefix("dc:"):
            continue
        matched = row_sender_matches(r, uid, name)
        if not matched:
            continue
        text = usable_text(r)
        if not text:
            continue
        samples.append(text)
        basis = basis or matched
    return samples, basis


def group_samples(rows, group_key):
    samples = []
    for r in rows:
        if not is_public_group_row(r):
            continue
        if row_group_id(r) != str(group_key).removeprefix("tg:").removeprefix("dc:"):
            continue
        text = usable_text(r)
        if text:
            samples.append(text)
    return samples


EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿️]")
KAOMOJI_RE = re.compile(r"[（(][^（）()]{1,12}[）)]|[_^][ωw][_^]|>_<|T_T|QAQ|qwq|orz", re.I)
ENDING_PARTICLES = ["呢", "吧", "啊", "哦", "嘛", "啦", "捏", "哇", "耶", "哈"]


def build_features(samples):
    """Structured style features only; never stores full texts."""
    n = len(samples)
    lengths = sorted(len(s) for s in samples)
    word_counts = collections.Counter()
    for s in samples:
        for term in tokenize_terms(s):
            if term not in STOPWORDS and len(term) <= 3:
                word_counts[term] += 1
    ranked = sorted(((t, c) for t, c in word_counts.items() if c >= 2),
                    key=lambda x: (-x[1], -len(x[0]), x[0]))
    catchphrases = []
    for term, count in ranked:
        if any(term in sel for sel, _ in catchphrases):
            continue
        catchphrases.append((term, count))
        if len(catchphrases) >= 12:
            break

    def rate(pred):
        return round(sum(1 for s in samples if pred(s)) / n, 3) if n else 0

    def per_msg(chars):
        return round(sum(s.count(c) for s in samples for c in chars) / n, 3) if n else 0

    endings = collections.Counter(
        s[-1] for s in samples if s and s[-1] in ENDING_PARTICLES)
    return {
        "avg_len": round(sum(lengths) / n, 1) if n else 0,
        "median_len": lengths[n // 2] if n else 0,
        "short_msg_rate": rate(lambda s: len(s) <= 10),
        "catchphrases": [{"term": t, "count": c} for t, c in catchphrases],
        "punctuation_per_msg": {
            "exclamation": per_msg("!！"), "question": per_msg("?？"),
            "tilde": per_msg("~～"), "ellipsis": per_msg("…"),
            "period": per_msg("。."), "comma": per_msg("，,"),
        },
        "emoji_per_msg": round(
            sum(len(EMOJI_RE.findall(s)) for s in samples) / n, 3) if n else 0,
        "kaomoji_rate": rate(lambda s: bool(KAOMOJI_RE.search(s))),
        "multiline_rate": rate(lambda s: "\n" in s),
        "ending_particles": [{"char": c, "count": k}
                             for c, k in endings.most_common(5)],
    }


def profile_summary(profile):
    if not profile:
        return None
    return {
        "uid": profile.get("uid"), "name": profile.get("name"),
        "source_type": profile.get("source_type", "person"),
        "scope_type": profile.get("scope_type", "person"),
        "sample_count": profile.get("sample_count"),
        "features": profile.get("features", {}),
    }


def cmd_style_on(ctx, arg):
    uid = str(ctx.get("uid") or "")
    if not uid:
        emit({"ok": True, "text": "没拿到你的身份标识，开不了学我。"})
    samples, basis = person_samples(read_chatlog(), ctx)
    if len(samples) < STYLE_MIN_SAMPLES:
        emit({"ok": True,
              "text": f"🎭 你在本群的公开发言样本只有 {len(samples)} 条"
                      f"（要 ≥{STYLE_MIN_SAMPLES} 条），样本太少学不像，先不开。"
                      "多在群里聊聊再来开。",
              "sample_count": len(samples)})
    _lock = locked(STYLE_PATH)
    state = load_style()
    now = int(time.time())
    pkey = f"{ctx.get('group_key','')}:{uid}"
    old = state["profiles"].get(pkey, {})
    profile = {
        "uid": uid, "name": ctx.get("name") or old.get("name", ""),
        "authorized": True, "source_type": "person", "scope_type": "person",
        "identity_basis": basis,
        "group_key_origin": str(ctx.get("group_key") or ""),
        "sample_count": len(samples), "features": build_features(samples),
        "created_at": old.get("created_at", now), "updated_at": now,
    }
    state["profiles"][pkey] = profile
    save_json(STYLE_PATH, state)
    top = "、".join(c["term"] for c in profile["features"]["catchphrases"][:5])
    emit({"ok": True,
          "text": f"🎭 学我已开：用了你 {len(samples)} 条公开发言建画像"
                  "（只存口头禅/句长/标点表情习惯，不存全文）。"
                  f"{('高频词：' + top + '。') if top else ''}"
                  "关掉随时 /学我 关，画像会删干净。",
          "profile": profile_summary(profile)})


def cmd_style_off(ctx, arg):
    uid = str(ctx.get("uid") or "")
    _lock = locked(STYLE_PATH)
    state = load_style()
    pkey = f"{ctx.get('group_key','')}:{uid}"
    legacy = state["profiles"].get(uid)
    if pkey in state["profiles"] or (legacy and legacy.get("group_key_origin") == str(ctx.get("group_key") or "")):
        state["profiles"].pop(pkey, None)
        if legacy and legacy.get("group_key_origin") == str(ctx.get("group_key") or ""):
            state["profiles"].pop(uid, None)
        save_json(STYLE_PATH, state)
        emit({"ok": True, "text": "🎭 学我已关，画像已删除。"})
    emit({"ok": True, "text": "你本来就没开学我。"})


def cmd_style_status(ctx, arg):
    uid = str(ctx.get("uid") or "")
    state = load_style()
    profile = find_profile(state, uid, None, str(ctx.get("group_key") or ""))
    if not profile or not profile.get("authorized"):
        emit({"ok": True,
              "text": "🎭 你没开学我。开：/学我 开（用本群公开发言建画像，可随时关）",
              "authorized": False})
    top = "、".join(c["term"] for c in profile["features"].get("catchphrases", [])[:5])
    emit({"ok": True,
          "text": f"🎭 学我开着：样本 {profile.get('sample_count')} 条"
                  f"{('，高频词：' + top) if top else ''}。关：/学我 关",
          "authorized": True, "profile": profile_summary(profile)})


def find_profile(state, uid, name=None, group_key=None):
    # 画像按群隔离: 只认 group:uid; legacy uid键仅当来源群一致。昵称不查画像。
    if not uid:
        return None
    if group_key:
        p = state["profiles"].get(f"{group_key}:{uid}")
        if p:
            return p
    legacy = state["profiles"].get(str(uid))
    if legacy and group_key and legacy.get("group_key_origin") == str(group_key):
        return legacy
    return None


def cmd_imitate(ctx, arg):
    mentions = ctx.get("mentions") or []
    target_uid = target_name = ""
    topic = (arg or "").strip()
    if mentions:
        target_uid = str(mentions[0].get("uid") or "")
        target_name = mentions[0].get("name") or ""
    m = re.match(r"^@(\S+)\s*(.*)$", topic, re.S)
    if m:
        target_name = target_name or m.group(1)
        topic = m.group(2).strip()
    elif target_name and topic.startswith(target_name):
        topic = topic[len(target_name):].strip()
    if not target_uid:
        emit({"ok": True, "text": "模仿要 @ 到真人（纯文本 @昵称认不出是谁，防冒充）。用法：/模仿 @群友 [话题]"})
    state = load_style()
    profile = find_profile(state, target_uid, None, str(ctx.get("group_key") or ""))
    display = target_name or (profile or {}).get("name") or "对方"
    if not profile or not profile.get("authorized"):
        emit({"ok": True, "text": f"🎭 {display} 没开学我，不能模仿人家。"
                                  "得本人先 /学我 开 授权才行。"})
    emit({"ok": True, "needs_ai": True, "topic": topic,
          "profile": profile_summary(profile),
          "text": f"🎭模仿秀·学{display}"})


GROUP_STYLE_WORDS = {"开": "light", "on": "light", "轻微": "light",
                     "light": "light", "明显": "strong", "strong": "strong",
                     "关": "off", "off": "off"}
INTENSITY_LABEL = {"off": "关", "light": "轻微", "strong": "明显"}


def cmd_group_style(ctx, arg):
    word = (arg or "").strip() or "状态"
    group_key = str(ctx.get("group_key") or "")
    state = load_style()
    current = state["group_styles"].get(group_key, {})
    if word in ("状态", "status"):
        intensity = current.get("intensity", "off") if current.get("enabled") else "off"
        emit({"ok": True,
              "text": f"🎭 本群群风格：{INTENSITY_LABEL.get(intensity, intensity)}"
                      "（整群生效、按群隔离）。调：/群风格 开|关|轻微|明显",
              "intensity": intensity})
    if word not in GROUP_STYLE_WORDS:
        emit({"ok": True, "text": "用法：/群风格 开|关|轻微|明显|状态"})
    if not can_manage(ctx):
        emit({"ok": True, "text": "群风格只有锐锐能调。"})
    intensity = GROUP_STYLE_WORDS[word]
    _lock = locked(STYLE_PATH)
    state = load_style()
    entry = {"enabled": intensity != "off", "intensity": intensity,
             "source_type": "group", "scope_type": "group",
             "updated_by": str(ctx.get("uid") or ""), "at": int(time.time()),
             "profile": None}
    note = ""
    if intensity != "off":
        samples = group_samples(read_chatlog(), group_key)
        if len(samples) >= STYLE_MIN_SAMPLES:
            entry["profile"] = {
                "uid": "", "name": "本群", "source_type": "group",
                "scope_type": "group", "sample_count": len(samples),
                "features": build_features(samples)}
            note = f"（用本群 {len(samples)} 条公开发言建了整群画像）"
        else:
            note = f"（本群公开样本只有 {len(samples)} 条，整群画像先建不起来）"
    state["group_styles"][group_key] = entry
    save_json(STYLE_PATH, state)
    emit({"ok": True,
          "text": f"🎭 群风格已设为「{INTENSITY_LABEL[intensity]}」{note}。",
          "intensity": intensity})


def cmd_style_inject(ctx, arg):
    """Internal: profile summary to inject. Priority explicit > personal > group."""
    state = load_style()
    speaker_uid = (arg or "").strip() or str(ctx.get("uid") or "")
    explicit_uid = str(ctx.get("explicit_style_uid")
                       or ctx.get("imitate_uid") or "")
    inject = None
    if explicit_uid:
        profile = find_profile(state, explicit_uid, None, str(ctx.get("group_key") or ""))
        if profile and profile.get("authorized"):
            inject = {"level": "explicit", "intensity": "strong",
                      "profile": profile_summary(profile)}
    if inject is None and speaker_uid:
        profile = find_profile(state, speaker_uid, None, str(ctx.get("group_key") or ""))
        if profile and profile.get("authorized"):
            inject = {"level": "personal", "intensity": "light",
                      "profile": profile_summary(profile)}
    if inject is None:
        group = state["group_styles"].get(str(ctx.get("group_key") or ""), {})
        if group.get("enabled") and group.get("profile"):
            inject = {"level": "group",
                      "intensity": group.get("intensity", "light"),
                      "profile": profile_summary(group["profile"])}
    lex_state = load_lexicon()
    lex_group = lexicon_group(lex_state, ctx)
    lexicon = [{"term": e["term"], "definition": e.get("definition", ""),
                "kind": e.get("kind", "黑话")}
               for e in builtin_lexicon(ctx) + lex_group["entries"]]
    emit({"ok": True, "text": "", "inject": inject, "lexicon": lexicon})


COMMANDS = {
    "menu": cmd_menu,
    "lexicon_list": cmd_lexicon_list,
    "lexicon_add": cmd_lexicon_add,
    "lexicon_candidates": cmd_lexicon_candidates,
    "lexicon_approve": cmd_lexicon_approve,
    "lexicon_reject": cmd_lexicon_reject,
    "lexicon_del": cmd_lexicon_del,
    "lexicon_extract": cmd_lexicon_extract,
    "style_on": cmd_style_on,
    "style_off": cmd_style_off,
    "style_status": cmd_style_status,
    "imitate": cmd_imitate,
    "group_style": cmd_group_style,
    "style_inject": cmd_style_inject,
}


def main():
    parser = JsonArgumentParser(description="QQ 锐喵第一批地基：菜单/词条/学法")
    parser.add_argument("command")
    parser.add_argument("--ctx", default="{}")
    parser.add_argument("--arg", default="")
    args = parser.parse_args()
    try:
        ctx = json.loads(args.ctx) if args.ctx else {}
    except json.JSONDecodeError:
        emit({"ok": False, "error": "--ctx 不是合法 JSON。"})
    if not isinstance(ctx, dict):
        emit({"ok": False, "error": "--ctx 必须是 JSON 对象。"})
    handler = COMMANDS.get(args.command.replace("-", "_"))
    if not handler:
        emit({"ok": False, "error": f"未知命令：{args.command}，可用："
                                   + "/".join(sorted(COMMANDS))})
    handler(ctx, args.arg)


if __name__ == "__main__":
    main()
