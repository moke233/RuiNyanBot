#!/usr/bin/env python3
"""Batch-1 command dispatcher shared by QQ/TG/DC bridges.
Bridges parse "/cmd arg", build ctx, call:
  python3 batch1_dispatch.py --cmd <raw> --arg '<arg>' --ctx '<json>'
Output one JSON line {ok,text,image_path?,needs_ai?,ai_text?,action?}
or {ok:false,error} or {ok:false,unknown:true} (bridge fallback).
ctx: platform,group_key,group_kind,uid,name,rule_break,is_owner,raw_id,
mentions[{uid,name,bot,owner,raw_id}],prev_speakers[...],quoted_text,
quoted_name,image_path,image_url,caps{mute_supported,mute_perm},menu_lang,balance/streak.
"""
import argparse, fcntl, hashlib, json, os, random, re, subprocess, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo

import ja_content as _jac  # 攻略/材料/敌人/攒抽/刷取/截图 日文映射(2026-12-18)

BASE = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(BASE, "data", "batch1", "menu_catalog.json")
STATE_PATH = os.environ.get("BATCH1_DISPATCH_STATE_PATH") or os.path.join(BASE, "data", "batch1_dispatch_state.json")
TZ = ZoneInfo("Asia/Shanghai")
TW_DISTINCT = set("動態單兌換簽悶澀龜麼這們個為與國時會後來對開關門問間點線餘運檢轉壓縮錄聽寫圖畫濾膠彈檔隨機險詞聯詩證調節變聲輯")

CURRENT_CTX = {}
CURRENT_CMD = ""
CURRENT_ARG = ""
# 无参必带参指令的追问(2026-12-19锐锐定): TG原生命令点选即发没法带参,
# QQ/DC文字指令同理——无参回追问+prompt_cmd, 各桥按群+发送者存10分钟,
# 下一条不带斜杠/@的消息作参数。无参有默认行为的不在此列(材料今日/
# 兑换码/图片随机/塔罗抽牌/敲闷砖敲楼上/提醒列表/订阅列表/状态类等)。
NO_ARG_PROMPTS = {
    "猜拳": {"zh": "出什么？直接发石头、剪刀或布就行（想押金币就 石头 50）。",
             "zh-tw": "出什麼？直接發石頭、剪刀或布就行（想押金幣就 石頭 50）。",
             "ja": "何を出す？グー・チョキ・パーをそのまま送ってね（コインを賭けるなら グー 50）。",
             "en": "What do you throw? Just send rock, paper or scissors (add a bet like: rock 50)."},
    "掷骰子": {"zh": "掷什么？直接发 2d6、d20 或检定数值就行。",
               "zh-tw": "擲什麼？直接發 2d6、d20 或檢定數值就行。",
               "ja": "何を振る？2d6 や d20、判定値をそのまま送ってね。",
               "en": "What should I roll? Just send 2d6, d20 or a check value."},
    "代码": {"zh": "想让我写什么代码？直接发需求或报错就行，我只写不执行。",
             "zh-tw": "想讓我寫什麼程式？直接發需求或報錯就行，我只寫不執行。",
             "ja": "どんなコードを書いてほしい？要件やエラーをそのまま送ってね（書くだけで実行はしないよ）。",
             "en": "What code do you want? Just send the request or the error — I write it, I don't run it."},
    "轮盘": {"zh": "押多少？直接发数字就行（10-1000金币）。",
             "zh-tw": "押多少？直接發數字就行（10-1000金幣）。",
             "ja": "いくら賭ける？数字をそのまま送ってね（10〜1000コイン）。",
             "en": "How much do you bet? Just send a number (10-1000 coins)."},
    "21点": {"zh": "押多少？直接发数字就行（10-1000金币）。",
             "zh-tw": "押多少？直接發數字就行（10-1000金幣）。",
             "ja": "いくら賭ける？数字をそのまま送ってね（10〜1000コイン）。",
             "en": "How much do you bet? Just send a number (10-1000 coins)."},
    "玩家查询": "pid", "玩家英雄": "pid", "玩家装备": "pid", "玩家兵种": "pid",
    "玩家排名": "pid", "战力构成": "pid",
    "联盟查询": "alliance", "联盟成员": "alliance", "区排行榜": "state",
}
_NO_ARG_TEMPLATES = {
    "pid": {"zh": "发玩家ID就行，我帮你查。", "zh-tw": "發玩家ID就行，我幫你查。",
            "ja": "プレイヤーIDを送ってね、調べるよ。",
            "en": "Just send the player ID and I'll look it up."},
    "alliance": {"zh": "发区号和联盟略称就行，比如 1548 JRX。",
                 "zh-tw": "發區號和聯盟略稱就行，比如 1548 JRX。",
                 "ja": "鯖番号と同盟の略称を送ってね（例：1548 JRX）。",
                 "en": "Just send the state number and alliance tag, e.g. 1548 JRX."},
    "state": {"zh": "发区号就行，比如 1548。", "zh-tw": "發區號就行，比如 1548。",
              "ja": "鯖番号を送ってね（例：1548）。",
              "en": "Just send the state number, e.g. 1548."},
}
def _prompt_lang():
    """追问文案语言按对方语言: owner在Discord例外日文; TG原生命令名被迫
    英文不算英文证据, 按频道语言; QQ/DC主动打英文指令算英文。"""
    ctx = CURRENT_CTX
    if ctx.get("is_owner") and str(ctx.get("platform") or "").lower() == "dc":
        return "ja"
    trigger = ctx.get("trigger_lang")
    if trigger in ("zh", "zh-tw", "ja"):
        return trigger
    if str(ctx.get("platform") or "").lower() == "tg":
        return ctx.get("menu_lang") if ctx.get("menu_lang") in ("zh", "zh-tw", "ja", "en") else "zh"
    if trigger == "en":
        return "en"
    return ctx.get("menu_lang") if ctx.get("menu_lang") in ("zh", "zh-tw", "ja", "en") else "zh"
def _inject_no_arg_prompt(obj):
    if (CURRENT_ARG or "").strip() or CURRENT_CMD not in NO_ARG_PROMPTS:
        return obj
    if not isinstance(obj, dict) or not obj.get("ok") or obj.get("needs_ai") \
            or obj.get("prompt_cmd") or not obj.get("text"):
        return obj
    spec = NO_ARG_PROMPTS[CURRENT_CMD]
    texts = _NO_ARG_TEMPLATES[spec] if isinstance(spec, str) else spec
    obj = dict(obj)
    obj["text"] = texts.get(_prompt_lang()) or texts["zh"]
    obj["prompt_cmd"] = CURRENT_CMD
    return obj
def _bidi_close(text):
    if not isinstance(text, str):
        return text
    opens = sum(text.count(c) for c in "\u2066\u2067\u2068")
    closes = text.count("\u2069")
    return text + "\u2069" * max(0, opens - closes)

def emit(obj):
    obj = _inject_no_arg_prompt(obj)
    if isinstance(obj, dict):
        obj = dict(obj)
        if obj.get("private_text") and CURRENT_CTX.get("group_kind") not in (None, "c2c"):
            # 私密内容绝不在群里发: 只提示去私聊
            del obj["private_text"]
            if obj.get("text") and "私聊" not in str(obj["text"]):
                obj["text"] = str(obj["text"]) + "\n（私密内容不在群里发，去私聊看）"
        for k in ("text", "private_text", "error"):
            if k in obj:
                if CURRENT_CTX.get("menu_lang") == "ja" or CURRENT_CTX.get("trigger_lang") == "ja":
                    obj[k] = ja_fix_text(obj[k]) if "ja_fix_text" in globals() else obj[k]
                obj[k] = _bidi_close(obj[k])
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)

def load_catalog():
    try:
        return json.load(open(CATALOG, encoding="utf-8"))
    except Exception:
        return []

def detect_lang(cmd):
    if re.search(r"[ぁ-んァ-ヶー]", cmd):
        return "ja"
    if re.fullmatch(r"[A-Za-z0-9_]+", cmd):
        return "en"
    if any(ch in TW_DISTINCT for ch in cmd):
        return "zh-tw"
    return "zh"

def resolve(cmd):
    lang = detect_lang(cmd)
    for e in load_catalog():
        if cmd == e.get("cmd") or cmd in (e.get("aliases") or []):
            return e["cmd"], lang
        if e.get("ja") and cmd == e["ja"]:
            return e["cmd"], "ja"
        if e.get("en") and cmd.lower() == e["en"].lower():
            return e["cmd"], "en"
        if e.get("tw") and cmd == e["tw"]:
            return e["cmd"], ("zh-tw" if any(c in TW_DISTINCT for c in cmd) else "zh")
    return None, lang


_SLASH_EXTRA = ["大脑","大脑帮助","自动切换","上传Cookie","上传API","删除凭证","凭证状态","测大脑","专属功能","专属菜单","怼人设置","怼人目标","怼人形式","怼人冷却","怼人文案池","怼人文案","怼人开关","怼人关键词","夺舍","生成设置","音源设置",
                "显示模式","图片模式","巡检","巡查","群类型","群類型","推码","推碼",
                "推码频道","推碼頻道","群开关","群開關","原神","星铁","原神星铁",
                "星鐵","スターレイル","绝区零","絕區零","崩坏三","崩壞三","崩三",
                "米哈游","米哈遊","角色面板","角色总览","角色","突破材料","礼包码",
                "cdk","模拟抽卡","十连","打卡","体力","help","绑定","抽卡",
                "groupswitch","group-switch","grouptype","group-type","codepush",
                "code-push","codechannel","code-channel","wxlogin","wechat-login",
                "groupmigrate","group-migrate","genshin","starrail","mihoyo",
                "zzz","zenless","bh3","hi3","honkai3"]
def normalize_slash_cmd(cmd, arg):
    """斜杠后带空格归一(2026-12-27): / 唱歌、/ 唱歌 江南 同 /唱歌。"""
    nc = re.sub(r"^\s*/\s*", "", cmd or "")
    if " " in nc.strip() and not (arg or "").strip():
        nc, arg = nc.strip().split(None, 1)
    return nc.strip(), arg

def split_slash_attach(cmd, arg):
    """斜杠粘连参数中央兜底(2026-12-25): 桥侧已拆的不会到这里;
    任何入口传来 /面板123456789、/订阅列表、/Panel123 这类cURL,
    按已知指令名最长前缀拆, 英文别名大小写不敏感。精确命中不拆
    (/兑换码巡检 不拆成兑换码+巡检), 拆不出原样(不存在指令安静吞)。"""
    raw = (cmd or "").strip().lstrip("/").strip()  # / 唱歌 斜杠后带空格也认
    if not raw:
        return cmd, arg
    names = set(_SLASH_EXTRA)
    for e in load_catalog():
        if e.get("cmd"):
            names.add(e["cmd"])
        for a in e.get("aliases") or []:
            names.add(a)
        for k in ("ja", "en", "tw"):
            if e.get(k):
                names.add(e[k])
    if raw in names or resolve(raw)[0]:
        return cmd, arg
    low = raw.lower()
    for k in sorted(names, key=len, reverse=True):
        if len(raw) <= len(k):
            continue
        if raw.startswith(k) or (k.isascii() and low.startswith(k.lower())):
            rest = raw[len(k):]
            if rest[0].isdigit() or (len(rest) <= 40
                    and not re.search(r"[，。！？?、；：]", rest)):
                return k, (rest + " " + arg).strip() if arg else rest
    return cmd, arg

def run(script, sub, ctx, arg, timeout=30):
    try:
        out = subprocess.run(["python3", os.path.join(BASE, script), sub,
                              "--ctx", json.dumps(ctx, ensure_ascii=False),
                              "--arg", arg or ""],
                             capture_output=True, text=True, timeout=timeout)
        try:
            return json.loads(out.stdout.strip())
        except Exception:
            return json.loads(out.stdout.strip().split("\n")[-1])
    except Exception as e:
        return {"ok": False, "error": f"功能暂时没响应（{type(e).__name__}），稍后再试。"}

def _strip_text_suffix(arg):
    """图片菜单复制规则: 参数尾「文字/文本/text」强制文字版
    (/菜单 文字、/订阅 文字、/菜单 游戏 文字)。返回 (arg, 是否文字)。"""
    parts = (arg or "").strip().split()
    if parts and parts[-1].lower() in ("文字", "文本", "text"):
        return " ".join(parts[:-1]), True
    return arg, False


def menu_image_result(ctx, arg, text):
    """显示模式=图片时把菜单页渲染成图(2026-12-24覆盖子菜单)。

    主菜单(arg空)走胶囊版; 分类/子分类/搜索/AI助手等子菜单页按
    文本菜单真实内容渲染, 可见性/语言/权限与文本版一致。只发图
    不带额外文字(附文拉宽气泡); 渲染不了回 None 退回文本。
    """
    try:
        if ctx.get("force_text"):
            return None
        import image_mode as _im
        if _im.load_config().get("menu") != "image":
            return None
        if (arg or "").strip():
            if not text:
                return None
            r = run("image_mode.py", "render-menu-page", ctx, text,
                    timeout=30)
        else:
            r = run("image_mode.py", "render-menu", ctx, "", timeout=30)
        if r.get("image_path"):
            return {"ok": True, "image_path": r["image_path"], "text": "",
                    "text_fallback": text or ""}  # 图片发送失败时适配器退文字版, 不静默
    except Exception:
        pass
    return None

def page_image_result(ctx, result):
    """菜单类页面(专属功能/设置页/生图子菜单等)图片显示补全(2026-12-24)。

    显示模式=图片时按文本页真实内容渲染, 只发图不带额外文字;
    prompt_cmd/mode 等字段保留(追问状态不断); 渲染不了退回文本。
    改设置确认/带地址类结果由调用方决定不走这里, 免得没法复制。
    """
    try:
        if not isinstance(result, dict) or not result.get("ok") \
                or not result.get("text") or result.get("needs_ai") \
                or result.get("image_path"):
            return result
        # 短确认/报错一律文本(2026-12-24): 图片只留成页内容,
        # 一两行短句转图标题还会写成「菜单」, 直接文本。
        if ctx.get("force_text"):
            return result
        _txt = str(result["text"]).strip()
        if len(_txt) < 120 and _txt.count("\n") < 3:
            return result
        import image_mode as _im
        if _im.load_config().get("menu") != "image":
            return result
        r = run("image_mode.py", "render-menu-page", ctx,
                str(result["text"]), timeout=30)
        if r.get("image_path"):
            out = dict(result)
            out["image_path"] = r["image_path"]
            out["text_fallback"] = str(result["text"])
            out["text"] = ""
            return out
    except Exception:
        pass
    return result

def sing_image_result(ctx, result):
    """唱歌无参追问页跟随显示模式(2026-12-27锐锐定): 菜单图片
    模式出图片版(底部不加文字子命令提示, 这一页无复制需求),
    文字模式/渲染失败退文字; prompt_cmd 保留追问状态不断。"""
    try:
        if not isinstance(result, dict) or not result.get("ok") \
                or result.get("page") != "sing_usage" \
                or not result.get("text") or ctx.get("force_text"):
            return result
        import image_mode as _im
        if _im.load_config().get("menu") != "image":
            return result
        _ctx = dict(ctx, sing_lang=result.get("lang") or "zh")
        r = run("image_mode.py", "render-sing-usage", _ctx,
                str(result["text"]), timeout=30)
        if r.get("image_path"):
            out = dict(result)
            out["image_path"] = r["image_path"]
            out["text_fallback"] = str(result["text"])
            out["text"] = ""
            return out
    except Exception:
        pass
    return result

def run_args(script, args):
    try:
        out = subprocess.run(["python3", os.path.join(BASE, script)] + args,
                             capture_output=True, text=True, timeout=60)
        try:
            return json.loads(out.stdout.strip())
        except Exception:
            return json.loads(out.stdout.strip().split("\n")[-1])
    except Exception as e:
        return {"ok": False, "error": f"功能暂时没响应（{type(e).__name__}），稍后再试。"}

def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            state = json.load(open(STATE_PATH, encoding="utf-8"))
        except FileNotFoundError:
            state = {}
        except Exception:
            emit({"ok": False, "error": "状态文件损坏，已停下没敢覆盖，找主人处理。"})
        result = fn(state)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

def today():
    # 游戏日界凌晨4点(2026-12-18审计待定锐锐批准): 4点前算前一天
    from datetime import timedelta
    return (datetime.now(TZ) - timedelta(hours=4)).strftime("%Y-%m-%d")

# 禁言文案分层(2026-12-18锐锐定): 判定顺序 平台/协议支不支持 -> 机器人有没有权限 -> 目标是否免疫
MUTE_HINT_NO_PERM = {  # 平台支持但机器人没管理员/禁言权限
    "zh": "可惜我不是管理员，禁言不了，只能口头敲晕。",
    "zh-tw": "可惜我不是管理員，禁言不了，只能口頭敲暈。",
    "ja": "残念ながら私は管理者ではないので、実際にはミュートできません。口頭で気絶させるだけです。",
    "en": "Sadly I'm not an admin here, so I can't actually mute — verbal knockout only.",
}
MUTE_HINT_UNSUPPORTED = {  # 平台/协议不支持或未确认支持(如微信): 中性文案,不断言官方没功能,也不说不是管理员
    "zh": "这边禁言不了，只能口头敲晕。",
    "zh-tw": "這邊禁言不了，只能口頭敲暈。",
    "ja": "ここではミュートできないので、口頭で気絶させるだけです。",
    "en": "Muting isn't available here, so verbal knockout only.",
}

def mute_hint(ctx, lang):
    caps = ctx.get("caps") or {}
    if caps.get("mute_supported") is False or ctx.get("platform") in ("wechat", "wx", "weixin"):
        return MUTE_HINT_UNSUPPORTED.get(lang, MUTE_HINT_UNSUPPORTED["zh"])
    if caps.get("mute_perm") is False or caps.get("mute") is False:
        return MUTE_HINT_NO_PERM.get(lang, MUTE_HINT_NO_PERM["zh"])
    return ""

# 日文子指令别名(2026-12-18 日文菜单131条示例本地化): 按 cmd 映射首 token,
# 不做全局替换(開始在棋类=start/拆弹≠开始, 自由文本会被误伤)。
JA_ARG_MAP = {}
def _ja(cmds, mapping):
    for c in cmds.split():
        JA_ARG_MAP.setdefault(c, {}).update(mapping)
_ja("猜数字 24点 抢答 答题 扫雷 成语接龙 找茬 猜剪影 20问 人生重开 波长 荒诞法庭 微型搜证 谁是卧底 阿瓦隆 UNO 记忆翻牌 飞行棋 狼人杀 你说我猜 你画我猜 猜歌 烟花 双人代号 拆弹 心灵感应 视觉小说",
    {"開始": "开局", "終了": "结束", "状態": "状态", "ヒント": "提示", "ランキング": "排行", "参加": "加入", "退出": "退出"})
_ja("汉兜 收集 监狱 彩票 结婚 狩猎 填空梗王 语音房 绑定账号 AFK 确认回执 群风格",
    {"状態": "状态", "リスト": "列表", "開始": "开局", "終了": "结束"})
_ja("市场 决斗 红包 商店 集章 订阅 房产 身份组 日程 关键词提醒 投票 测验 地雷 暗号胶囊 默契盲答 贴纸包 小众",
    {"リスト": "列表", "状態": "状态", "追加": "加", "削除": "删", "作成": "创建"})
_ja("报名 抽奖 预测 集结", {"作成": "创建", "参加": "参加", "リスト": "列表", "終了": "结束", "キャンセル": "取消"})
_ja("五子棋 黑白棋 四子棋 井字棋 围棋 国际象棋", {"対局": "约局", "リスト": "列表"})
_ja("耳语 投稿箱", {"説明": "说明", "状態": "状态"})
_ja("欢迎", {"プレビュー": "预览", "状態": "状态", "オン": "开", "オフ": "关", "テンプレート": "模板"})
_ja("群周报", {"プレビュー": "预览", "状態": "状态", "オン": "开", "オフ": "关"})
_ja("群管 敏感词 刷屏监控 入群审核 全员禁言 踢人",
    {"オン": "开", "オフ": "关", "状態": "状态", "リスト": "列表",
     "追加": "加", "削除": "删", "閾値": "阈值", "処置": "处置",
     "注意": "提醒", "承認": "通过", "却下": "拒绝", "審査待ち": "待审核"})
_ja("钓鱼 动物园", {"図鑑": "图鉴", "状態": "状态", "リスト": "列表"})
_ja("计数接龙 表情宾果 联谊房 MiniApp 高分榜 雇佣战队",
    {"オン": "开", "オフ": "关", "状態": "状态", "リスト": "列表",
     "目標": "目标", "救済": "救场", "再開": "重开", "送信": "说",
     "記録": "记录", "出品": "上架", "取下げ": "下架", "取り下げ": "下架",
     "雇う": "雇佣", "自分": "我的", "キャンバス": "画布",
     "バッグ": "背包", "マップ": "地图"})
_ja("猜拳", {"グー": "石头", "チョキ": "剪刀", "パー": "布"})
_ja("押大小", {"大": "大", "小": "小"})
_ja("检定", {"筋力": "力量", "敏捷": "敏捷", "知力": "智力", "魅力": "魅力", "幸運": "幸运"})
_ja("漂流瓶", {"投げる": "扔", "拾う": "捞", "リスト": "列表"})
_ja("学我", {"オン": "开", "オフ": "关", "状態": "状态"})
_ja("抢劫", {"免戦": "免战", "状態": "状态", "リスト": "列表"})
_ja("转账", {"キャンセル": "取消", "確認": "确认"})
_ja("真心话大冒险", {"真実": "真心话", "挑戦": "大冒险"})
# 答题/成语接龙/真心话大冒险/荒诞法庭/微型搜证/市场/确认回执 日文子指令(2026-12-18 全译)
_ja("成语接龙", {"降参": "认输"})
_ja("真心话大冒险", {"引き直す": "换一题"})
_ja("荒诞法庭", {"証拠確認": "查证", "証拠": "查证", "調査": "查证", "判決": "宣判", "宣告": "宣判"})
_ja("微型搜证", {"捜索": "搜", "探す": "搜", "調べる": "搜", "尋問": "盘问", "質問": "盘问", "指名": "指认", "告発": "指认"})
_ja("市场", {"出品": "挂单", "オークション": "拍卖", "購入": "买", "入札": "竞价", "精算": "结算", "キャンセル": "取消", "ヘルプ": "帮助"})
_ja("确认回执", {"確認": "确认", "出席": "确认", "欠席": "请假", "リマインド": "提醒", "催促": "提醒"})
_ja("petpet", {"なでなで": "摸头", "すりすり": "贴贴"})
_ja("Steam状态", {"連携": "绑定", "状態": "状态", "解除": "解绑"})
_ja("报刀", {"予約": "预约", "リスト": "列表", "キャンセル": "取消"})
_ja("关注提醒 活动日历", {"追加": "加", "リスト": "列表", "削除": "删"})
_ja("团本", {"開始": "开团", "募集": "开团", "参加": "报名", "状態": "状态", "終了": "结束", "ゲーム開始": "开始"})
_ja("阿瓦隆 烟花 UNO 双人代号 谁是卧底 心灵感应 狼人杀", {"ゲーム開始": "开始"})
_ja("狼人杀", {"バランス": "平衡", "カオス": "混沌"})
_ja("收藏清单", {"未所持": "缺失", "リスト": "列表"})
_ja("周常看板", {"自分": "我的", "リスト": "列表"})
_ja("提案审批", {"申請": "申请", "リスト": "列表"})
_ja("每日一问", {"質問": "提问", "回答": "回答", "リスト": "列表"})
_ja("秘密搭子", {"参加": "加入", "状態": "状态", "終了": "结束"})
_ja("舞台", {"開演": "开场", "挙手": "举手", "終了": "结束"})
_ja("习惯打卡", {"おはよう": "早安", "おやすみ": "晚安", "状態": "状态"})
_ja("稀有目标", {"購読": "订阅", "解除": "退订", "状態": "状态", "リスト": "列表"})
_ja("攒抽", {"原神": "原神", "スターレイル": "星铁"})
# 专名/关键词归一(cURL替换, 仅限这些指令)
JA_ARG_REPLACE = {
    "攻略": {"フリーナ": "芙宁娜"}, "材料": {"フリーナ": "芙宁娜"},
    "图片": {"フリーナ": "芙宁娜"}, "Pixiv": {"フリーナ": "芙宁娜"},
    "召唤": {"フリーナ": "芙宁娜"},
    "关注提醒": {"フリーナ復刻": "芙宁娜复刻", "フリーナ": "芙宁娜", "復刻": "复刻"},
    "敌人": {"無相の雷": "无相之雷"}, "反制配队": {"無相の雷": "无相之雷"},
    "天气": {"東京": "东京", "大阪": "大阪", "京都": "京都"},
    "环境增益": {"深境螺旋": "深渊", "深淵": "深渊"},
    "收藏清单": {"レシピ": "食谱"},
    "刷取规划": {"天賦本・青": "天赋书蓝", "モラ": "摩拉"},
    "截图识别": {"会心率": "暴击率", "会心ダメージ": "暴击伤害",
                "元素チャージ効率": "元素充能效率", "元素熟知": "元素精通",
                "攻撃力": "攻击力", "防御力": "防御力",
                "撃破特効": "击破特效", "効果命中": "效果命中",
                "ダメージ": "伤害"},
    "配装反搜": {"元素チャージ効率": "充能", "会心率": "暴击率", "会心ダメージ": "暴击伤害",
                "花": "花", "羽": "羽", "砂": "沙", "杯": "杯", "冠": "冠"},
    "麻将": {"飜": "番", "翻": "番"},
    "报名": {"熊罠": "熊坑", "ドライバー": "车头", "アタッカー": "输出"},
    "集结": {"熊罠": "熊坑"},
    "活動日历": {"熊罠": "熊坑"},
    "活动日历": {"熊罠": "熊坑"},
    "报刀": {"一王": "一王"},
    "攒抽": {"スターレイル": "星铁", "星玉": "星琼",
            "紡がれた運命": "纠缠之缘", "星軌専用チケット": "专票",
            "確定天井": "保底大", "通常天井": "保底小", "天井": "保底",
            "所持": "现有", "月パスあり": "月卡有", "月パスなし": "月卡无",
            "月パス": "月卡", "目標": "目标", "日": "天"},
    "抽奖": {"コイン": "金币"},
    "提醒": {"明日の夜8時に": "明晚八点打", "明日": "明天", "時に": "点打", "熊罠": "熊坑"},
    "AA分账": {"支払い": "付", "参加": "参与"},
    "拍一拍": {"鋭にゃん": "锐喵"},
}
def ja_normalize_arg(cmd, arg):
    if not arg:
        return arg
    # 攻略/材料/敌人/刷取规划: 日文专名 -> 本地数据集中文 key(长名优先)
    if cmd in ("攻略", "材料"):
        arg = re.sub(r"^(?:崩壊[:：]?)?スターレイル[\s　]+", "星铁 ", arg)
        arg = re.sub(r"^(?:ゼンレスゾーンゼロ|ゼンゼロ)[\s　]+", "绝区零 ", arg)
        arg = re.sub(r"^崩壊3rd[\s　]+", "崩坏三 ", arg)
        arg = _jac.normalize_char_arg(arg)
    elif cmd == "敌人":
        for ja in sorted(_jac.ENEMY_JA_REVERSE, key=len, reverse=True):
            arg = arg.replace(ja, _jac.ENEMY_JA_REVERSE[ja])
        arg = arg.replace("溶鉱炉", "熔炉")
    elif cmd == "刷取规划":
        for ja in sorted(_jac.FARM_MAT_JA_INPUT, key=len, reverse=True):
            arg = arg.replace(ja, _jac.FARM_MAT_JA_INPUT[ja])
    for k, v in (JA_ARG_REPLACE.get(cmd) or {}).items():
        if k != v:
            arg = arg.replace(k, v)
    mapping = JA_ARG_MAP.get(cmd)
    if mapping:
        head, sep, rest = arg.partition(" ")
        if head in mapping:
            arg = mapping[head] + (sep + rest if sep else "")
        # 狼人杀第二 token(平衡/混沌)等: 全 token 映射
        if cmd in ("狼人杀", "抢劫"):
            arg = " ".join(mapping.get(t, t) for t in arg.split(" "))
    return arg

# 日文回复常见文案替换(2026-12-18): 模块模板多为中文, 先覆盖示例路径的固定文案;
# 攻略数据/题库/游戏内容本身仍中文, 不假装全译。
JA_TEXT_FIX = [
    ("是预留功能，当前协议未启用，还不能用。发 /菜单 看能用的。",
     "は予約機能で、現在のプロトコルでは未有効のため使えません。/メニュー で使える機能を見てください。"),
    ("芙宁娜图片来啦", "フリーナの画像です"),
    ("（降级：Pixiv凭证未配，回退本地图库）给你一张「芙宁娜」的图，图库已做全年龄净化。",
     "（Pixivの認証情報が未設定のため、ローカル画像庫から）フリーナの画像です。全年齢向けに選別済みです。"),
    ("用法：/Steam状态 绑定 <17位SteamID64>（自愿绑定，只存ID不存密码；个人资料设为公开才能查状态）",
     "使い方：/Steamステータス 連携 <17桁のSteamID64>（任意連携、IDのみ保存しパスワードは保存しません。プロフィール公開が必要です）"),
    ("没有待确认的转账。", "確認待ちの送金はありません。"),
    ("现在没有未抢完的红包。", "現在、受け取れる紅包はありません。"),
    ("现在没有待应战的决斗，/决斗 @群友 100 来一场。",
     "現在、対戦待ちの決闘はありません。/決闘 @メンバー 100 で始められます。"),
    ("本群还没有日程。", "このグループにはまだスケジュールがありません。"),
    ("你没在AFK。", "離席中ではありません。"),
    ("本群没有进行中的投票。", "このグループで進行中の投票はありません。"),
    ("本群没有进行中的测验。", "このグループで進行中の小テストはありません。"),
    ("本群没有地雷。", "このグループに地雷はありません。"),
    ("你没有暗号胶囊。", "暗号カプセルはありません。"),
    ("本群没有默契盲答。", "このグループに以心伝心はありません。"),
    ("还没出发。", "まだ出発していません。"),
    ("不在监狱里，自由身。", "刑務所にはいません。自由の身です。"),
    ("你还没结婚，", "まだ結婚していません。"),
    ("还没有集章活动，", "まだスタンプイベントはありません。"),
    ("在售： 暂无挂单，", "出品中：現在出品はありません。"),
    ("你的免战状态：关。", "免戦状態：オフ。"),
    ("漂流瓶扔进海里啦，愿有缘人捞到它", "ボトルメールを海に流しました。誰かに届きますように"),
    ("已收进建议箱，群友可 /建议 投票", "提案箱に入れました。/提案 投票"),
    ("支持", "で支持できます"),
    ("抽奖开始：", "抽選開始："),
    ("报名：/参加抽奖（只回人数，不刷屏）；开奖由发起人 /开奖",
     "参加：/抽選 参加（人数だけ返します）。抽選は主催者が /抽選 開票"),
    ("本群群风格：关（整群生效、按群隔离）。调：/群风格 开|关|轻微|明显",
     "このグループのスタイル：オフ（グループ全体・グループ別）。変更：/グループスタイル オン|オフ|弱め|強め"),
    ("没开学我，不能模仿人家。得本人先 /学我 开 授权才行。",
     "は真似を許可していないので真似できません。本人が先に /私を真似て オン で許可する必要があります。"),
    ("你还没设关键词。", "まだキーワードを設定していません。"),
    ("已关注「芙宁娜复刻」，有变化时提醒。",
     "「フリーナ復刻」をフォローしました。変化があれば通知します。"),
    ("已加活动「熊坑」", "イベント「熊罠」を追加しました"),
    ("开始前30分钟提醒（推送走订阅队列接线）。", "開始30分前に通知します。"),
    ("在售： 暂无挂单，/市场 挂单 <角色> <价格> 来卖卡",
     "出品中：現在出品はありません。/マーケット 出品 <キャラ> <価格> で出品できます"),
    ("余额不足：你有", "残高不足：所持"),
    ("金币，需要", "コイン、必要"),
    ("。先签到或打工攒一点吧。", "コイン。サインインやバイトで貯めてください。"),
    ("记下了", "記録しました"),
    ("到点私聊提醒你。/提醒 列表 查看。", "時間になったらDMで通知します。/リマインダー リスト で確認できます。"),
    ("确认回执（", "出欠確認（"),
    ("已确认） 已报名的人发 /确认回执 确认 到场；来不了发 /确认回执 请假（自动递补候补）。",
     "確認済み）申込者は /出欠確認 確認 で出席、来られない場合は /出欠確認 欠席（自動で繰り上げ）。"),
    ("临时语音房（Discord）：大厅频道 未设置", "一時ボイスルーム（Discord）：ロビーチャンネル未設定"),
    ("当前临时房", "現在の一時ルーム"),
    ("间。", "室。"),
    ("日麻算点：", "麻雀の点数計算："),
    ("闲家荣和", "子のロン"),
    ("没写庄家/自摸默认闲家荣和；国标番种算法不同，这个是日麻的",
     "親/ツモ指定なしは子のロン扱い。これは日本麻雀の計算です"),
    ("摸摸头", "なでなで"),
    ("（没拿到头像，用昵称字图做的）可选：", "（アイコンが取れなかったので名前の文字画像で作りました）選択肢："),
    ("你在本群的公开发言样本只有", "このグループでの公開発言サンプルは"),
    ("条（要 ≥20 条），样本太少学不像，先不开。多在群里聊聊再来开。",
     "件（20件以上必要）。サンプルが少なすぎて似せられないので、まだ有効化しません。もっと話してからどうぞ。"),
    ("随机刷新：关（默认关，主人/管理员 /收集 开）；当前没有待抓的刷新。",
     "ランダム出現：オフ（デフォルトオフ、管理者が /コレクション オン）。現在捕まえられる出現はありません。"),
    ("你的图鉴", "あなたの図鑑"),
    ("种，共", "種、合計"),
    ("张；今日 roll", "枚。本日のロール"),
    ("次。", "回。"),
    ("商店（装饰/娱乐，不卖管理权）：", "ショップ（装飾/娯楽用、管理権限は売りません）："),
    ("金币 — 装饰称号", "コイン — 装飾称号"),
    ("彩票第", "宝くじ第"),
    ("期：奖池", "回：賞金プール"),
    ("金币，已售", "コイン、販売済み"),
    ("注，", "口、"),
    ("开奖。 你的票：无，/彩票 买 机选 来一注",
     "抽選。あなたの券：なし。/宝くじ 購入 自動 で1口どうぞ"),
    ("填空梗王（清洁版）：", "穴埋め大喜利（クリーン版）："),
    ("贴纸包（Telegram 整包安装）：", "スタンプパック（Telegram一括インストール）："),
    ("尚未上架（桥在 TG 建包后填链接，我不编假链接）",
     "未公開（TGでパック作成後にリンクを入れます。偽リンクは作りません）"),
    ("点开局！题目：", "点ゲーム開始！問題："),
    ("用 + - * / 和括号凑出 24，每个数正好用一次。",
     "+ - * / と括弧で24を作ってください。各数字は1回だけ使えます。"),
    ("抢答，答对奖励", "で回答、正解で"),
    ("金币！", "コイン！"),
    ("找茬开局！左右两图有", "間違い探し開始！左右の絵に"),
    ("处不同，找到一处就报坐标，比如 /找茬 B2。每处20分，10分钟内找完。",
     "か所の違いがあります。見つけたら座標を報告してください（例：/間違い探し B2）。1か所20点、10分以内に全部見つけてください。"),
    ("猜剪影开局", "シルエット当て開始"),
    ("图里是哪个角色？", "絵のキャラは誰でしょう？"),
    ("猜 <角色名>（别名也认），5分钟内猜中。猜错5次自动给提示。",
     "推測 <キャラ名>（別名も可）、5分以内に当ててください。5回間違えるとヒントが出ます。"),
    ("20问开局！我想好了一样东西（答案已冻结，不会偷改），你们最多问20个是非问题，我只答「是/否/无关」。",
     "20の質問開始！あるものを思い浮かべました（答えは固定済み）。はい/いいえで答えられる質問を最大20回どうぞ。「はい/いいえ/関係ない」で答えます。"),
]
def ja_fix_text(text):
    if not isinstance(text, str):
        return text
    for zh, ja in JA_TEXT_FIX:
        text = text.replace(zh, ja)
    return text

ROUTES = {
    "猜拳": ("batch1_games.py", "guess_fist", ""),
    "猜数字": ("batch1_games.py", "guess_num", ""),
    "押大小": ("batch1_games.py", "dice_bet", ""),
    "掷骰子": ("batch1_games.py", "dice", ""),
    "检定": ("batch1_games.py", "dice", "coc "),
    "24点": ("batch1_games.py", "point24", ""),
    "汉兜": ("batch1_games.py", "handou", ""),
    "抢答": ("batch1_games.py", "quiz", ""),
    "答题": ("batch1_games.py", "quiz", ""),
    "二选一": ("batch1_games.py", "either", ""),
    "我的呆毛": ("batch1_games.py", "ahoge", ""),
    "比划": ("batch1_games.py", "ahoge", "比划 "),
    "呆毛比拼": ("batch1_games.py", "ahoge", "比划 "),
    "拔呆毛": ("batch1_games.py", "ahoge", "拔 "),
    "粘回去": ("batch1_games.py", "ahoge", "粘回去"),
    "呆毛排行": ("batch1_games.py", "ahoge", "排行 "),
    "护理液": ("batch1_games.py", "ahoge", "护理液"),
    "摸呆毛": ("batch1_games.py", "ahoge", "摸 "),
    "梳理": ("batch1_games.py", "ahoge", "梳理"),
    "修剪": ("batch1_games.py", "ahoge", "修剪 "),
    "定型": ("batch1_games.py", "ahoge", "定型"),
    "笑话": ("batch1_fun.py", "joke", "笑话"),
    "毒鸡汤": ("batch1_fun.py", "joke", "毒鸡汤"),
    "彩虹屁": ("batch1_fun.py", "joke", "彩虹屁"),
    "人品": ("batch1_fun.py", "renpin", ""),
    "抽签": ("batch1_fun.py", "renpin", ""),
    "藏头诗": ("batch1_fun.py", "cangtou", ""),
    "二维码": ("batch1_fun.py", "qrcode", ""),
    "摸鱼": ("batch1_fun.py", "moyu", ""),
    "切噜语": ("batch1_fun.py", "qieluyu", ""),
    "漂流瓶": ("batch1_fun.py", "bottle", ""),
    "作诗": ("batch1_fun.py", "poem", ""),
    "任务": ("batch1_act.py", "tasks_list", ""),
    "成就": ("batch1_act.py", "achievements", ""),
    "敌人": ("batch1_act.py", "enemy", ""),
    "攒抽": ("batch1_act.py", "pullplan", ""),
    "搜图": ("batch1_ext.py", "sauce", ""),
    "搜番": ("batch1_ext.py", "sauce", ""),
    "B站解析": ("batch1_ext.py", "bili", ""),
}
BATCH2_ROUTES = {
 **{c:("batch2_core.py",sub,"") for c,sub in {
  "冒险者":"adventurer","每日":"daily_status","行动力":"ap","委托":"quests","训练":"training",
  "转职":"job","晋升":"promotion","装备":"equipment","制作":"crafting","转生":"prestige",
  "魔王":"demon","使魔":"familiar","菜园":"garden"}.items()},
 **{c:("batch2_econ.py",sub,"") for c,sub in {
  "收集":"collect","市场":"market","决斗":"duel","抢劫":"rob","监狱":"jail","红包":"redpacket",
  "转账":"transfer","商店":"shop","库存":"inventory","彩票":"lottery","钓鱼":"fishing",
  "结婚":"marry","好感":"affection","集章":"stamps"}.items()},
 **{c:("batch2_games.py",sub,"") for c,sub in {
  "扫雷":"minesweeper","成语接龙":"idiom_chain","找茬":"spot_diff","真心话大冒险":"truth_dare",
  "猜剪影":"silhouette","20问":"twenty_q","人生重开":"life_restart","波长":"wavelength",
  "荒诞法庭":"court","微型搜证":"evidence","麻将":"mahjong","谁是卧底":"undercover",
  "阿瓦隆":"avalon","UNO":"uno"}.items()},
 **{c:("batch2_fun.py",sub,"") for c,sub in {
  "petpet":"petpet","草图":"grass","词云":"wordcloud","发言榜":"speaker_rank","拍一拍":"pat"}.items()},
 "订阅":("batch2_sub.py","subs",""),"B站订阅":("batch2_sub.py","subs","可加 "),"GitHub订阅":("batch2_sub.py","subs","可加 "),"Steam状态":("batch2_sub.py","steam",""),"Pixiv":("batch2_sub.py","pixiv",""),
 **{c:("batch2_tools.py",sub,"") for c,sub in {
  "报刀":"baodao","刷取规划":"farm","截图识别":"shot","关注提醒":"watch",
  "随机挑战":"challenge","好感计算":"affection","活动日历":"calendar"}.items()},
}
ROUTES.update(BATCH2_ROUTES)

BATCH3_ROUTES = {
 **{c:("batch3_board.py",sub,"") for c,sub in {
  "五子棋":"gomoku","黑白棋":"reversi","四子棋":"connect4","井字棋":"tictactoe","记忆翻牌":"memory",
  "围棋":"go","国际象棋":"chess","飞行棋":"ludo","狼人杀":"werewolf"}.items()},
 **{c:("batch3_party.py",sub,"") for c,sub in {
  "你说我猜":"say_guess","你画我猜":"draw_guess","猜歌":"song_guess","烟花":"hanabi","双人代号":"codename",
  "拆弹":"bomb","心灵感应":"telepathy","视觉小说":"vn","团本":"raid","动物园":"zoo","狩猎":"hunt"}.items()},
 **{c:("batch3_econ.py",sub,"") for c,sub in {
  "房产":"house","等级":"level","库存手册":"handbook","身份组":"tags","绑定账号":"bind","提醒":"remind",
  "日程":"schedule","AFK":"afk","关键词提醒":"keywords","投票":"vote","测验":"quiz","动画骰子":"dice",
  "锐喵在干嘛":"mood","地雷":"mine","暗号胶囊":"capsule","默契盲答":"blind"}.items()},
 **{c:("batch3_tools.py",sub,"") for c,sub in {
  "反制配队":"counter","配装反搜":"gear","收藏清单":"collection","环境增益":"env","集结":"rally",
  "寒霜计算":"wos","周常看板":"weekly","小众":"niche","提案审批":"proposal","每日一问":"ama",
  "秘密搭子":"buddy","舞台":"stage","AA分账":"aa","习惯打卡":"checkin"}.items()},
 **{c:("batch3_platform.py",sub,"") for c,sub in {
  "召唤":"inline","填空梗王":"meme_king","耳语":"whisper","投稿箱":"anonbox","语音房":"voice_room",
  "贴纸包":"sticker_pack","变通订阅":"extra_subs"}.items()},
 "戳一戳":("batch3_platform.py","reserved","poke "),
 "音乐卡":("batch3_platform.py","reserved","music_card "),
 "合并转发":("batch3_platform.py","reserved","merge_forward "),
 "私聊发牌":("batch3_platform.py","reserved","dm_deal "),
 "改名片":("batch3_platform.py","reserved","group_card "),
 "语音条":("batch3_platform.py","reserved","voice_msg "),
}
ROUTES.update(BATCH3_ROUTES)

BATCH4_ROUTES = {c: ("batch4_revive.py", sub, "") for c, sub in {
  "欢迎": "welcome", "群周报": "weekly", "确认回执": "rsvp", "稀有目标": "rare"}.items()}
ROUTES.update(BATCH4_ROUTES)

# 群管(2026-12-18锐锐定: 默认关按群开; 踢人单独开关默认关, 双开才踢)
GROUP_ADMIN_ROUTES = {c: ("group_admin.py", sub, "") for c, sub in {
  "群管": "overview", "禁言": "mute", "解禁": "unmute", "敏感词": "sensitive",
  "刷屏监控": "spam", "入群审核": "join", "全员禁言": "muteall",
  "踢人": "kick"}.items()}
ROUTES.update(GROUP_ADMIN_ROUTES)

# 看氛围6项(2026-12-18锐锐定: 能默认关就复刻, 按群开启)
BATCH5_ROUTES = {c: ("batch5_atmosphere.py", sub, "") for c, sub in {
  "计数接龙": "count", "表情宾果": "bingo", "联谊房": "relay",
  "MiniApp": "miniapp", "高分榜": "score", "雇佣战队": "merc"}.items()}
ROUTES.update(BATCH5_ROUTES)

FAMILIES = {
    "语录": ("batch1_fun.py", {"存": "quote_add", "添加": "quote_add", "随机": "quote_random", "抽": "quote_random", "查": "quote_by", "删": "quote_del", "删除": "quote_del", "列表": "quote_list", "": "quote_random"}),
    "精华": ("batch1_fun.py", {"上墙": "essence_add", "存": "essence_add", "投票": "essence_vote", "列表": "essence_list", "": "essence_list"}),
    "建议": ("batch1_fun.py", {"提": "suggest_add", "列表": "suggest_list", "投票": "suggest_vote", "关闭": "suggest_close", "": "suggest_list"}),
    "生日": ("batch1_fun.py", {"登记": "birthday_set", "设置": "birthday_set", "列表": "birthday_list", "今天": "birthday_today", "": "birthday_list"}),
    "报名": ("batch1_act.py", {"创建": "signup_create", "开": "signup_create", "加入": "signup_join", "报": "signup_join", "退出": "signup_leave", "列表": "signup_list", "关闭": "signup_close", "": "signup_list"}),
    "抽奖": ("batch1_act.py", {"创建": "giveaway_create", "开": "giveaway_create", "参加": "giveaway_join", "报名": "giveaway_join", "开奖": "giveaway_draw", "重抽": "giveaway_reroll", "列表": "giveaway_list", "": "giveaway_list"}),
    "感谢": ("batch1_act.py", {"送": "thanks_give", "列表": "thanks_list", "": "thanks_list"}),
    "预测": ("batch1_act.py", {"创建": "predict_create", "开": "predict_create", "押": "predict_bet", "下注": "predict_bet", "锁盘": "predict_close", "结算": "predict_settle", "退款": "predict_refund", "列表": "predict_list", "": "predict_list"}),
    "词条": ("batch1_foundation.py", {"列表": "lexicon_list", "加": "lexicon_add", "添加": "lexicon_add", "候选": "lexicon_candidates", "批准": "lexicon_approve", "驳回": "lexicon_reject", "删": "lexicon_del", "提取": "lexicon_extract", "": "lexicon_list"}),
    "学我": ("batch1_foundation.py", {"开": "style_on", "开启": "style_on", "关": "style_off", "关闭": "style_off", "状态": "style_status", "": "style_status"}),
    "群风格": ("batch1_foundation.py", {"": "group_style"}),
}

def family_dispatch(cmd, ctx, arg):
    script, submap = FAMILIES[cmd]
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    if cmd == "感谢" and head not in submap:
        return run(script, "thanks_give", ctx, arg)
    if cmd == "建议" and head not in submap and head:
        return run(script, "suggest_add", ctx, arg)
    if cmd == "生日" and re.fullmatch(r"\d{1,2}[-/]\d{1,2}", head or ""):
        return run(script, "birthday_set", ctx, head)
    if cmd == "报名" and head not in submap and head:
        return run(script, "signup_join", ctx, arg)
    sub = submap.get(head)
    if sub is None:
        return {"ok": True, "text": f"「/{cmd}」用法：/{cmd} " + "/".join(k for k in submap if k) + " …"}
    return run(script, sub, ctx, rest if head else arg)

def cmd_chosen(ctx, lang):
    if ctx.get("group_kind") == "c2c":
        return {"ok": True, "text": "天选之人是群里玩的，去群里抽吧。"}
    pool = [p for p in (ctx.get("prev_speakers") or [])
            if p.get("uid") != ctx.get("uid") and not p.get("bot") and not p.get("owner")]
    if not pool:
        return {"ok": True, "text": "最近没人说话，抽不到天选之人，先聊起来再抽。"}
    gk, uid = ctx.get("group_key", ""), ctx.get("uid", "")
    def work(state):
        day = state.setdefault("chosen", {}).setdefault(today(), {})
        mine = day.get(f"{gk}:{uid}", 0)
        if not ctx.get("rule_break") and mine >= 3:
            return {"ok": True, "text": "你今天已经抽过3次天选之人了，明天再来。"}
        if not ctx.get("rule_break") and day.get(f"{gk}:total", 0) >= 10:
            return {"ok": True, "text": "这个群今天天选之人抽满了，明天再来。"}
        target = random.choice(pool)
        secs = random.randint(5, 30)
        day[f"{gk}:{uid}"] = mine + 1
        day[f"{gk}:total"] = day.get(f"{gk}:total", 0) + 1
        state.setdefault("ransom", {})[f"{gk}:{target['uid']}"] = {
            "until": time.time() + secs, "name": target.get("name"),
            "raw_id": target.get("raw_id")}
        hint = mute_hint(ctx, lang)
        return {"ok": True,
                "text": f"🎯 天选之人是 {target.get('name','群友')}！{'本来要' if hint else ''}禁言{secs}秒，不想等可以 /赎身 花100金币提前出来。" + hint,
                "action": {"type": "mute", "target_raw_id": target.get("raw_id"),
                           "target_uid": target["uid"],
                           "target_name": target.get("name"), "secs": secs}}
    return with_state(work)

def cmd_self_mute(ctx, arg, lang):
    if ctx.get("group_kind") == "c2c":
        return {"ok": True, "text": "自闭是群里玩的，私聊不用自闭。"}
    m = re.search(r"(\d+)\s*(秒|分钟|分)?", arg or "")
    secs = 60
    if m:
        n = int(m.group(1))
        secs = n if m.group(2) == "秒" else n * 60
    secs = max(10, min(secs, 1800))
    def reg(state):
        state.setdefault("ransom", {})[f"{ctx.get('group_key','')}:{ctx.get('uid','')}"] = {
            "until": time.time() + secs, "name": ctx.get("name"),
            "raw_id": ctx.get("raw_id")}
    with_state(reg)
    hint = mute_hint(ctx, lang)
    return {"ok": True,
            "text": f"🫥 {ctx.get('name','群友')} {'本来要' if hint else ''}自闭{secs//60}分{secs%60}秒，想提前出来 /赎身 花100金币。" + hint,
            "action": {"type": "mute", "target_raw_id": ctx.get("raw_id"),
                       "target_uid": ctx.get("uid"),
                       "target_name": ctx.get("name"), "secs": secs}}

def cmd_ransom(ctx, lang):
    gk, uid = ctx.get("group_key", ""), ctx.get("uid", "")
    def work(state):
        rec = (state.get("ransom") or {}).get(f"{gk}:{uid}")
        if not rec or (rec.get("until") or 0) <= time.time():
            (state.get("ransom") or {}).pop(f"{gk}:{uid}", None)
            return {"ok": True, "text": "你现在没被禁言，不用赎身，没扣钱。"}
        r = run_args("economy.py", ["adjust", "--name", ctx.get("name", "群友"),
                                    "--uid", uid, "--delta", "-100"] +
                     (["--allow-negative"] if ctx.get("rule_break") else []))
        if not r.get("ok"):
            return {"ok": True, "text": r.get("error", "金币不够赎身（要100）。")}
        (state.get("ransom") or {}).pop(f"{gk}:{uid}", None)
        return {"ok": True,
                "text": f"💸 {ctx.get('name','群友')} 花100金币赎身成功，出来了！",
                "action": {"type": "unmute", "target_raw_id": ctx.get("raw_id"),
                           "target_uid": uid, "target_name": ctx.get("name"), "secs": 0}}
    return with_state(work)

BEHAVIOR_BY_CMD = {
    "签到": "签到", "打工": "打工",
    **{c: "玩游戏" for c in ["天选之人", "我要自闭", "猜拳", "猜数字", "押大小",
        "掷骰子", "检定", "24点", "汉兜", "抢答", "答题", "二选一", "比划",
        "呆毛比拼", "拔呆毛", "摸呆毛", "抽闷砖", "敲闷砖", "送闷砖", "偷闷砖", "抢闷砖", "合成闷砖", "埋闷砖", "轮盘", "21点", "塔罗", "海龟汤", "抽卡","扫雷","成语接龙","找茬","猜剪影","20问","人生重开","波长","委托","钓鱼","决斗","五子棋","围棋","国际象棋","狼人杀","团本","猜歌","视觉小说"]},
}

def finish(result, cmd, ctx, arg=""):
    """Report pre-existing/game behavior to tasks/achievements, then emit."""
    behavior = BEHAVIOR_BY_CMD.get(cmd)
    if behavior and isinstance(result, dict) and result.get("ok") and result.get("text"):
        text = str(result["text"])
        skip = result.get("already_signed") or any(x in text for x in
            ["已经签到", "已经打工", "押多少", "余额不足", "冷却", "太快", "上限", "用法：",
             "歇会儿", "玩满", "领满", "没响应", "查不到", "没有找到", "怎么玩", "明天再来"])
        if cmd == "委托" and (not arg or arg.split()[0] in ("列表", "状态", "查看")):
            skip = True  # 看委托列表不算完成委托
        if cmd == "打工" and not result.get("income"):
            skip = True  # 冷却/打满不算打工行为
        if cmd in ("天选之人", "我要自闭") and not result.get("action"):
            skip = True
        if not skip:
            r = run("batch1_act.py", "tasks_report", ctx, behavior)
            notes = [ln for ln in str(r.get("text") or "").splitlines()
                     if ln and not ln.startswith("已记录")]
            if ctx.get("menu_lang") == "ja":
                _titles = {"每日签到": "デイリーサインイン", "打工一次": "バイト1回",
                           "玩一次游戏/活动（预测·抽奖·报名·小游戏）": "ゲーム/イベントを1回遊ぶ",
                           "送出一条小鱼干感谢": "感謝を1回送る",
                           "查一次敌人/材料/攒抽规划": "敵/素材/計画を1回調べる"}
                def _ja_note(ln):
                    for zh, jp in _titles.items():
                        ln = ln.replace(zh, jp)
                    ln = ln.replace("每日任务", "デイリー任務").replace("完成，+", "完了、+")
                    ln = ln.replace("今日任务全清，额外+", "今日の任務全クリア、追加+")
                    ln = ln.replace("解锁成就", "実績解除").replace("金币", "コイン")
                    ln = ln.replace("已完成但コイン发放失败", "完了したがコイン付与失敗")
                    ln = ln.replace("已达成但コイン发放失败", "達成したがコイン付与失敗")
                    ln = ln.replace("稍后再查任务可重试", "後で任務を確認すれば再試行できます")
                    ln = ln.replace("稍后重试", "後で再試行してください")
                    return ln
                notes = [_ja_note(ln) for ln in notes]
            if notes:
                result = dict(result)
                result["text"] = text + "\n" + "\n".join(notes)
    emit(result)


# 米哈游四款(2026-12-24 绝区零/崩坏三齐平): 抽卡模拟/期望四款共用
# gacha.py --game; 菜单分类显示名改「米哈游」(内部key/别名仍原神/星铁,
# foundation/image_mode 的标签同步由父级汇总, 这里只改文本菜单出口,
# 子菜单图片由文本渲染所以一并生效; 按群显隐不变: acg/mixed/私聊露,
# 寒霜群不露)。面板/深渊/材料目前仍原神/星铁, 分类页明说不冒充四款。
MIHOYO_GAME_ALIASES = {
    "原神": "genshin", "genshin": "genshin",
    "星铁": "starrail", "崩铁": "starrail", "星鐵": "starrail",
    "スターレイル": "starrail", "starrail": "starrail",
    "绝区零": "zzz", "絕區零": "zzz", "ゼンゼロ": "zzz",
    "ゼンレスゾーンゼロ": "zzz", "zzz": "zzz", "zenless": "zzz",
    "崩坏三": "bh3", "崩壞三": "bh3", "崩三": "bh3", "崩壊3rd": "bh3",
    "bh3": "bh3", "hi3": "bh3", "honkai3": "bh3",
}
MIHOYO_GAME_NAME = {"genshin": "原神", "starrail": "星铁",
                    "zzz": "绝区零", "bh3": "崩坏三"}
MIHOYO_PULL_COST = {"genshin": 160, "starrail": 160, "zzz": 160, "bh3": 280}
GACHA_USAGE = (
    "抽卡模拟/期望（米哈游四款，纯模拟不影响账号）：\n"
    "· 模拟十连：/抽卡（原神）/抽卡 星铁 黄泉 /抽卡 绝区零 艾莲 /抽卡 崩三\n"
    "· 期望计算：/抽卡 期望 绝区零 160抽 垫30 大保底"
    "（崩三不会歪：/抽卡 期望 崩三 90抽 垫20）\n"
    "· 重置垫抽：/抽卡 绝区零 重置（四款垫抽分开记）")

def _gacha_cmd(uid, arg):
    """解析 /抽卡 [游戏] [期望|模拟|重置] [UP名|抽数 垫N 大/小保底 目标N]。

    旧用法兼容: /抽卡、/抽卡 胡桃、/抽卡 重置 都是原神模拟。
    四语游戏名/模式词都认(简/繁/日/英)。
    """
    tokens = (arg or "").strip().split()
    game, mode, rest = "genshin", "sim", []
    for tok in tokens:  # 先定游戏, 货币换算要用对应单抽价
        g = MIHOYO_GAME_ALIASES.get(tok) or MIHOYO_GAME_ALIASES.get(tok.lower())
        if g:
            game = g
            break
    pulls = pity = None
    guaranteed, target = 0, 1
    for tok in tokens:
        low = tok.lower()
        if tok in MIHOYO_GAME_ALIASES or low in MIHOYO_GAME_ALIASES:
            continue
        if tok in ("期望", "計算", "计算", "期待値") or low in ("calc", "expect"):
            mode = "calc"; continue
        if tok in ("模拟", "模擬", "十连", "十連", "シミュレーション") or low == "sim":
            mode = "sim"; continue
        if tok in ("重置", "リセット") or low == "reset":
            mode = "reset"; continue
        if tok in ("帮助", "說明", "说明", "用法", "ヘルプ") or low == "help":
            return {"ok": True, "text": GACHA_USAGE}
        if tok in ("大保底", "確定天井", "保底大"):
            guaranteed = 1; continue
        if tok in ("小保底", "通常天井", "保底小"):
            guaranteed = 0; continue
        m = re.fullmatch(r"(?:垫|已垫|墊|天井)\s*(\d+)", tok) or \
            re.fullmatch(r"(\d+)\s*(?:垫|墊)", tok)
        if m:
            pity = int(m.group(1)); continue
        m = re.fullmatch(r"(?:目标|目標)\s*(\d+)(?:个|個)?", tok)
        if m:
            target = int(m.group(1)); continue
        m = re.fullmatch(r"(\d+)\s*(原石|星琼|星玉|菲林|水晶|粉球|专票|專票|母带|母帶)", tok)
        if m:
            pulls = int(m.group(1)) // MIHOYO_PULL_COST[game]; continue
        m = re.fullmatch(r"(\d+)\s*(?:抽|連|连)?", tok)
        if m and mode == "calc" or (m and pulls is None and
                                    any(t in ("期望", "計算", "计算", "期待値")
                                        or t.lower() in ("calc", "expect")
                                        for t in tokens)):
            pulls = int(m.group(1)); continue
        rest.append(tok)
    if mode == "calc":
        if pulls is None:
            return {"ok": True, "text": "期望计算要带手里抽数，比如 "
                    "/抽卡 期望 绝区零 160抽 垫30 大保底。\n" + GACHA_USAGE}
        return run_args("gacha.py", ["calc", "--game", game,
                                     "--pulls", str(pulls),
                                     "--pity", str(pity or 0),
                                     "--guaranteed", str(guaranteed),
                                     "--target", str(target)])
    args = ["sim", "--game", game, "--uid", uid]
    if mode == "reset":
        args.append("--reset")
    elif rest:
        args += ["--up5", " ".join(rest)]
    return run_args("gacha.py", args)

def _mihoyo_menu_text(text):
    """文本菜单分类标签 原神/星铁 -> 米哈游(四语), 分类页加口径说明。

    只换分类标题行, 不动条目描述里的「查原神/星铁角色面板」等实话。
    """
    if not isinstance(text, str) or not text:
        return text
    reps = [
        ("📂 米哈游\n",
         "📂 米哈游（原神/星铁/绝区零/崩坏三）\n"
         "攻略/材料/抽卡/兑换码/自动兑换/签到便签四款都能用"
         "（如 /抽卡 绝区零、/攻略 黄泉，攻略/材料不带游戏名跨四款对）；面板/深渊仍是原神/星铁的。\n"),
        ("📂 米哈遊\n",
         "📂 米哈遊（原神/星鐵/絕區零/崩壞三）\n"
         "攻略/材料/抽卡/兌換碼/自動兌換/簽到便簽四款都能用；面板/深淵仍是原神/星鐵的。\n"),
    ]
    if (CURRENT_CTX.get("menu_lang") or CURRENT_CTX.get("trigger_lang")) == "en":
        reps.append(("📂 miHoYo\n",
                     "📂 miHoYo (Genshin/Star Rail/ZZZ/Honkai Impact 3rd)\n"
                     "Guides/materials/gacha/codes/auto-redeem/sign-in cover all 4; panel/abyss are Genshin/Star Rail only.\n"))
    else:
        reps.append(("📂 miHoYo\n",
                     "📂 miHoYo（原神/スターレイル/ゼンゼロ/崩壊3rd）\n"
                     "攻略・素材・ガチャ・ギフトコード・自動交換・サインインは4作対応；パネル/深淵は原神/スタレのみ。\n"))
    for old, new in reps:
        text = text.replace(old, new)
    return text

def existing_fast(cmd, ctx, arg):
    name, uid = ctx.get("name", "群友"), ctx.get("uid", "")
    econ = {"签到": "signin", "余额": "balance", "打工": "work", "排行": "rank"}
    if cmd in econ:
        return run_args("economy.py", [econ[cmd], "--name", name, "--uid", uid])
    if cmd in ("轮盘", "21点"):
        bet = re.search(r"-?\d+", arg or "")
        if not bet:
            return {"ok": True, "text": f"押多少？比如 /{cmd} 50（10-1000金币）"}
        args = ["russian" if cmd == "轮盘" else "blackjack", "--name", name,
                "--uid", uid, "--bet", bet.group(0)]
        if ctx.get("rule_break"):
            args.append("--rule-break")
        return run_args("economy.py", args)
    if cmd == "运势":
        lang = "ja" if ctx.get("menu_lang") == "ja" else "zh"
        return run_args("fun.py", ["fortune", "--name", name, "--seed-id", uid,
                                   "--lang", lang])
    if cmd == "吃什么":
        lang = "ja" if ctx.get("menu_lang") == "ja" else "zh"
        return run_args("fun.py", ["eat", "--name", name, "--seed-id", uid,
                                   "--lang", lang] +
                        (["--reroll"] if arg in ("换一个", "変えて", "別の",
                                                  "もう一度", "チェンジ") else []))
    if cmd in ("塔罗", "算卦"):
        sub = "tarot" if cmd == "塔罗" else "suangua"
        lang = "ja" if ctx.get("menu_lang") == "ja" else "zh"
        return run_args("fun2.py", [sub, "--name", name, "--seed-id", uid,
                                    "--lang", lang] +
                        (["--question", arg] if arg else []))
    if cmd == "海龟汤":
        action = {"提示": "hint", "揭晓": "reveal"}.get(arg, "start")
        return run_args("soup.py", [action, ctx.get("group_key", uid), uid])
    if cmd == "抽卡":
        return _gacha_cmd(uid, arg)
    if cmd == "寒霜美图":
        lang = "ja" if ctx.get("menu_lang") == "ja" else "zh"
        return run_args("wos_gallery.py", ["pick", arg or "寒霜美图", "--lang", lang])
    if cmd in ("图片", "涩图", "色图", "美图"):
        # 按群裁剪: acg群只原神星铁图库; wos/mixed/c2c先寒霜图库, 查不到再原神
        gk = ctx.get("group_kind")
        who = arg or "涩图"
        if gk in ("wos", "mixed", "c2c") and who not in ("涩图", "色图", "美图"):
            lang = "ja" if ctx.get("menu_lang") == "ja" else "zh"
            r = run_args("wos_gallery.py", ["pick", who, "--lang", lang])
            if r.get("ok"):
                return r
            if gk == "wos":
                return r  # 寒霜群查不到明说, 不串原神示例
        return run_args("gallery.py", ["pick", who])
    return None

# ------------------------------------------------------------ 原生指令(三桥共用)
UID_BIND_F = os.environ.get("UID_BINDINGS_PATH") or os.path.join(BASE, "data", "uid_bindings.json")
def _load_bindings():
    try:
        return json.load(open(UID_BIND_F, encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception:
        return None  # 损坏 fail-closed, 不覆盖

def _bound_uid(bindings, game, ctx):
    rec = (bindings.get(game) or {}).get(f"id:{ctx.get('uid','')}")
    if isinstance(rec, str):
        return rec  # 旧 id: 字符串值兼容
    if isinstance(rec, dict) and rec.get("uid"):
        if rec.get("source") == "c2c" and ctx.get("group_kind") != "c2c":
            return None  # 私下给的UID不进群
        return str(rec["uid"])
    return None

def _save_binding(bindings, game, ctx, uid):
    bindings.setdefault(game, {})[f"id:{ctx.get('uid','')}"] = {
        "uid": uid, "source": "c2c" if ctx.get("group_kind") == "c2c" else "group",
        "platform": ctx.get("platform"), "group_key": ctx.get("group_key"),
        "at": int(time.time())}
    tmp = f"{UID_BIND_F}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(bindings, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, UID_BIND_F)

def _uid_flow(ctx, arg, game):
    """返回 (uid, who, note, prompt_text|None)。查别人不覆盖自己绑定。"""
    bindings = _load_bindings()
    if bindings is None:
        return None, None, "", "UID绑定文件损坏，我没敢覆盖，找主人处理。"
    bound = _bound_uid(bindings, game, ctx)
    parts = arg.split() if arg else []
    if parts and parts[0] in ("绑定", "bind"):
        uid = parts[1] if len(parts) > 1 else ""
        if not re.fullmatch(r"\d{9,10}", uid):
            return None, None, "", "绑定要带9位UID，比如 /面板 绑定 123456789。"
        _save_binding(bindings, game, ctx, uid)
        return uid, None, "已绑定这个UID，下次直接查。", None
    uid, who = None, None
    if parts and parts[0].isdigit():
        uid, who = parts[0], (parts[1] if len(parts) > 1 else None)
    elif parts:
        uid, who = bound, parts[0]
    else:
        uid = bound
    if not uid:
        return None, None, "", None
    if not re.fullmatch(r"\d{9,10}", str(uid)):
        hint = "你发的是8位，是不是少打了一位？UID是9位。" if len(str(uid)) == 8 else "UID是9位数字，检查一下再发我。"
        return None, None, "", hint
    note = ""
    if parts and parts[0].isdigit():
        if bound and bound != uid:
            note = "（查的是另一个UID，没覆盖你自己的绑定；换绑发 /面板 绑定 UID）"
        elif not bound:
            _save_binding(bindings, game, ctx, uid)
            note = "（已记住你的UID，下次直接查）"
    return uid, who, note, None

# 最近面板上下文(2026-12-24): 同会话同人刚查过的 UID+游戏记 30 分钟,
# 详细面板只发角色名就接着查; 私聊查的不会带进群(键含会话)。
PANEL_RECENT_F = os.environ.get("PANEL_RECENT_PATH") or os.path.join(
    BASE, "data", "panel_recent.json")
_PANEL_HINT_ZH = "想看谁的详细面板，发 /面板 角色名 就行。"
_PANEL_HINTS = {
    "zh": _PANEL_HINT_ZH,
    "zh-tw": "想看誰的詳細面板，發 /面板 角色名 就行。",
    "ja": "誰の詳細ステータスを見る？ /パネル キャラ名 でOK。",
    "en": "Want a detailed panel? Just send /panel <character name>.",
}
def _panel_recent_key(ctx):
    return (f"{ctx.get('platform') or ''}:{ctx.get('group_key') or ''}"
            f":{ctx.get('uid') or ''}")
def _recent_panel(ctx):
    try:
        all_ = json.load(open(PANEL_RECENT_F, encoding="utf-8"))
        rec = all_.get(_panel_recent_key(ctx)) or {}
        if rec.get("uid") and rec.get("game") in ("genshin", "starrail") \
                and time.time() - float(rec.get("at") or 0) < 1800:
            return rec
    except Exception:
        pass
    return None
def _save_recent_panel(ctx, game, uid):
    try:
        try:
            all_ = json.load(open(PANEL_RECENT_F, encoding="utf-8"))
            if not isinstance(all_, dict):
                all_ = {}
        except Exception:
            all_ = {}
        now_ = time.time()
        all_ = {k: v for k, v in all_.items()
                if isinstance(v, dict) and now_ - float(v.get("at") or 0) < 1800}
        all_[_panel_recent_key(ctx)] = {"game": game, "uid": str(uid),
                                         "at": int(now_)}
        os.makedirs(os.path.dirname(PANEL_RECENT_F), exist_ok=True)
        tmp = f"{PANEL_RECENT_F}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(all_, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, PANEL_RECENT_F)
    except Exception:
        pass  # 记不住最近上下文不挡查询本身
def _localize_panel_hint(text):
    return text.replace(_PANEL_HINT_ZH,
                        _PANEL_HINTS.get(_prompt_lang()) or _PANEL_HINT_ZH)
def _panel_ask_uid_text(game, who=None):
    lang = _prompt_lang()
    if who:
        return {"zh": f"还没记住你的UID，发我UID就行，比如 /面板 123456789；查完之后发 /面板 {who} 就能看详细面板。",
                "zh-tw": f"還沒記住你的UID，發我UID就行，比如 /面板 123456789；查完之後發 /面板 {who} 就能看詳細面板。",
                "ja": f"まだUIDを覚えてないよ。UIDを送ってね（例：/パネル 123456789）。調べた後は /パネル {who} で詳細が見れるよ。",
                "en": f"I don't have your UID yet — send it like /panel 123456789, then /panel {who} shows the detailed panel.",
                }.get(lang) or f"还没记住你的UID，发我UID就行，比如 /面板 123456789；查完之后发 /面板 {who} 就能看详细面板。"
    if game == "starrail":
        return {"zh": "发我星铁UID就行，比如 /面板 星铁 123456789；报过一次我就记住了。",
                "zh-tw": "發我星鐵UID就行，比如 /面板 星鐵 123456789；報過一次我就記住了。",
                "ja": "スターレイルのUIDを送ってね（例：/パネル スターレイル 123456789）。一度教えてくれれば覚えるよ。",
                "en": "Send your Star Rail UID like /panel starrail 123456789 — I'll remember it.",
                }.get(lang) or "发我星铁UID就行，比如 /面板 星铁 123456789；报过一次我就记住了。"
    return {"zh": "发我UID就行，比如 /面板 123456789；报过一次我就记住了，下次直接查。",
            "zh-tw": "發我UID就行，比如 /面板 123456789；報過一次我就記住了，下次直接查。",
            "ja": "UIDを送ってね（例：/パネル 123456789）。一度教えてくれれば覚えて、次からすぐ調べるよ。",
            "en": "Send your UID like /panel 123456789 — I'll remember it for next time.",
            }.get(lang) or "发我UID就行，比如 /面板 123456789；报过一次我就记住了，下次直接查。"

def _panel_avatar_candidates(ctx, native):
    """面板头像优先级: 游戏头像>米游社>本人QQ库存/TG·DC头像>展柜首角色
    (锐喵在渲染层兜底)。查别人UID时不用查询者头像。"""
    cands = [native.get("avatar_url") or "", native.get("mys_avatar_url") or ""]
    if native.get("panel_own"):
        sender = ctx.get("sender_avatar") or {}
        for src in (ctx.get("avatar_path"), ctx.get("avatar_url"),
                    sender.get("avatar_path") if isinstance(sender, dict) else None,
                    sender.get("avatar_url") if isinstance(sender, dict) else None):
            if src:
                cands.append(src)
        try:
            idx = json.load(open(os.path.join(
                BASE, "data", "reference", "avatar_index.json"),
                encoding="utf-8"))
            for key, rec in (idx or {}).items():
                names = [key] + list((rec or {}).get("aliases") or [])
                if (str((rec or {}).get("sender_uid") or "") ==
                        str(ctx.get("uid") or "") and ctx.get("uid")) or \
                        ctx.get("name") in names:
                    for field in ("file", "master"):
                        rel = (rec or {}).get(field)
                        if rel:
                            p = rel if os.path.isabs(rel) else os.path.join(BASE, rel)
                            if os.path.isfile(p):
                                cands.append(p)
                    break
        except Exception:
            pass
    cands.append(native.get("showcase_avatar_url") or "")
    out = []
    for c in cands:
        if c and c not in out:
            out.append(c)
    return out


def native_cmd(cmd, ctx, arg):
    """兑换码/面板/深渊/全部角色/攻略/材料/天气/翻译 本地逻辑, 三桥共用。
    返回 dict 或 None(非原生)。不能本地完成的明说/明确转AI一次, 不装懂。"""
    if cmd == "兑换码":
        game_map = {"原神": "genshin", "星铁": "starrail", "崩铁": "starrail",
                    "绝区零": "zzz", "崩坏三": "bh3", "崩三": "bh3",
                    "无尽": "wujin", "无尽冬日": "wujin", "寒霜": "hanshuang",
                    "寒霜启示录": "hanshuang", "ホワサバ": "hanshuang",
                    "ホワイトアウト": "hanshuang"}
        if arg and arg not in game_map:
            return {"ok": True, "text": "兑换码可以带游戏名：/兑换码 原神、/兑换码 星铁、/兑换码 绝区零、/兑换码 崩坏三、/兑换码 无尽、/兑换码 寒霜，不带就按这个群的游戏回。"}
        if arg:
            target, only = "all", game_map[arg]
        elif ctx.get("platform") == "qq" and ctx.get("group_kind") != "c2c":
            target, only = ctx.get("group_key", "all"), None
        elif ctx.get("platform") == "dc":
            target, only = "all", "hanshuang"  # 1548はホワサバのみ
        elif ctx.get("group_kind") == "c2c":
            target, only = "all", None
        else:
            # 与寒霜/无尽无关的群默认原神+星铁套 (2026-12-18 锐锐定)
            target, only = "all", None
        r = run_args("codes_latest.py", [target] + ([only] if only else []))
        if isinstance(r, dict) and target == "all" and not only \
                and ctx.get("platform") != "qq" and ctx.get("group_kind") != "c2c" \
                and ctx.get("platform") != "dc":
            r = {k: v for k, v in r.items()
                 if k in ("原神", "崩坏：星穹铁道")}
        if not isinstance(r, dict) or r.get("ok") is False:
            return {"ok": True, "text": "兑换码暂时没查到，稍等一下再试。"}
        if r.get("__unknown_group__"):
            return {"ok": True, "text": "这个群还没配兑换码推送，带游戏名查也行，比如 /兑换码 原神。"}
        lines, empty = [], []
        for game, rows in r.items():
            if not isinstance(rows, list):
                continue
            if not rows:
                empty.append(game); continue
            if ctx.get("menu_lang") == "ja":
                lines.append("🎁 ホワサバのギフトコード" if game == "寒霜启示录"
                             else f"🎁 {game}のギフトコード")
            else:
                lines.append(f"🎁 {game}兑换码")
            for row in rows:
                exp = row.get("expiry")
                lines.append(row["code"] + ((f"（期限：{exp}）" if ctx.get("menu_lang") == "ja"
                                             else f"（至{exp}）") if exp else ""))
        if lines and empty and ctx.get("group_kind") == "c2c":
            lines.append(f"（{'/'.join(empty)}暂时没有有效码）")
        if not lines and ctx.get("menu_lang") == "ja":
            return {"ok": True, "text": "現在有効なギフトコードは見つかりませんでした。新着があればお知らせします。"}
        if lines:
            return {"ok": True, "text": "\n".join(lines)}
        # no_push 群不主动推码，空码文案不能承诺推送（2026-12-18 chen群）
        no_push = False
        try:
            routing = json.load(open(os.path.join(BASE, "data", "codes_routing.json")))
            route = next((g for g in routing.get("groups", [])
                          if g.get("channel") == "qq"
                          and g.get("group_openid") == ctx.get("group_key")), None)
            # 没配路由的新群默认套不主动推; TG群同理不承诺推送
            no_push = (ctx.get("group_kind") != "c2c"
                       and (ctx.get("platform") != "qq" or route is None
                            or bool(route.get("no_push"))))
        except Exception:
            pass
        return {"ok": True, "text": ("暂时没有查到有效的兑换码，有新码再发 /兑换码 查就行。"
                                     if no_push else
                                     "暂时没有查到有效的兑换码，有新码我会主动推。")}
    if cmd == "面板":
        # 详细面板自洽(2026-12-24): 刚查完面板 UID 已知, 只发角色名
        # (/面板 胡桃 / @锐喵 胡桃详细面板)就按最近上下文查; 没上下文
        # 用绑定 UID; 都没有才追问 UID。星铁同理(最近是星铁就查星铁)。
        game, rest, explicit = "genshin", arg, False
        if re.match(r"^(星铁|崩铁|スターレイル|starrail)(\s+|$)", rest, re.I):
            game, explicit = "starrail", True
            rest = re.sub(r"^(星铁|崩铁|スターレイル|starrail)\s*", "", rest, flags=re.I)
        elif re.match(r"^(原神|genshin)(\s+|$)", rest, re.I):
            explicit = True
            rest = re.sub(r"^(原神|genshin)\s*", "", rest, flags=re.I)
        parts = rest.split() if rest else []
        recent = _recent_panel(ctx)
        if parts and not parts[0].isdigit() and parts[0] not in ("绑定", "bind"):
            who = parts[0]
            if explicit:
                uid, _w, note, prompt = _uid_flow(ctx, rest, game)
                if prompt:
                    return {"ok": True, "text": prompt}
                if not uid and recent and recent.get("game") == game:
                    uid, note = str(recent["uid"]), ""
            elif recent:
                game, uid, note = recent["game"], str(recent["uid"]), ""
            else:
                uid, _w, note, prompt = _uid_flow(ctx, rest, game)
                if prompt:
                    return {"ok": True, "text": prompt}
                if not uid:  # 只绑了星铁: /面板 黄泉 直接查星铁
                    uid, _w, note, prompt = _uid_flow(ctx, rest, "starrail")
                    if uid:
                        game = "starrail"
            if not uid:
                return {"ok": True, "prompt_cmd": "面板",
                        "text": _panel_ask_uid_text(game, who)}
        else:
            uid, who, note, prompt = _uid_flow(ctx, rest, game)
            if prompt:
                return {"ok": True, "text": prompt}
            if not uid and recent and (not explicit or recent.get("game") == game):
                game, uid, who, note = recent["game"], str(recent["uid"]), None, ""
            if not uid:
                return {"ok": True, "prompt_cmd": "面板",
                        "text": _panel_ask_uid_text(game)}
        script = "starrail_panel.py" if game == "starrail" else "genshin_panel.py"
        r = run_args(script, [uid] + ([who] if who else []))
        if r.get("ok"):
            _save_recent_panel(ctx, game, uid)
            bindings = _load_bindings() or {}
            r = dict(r)
            r["panel_own"] = _bound_uid(bindings, game, ctx) == str(uid)
            if r.get("text"):
                r["text"] = _localize_panel_hint(str(r["text"]))
            if note:
                r["text"] = str(r.get("text") or "") + "\n" + note
            return r
        return {"ok": True, "text": (f"面板没查到：{r.get('error')}" if r.get("error") else
                f"你的UID {uid} 我记着呢，是面板接口刚才没响应，稍等一下再点一次。")}
    if cmd in ("深渊", "全部角色"):
        uid, _who, note, prompt = _uid_flow(ctx, arg, "genshin")
        if prompt:
            return {"ok": True, "text": prompt}
        if not uid:
            return {"ok": True, "prompt_cmd": cmd,
                    "text": f"发我UID就行，比如 /{cmd} 123456789；报过一次我就记住了。"}
        r = run_args("mys_master.py", ["abyss" if cmd == "深渊" else "query", uid])
        if r.get("ok") and r.get("text"):
            r = dict(r); r["panel_own"] = "另一个UID" not in (note or "")
            if note:
                r = dict(r); r["text"] = str(r["text"]) + "\n" + note
            return r
        return {"ok": True, "text": str(r.get("error") or r.get("text") or
                f"{cmd}没查到：米游社接口刚才没响应或对方没公开，稍等一下再试。")}
    if cmd in ("攻略", "材料"):
        ja = _jac.is_ja(ctx)
        if not arg:
            if cmd == "材料":
                r = run_args("guide.py", ["daily"])
                if r.get("text"):
                    if ja:
                        r = dict(r); r["text"] = _jac.translate_daily_text(r["text"])
                    return r
                return {"ok": True, "prompt_cmd": "材料",
                        "text": ("誰の素材を調べますか？例：/素材 フリーナ" if ja
                                 else "想查谁的材料？比如 /材料 芙宁娜")}
            return {"ok": True, "prompt_cmd": "攻略",
                    "text": ("誰の攻略を調べますか？例：/攻略 フリーナ、/攻略 黄泉"
                             "（ゲーム名なしで4作から探します）" if ja
                             else "想查谁的攻略？比如 /攻略 芙宁娜、/攻略 黄泉，"
                                  "不带游戏名我跨四款帮你对，撞名会问你哪款")}
        if cmd == "攻略" and (len(arg) > 14 or re.search(
                r"怎么|如何|配队|圣遗物|武器|天赋|命座|抽不抽|值得|毕业|伤害|循环|配装|队伍|带什么"
                r"|どう|おすすめ|聖遺物|武器|天賦|凸|引くべき|編成|パーティ|育成", arg)):
            return {"ok": True, "needs_ai": True,
                    "ai_text": f"【攻略】{ctx.get('name','群友')} 问：{arg}\n按米哈游四款（原神/星铁/绝区零/崩坏三）攻略口径认真答，优先本地插件数据与哔哩哔哩游戏Wiki，查不到如实说。"
                               + ("\n回复用日文，角色/材料等专名用日服日文名。" if ja else "")}
        # 不带游戏名跨四款匹配(any): 唯一命中直出、撞名追问;
        # 带游戏名(含粘连无空格)按原写法只查该款。
        game, who = "any", arg
        _gm = re.match(r"^(原神|星铁|崩铁|绝区零|絕區零|崩坏三|崩壞三|崩三|"
                       r"genshin|starrail|zzz|bh3|zenless|honkai3)\s*"
                       r"(?=\S)", arg, re.I)
        if _gm:
            _gname = _gm.group(1).lower()
            game = ("genshin" if _gname in ("原神", "genshin") else
                    "starrail" if _gname in ("星铁", "崩铁", "starrail") else
                    "zzz" if _gname in ("绝区零", "絕區零", "zzz", "zenless")
                    else "bh3")
            who = arg[_gm.end():]
        r = run_args("guide.py", [game, who] + (["--materials"] if cmd == "材料" else []))
        if r.get("text"):
            if ja:
                r = dict(r); r["text"] = _jac.translate_guide_text(r["text"])
            return r
        if ja:
            return {"ok": True, "text": f"調べましたが、「{_jac.term_ja(who)}」はローカルデータに"
                                        "見つかりませんでした。@で聞いてくれれば調べます。"}
        return {"ok": True, "text": f"{r.get('error') or '本地数据里没查到'}，@我问也可以，我帮你查。"}
    if cmd == "天气":
        if not arg:
            return {"ok": True, "prompt_cmd": "天气", "text": "查哪个城市？比如 /天气 上海"}
        return {"ok": True, "needs_ai": True,
                "ai_text": f"【天气】{ctx.get('name','群友')} 查天气：{arg}\n用天气工具查实时天气再回，不要凭印象编。"}
    if cmd == "翻译":
        if not arg:
            return {"ok": True, "prompt_cmd": "翻译", "text": "把要翻译的文本发我，比如 /翻译 hello"}
        return {"ok": True, "needs_ai": True,
                "ai_text": f"【翻译】{ctx.get('name','群友')} 要翻译：{arg}\n译成最合适的语言（中文↔外语自动判断），只给译文加必要说明。"}
    return None

BRICK_TYPES = [("豆腐砖","⬜",5,95,2,3,8),("泡沫砖","🫧",25,90,3,5,15),
    ("红砖","🧱",30,80,6,20,60),("青砖","🟦",18,75,8,60,120),
    ("金砖","🟨",12,70,10,120,180),("板砖王","👑",7,65,12,180,240),
    ("陨石砖","☄️",3,60,15,240,300)]
BRICK_STEAL_PCT = {"豆腐砖":80,"泡沫砖":75,"红砖":65,"青砖":58,"金砖":50,"板砖王":42,"陨石砖":35}
BRICK_CLAIM = {"豆腐砖":20,"泡沫砖":50,"红砖":80,"青砖":120,"金砖":180,"板砖王":240,"陨石砖":300}
BRICK_CMDS = ("闷砖","抽闷砖","敲闷砖","送闷砖","偷闷砖","抢闷砖","合成闷砖","埋闷砖","我的闷砖")
BRICK_JA = {"豆腐砖":"豆腐レンガ","泡沫砖":"スポンジレンガ","红砖":"赤レンガ","青砖":"青レンガ",
            "金砖":"金レンガ","板砖王":"板レンガ王","陨石砖":"隕石レンガ"}
def _brick_name(name, ja):
    return BRICK_JA.get(name, name) if ja else name
def _fmt_dur_ja(sec):
    return f"{sec}秒" if sec < 60 else (f"{sec//60}分{sec%60}秒" if sec % 60 else f"{sec//60}分")
def _fmt_dur(sec):
    return f"{sec}秒" if sec < 60 else (f"{sec//60}分{sec%60}秒" if sec % 60 else f"{sec//60}分钟")
def _brick_rng():
    seed = os.environ.get("BRICK_SEED")
    return random.Random(seed) if seed else random
def _brick_user(users, key):
    u = users.setdefault(key, {})
    if "inv" not in u:  # 旧砖位迁移: 单砖 -> 库存, 不丢(砖已不过期)
        u["inv"] = [u.pop("brick")] if u.get("brick") else []
        u.pop("expires", None)
    u.setdefault("inv", [])
    return u
def _brick_day_reset(u):
    day = today()  # 凌晨4点日界(见 today())
    if u.get("day") != day:
        u["day"] = day; u["draws"] = 0; u["knocks"] = 0; u["steals"] = 0
    # 旧字段兼容
    if "count" in u and not u.get("knocks"):
        u["knocks"] = u.pop("count")
def _brick_pick(u, arg, rng, ja=False):
    """指定档位或随机一块; 返回 (brick_tuple, err_text)。不消耗。"""
    tier = next((b[0] for b in BRICK_TYPES
                 if b[0] in (arg or "") or BRICK_JA[b[0]] in (arg or "")), None)
    if tier:
        if tier not in u["inv"]:
            if ja:
                return None, f"【{BRICK_JA[tier]}】を持っていません。/マイレンガ で確認してください。"
            return None, f"你没有【{tier}】，/我的闷砖 看看有什么。"
        return next(b for b in BRICK_TYPES if b[0] == tier), None
    if not u["inv"]:
        return None, None
    name = rng.choice(u["inv"])
    return next(b for b in BRICK_TYPES if b[0] == name), None
def _econ_state_path():
    return os.environ.get("BATCH2_ECON_STATE_PATH") or os.path.join(BASE, "data", "batch2", "econ_state.json")
def _brick_guard_consume(uid):
    """护砖符: 商店购买存 econ users[uid].brick_guard_charges=[到期ts...]; 挡一次消费一枚。"""
    path = _econ_state_path()
    if not os.path.exists(path):
        return False
    fd = os.open(path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            s = json.load(open(path, encoding="utf-8"))
        except Exception:
            return False
        u = (s.get("users") or {}).get(uid) or {}
        charges = [c for c in (u.get("brick_guard_charges") or []) if c > time.time()]
        if not charges:
            return False
        charges.pop(0)
        u["brick_guard_charges"] = charges
        if u.get("items", {}).get("护砖符"):
            u["items"]["护砖符"] = len(charges)
            if not charges:
                del u["items"]["护砖符"]
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600); os.replace(tmp, path)
        return True
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)
def _brick_guard_left(uid):
    try:
        s = json.load(open(_econ_state_path(), encoding="utf-8"))
        u = (s.get("users") or {}).get(uid) or {}
        return len([c for c in (u.get("brick_guard_charges") or []) if c > time.time()])
    except Exception:
        return 0
def brick_cmd(cmd, ctx, arg):
    cmd = cmd.replace("萌砖", "闷砖")
    ja = ctx.get("menu_lang") == "ja"
    def L(zh, jp):
        return jp if ja else zh
    def bn(name):
        return _brick_name(name, ja)
    private = ctx.get("group_kind") == "c2c"
    gk, uid, name = ctx.get("group_key",""), ctx.get("uid",""), ctx.get("name","群友")
    rb = bool(ctx.get("rule_break"))
    rng = _brick_rng()
    hint = mute_hint(ctx, "ja" if ja else (ctx.get("trigger_lang") or "zh"))
    def target_of():
        mentions = [m for m in (ctx.get("mentions") or []) if m.get("uid")]
        t = next((m for m in mentions if not m.get("bot")), None)
        return t, bool(mentions and t is None)
    def help_text(inv, private=False):
        from collections import Counter
        c = Counter(inv)
        if inv:
            parts = "、".join(f"{b[1]}{bn(b[0])}×{c[b[0]]}" for b in BRICK_TYPES if c.get(b[0]))
            inv_line = L(f"🧱 {name}的闷砖（{len(inv)}块）：{parts}",
                         f"🧱 {name}のレンガ（{len(inv)}個）：{parts}")
        else:
            inv_line = L(f"🧱 {name}还没有砖，先 /抽闷砖 抽一块。",
                         f"🧱 {name}はまだレンガがありません。/レンガ引き から。")
        guard = _brick_guard_left(uid)
        if guard:
            inv_line += L(f"（护砖符×{guard}生效中）", f"（守り札×{guard}有効）")
        tiers = "｜".join(
            f"{b[1]}{bn(b[0])} 命中率{b[3]}% {_fmt_dur_ja(b[5])}~{_fmt_dur_ja(b[6])}" if ja else
            f"{b[1]}{b[0]} 命中{b[3]}% {_fmt_dur(b[5])}~{_fmt_dur(b[6])}" for b in BRICK_TYPES)
        if ja:
            txt = (inv_line + "\n"
                   "・/レンガ引き レンガを引く（1日3回、CD30秒）\n"
                   "・/レンガ投げ @メンバー\n"
                   "・/レンガ送り @メンバー\n"
                   "・/レンガ盗み・/レンガ奪い @メンバー 盗む/奪う（共通CD10分、1日3回、失敗で反撃）\n"
                   "・/レンガ合成 同ランク2個で1ランク上（成功70%）\n"
                   "・/レンガ埋め 埋める（グループに1個まで、10分以内に踏んだ人がミュート半分）\n"
                   "・/マイレンガ 自分のレンガを見る\n"
                   "ランク：" + tiers + "\n"
                   "スラッシュなしでもOK。守り札はショップで200コイン。")
            if private:
                txt += "\n投げる・盗む・奪う・埋めるはグループで遊んでね。DMではレンガとヘルプだけ見られます。"
        else:
            txt = (inv_line + "\n"
                   "・/抽闷砖 抽砖（每日3次，冷却30秒）\n"
                   "・/敲闷砖 @群友\n"
                   "・/送闷砖 @群友\n"
                   "・/偷闷砖、/抢闷砖 @群友 偷/抢砖（共享冷却10分钟，每日3次，失败有反噬）\n"
                   "・/合成闷砖 两块同档升一档（70%成功）\n"
                   "・/埋闷砖 埋砖（每群同时1块，10分钟内发言群友可能踩中被敲减半）\n"
                   "・/我的闷砖 看看自己的砖\n"
                   "档位：" + tiers + "\n"
                   "带不带斜杠都行，萌砖等效。护砖符商店200金币，挡一次偷抢。")
            if private:
                txt += "\n敲/偷/抢/埋要在群里玩，私聊只能看自己的砖和帮助。"
        return txt
    def work(state):
        users = state.setdefault("brick", {})
        buried_map = state.setdefault("brick_buried", {})
        if private:
            # 私聊: 聚合各群库存只看不玩, 不建 c2c 库存键
            inv = []
            for k, rec in users.items():
                if k.rsplit(":", 1)[-1] != str(uid) or not isinstance(rec, dict):
                    continue
                if isinstance(rec.get("inv"), list):
                    inv += [x for x in rec["inv"] if x in BRICK_CLAIM]
                elif rec.get("brick") in BRICK_CLAIM:
                    inv.append(rec["brick"])
            if cmd in ("闷砖", "我的闷砖"):
                return {"ok": True, "text": help_text(inv, private=True)}
            expl = {
                "抽闷砖": ("抽闷砖：随机抽一块砖，每日3次、冷却30秒。7档从豆腐砖到陨石砖，档位越高禁言越久命中率越低。",
                           "レンガ引き：ランダムに1個引く。1日3回、CD30秒。"),
                "敲闷砖": ("敲闷砖：/敲闷砖 @群友。",
                           "レンガ投げ：/レンガ投げ @メンバー。"),
                "送闷砖": ("送闷砖：/送闷砖 @群友。",
                           "レンガ送り：/レンガ送り @メンバー。"),
                "偷闷砖": ("偷闷砖：/偷闷砖 @群友 悄悄摸走对方随机一块，成功率按对方最强砖80%~35%，失败有反噬（反拿/索赔/被敲/砸脚），共享冷却10分钟、每日3次。",
                           "レンガ盗み：相手のレンガをこっそり1個。失敗で反撃、共通CD10分、1日3回。"),
                "抢闷砖": ("抢闷砖：/抢闷砖 @群友 明着夺走对方随机一块，成功率按对方最强砖80%~35%，失败有反噬（反拿/索赔/被敲/砸脚），与偷闷砖共享冷却10分钟、每日3次。",
                           "レンガ奪い：相手のレンガを堂々と1個。失敗で反撃、共通CD10分、1日3回。"),
                "合成闷砖": ("合成闷砖：两块同档砖合成升一档，70%成功、失败碎一块，陨石砖是顶档不能合成。",
                             "レンガ合成：同ランク2個で1ランク上、成功70%。"),
                "埋闷砖": ("埋闷砖：在群里埋一块砖，每群同时1块，10分钟内发言群友可能踩中被敲（时长减半），没人踩到期回来。",
                           "レンガ埋め：グループに1個埋める。10分以内に踏んだ人がミュート半分。"),
            }.get(cmd)
            head = L(expl[0], expl[1]) if expl else ""
            return {"ok": True, "text": head + "\n" + help_text(inv, private=True)}
        u = _brick_user(users, f"{gk}:{uid}")
        _brick_day_reset(u)
        t = time.time()
        # 埋砖到期回库存(任何闷砖指令顺手结算本群)
        brec = buried_map.get(gk)
        if brec and brec.get("until", 0) <= t:
            owner = _brick_user(users, f"{gk}:{brec['by_uid']}")
            owner["inv"].append(brec["brick"])
            buried_map.pop(gk, None)
            brec = None
        if cmd == "闷砖":
            return {"ok": True, "text": help_text(u["inv"])}
        if cmd == "抽闷砖":
            if not rb and u.get("last_draw") and t - u["last_draw"] < 30:
                return {"ok": True, "text": L(f"砖还在路上，{int(30-(t-u['last_draw']))}秒后再抽。",
                                               f"レンガはまだ道中、あと{int(30-(t-u['last_draw']))}秒。")}
            if not rb and u.get("draws", 0) >= 3:
                return {"ok": True, "text": L("今天抽满3次了，砖厂下班，明天凌晨4点刷新。",
                                               "今日のレンガ引きは3回まで。明日4時にリセット。")}
            total = sum(b[2] for b in BRICK_TYPES)
            roll = rng.random() * total; brick = BRICK_TYPES[0]
            for b in BRICK_TYPES:
                roll -= b[2]
                if roll <= 0: brick = b; break
            u["inv"].append(brick[0]); u["last_draw"] = t; u["draws"] = u.get("draws",0)+1
            return {"ok": True, "text": L(
                f"{name}抽到了{brick[1]}【{brick[0]}】！命中率{brick[3]}%，敲晕禁言{_fmt_dur(brick[5])}~{_fmt_dur(brick[6])}（现有{len(u['inv'])}块，今天还能抽{max(0,3-u['draws'])}次）。/敲闷砖 @某人。",
                f"{name}は{brick[1]}【{bn(brick[0])}】を引いた！命中率{brick[3]}%、ミュート{_fmt_dur_ja(brick[5])}~{_fmt_dur_ja(brick[6])}（{len(u['inv'])}個）。")}
        if cmd == "我的闷砖":
            if not u["inv"]:
                txt = L(f"{name}还没有砖，/抽闷砖 抽一块（每日3次）。",
                        f"{name}はまだレンガがありません。/レンガ引き で引こう。")
            else:
                from collections import Counter
                c = Counter(u["inv"])
                parts = "、".join(f"{b[1]}{bn(b[0])}×{c[b[0]]}" for b in BRICK_TYPES if c.get(b[0]))
                txt = L(f"🧱 {name}的闷砖（{len(u['inv'])}块）：{parts}。/敲闷砖 默认随机一块，可指定档位；/送闷砖 @群友 送人；/合成闷砖 两块同档升一档。",
                        f"🧱 {name}のレンガ（{len(u['inv'])}個）：{parts}")
            guard = _brick_guard_left(uid)
            if guard:
                txt += L(f" 护砖符×{guard}生效中（挡偷抢）。", f" 守り札×{guard}有効。")
            if brec:
                txt += L(f" 本群埋着一块砖（{brec['by_name']}埋的，{max(0,int(brec['until']-t))}秒后没人踩就回来）。",
                         " このグループに埋まったレンガあり。")
            return {"ok": True, "text": txt}
        if cmd == "合成闷砖":
            tier = next((b[0] for b in BRICK_TYPES[:-1]
                         if b[0] in (arg or "") or BRICK_JA[b[0]] in (arg or "")), None)
            if "陨石砖" in (arg or "") or BRICK_JA["陨石砖"] in (arg or ""):
                return {"ok": True, "text": L("陨石砖已经是顶档，合成不了。",
                                               "隕石レンガは最上位なので合成できません。")}
            if tier is None:
                tier = next((b[0] for b in BRICK_TYPES[:-1] if u["inv"].count(b[0]) >= 2), None)
            if tier is None or u["inv"].count(tier) < 2:
                return {"ok": True, "text": L("合成要两块同档砖，你凑不齐一对。/我的闷砖 看看。",
                                               "合成には同ランク2個必要。")}
            idx = [b[0] for b in BRICK_TYPES].index(tier)
            up = BRICK_TYPES[idx+1]
            u["inv"].remove(tier); u["inv"].remove(tier)
            if rng.random() < 0.7:
                u["inv"].append(up[0])
                return {"ok": True, "text": L(f"🔨 合成成功！两块【{tier}】合成{up[1]}【{up[0]}】，现有{len(u['inv'])}块。",
                                               f"🔨 合成成功！【{bn(tier)}】×2→{up[1]}【{bn(up[0])}】")}
            u["inv"].append(tier)  # 失败碎一块, 净耗一块
            return {"ok": True, "text": L(f"💔 合成失败，一块【{tier}】碎了，只剩一块。现有{len(u['inv'])}块。",
                                           f"💔 合成失敗、【{bn(tier)}】が1個割れた。")}
        if cmd == "埋闷砖":
            if brec:
                return {"ok": True, "text": L(f"本群已经埋着一块砖了（{brec['by_name']}埋的），等它被踩或到期回来再埋。",
                                               "すでに埋まったレンガがあります。")}
            brick, err = _brick_pick(u, arg, rng, ja)
            if err: return {"ok": True, "text": err}
            if not brick:
                return {"ok": True, "text": L(f"{name}手里没砖，先 /抽闷砖。", "レンガがありません。")}
            u["inv"].remove(brick[0])
            buried_map[gk] = {"brick": brick[0], "by_uid": uid, "by_name": name,
                              "until": t + 600}
            return {"ok": True, "text": L(f"🕳️ {name}在群里埋了一块砖，10分钟内随机一位发言群友可能踩中被敲（时长减半）。没人踩到期回来，不吞砖。",
                                           f"🕳️ {name}がレンガを埋めた。10分以内に踏んだ人がミュート（半分）。")}
        if cmd == "送闷砖":
            target, only_bot = target_of()
            if only_bot:
                return {"ok": True, "text": L("砖送我干嘛，我又不敲人😏 送群友吧。", "私には要りません。")}
            if not target:
                return {"ok": True, "text": L("送给谁？/送闷砖 @群友（可指定档位：/送闷砖 金砖 @群友，默认随机一块）。",
                                               "誰に？/レンガ送り @メンバー")}
            if target.get("uid") == uid:
                return {"ok": True, "text": L("自己送自己没意思，砖还在你手里。", "自分には送れません。")}
            brick, err = _brick_pick(u, arg, rng, ja)
            if err: return {"ok": True, "text": err}
            if not brick:
                return {"ok": True, "text": L(f"{name}手里没砖，先 /抽闷砖。", "レンガがありません。")}
            u["inv"].remove(brick[0])
            tu = _brick_user(users, f"{gk}:{target['uid']}")
            tu["inv"].append(brick[0])
            return {"ok": True, "text": L(f"🎁 {name}送给{target.get('name','群友')}一块{brick[1]}【{brick[0]}】，对方现有{len(tu['inv'])}块。",
                                           f"🎁 {name}から{target.get('name','メンバー')}へ{brick[1]}【{bn(brick[0])}】をプレゼント。")}
        if cmd in ("偷闷砖", "抢闷砖"):
            verb = "偷" if cmd == "偷闷砖" else "抢"
            target, only_bot = target_of()
            if only_bot:
                return {"ok": True, "text": L(f"想{verb}我的砖？我没砖，只有菜单😏", "私のレンガはありません。")}
            if not target:
                return {"ok": True, "text": L(f"{verb}谁的？/{verb}闷砖 @群友。", f"誰から？")}
            if target.get("uid") == uid:
                return {"ok": True, "text": L(f"自己{verb}自己，左手倒右手，没意思。", "自分からは取れません。")}
            if not rb and u.get("last_steal") and t - u["last_steal"] < 600:
                return {"ok": True, "text": L(f"刚{verb}过，{'风紧，' if verb=='偷' else '先歇口气，'}{int(600-(t-u['last_steal']))}秒后再动手（偷抢共享冷却10分钟）。",
                                               "クールダウン中（10分）。")}
            if not rb and u.get("steals", 0) >= 3:
                return {"ok": True, "text": L("今天偷抢满3次了，收手吧，明天凌晨4点刷新。", "今日は3回まで。")}
            tu = _brick_user(users, f"{gk}:{target['uid']}")
            _brick_day_reset(tu)
            if not tu["inv"]:
                return {"ok": True, "text": L(f"{target.get('name','群友')}还没有砖，{verb}了个寂寞，冷却不算。",
                                               f"{target.get('name','メンバー')}はレンガを持っていません。")}
            if not rb and tu.get("immune_until", 0) > t:
                return {"ok": True, "text": L(f"{target.get('name','群友')}刚被下过手，1小时免疫中，换个人吧。冷却不算。",
                                               "免疫中（1時間）。")}
            # 动手: 冷却/次数照算(含护砖符挡下)
            u["last_steal"] = t; u["steals"] = u.get("steals",0)+1
            if _brick_guard_consume(target["uid"]):
                return {"ok": True, "text": L(f"🛡️ {name}想{verb}{target.get('name','群友')}的砖，被护砖符挡下了！符失效，{name}无功而返（不触发反噬，冷却照算）。",
                                               f"🛡️ 守り札に阻まれた！")}
            strongest = max(tu["inv"], key=lambda n: [b[0] for b in BRICK_TYPES].index(n))
            pct = BRICK_STEAL_PCT[strongest] + (10 if u["inv"] else 0)
            if rng.random() * 100 < pct:
                got = rng.choice(tu["inv"])
                tu["inv"].remove(got); u["inv"].append(got)
                tu["immune_until"] = t + 3600
                gb = next(b for b in BRICK_TYPES if b[0] == got)
                return {"ok": True, "text": L(
                    f"{'🤫' if verb=='偷' else '💪'} {name}{'悄悄摸走' if verb=='偷' else '明着夺走'}了{target.get('name','群友')}一块{gb[1]}【{got}】！{target.get('name','群友')}1小时免疫，{name}现有{len(u['inv'])}块。",
                    f"{name}は{target.get('name','メンバー')}から{gb[1]}【{bn(got)}】を奪った！")}
            # 失败反噬随机一种(条件不满足换其他)
            options = ["claim", "knock"]
            if u["inv"]:
                options += ["reverse", "smash"]
            kind = rng.choice(options)
            tname = target.get("name", "群友")
            if kind == "reverse":
                lost = rng.choice(u["inv"]); u["inv"].remove(lost); tu["inv"].append(lost)
                return {"ok": True, "text": L(f"😱 {verb}砖不成反被{verb}！{tname}反手{'摸走' if verb=='偷' else '夺走'}了{name}一块【{lost}】。",
                                               f"😱 逆に【{bn(lost)}】を取られた！")}
            if kind == "smash":
                lost = rng.choice(u["inv"]); u["inv"].remove(lost)
                return {"ok": True, "text": L(f"🦶 {name}{verb}砖失手，一块【{lost}】砸在自己脚上碎了。",
                                               f"🦶 【{bn(lost)}】が足に落ちて割れた。")}
            if kind == "claim":
                amt = BRICK_CLAIM[strongest]
                bal = run_args("economy.py", ["balance", "--name", name, "--uid", uid])
                have = bal.get("balance") if bal.get("ok") else None
                pay = amt if have is None else max(0, min(amt, have))
                if pay > 0:
                    r1 = run_args("economy.py", ["adjust", "--name", name, "--uid", uid,
                                                 "--delta", str(-pay)])
                    if r1.get("ok"):
                        run_args("economy.py", ["adjust", "--name", tname,
                                               "--uid", target["uid"], "--delta", str(pay)])
                    else:
                        pay = 0
                return {"ok": True, "text": L(
                    f"💸 {name}{'偷砖被抓现行' if verb=='偷' else '抢砖不成'}，{tname}索赔{amt}金币，{name}赔了{pay}金币" +
                    ("（余额不足，赔到0不欠债）。" if pay < amt else "。"),
                    f"💸 {'捕まって' if verb=='偷' else '奪い損ねて'}{pay}コイン賠償。")}
            # knock: 被对方敲, 时长按其最强砖一半
            sb = next(b for b in BRICK_TYPES if b[0] == strongest)
            dur = rng.randint(sb[5], sb[6])
            secs = max(3, dur // 2)
            state.setdefault("ransom", {})[f"{gk}:{uid}"] = {
                "until": t+secs, "name": name, "raw_id": ctx.get("raw_id")}
            return {"ok": True,
                    "text": L(f"🧱 {name}{'偷砖被发现，' + tname + '顺手' if verb=='偷' else '抢砖没抢过，' + tname + '反手'}一记【{strongest}】敲回来，{name}{'本来要' if hint else ''}禁言{_fmt_dur(secs)}。{hint}",
                              f"🧱 {'見つかって' if verb=='偷' else '奪い損ねて'}【{bn(strongest)}】で殴り返された、ミュート{_fmt_dur_ja(secs)}。{hint}"),
                    "action": {"type": "mute", "target_raw_id": ctx.get("raw_id"),
                               "target_uid": uid, "target_name": name, "secs": secs}}
        # 敲闷砖
        brick, err = _brick_pick(u, arg, rng, ja)
        if err: return {"ok": True, "text": err}
        if not brick:
            return {"ok": True, "text": L(f"{name}手里没砖，先 /抽闷砖 再敲。", "レンガがありません。/レンガ引き から。")}
        if not rb and u.get("last_knock") and t - u["last_knock"] < 60:
            return {"ok": True, "text": L(f"刚敲完，手还麻着，{int(60-(t-u['last_knock']))}秒后再敲。",
                                           "クールダウン中。")}
        if not rb and u.get("knocks", 0) >= 5:
            return {"ok": True, "text": L("今天敲满5次了，砖厂下班，明天凌晨4点刷新。", "今日は5回まで。")}
        target, only_bot = target_of()
        if target is None and only_bot:
            return {"ok": True, "text": L("想敲我？砖我先没收了😏 机器人敲不晕，换个人敲。", "私には効きません。")}
        if target is None:
            target = next((p for p in (ctx.get("prev_speakers") or [])
                           if p.get("uid") != uid and not p.get("bot")), None)
        if not target:
            return {"ok": True, "text": L("楼上没人可敲，@一个人再敲吧。", "直前の発言者がいません。@してください。")}
        if target.get("uid") == uid:
            return {"ok": True, "text": L("敲自己算什么本事，砖留着敲别人。", "自分は殴れません。")}
        if target.get("owner"):
            return {"ok": True, "text": L(f"【{brick[0]}】飞到一半拐弯了——群主有护体，敲不晕。砖还在，换个人吧。",
                                           "オーナーには効きません。レンガは無事。")}
        u["inv"].remove(brick[0]); u["last_knock"] = t; u["knocks"] = u.get("knocks",0)+1
        roll = rng.random() * 100
        dur = brick[5] + rng.randint(0, brick[6]-brick[5])
        if roll < brick[3]:
            crit = rng.random() * 100 < 8
            secs = min(dur*2 if crit else dur, 300)
            state.setdefault("ransom", {})[f"{gk}:{target['uid']}"] = {
                "until": t+secs, "name": target.get("name"), "raw_id": target.get("raw_id")}
            return {"ok": True,
                    "text": L(f"{'💥暴击！' if crit else ''}{name}的{brick[1]}【{brick[0]}】敲晕了{target.get('name','群友')}，{'本来要' if hint else ''}禁言{_fmt_dur(secs)}。{hint}",
                              f"{'💥クリティカル！' if crit else ''}{name}の{brick[1]}【{bn(brick[0])}】が{target.get('name','メンバー')}に命中、ミュート{_fmt_dur_ja(secs)}。{hint}"),
                    "action": {"type": "mute", "target_raw_id": target.get("raw_id"),
                               "target_uid": target["uid"], "target_name": target.get("name"), "secs": secs}}
        if roll < brick[3] + brick[4]:
            secs = max(5, dur//2)
            state.setdefault("ransom", {})[f"{gk}:{uid}"] = {
                "until": t+secs, "name": name, "raw_id": ctx.get("raw_id")}
            return {"ok": True,
                    "text": L(f"😵失手了！{brick[0]}反弹回来，{name}自己被敲晕，{'本来要' if hint else ''}禁言{_fmt_dur(secs)}。{hint}",
                              f"😵 失敗！{bn(brick[0])}が跳ね返って{name}がミュート{_fmt_dur_ja(secs)}。{hint}"),
                    "action": {"type": "mute", "target_raw_id": ctx.get("raw_id"),
                               "target_uid": uid, "target_name": name, "secs": secs}}
        return {"ok": True, "text": L(f"啪！{name}的【{brick[0]}】敲在{target.get('name','群友')}头上碎成了渣，对方摸了摸头，毫发无伤。",
                                       f"パン！【{bn(brick[0])}】は{target.get('name','メンバー')}の頭で砕けた。無傷。")}
    return with_state(work)

def brick_step(ctx):
    """埋砖踩中检查(ambient钩子调用): 发言者随机踩中, 埋砖者/机器人不踩。"""
    gk, uid, name = ctx.get("group_key",""), ctx.get("uid",""), ctx.get("name","群友")
    ja = ctx.get("menu_lang") == "ja"
    rng = _brick_rng()
    def work(state):
        buried_map = state.setdefault("brick_buried", {})
        brec = buried_map.get(gk)
        if not brec:
            return {"ok": True, "text": ""}
        t = time.time()
        users = state.setdefault("brick", {})
        if brec.get("until", 0) <= t:
            owner = _brick_user(users, f"{gk}:{brec['by_uid']}")
            owner["inv"].append(brec["brick"])
            buried_map.pop(gk, None)
            return {"ok": True, "text": ""}
        if uid == brec["by_uid"] or ctx.get("is_bot"):
            return {"ok": True, "text": ""}
        if rng.random() >= 0.35:
            return {"ok": True, "text": ""}
        buried_map.pop(gk, None)
        brick = next(b for b in BRICK_TYPES if b[0] == brec["brick"])
        secs = max(3, rng.randint(brick[5], brick[6]) // 2)
        hint = mute_hint(ctx, "ja" if ja else "zh")
        state.setdefault("ransom", {})[f"{gk}:{uid}"] = {
            "until": t+secs, "name": name, "raw_id": ctx.get("raw_id")}
        text = (f"🕳️ {name}踩中了{brec['by_name']}埋的{brick[1]}【{brick[0]}】，"
                f"{'本来要' if hint else ''}被敲晕禁言{_fmt_dur(secs)}。{hint}") if not ja else \
               (f"🕳️ {name}が{brec['by_name']}の埋めた{brick[1]}【{_brick_name(brick[0], True)}】を踏んだ、ミュート{_fmt_dur_ja(secs)}。{hint}")
        return {"ok": True, "text": text,
                "action": {"type": "mute", "target_raw_id": ctx.get("raw_id"),
                           "target_uid": uid, "target_name": name, "secs": secs}}
    return with_state(work)


def _raw_hash(ctx):
    raw = ctx.get("raw_id")
    if raw in (None, ""):
        return ""
    return hashlib.sha256(str(raw).encode()).hexdigest()[:16]

REDEEM_GAMES = {
    "hanshuang": {"name": "寒霜", "kid_label": "区", "kid_word": "区号",
                  "prompt_cmd": "自动兑换添加",
                  "env": "WOS_REDEEM_REGISTRY_PATH",
                  "file": "wos_redeem_registry.json",
                  "script": "wos_redeem.py"},
    "wujin": {"name": "无尽", "kid_label": "王国", "kid_word": "王国",
              "prompt_cmd": "无尽自动兑换添加",
              "env": "WJDR_REDEEM_REGISTRY_PATH",
              "file": "wjdr_redeem_registry.json",
              "script": "wjdr_redeem.py"},
}

def _redeem_reg_path(game="hanshuang"):
    g = REDEEM_GAMES[game]
    return os.environ.get(g["env"]) or os.path.join(BASE, "data", g["file"])

def _redeem_load_reg(game="hanshuang"):
    """登记表 list; 文件不存在=[]; 读不出来/格式坏=None(不乱改)。"""
    try:
        reg = json.load(open(_redeem_reg_path(game), encoding="utf-8"))
        return reg if isinstance(reg, list) else None
    except FileNotFoundError:
        return []
    except Exception:
        return None

def _redeem_mine(reg, ctx):
    """只按账号身份匹配名下登记, 不按昵称(防冒充)。"""
    platform = str(ctx.get("platform") or "qq").lower()
    uid = str(ctx.get("uid") or "")
    raw_hash = _raw_hash(ctx)
    mine = []
    for e in reg:
        if not isinstance(e, dict):
            continue
        idents = e.get("identities") or []
        if isinstance(idents, dict):
            idents = [idents]
        if e.get("uid") or e.get("raw_hash"):
            idents = list(idents) + [{"platform": e.get("platform"),
                                      "uid": e.get("uid"),
                                      "raw_hash": e.get("raw_hash")}]
        for ident in idents:
            if not isinstance(ident, dict):
                continue
            i_uid = str(ident.get("uid") or "")
            i_raw = str(ident.get("raw_hash") or "")
            i_platform = str(ident.get("platform") or "").lower()
            # uid 是跨平台绑定后的主账号哈希, 任一平台查都认;
            # raw_hash 是本平台 openid/账号id 哈希, 须同平台才认
            if (uid and i_uid and i_uid == uid) or \
               (raw_hash and i_platform == platform and
                    (i_raw == raw_hash or i_uid == raw_hash)):
                mine.append(e)
                break
    return mine

def _redeem_mask(pid):
    pid = str(pid or "")
    return "****" + pid[-4:] if len(pid) > 4 else "****"


# ---------- 自动兑换通知跟随(2026-12-24 锐锐定) ----------
# 结果/验证码提醒发到本人最后查状态的地方; 按人+游戏系+登记号分开
# 记: 私信号默认固定私信、各群号默认跟随各自登记群, 不合并拽走;
# 私信开启跟随/固定私信才统一该系全部号; 群里「固定」只固定当前通知在本群的号。
# 状态存 redeem_notify.py 的本地文件, 纯本地模式同样生效。
def _rn():
    import redeem_notify
    return redeem_notify

def _notify_dest(ctx):
    platform = str(ctx.get("platform") or "qq").lower()
    if ctx.get("group_kind") == "c2c":
        return f"{platform}:c2c"
    gk = str(ctx.get("group_key") or "")
    if gk.startswith(("dc:", "tg:", "wechat:", "qq:")):
        return gk
    if platform == "qq" and gk and not gk.startswith("c2c:"):
        return f"qq:{gk}"
    if platform == "wechat" and gk:
        return f"wechat:{gk}"
    if gk:
        return f"{platform}:{gk}"
    return f"{platform}:group"

def _notify_identities(ctx):
    platform = str(ctx.get("platform") or "qq").lower()
    ident = {"platform": platform, "uid": str(ctx.get("uid") or ""),
             "raw_hash": _raw_hash(ctx)}
    if ctx.get("raw_id") and ctx.get("group_kind") != "c2c":
        ident["mention_id"] = str(ctx["raw_id"])
    return [ident]

def _mys_mine(ctx):
    """本人米哈游登记条目(只读登记表判已登记/来源, 不碰 cookie)。"""
    cands = [os.environ.get("MYS_REDEEM_REGISTRY"),
             os.path.join(BASE, "data", "mys_redeem_registry.json"),
             os.path.join(BASE, "core", "data", "mys_redeem_registry.json")]
    reg = []
    for p in cands:
        if p and os.path.exists(p):
            try:
                reg = json.load(open(p, encoding="utf-8"))
            except Exception:
                reg = []
            break
    if not isinstance(reg, list):
        return []
    mine = _redeem_mine(reg, ctx)
    if ctx.get("is_owner"):
        mine += [e for e in reg if isinstance(e, dict) and e.get("master")
                 and e not in mine]
    return mine

def _registered_families(ctx):
    fams = []
    if _mys_mine(ctx):
        fams.append("mys")
    for gm in ("hanshuang", "wujin"):
        reg = _redeem_load_reg(gm)
        if reg and _redeem_mine(reg, ctx):
            fams.append(gm)
    return fams

def _notify_source(ctx, family):
    """该系登记来源(默认通知地/隐私判定): 取名下条目的 source_group。"""
    entries = _mys_mine(ctx) if family == "mys" else \
        _redeem_mine(_redeem_load_reg(family) or [], ctx)
    for e in entries:
        src = str(e.get("source_group") or "").strip()
        if src:
            return src
    return _notify_dest(ctx)

def _notify_accounts(ctx, family):
    """名下该系全部登记号 -> [{key,label,source_dest}], 按号记通知。
    label=游戏昵称…ID后4位, 状态多行显示用。"""
    entries = _mys_mine(ctx) if family == "mys" else \
        _redeem_mine(_redeem_load_reg(family) or [], ctx)
    rn = _rn()
    out = []
    for e in entries:
        game = e.get("game") or family
        pid = str(e.get("player_id") or "")
        nick = str(e.get("game_nickname") or e.get("nickname")
                   or "").strip()
        label = f"{nick}…{pid[-4:]}" if nick and pid else \
            (f"…{pid[-4:]}" if pid else nick)
        out.append({"key": rn.account_key(
                        game, pid,
                        f"{e.get('source_group') or ''}:{nick}"),
                    "label": label,
                    "source_dest": str(e.get("source_group") or "")
                    or _notify_dest(ctx),
                    "raw_source": str(e.get("source_group") or "")})
    return out

def _dest_display_name(dest):
    """通知地具体群/频道名(只私信查看本人时展示): 按 codes_routing
    匹配 group_openid/channel_id/chat_id -> name; 微信 dest 本身带群名。"""
    d = str(dest or "")
    if d.startswith("wechat:") and len(d) > 7:
        return d[7:]
    suffix = d.split(":", 1)[1] if ":" in d else ""
    if not suffix:
        return ""
    try:
        path = os.environ.get("CODES_ROUTING_PATH") or os.path.join(
            BASE, "data", "codes_routing.json")
        routing = json.load(open(path, encoding="utf-8"))
        for g in routing.get("groups") or []:
            for k in ("group_openid", "channel_id", "chat_id"):
                if str(g.get(k) or "") == suffix and g.get("name"):
                    return str(g["name"])
    except Exception:
        pass
    return ""

def _notify_pref_label(ctx, pref, ja=False):
    """状态通知地文案: 当前群跟随/固定写本群(频道), 私信固定写
    私信; 其他群固定号: 私信查看显示具体群/频道名(本人的),
    群里查看只写其他群/其他频道, 防泄群成员关系。"""
    rn = _rn()
    dest = str((pref or {}).get("dest") or "")
    mode = (pref or {}).get("mode")
    mode_zh = "跟随" if mode == "follow" else "固定"
    mode_ja = "追従" if mode == "follow" else "固定"
    if rn.is_private_dest(dest):
        return f"DM（{mode_ja}）" if ja else f"私信（{mode_zh}）"
    cur = _notify_dest(ctx)
    is_dc = dest.startswith("dc:")
    if dest == cur:
        if mode == "follow":
            return mode_ja if ja else mode_zh  # 跟随到当前地省略本群
        if ja:
            return f"{'このチャンネル' if is_dc else 'このグループ'}（固定）"
        return f"{'本频道' if is_dc else '本群'}（固定）"
    if ctx.get("group_kind") == "c2c":
        name = _dest_display_name(dest)
        if name:
            return f"{name}（{mode_ja if ja else mode_zh}）"
    if ja:
        return f"{'他のチャンネル' if is_dc else '他のグループ'}（{mode_ja}）"
    return f"{'其他频道' if is_dc else '其他群'}（{mode_zh}）"

def _register_notify_hint(ctx, ja=False):
    """登记成功通知口径一句: 群登记默认跟随/固定写法;
    私信登记默认固定私信/跟随写法。"""
    if ctx.get("group_kind") == "c2c":
        return ("通知先はデフォルトでDMに固定です。追従したい場合は "
                "/自動交換 追従。" if ja else
                "通知默认固定私信；想跟随发 /自动兑换 跟随"
                "（开启后去群/频道查一次状态就跟过去）。")
    return ("通知先はデフォルトで追従します：今後 /自動交換 の状態を"
            "確認した場所に結果が届きます。ここに固定したい場合は "
            "/自動交換 固定。" if ja else
            "通知默认跟随：之后在哪查自动兑换状态，结果就发哪；"
            "想钉在本群发 /自动兑换 固定。")

def _notify_line(ctx, family, ja=False):
    """查状态顺带更新跟随号通知地; 全跟随时通知地即查状态处, 整行省略;
    含固定号才显示: 各号一致一行, 不一致按号多行。"""
    try:
        accounts = _notify_accounts(ctx, family)
        if not accounts:
            return ""
        got = _rn().touch_accounts(_notify_identities(ctx), family,
                                   _notify_dest(ctx), accounts)
    except Exception:
        return ""
    if not got:
        return ""
    if all((pref or {}).get("mode") == "follow" for _, pref in got):
        return ""
    dest = _notify_dest(ctx)
    labels = [_notify_pref_label(ctx, pref, ja) for _, pref in got]
    if len(set(labels)) == 1:
        return f"通知：{labels[0]}" if not ja else f"通知先：{labels[0]}"
    return "\n".join(
        (f"{acc['label']} 通知：{label}" if not ja
         else f"{acc['label']} 通知先：{label}")
        for (acc, _), label in zip(got, labels))

def _notify_options(ctx, ja=False):
    """私信通知选项: 只对已登记的人展示, 没登记隐藏全部选项。"""
    if ctx.get("group_kind") != "c2c":
        return ""
    if not _registered_families(ctx):
        return ""
    if ja:
        return ("通知設定：/自動交換 追従（オンにした後、通知したい"
                "グループ/チャンネルで一度状態を確認すると通知先が"
                "そこへ移ります。DMで確認すればDMに戻ります）／"
                "/自動交換 DM（DMに固定）")
    return ("通知设置：/自动兑换 跟随（开启后去想收通知的群/频道"
            "查一次状态，通知就跟到那里；私信查则跟回私信）／"
            "/自动兑换 私信（固定私信）")

_NOTIFY_FAMILY_WORDS = (("原神", "mys"), ("星铁", "mys"), ("绝区零", "mys"),
                        ("崩坏三", "mys"), ("崩三", "mys"), ("米哈游", "mys"),
                        ("寒霜", "hanshuang"), ("无尽冬日", "wujin"),
                        ("无尽", "wujin"), ("ホワサバ", "hanshuang"),
                        ("genshin", "mys"), ("starrail", "mys"),
                        ("zzz", "mys"), ("bh3", "mys"))

def _handle_notify_cmd(ctx, arg):
    """通知模式指令: 只认省略版 /自动兑换 跟随|私信(可带游戏名,
    前后都行), 日文 追従|DM、英文 follow|dm 同理; 原「通知 跟随」
    写法不保留。群/频道 /自动兑换 固定(日文 固定/英文 fixed)
    只固定当前通知地就是本群/频道的号, 旧「通知到这里」不认; 私信发
    「固定」不新增语义, 按未知子命令交回。没登记不露选项。
    返回 dict 或 None(不是通知指令)。"""
    t = (arg or "").strip()
    ja = ctx.get("menu_lang") == "ja"
    mode = None
    rest = ""
    words = r"(跟随|跟隨|追従|follow|固定私信|私信|私訊|DM|dm|固定|fixed)"
    m = re.fullmatch(words + r"\s*(.*)", t)
    if m:
        word, rest = m.group(1), (m.group(2) or "").strip()
    else:
        # 「寒霜 跟随」游戏名在前也认; 只认已知游戏名, 不撞其他子命令
        m2 = re.fullmatch(r"(原神|星铁|星鐵|绝区零|絕區零|崩坏三|"
                          r"崩壞三|崩三|米哈游|米哈遊|寒霜|无尽冬日|"
                          r"無盡冬日|无尽|無盡|ホワサバ|genshin|"
                          r"starrail|zzz|bh3)\s*" + words, t)
        if not m2:
            return None
        rest, word = m2.group(1), m2.group(2)
    if rest and rest not in tuple(w for w, _ in _NOTIFY_FAMILY_WORDS) \
            and rest not in ("星鐵", "絕區零", "崩壞三", "米哈遊",
                             "無盡冬日", "無盡"):
        return None  # 模式词后只许带游戏名, 不吞其他子命令
    if word in ("跟随", "跟隨", "追従", "follow"):
        mode = "follow"
    elif word in ("私信", "私訊", "固定私信", "DM", "dm"):
        mode = "private"
    elif word in ("固定", "fixed"):
        if ctx.get("group_kind") == "c2c":
            return None  # 私信「固定」不新增语义, 交回未知子命令处理
        mode = "fixed_here"
    else:
        return None
    family = None
    for word, fam in _NOTIFY_FAMILY_WORDS:
        if word in rest:
            family = fam
            break
    registered = _registered_families(ctx)
    targets = [family] if family else registered
    targets = [f for f in targets if f in registered]
    if not targets:
        # 没登记隐藏通知选项, 只给登记指引
        return {"ok": True, "text":
                ("あなた名義の自動交換登録がまだありません。先に登録して"
                 "ください。" if ja else
                 "你名下还没查到自动兑换登记，先登记了再设置通知吧。")}
    platform = str(ctx.get("platform") or "qq").lower()
    dest = _notify_dest(ctx)
    lines = []
    fixed_any = False
    for fam in targets:
        src = _notify_source(ctx, fam)
        accounts = _notify_accounts(ctx, fam)
        if mode == "follow":
            pref = _rn().set_pref(_notify_identities(ctx), fam,
                                  "follow", dest, src, accounts)
        elif mode == "private":
            pref = _rn().set_pref(_notify_identities(ctx), fam, "fixed",
                                  f"{platform}:c2c", src, accounts)
        else:  # fixed_here: 只固定当前通知地就是本群/频道的号
            # 全跟随时查状态已把全部号跟到本群 -> 全固定; 混合时
            # 私信固定/别群号的当前通知地不在本群, 不动。
            rn = _rn()
            local = [a for a in accounts
                     if rn.peek(_notify_identities(ctx), fam,
                                a.get("source_dest") or "",
                                a["key"]).get("dest") == dest]
            if not local:
                continue
            pref = _rn().set_accounts_fixed(
                _notify_identities(ctx), fam, dest, local, accounts)
            fixed_any = True
        name = _rn().FAMILY_NAMES.get(fam, fam)
        label = _notify_pref_label(ctx, pref, ja)
        lines.append(f"{name}通知：{label}" if not ja
                     else f"{name}通知先：{label}")
    if mode == "fixed_here" and not fixed_any:
        return {"ok": True, "text":
                ("現在このグループ/チャンネルに通知先がある"
                 "アカウントがありません。全体を変えたい場合はDMで"
                 "設定してください。" if ja else
                 "当前没有通知在本群的号，不固定别处的号；想统一"
                 "全部号去私信发 /自动兑换 跟随 或 /自动兑换 私信。")}
    if mode == "follow" and ctx.get("group_kind") == "c2c":
        lines.append("之后去想收通知的群/频道查一次 /自动兑换 状态，"
                     "通知就跟到那里；在私信查就跟回私信。" if not ja else
                     "通知したいグループ/チャンネルで一度状態を確認すると"
                     "通知先が移ります。")
    return {"ok": True, "text": "\n".join(lines)}

# 连续添加追问状态的内部指令名(qq.mjs fast_prompt 存这个, 10分钟过期)
REDEEM_PROMPT_CMD = "自动兑换添加"
REDEEM_PROMPT_CMDS = {"自动兑换添加": "hanshuang", "无尽自动兑换添加": "wujin",
                      "自动兑换选游戏": None}
REDEEM_EXIT_WORDS = ("完成", "好了", "取消", "结束", "不用了", "没有了",
                     "完了", "終わり", "キャンセル", "done", "cancel", "finish")


def _mys_redeem_cmd(ctx, arg, brief=False):
    """米哈游自动兑换(2026-12-22, 绝区零/崩坏三2026-12-24预留转正式):
    cookie 登记邮箱最推荐/私信带绑定码
    也可以, 群里只做说明/状态/绑定/注销, 绝不在群里收 cookie。
    返回 dict 或 None(不归我管)。"""
    arg = (arg or "").strip()
    words = arg.split()
    game = None
    rest = arg
    for word, g in (("原神", "genshin"), ("星铁", "starrail"),
                    ("绝区零", "zzz"), ("崩坏三", "bh3"), ("崩三", "bh3"),
                    ("genshin", "genshin"), ("starrail", "starrail"),
                    ("zzz", "zzz"), ("bh3", "bh3")):
        if arg == word or arg.startswith(word + " "):
            game, rest = g, arg[len(word):].strip()
            break
    platform = str(ctx.get("platform") or "qq").lower()
    uid = str(ctx.get("uid") or "")
    raw_hash = _raw_hash(ctx)
    src = str(ctx.get("group_key") or "")
    if ctx.get("group_kind") == "c2c":
        src = "qq:c2c"
    elif src and not src.startswith(("qq:", "dc:", "wechat:")):
        src = f"qq:{src}" if platform == "qq" else src
    def run_mys(*args):
        try:
            out = subprocess.run(["python3", (os.path.join(BASE, "mys_redeem.py") if os.path.exists(os.path.join(BASE, "mys_redeem.py")) else os.path.join(BASE, "core", "mys_redeem.py")),
                                  *args], capture_output=True, text=True,
                                 timeout=60)
            return out.stdout.strip() or "自动兑换脚本没回话，稍后再试。"
        except Exception:
            return "自动兑换脚本出错，稍后再试。"
    if "cookie_token=" in arg or "ltoken=" in arg:
        # cookie 三路: 邮箱(推荐)/私聊带绑定码/群里不绑提醒撤回
        if ctx.get("group_kind") != "c2c":
            return {"ok": True, "text": "⚠️ 不要在群里发 cookie！这条赶紧撤回，"
                    "cookie 已经暴露、去米游社换新 cookie，旧的作废我不登记。"
                    "登记走邮箱（最推荐）或私信带绑定码：发 /自动兑换 绑定码 生成码，"
                    "再按说明发邮件或私信发我。"}
        try:
            out = subprocess.run(
                ["python3", (os.path.join(BASE, "mys_redeem.py") if os.path.exists(os.path.join(BASE, "mys_redeem.py")) else os.path.join(BASE, "core", "mys_redeem.py")), "register-dm"],
                input=json.dumps({"subject": arg, "body": arg,
                                  "uid": uid, "raw_hash": raw_hash}),
                capture_output=True, text=True, timeout=90)
            text = out.stdout.strip() or "登记脚本没回话，稍后再试。"
        except Exception:
            text = "登记脚本出错，稍后再试。"
        return {"ok": True, "text": text + "\n（提醒：私聊 cookie 平台可见，"
                "下次推荐邮箱登记；这条消息建议删掉。）"}
    if words and words[0] in ("绑定码", "bindcode"):
        return {"ok": True, "text": run_mys(
            "bindcode-gen", "--platform", platform, "--uid", uid,
            "--raw-hash", raw_hash, "--nickname", str(ctx.get("name") or ""),
            "--source-group", src)}
    if words and words[0] in ("绑定", "bind"):
        if len(words) < 2:
            return {"ok": True, "text": "发 /自动兑换 绑定 <登记回信里的绑定码>。"}
        return {"ok": True, "text": run_mys(
            "bind", "--platform", platform, "--uid", uid,
            "--raw-hash", raw_hash, "--nickname", str(ctx.get("name") or ""),
            "--source-group", src, "--claim", words[1])}
    if rest in ("注销", "取消", "删除", "unregister") or \
            (words and words[0] in ("注销", "取消登记")):
        args = ["unregister", "--platform",
                "owner" if ctx.get("is_owner") else platform,
                "--uid", uid, "--raw-hash", raw_hash]
        if game:
            args += ["--game", game]
        return {"ok": True, "text": run_mys(*args)}
    if game or rest in ("原神星铁", "米哈游", "绝区零崩坏三"):
        if rest in ("", "查看", "状态", "说明", "登记", "帮助", "help"):
            text = run_mys(
                "status", "--platform",
                "owner" if ctx.get("is_owner") else platform,
                "--uid", uid, "--raw-hash", raw_hash,
                *(["--brief"] if brief else []))
            if _mys_mine(ctx):
                line = _notify_line(ctx, "mys",
                                    ctx.get("menu_lang") == "ja")
                if line:
                    text += "\n" + line
                if not brief:
                    opt = _notify_options(ctx,
                                          ctx.get("menu_lang") == "ja")
                    if opt:
                        text += "\n" + opt
            return {"ok": True, "text": text}
        return {"ok": True, "text": "米哈游自动兑换不在群里收 cookie，"
                "群里发了作废。发 /自动兑换 原神 看登记办法：邮箱最推荐，"
                "私信带绑定码也可以（私聊平台可见）。"
                "绝区零/崩坏三已正式巡查，登记时一并存、新码自动兑。"}
    return None


def _redeem_group_games(ctx):
    """本群可自动兑换的游戏(按 codes_routing 路由): 单游戏群直接登记
    该游戏, 兼顾群(寒霜+无尽/原神+无尽)须区分, 私聊须带游戏名。
    路由查不到时按 group_kind 兜底: wos=寒霜(Discord寒霜服), 其余空。"""
    platform = str(ctx.get("platform") or "qq").lower()
    gk = str(ctx.get("group_key") or "")
    try:
        routing = json.load(open(os.path.join(BASE, "data",
                                              "codes_routing.json"),
                                 encoding="utf-8"))
        for g in routing.get("groups") or []:
            ch = g.get("channel")
            match = (ch == "qq" and platform == "qq"
                     and g.get("group_openid") == gk) or \
                    (ch == "discord" and platform == "dc"
                     and gk == f"dc:{g.get('channel_id')}") or \
                    (ch == "wechat" and platform == "wechat"
                     and gk in (g.get("name"), f"wechat:{g.get('name')}"))
            if match:
                return [x for x in (g.get("games") or [])
                        if x in REDEEM_GAMES]
    except Exception:
        pass
    if ctx.get("group_kind") == "wos":
        return ["hanshuang"]
    return []


def _redeem_all_games(ctx):
    """本群全部兑换游戏(含原神/星铁): 路由优先, group_kind 兜底。
    私聊四款都有。"""
    if ctx.get("group_kind") == "c2c":
        return ["genshin", "starrail", "hanshuang", "wujin"]
    platform = str(ctx.get("platform") or "qq").lower()
    gk = str(ctx.get("group_key") or "")
    try:
        routing = json.load(open(os.path.join(BASE, "data",
                                              "codes_routing.json"),
                                 encoding="utf-8"))
        for g in routing.get("groups") or []:
            ch = g.get("channel")
            match = (ch == "qq" and platform == "qq"
                     and g.get("group_openid") == gk) or \
                    (ch == "discord" and platform == "dc"
                     and gk == f"dc:{g.get('channel_id')}") or \
                    (ch == "wechat" and platform == "wechat"
                     and gk in (g.get("name"), f"wechat:{g.get('name')}"))
            if match:
                return [x for x in (g.get("games") or [])
                        if x in ("genshin", "starrail", "zzz", "bh3",
                                 "hanshuang", "wujin")]
    except Exception:
        pass
    kind = ctx.get("group_kind")
    if kind == "wos":
        return ["hanshuang"]
    if kind == "mixed":
        return ["genshin", "wujin"]
    return ["genshin", "starrail"]


def _redeem_is_mixed(ctx, games):
    """兼顾多个游戏系(原神/星铁系 + 寒霜/无尽系)或私聊:
    只展示绑定状态+子命令, 不堆说明(2026-12-24 锐锐定)。
    单系群(只有原神星铁/只有寒霜无尽)直接说明、省子命令。"""
    if ctx.get("group_kind") == "c2c":
        return True
    acg = any(g in ("genshin", "starrail", "zzz", "bh3") for g in games)
    wos = any(g in ("hanshuang", "wujin") for g in games)
    return acg and wos


def _redeem_overview(ctx, lang, games):
    """私聊/兼顾群总览: 各游戏绑定状态(简版) + 子命令清单。"""
    parts = []
    if any(g in ("genshin", "starrail") for g in games):
        mys = _mys_redeem_cmd(ctx, "原神", brief=True)
        if mys:
            parts.append(mys["text"])
    for gm in ("hanshuang", "wujin"):
        if gm in games:
            parts.append(wos_redeem_self(ctx, lang, gm, brief=True)["text"])
    subs = []
    if "genshin" in games:
        subs.append("/自动兑换 原神  原神登记说明/状态")
    if "starrail" in games:
        subs.append("/自动兑换 星铁  星铁登记说明/状态")
    if any(g in ("genshin", "starrail", "zzz", "bh3") for g in games):
        subs.append("/自动兑换 绝区零  绝区零登记说明/状态")
        subs.append("/自动兑换 崩坏三  崩坏三登记说明/状态")
        subs.append("/自动兑换 绑定码  生成绑定码（米哈游邮箱登记用）")
    if "hanshuang" in games:
        subs.append("/自动兑换 寒霜 玩家ID 区号  登记寒霜")
    if "wujin" in games:
        subs.append("/自动兑换 无尽 角色ID 王国  登记无尽")
    if any(g in ("genshin", "starrail") for g in games):
        subs.append("/自动兑换 注销  注销米哈游登记（四款一起）")
    parts.append("子命令：\n" + "\n".join(subs))
    opt = _notify_options(ctx, ctx.get("menu_lang") == "ja")
    if opt:
        parts.append(opt)
    return "\n\n".join(parts)


def _redeem_parse_game(arg):
    """参数开头游戏名 -> (game或None, 剩余参数)。"""
    t = (arg or "").strip()
    for word, game in (("寒霜", "hanshuang"), ("无尽冬日", "wujin"),
                       ("无尽", "wujin"), ("hanshuang", "hanshuang"),
                       ("wujin", "wujin"), ("ホワサバ", "hanshuang")):
        if t == word:
            return game, ""
        if t.startswith(word + " ") or t.startswith(word + "　"):
            return game, t[len(word):].strip()
    return None, t


def _redeem_choose_prompt(ctx):
    """兼顾群/私聊没带游戏名: 追问选哪个, 进追问状态不默认猜。"""
    platform = str(ctx.get("platform") or "qq").lower()
    text = "这个群寒霜和无尽都有，登记哪个？回「寒霜」或「无尽」。"
    r = {"ok": True, "text": text}
    if platform == "qq":
        r["prompt_cmd"] = "自动兑换选游戏"
    return r


def wos_redeem_entry(ctx, lang, game="hanshuang"):
    """/自动兑换 无参/添加: 显示该游戏自查并进入连续添加追问状态
    (QQ fast_prompt 10分钟, 按群+发送者); 私聊普通人只查看不登记。"""
    r = wos_redeem_self(ctx, lang, game)
    if ctx.get("group_kind") == "c2c" and not (ctx.get("is_owner") or ctx.get("rule_break")):
        return r
    platform = str(ctx.get("platform") or "qq").lower()
    ja = ctx.get("menu_lang") == "ja"
    g = REDEEM_GAMES[game]
    if platform != "qq":
        r["text"] = r["text"] + (("\n\n追加は /自動交換 プレイヤーID 鯖番号 で1件ずつどうぞ。"
                                  if ja else
                                  f"\n\n要添加就发 /自动兑换 {g['name']} 玩家ID {g['kid_word']}，一条一条加。"))
        return r
    r["text"] = r["text"] + (f"\n\n要添加{g['name']}就直接回「玩家ID {g['kid_word']}」，"
                             "不用再发 /自动兑换，可以连发多条；发「完成」退出（10分钟没回自动退出）。")
    r["prompt_cmd"] = g["prompt_cmd"]
    return r


def _redeem_game_name(player_id, kid):
    """登记时尽量存游戏昵称(汇总不用平台名): 查 Whiteout Stats 带缓存,
    最多等3秒不拖秒回, 查不到/超时回 '' 汇总时再补查。仅寒霜有接口。"""
    try:
        import threading
        import wos_redeem as _wr
        box = {}
        def _run():
            box["name"] = _wr.resolve_game_name(
                {"player_id": player_id, "kid": kid})
        t = threading.Thread(target=_run, daemon=True)
        t.start(); t.join(3)
        return box.get("name") or ""
    except Exception:
        return ""


def _redeem_source_group(ctx, platform):
    """登记来源存具体群/频道, 结果才能发回登记处(2026-12-19 锐锐定):
    dc:<频道ID> / qq:<group_openid> / tg:<chat_id>; 私聊只存 qq:c2c
    不存 openid 原值。"""
    if ctx.get("group_kind") == "c2c":
        return f"{platform}:c2c"
    gk = str(ctx.get("group_key") or "")
    if gk.startswith(("dc:", "tg:", "wechat:")):
        return gk
    if platform == "qq" and gk and not gk.startswith("c2c:"):
        return f"qq:{gk}"
    if platform == "wechat" and gk:
        return f"wechat:{gk}"
    return f"{platform}:{ctx.get('group_kind') or 'group'}"


def wos_redeem_add(ctx, lang, arg, game="hanshuang"):
    """连续添加状态里的一条输入(或 /自动兑换 [游戏] 玩家ID 区号/王国 直达):
    退出词->退出; 玩家ID+区号/王国->本地登记(去重按 player_id)并继续等
    下一条; 像尝试登记但格式不对->提示格式并继续等; 其他->None 交回 AI。"""
    t = (arg or "").strip().strip("。！!~～")
    platform = str(ctx.get("platform") or "qq").lower()
    ja = ctx.get("menu_lang") == "ja"
    g = REDEEM_GAMES[game]
    if ctx.get("group_kind") == "c2c" and not (ctx.get("is_owner") or ctx.get("rule_break")):
        return {"ok": True, "prompt_clear": True,
                "text": f"私聊发的ID不登记。要登记{g['name']}自动兑换，去群里公开报玩家ID+{g['kid_word']}。"}
    if t.lower() in REDEEM_EXIT_WORDS and \
            (ctx.get("redeem_followup") or t not in ("取消", "キャンセル", "cancel")):
        reg = _redeem_load_reg(game)
        n = len(_redeem_mine(reg, ctx)) if reg is not None else 0
        if ja:
            text = f"自動交換の追加を終了しました。あなた名義の登録は{n}件です。"
        else:
            text = f"好，{g['name']}自动兑换添加结束。你名下共{n}条登记，新码出来会自动帮你兑。"
        if n and _rn().hint_once(_notify_identities(ctx), game,
                                 _notify_dest(ctx)):
            text += "\n" + _register_notify_hint(ctx, ja)
        return {"ok": True, "text": text, "prompt_clear": True}
    # 只认 ID+区号/王国 格式(可带区/州/服/王国字样)
    m = re.fullmatch(r"(?:玩家ID|角色ID|ID|id)?\s*[:：]?\s*(\d{5,12})"
                     r"(?:[\s,，、:：\-]+(?:区号?|州号?|服号?|王国|鯖番号?|kid)?\s*[:：]?\s*(\d{1,6})\s*(?:区|州|服|王国|鯖)?"
                     r"|\s*(?:区|州|服|王国|鯖)\s*[:：]?\s*(\d{1,6}))", t)
    if not m:
        if re.search(r"\d", t) and len(t) <= 40:
            hint = ("形式が違います。「プレイヤーID 鯖番号」で送ってください"
                    "（例：12345678 123）。終わるときは「完了」。" if ja else
                    f"格式对不上，直接回「玩家ID {g['kid_word']}」就行，比如 12345678 123。"
                    "不想加了发「完成」退出。")
            r = {"ok": True, "text": hint}
            if platform == "qq":
                r["prompt_cmd"] = g["prompt_cmd"]
            return r
        return None
    player_id, kid = m.group(1), m.group(2) or m.group(3)
    game_name = _redeem_game_name(player_id, kid) if game == "hanshuang" else ""
    reg_path = _redeem_reg_path(game)
    lock_f = open(reg_path + ".lock", "a+")
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        reg = _redeem_load_reg(game)
        if reg is None:
            return {"ok": True,
                    "text": f"{g['name']}自动兑换登记表刚才读不出来，没敢乱改，稍后再试，或在群里 @我 说一声。"}
        ident = {"platform": platform, "uid": str(ctx.get("uid") or ""),
                 "raw_hash": _raw_hash(ctx),
                 # mention_id 供自动兑换合并回报时一条消息 @多人
                 # (Discord 用户ID/QQ member_openid, 本地0600登记表)
                 **({"mention_id": str(ctx["raw_id"])}
                    if ctx.get("raw_id") and ctx.get("group_kind") != "c2c"
                    else {})}
        exist = next((e for e in reg if isinstance(e, dict)
                      and str(e.get("player_id")) == player_id), None)
        dup = exist is not None
        if dup:
            exist["kid"] = kid
            exist["nickname"] = ctx.get("name") or exist.get("nickname") or "群友"
            exist["source_group"] = _redeem_source_group(ctx, platform)
            if game_name:
                exist["game_nickname"] = game_name
                exist["game_name_at"] = time.time()
            idents = exist.get("identities") or []
            same = next((i for i in idents if isinstance(i, dict)
                         and i.get("platform") == ident["platform"]
                         and i.get("uid") == ident["uid"]), None)
            if same is not None:
                same.update(ident)
            elif ident not in idents:
                idents.append(ident)
            exist["identities"] = idents
        else:
            reg.append({"nickname": ctx.get("name") or "群友",
                        "player_id": player_id, "kid": kid,
                        **({"game_nickname": game_name,
                            "game_name_at": time.time()} if game_name else {}),
                        "source_group": _redeem_source_group(ctx, platform),
                        "registered_at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                        "identities": [ident]})
        tmp = reg_path + f".tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(reg, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, reg_path)
        n = len(_redeem_mine(reg, ctx))
    finally:
        fcntl.flock(lock_f, fcntl.LOCK_UN)
        lock_f.close()
    try:
        _touch_notify(ctx, game)
    except Exception:
        pass
    masked = _redeem_mask(player_id)
    kid_disp = f"{kid}{g['kid_label']}" if game == "hanshuang" else f"王国{kid}"
    if ja:
        head = (f"そのID（{masked}、{kid}鯖）は登録済みです。重複保存はしていません。"
                if dup else f"✅ 登録しました：{masked}（{kid}鯖）。")
        tail = (f"あなた名義は{n}件です。続けて「プレイヤーID 鯖番号」を送れます。"
                "終わるときは「完了」。" if platform == "qq" else
                f"あなた名義は{n}件です。追加は /自動交換 プレイヤーID 鯖番号 でどうぞ。")
    else:
        head = (f"这条{g['name']}已经登记过了（{masked}，{kid_disp}），没重复存。"
                if dup else f"✅ 已登记{g['name']} {masked}（{kid_disp}）。")
        tail = (f"你名下{g['name']}共{n}条。继续发下一条「玩家ID {g['kid_word']}」就行，"
                "不用再发 /自动兑换；发「完成」退出。" if platform == "qq" else
                f"你名下{g['name']}共{n}条。再加就发 /自动兑换 {g['name']} 玩家ID {g['kid_word']}。")
    text = head + tail
    if not dup and _rn().hint_once(_notify_identities(ctx), game,
                                   _notify_dest(ctx)):
        text += "\n" + _register_notify_hint(ctx, ja)
    r = {"ok": True, "text": text}
    if platform == "qq":
        r["prompt_cmd"] = g["prompt_cmd"]
    return r


def _redeem_site_note(game, ja):
    """寒霜两个兑换码源站本身也能自动兑换(2026-12-24 锐锐定):
    /自动兑换 回复里提一句, 不想在这边登记的可以直接去那边兑。
    只寒霜带, 无尽不带(两站都是寒霜的)。"""
    if game != "hanshuang":
        return ""
    if ja:
        return ("\nなお、WhiteoutRedeem（whiteoutredeem.com）と"
                "WosTime（wostime.com）でも自動交換できます。"
                "こちらに登録しなくても、そちらで直接登録して交換できます。")
    return ("\n另外，WhiteoutRedeem（whiteoutredeem.com）和 "
            "WosTime（wostime.com）这两个站本身也能自动兑换，"
            "不想在这边登记的话，也可以直接去那边登记兑换。")


def wos_redeem_self(ctx, lang, game="hanshuang", brief=False):
    """自动兑换自查(本地秒回): 只按账号身份匹配登记表 identities,
    不按昵称(防冒充)。玩家ID只露后4位。"""
    reg = _redeem_load_reg(game)
    g = REDEEM_GAMES[game]
    if reg is None:
        return {"ok": True, "text": f"{g['name']}自动兑换登记表刚才读不出来，稍后再试，或在群里 @我 说一声。"}
    mine = _redeem_mine(reg, ctx)
    ja = ctx.get("menu_lang") == "ja"
    if mine:
        lines = []
        for e in mine:
            kid = str(e.get("kid") or "").strip()
            at = str(e.get("registered_at") or "").strip()
            kid_disp = (f"{kid or '未填'}区" if game == "hanshuang"
                        else f"王国{kid or '未填'}")
            lines.append(f"・プレイヤーID {_redeem_mask(e.get('player_id'))}｜{kid or '未登録'}鯖｜登録 {at or '記録なし'}"
                         if ja else
                         f"• 玩家ID {_redeem_mask(e.get('player_id'))}｜{kid_disp}｜登记于 {at or '未记录'}")
        head = (f"あなたの自動交換登録（{len(mine)}件）："
                if ja else f"你名下的{g['name']}自动兑换登记（{len(mine)}个）：")
        tail = ("新しいコードが出たら自動で交換します。やめたいときはグループで「自動交換キャンセル」と言ってください。"
                if ja else
                f"新码出来会自动帮你兑{g['name']}，取消在群里说「取消{g['name']}自动兑换」。")
        nline = _notify_line(ctx, game, ja)
        if brief:
            return {"ok": True, "text": "\n".join(
                [head] + lines + ([nline] if nline else []))}
        return {"ok": True, "text": "\n".join(
            [head] + lines + ([nline] if nline else []) + [tail])
            + _redeem_site_note(game, ja)}
    if brief:
        return {"ok": True, "text": f"{g['name']}自动兑换：未登记"}
    if ja:
        text = ("あなた名義の自動交換登録は見つかりませんでした。\n"
                "登録方法：グループでプレイヤーIDと鯖番号を公開で伝えて、自動交換を希望すると明言してください。登録後は新しいコードを自動で交換します。DMで送ったIDは登録しません。\n"
                "以前登録したのに見つからない場合は、旧登録にアカウントが紐付いていない可能性があります。グループでもう一度IDと鯖番号を公開で伝えてください。")
    else:
        text = (f"你名下还没查到{g['name']}自动兑换登记。\n"
                f"登记办法：在群里公开报你的玩家ID+{g['kid_word']}，并明确说要自动兑换，"
                f"登记后新码会自动帮你兑。私聊发的ID不登记（指定的人除外，私聊要带游戏名）。\n"
                f"以前登记过但查不到，多半是旧登记没绑这个账号身份，在群里重新公开报一次ID+{g['kid_word']}让我绑上就行。")
    return {"ok": True, "text": text + _redeem_site_note(game, ja)}


def canonicalize(ctx):
    """跨平台绑定真互通: 副账号 ctx uid 改写到主账号 bare uid。
    mentions/prev_speakers 同平台目标一并改写。绑定账号指令本身不改写。"""
    try:
        path = os.environ.get("BATCH3_ECON_STATE_PATH") or os.path.join(
            BASE, "data", "batch3", "econ_state.json")
        accounts = (json.load(open(path, encoding="utf-8")) or {}).get("accounts") or {}
    except Exception:
        return ctx
    platform = str(ctx.get("platform") or "qq").lower()
    def canon(uid):
        rec = accounts.get(f"{platform}:{uid}") or {}
        prim_key = rec.get("primary")
        if prim_key and prim_key != f"{platform}:{uid}":
            prim = accounts.get(prim_key) or {}
            return prim.get("bare_uid") or prim_key.split(":", 1)[-1], prim.get("name")
        return uid, None
    uid, pname = canon(str(ctx.get("uid") or ""))
    if uid != str(ctx.get("uid") or ""):
        ctx["uid"] = uid
        if pname:
            ctx["canonical_name"] = pname
    for key in ("mentions", "prev_speakers"):
        for m in ctx.get(key) or []:
            if isinstance(m, dict) and m.get("uid"):
                m["uid"], _ = canon(str(m["uid"]))
    return ctx

def gate_check(cmd, ctx):
    """执行门禁按 catalog groups/platforms/reserved。返回拦截文案或 None。"""
    entry = next((e for e in load_catalog() if e.get("cmd") == cmd), None)
    if not entry:
        return None
    if entry.get("reserved"):
        return f"「/{cmd}」是预留功能，当前协议未启用，还不能用。发 /菜单 看能用的。"
    platforms = entry.get("platforms") or []
    platform = str(ctx.get("platform") or "qq").lower()
    lobby_ok = cmd in ("谁是卧底", "阿瓦隆", "UNO", "狼人杀")  # QQ只开大厅明说去TG/DC
    if platforms and platform not in platforms and not (lobby_ok and platform == "qq"):
        names = {"qq": "QQ", "tg": "Telegram", "dc": "Discord"}
        where = "/".join(names.get(p, p) for p in platforms if p in names) or "其他平台"
        return f"「/{cmd}」在这个平台用不了，去 {where} 那边玩吧。"
    # 跨游戏群(2026-12-24): 菜单按群裁剪, 但具体命令直达能用
    # (寒霜群发原神命令/原神群发寒霜命令照常回, 不推码不串群);
    # 专属/私事由各自 handler 守, 这里不按 groups 拦。
    return None

def daily_core_menu_line(ctx, daily):
    """菜单底部每日核心行: 跟菜单语言(menu_lang)走, 不拼 batch2 的中文文案。
    daily 为 batch2_core daily_status 的结构化字段; 提示里的指令四语均可真触发
    (签到/委託/菜園収穫等别名见 catalog 与 batch2_core garden)。"""
    lang = ctx.get("menu_lang") if ctx.get("menu_lang") in ("zh", "zh-tw", "ja", "en") else "zh"
    name = _bidi_close(str(ctx.get("name") or "匿名").strip()[:64] or "匿名")
    signin = bool(daily.get("signin"))
    quests = int(daily.get("quests_done") or 0)
    harvested = bool(daily.get("harvested"))
    # (标题, 签到标签, 签到指令, 委托标签, 委托提示, 收菜标签, 收菜指令)
    labels = {
        "zh": ("每日核心", "签到", "/签到", "委托", "(/委托，做1个算完成)",
               "收菜", "/菜园 收菜"),
        "zh-tw": ("每日核心", "簽到", "/簽到", "委託", "(/委託，做1個算完成)",
                  "收穫", "/菜園 收穫"),
        "ja": ("デイリーコア", "サインイン", "/サインイン", "依頼",
               "(/依頼、1つで完了)", "収穫", "/菜園 収穫"),
        "en": ("Daily core", "Sign-in", "/signin", "Quests",
               "(/quests, 1 completes it)", "Harvest", "/garden harvest"),
    }[lang]
    title, s_label, s_cmd, q_label, q_hint, h_label, h_cmd = labels
    if lang == "en":
        return (f"📋 {title} ({name}): {s_label}{'✅' if signin else f'⬜({s_cmd})'}｜"
                f"{q_label} {quests}/3{'✅' if quests >= 1 else q_hint}｜"
                f"{h_label}{'✅' if harvested else f'⬜({h_cmd})'}")
    return (f"📋 {title}（{name}）：{s_label}{'✅' if signin else f'⬜({s_cmd})'}｜"
            f"{q_label}{quests}/3{'✅' if quests >= 1 else q_hint}｜"
            f"{h_label}{'✅' if harvested else f'⬜({h_cmd})'}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cmd", required=True)
    p.add_argument("--arg", default="")
    p.add_argument("--ctx", default="{}")
    a = p.parse_args()
    try:
        ctx = json.loads(a.ctx)
    except Exception:
        emit({"ok": False, "error": "ctx 不是合法 JSON"})
    CURRENT_CTX.clear(); CURRENT_CTX.update(ctx)
    a.cmd, a.arg = normalize_slash_cmd(a.cmd, a.arg)
    a.cmd, a.arg = split_slash_attach(a.cmd, a.arg)
    if a.cmd.strip().lstrip("/") in ("群开关","群開關","グループスイッチ","groupswitch","group-switch"):
        import group_switch as _gs
        emit({"ok": True, "text": _gs.handle(ctx, a.arg)})
    # 群开关关了: 除开关命令外一律安静(不回复), 三桥同口径(2026-12-24)
    if ctx.get("group_kind") != "c2c" and ctx.get("group_key"):
        try:
            import group_switch as _gs2
            if not _gs2.is_enabled(ctx.get("platform"), ctx.get("group_key")):
                emit({"ok": True, "text": ""})
        except Exception:
            pass
    if a.cmd.strip().lstrip("/") in ("群类型","群類型","グループ種別","grouptype","group-type"):
        import group_kind as _gk
        emit({"ok": True, "text": _gk.handle(ctx, a.arg)})
    if a.cmd.strip().lstrip("/") in ("推码","推碼","コード配信","codepush","code-push"):
        import codes_push as _cp
        emit({"ok": True, "text": _cp.handle(ctx, a.arg)})
    if a.cmd.strip().lstrip("/") in ("推码频道","推碼頻道","コード配信チャンネル","codechannel","code-channel"):
        import codes_channel as _cc
        emit({"ok": True, "text": _cc.handle(ctx, a.arg)})
    if a.cmd.strip().lstrip("/") in ("批准群","拒绝群","待批准群","新群批准","信任名单","重启桥接","清缓存","备份导出","怼人目标","怼人形式","怼人冷却","怼人文案池","怼人文案","怼人开关","怼人关键词"):
        import owner_ops as _ops
        emit({"ok": True, "text": _ops.handle(ctx, a.cmd.strip().lstrip("/"), a.arg)})
    if a.cmd.strip().lstrip("/") in ("更新","アップデート","update"):
        import update_cmd as _upd
        emit({"ok": True, "text": _upd.handle(ctx, a.arg)})
    if a.cmd.strip().lstrip("/") in ("微信登录","微信登入","微信ログイン","wxlogin","wechat-login"):
        import wx_login as _wxl
        emit({"ok": True, "text": _wxl.handle(ctx, a.arg)})
    if a.cmd.strip().lstrip("/") in ("群迁移","群遷移","グループ移行","groupmigrate","group-migrate"):
        import migration as _mig
        emit({"ok": True, "text": _mig.handle(ctx, a.arg)})
    if a.cmd.strip().lstrip("/") in ("大脑","大脑帮助","自动切换","上传Cookie","上传API","删除凭证","凭证状态","测大脑","__brain_attachment","__brain_text"):
        # 大脑切换/凭证管理(2026-12-26): 菜单只主人私信, 群里指令
        # 生效不显示菜单结果私信确认, 别人发安静吞掉(认账号)。
        import brain_menu as _bm
        # 本地口径(老滑稽 2026-12-27 定 A): 大脑/凭证配置保留在
        # 仓库 providers/ 下, 不用上游 core/data/providers 新路径
        _pdir = os.path.join(os.path.dirname(BASE), "providers")
        os.makedirs(_pdir, exist_ok=True)
        _cfgp = os.path.join(_pdir, "config.json")
        if not os.path.exists(_cfgp):
            with open(_cfgp, "w", encoding="utf-8") as _f:
                json.dump({"brain": "agent", "auto_switch": {
                    "enabled": False, "preferred": "agent"},
                    "fallback_order": ["agent", "api", "cookie:deepseek",
                                       "cookie:kimi", "cookie:doubao",
                                       "local"],
                    "upload_enabled": False, "display": "text"}, _f,
                    ensure_ascii=False, indent=2)
            os.chmod(_cfgp, 0o600)
        _att_text = None
        _mp = ctx.get("media_path") or ""
        if _mp and os.path.exists(_mp):
            try:
                with open(_mp, "rb") as _f:
                    _att_text = _f.read(2 * 1024 * 1024 + 1).decode(
                        "utf-8", "ignore")
            except OSError:
                _att_text = None
        if a.cmd.strip() == "__brain_attachment":
            _r = _bm.handle_attachment(ctx, _pdir, _cfgp, _att_text or "")
            emit(_r or {"ok": True, "unknown": True})
        if a.cmd.strip() == "__brain_text":
            _r = _bm.handle_text(ctx, _pdir, _cfgp,
                                 ctx.get("brain_text") or "")
            emit(_r or {"ok": True, "unknown": True})
        def _probe():
            import subprocess as _sp
            _repo = os.path.join(_pdir, "cookie_web.py")
            _out = _sp.run(["python3", _repo, "--config", _cfgp,
                            "--probe", "你好"], capture_output=True,
                           text=True, timeout=120)
            if _out.returncode != 0:
                raise RuntimeError((_out.stderr or "probe 失败").strip()[-200:])
            return _out.stdout
        _brain_arg, _brain_text = _strip_text_suffix(a.arg) \
            if a.cmd.strip().lstrip("/") == "大脑" else (a.arg, False)
        if _brain_text:
            ctx["force_text"] = True
        _r = _bm.handle_command(a.cmd.strip().lstrip("/"), _brain_arg, ctx,
                                _pdir, _cfgp, attachment_text=_att_text,
                                probe_fn=_probe)
        # 大脑菜单图片模式(2026-12-26): /大脑 无参跟随 /显示模式 菜单
        # 图片设置, 主人私信菜单图/群里状态表图, 只发图不附文字,
        # 渲染失败退文本, 编号与文本版一致仍可回复切换。
        if (((a.cmd.strip().lstrip("/") == "大脑"
              and not (a.arg or "").strip())
             or _r.get("help_image")) and _r.get("text")
                and not ctx.get("force_text")):
            try:
                import image_mode as _im_brain
                if _im_brain.load_config().get("menu") == "image":
                    _kind = "help" if _r.get("help_image") else (
                        "menu" if (ctx.get("group_kind") in (None, "", "c2c")
                                   and (ctx.get("from_owner")
                                        or ctx.get("is_owner"))) else "status")
                    _img = run("image_mode.py", "render-brain", ctx, _kind,
                               timeout=30)
                    if _img.get("image_path"):
                        _r = {"ok": True, "image_path": _img["image_path"],
                              "text": "", "text_fallback": _r["text"]}
            except Exception:
                pass
        if _r.get("notify_owner"):
            try:
                import owner_ops as _ops2
                _ops2.notify("general", _r["notify_owner"],
                             platforms=["qq"], force=True)
            except Exception:
                pass
        emit(_r)
    if a.cmd.strip().lstrip("/") in ("绑定","綁定"):
        a.cmd = "绑定账号"  # 个人迁移别名, 走既有绑定码
    # 群同名迁移首次触发先问确认(2026-12-24), 确认/拒绝后不再问
    if ctx.get("group_kind") != "c2c" and ctx.get("group_key"):
        try:
            import migration as _mig2
            _mig2.touch(ctx)
            _p = _mig2.prompt(ctx)
            if _p:
                emit({"ok": True, "text": _p})
        except Exception:
            pass
    if a.cmd.strip() == "__brick_step":
        emit(brick_step(ctx))
    cmd, lang = resolve(a.cmd.strip().lstrip("/"))
    if a.cmd.strip().lstrip("/").upper() == "OCR" and ctx.get("menu_lang") in ("zh", "zh-tw", "ja"):
        lang = ctx["menu_lang"]  # OCR 四语同名, 按群语言不算英文证据
    if a.cmd.strip().lstrip("/") in REDEEM_PROMPT_CMDS:
        cmd, lang = "自动兑换", "zh"  # 连续添加/选游戏追问状态的内部指令名
        ctx["redeem_followup"] = True
        ctx["redeem_prompt_game"] = REDEEM_PROMPT_CMDS[a.cmd.strip().lstrip("/")]
        CURRENT_CTX.clear(); CURRENT_CTX.update(ctx)
    if cmd is None and a.cmd.strip().lstrip("/") in list(ROUTES) + list(FAMILIES) + ["天选之人", "我要自闭", "赎身", "代码", "模仿", "菜单", "专属功能", "专属菜单", "怼人设置", "夺舍", "生成设置", "巡检", "显示模式", "图片模式"]:
        cmd = a.cmd.strip().lstrip("/")
    if cmd is None and a.cmd.strip().lstrip("/") == "巡查":
        cmd = "巡检"  # 巡查=巡检别名(2026-12-24: /兑换码巡查曾被拆成兑换码+巡查)
    # 子分类直达: /游戏 等价 /菜单 游戏 (收集/订阅是真指令不抢; 攻略带参走AI查询)
    CAT_DIRECT = {"AI助手":"AI助手","AI":"AI助手","ai":"AI助手","AIアシスタント":"AI助手","aiアシスタント":"AI助手",
                  "创作":"创作","游戏":"游戏","经济":"经济","查询":"查询","整活":"整活","活动":"活动",
                  "寒霜":"寒霜","无尽":"寒霜","群功能":"群功能","平台独占":"平台独占",
                  "原神":"原神/星铁","星铁":"原神/星铁","原神星铁":"原神/星铁","星鐵":"原神/星铁","スターレイル":"原神/星铁","genshin":"原神/星铁","starrail":"原神/星铁",
                  "绝区零":"原神/星铁","絕區零":"原神/星铁","ゼンゼロ":"原神/星铁","ゼンレスゾーンゼロ":"原神/星铁","zzz":"原神/星铁","zenless":"原神/星铁",
                  "崩坏三":"原神/星铁","崩壞三":"原神/星铁","崩三":"原神/星铁","崩壊3rd":"原神/星铁","bh3":"原神/星铁","hi3":"原神/星铁","honkai3":"原神/星铁",
                  "米哈游":"原神/星铁","米哈遊":"原神/星铁","mihoyo":"原神/星铁","ミホヨ":"原神/星铁",
                  "クリエイティブ":"创作","ゲーム":"游戏","経済":"经济","調べもの":"查询","ネタ":"整活","イベント":"活动",
                  "ホワサバ":"寒霜","グループ機能":"群功能","プラットフォーム限定":"平台独占",
                  "creation":"创作","games":"游戏","economy":"经济","query":"查询","fun":"整活","events":"活动",
                  "wos":"寒霜","group":"群功能","moderation":"群管","platform":"平台独占",
                  "創作":"创作","遊戲":"游戏","經濟":"经济","查詢":"查询","活動":"活动","群功能":"群功能"}
    raw_cmd = a.cmd.strip().lstrip("/")
    if raw_cmd in CAT_DIRECT and not (a.arg or "").strip():
        cmd = "菜单"
        a.arg = CAT_DIRECT[raw_cmd]
    # /原神 芙宁娜、/星铁 黄泉、/绝区零 艾莲、/崩三 芽衣: 带参按查攻略走
    # (/攻略 本身仍是查攻略指令, 分类旧名只在 /菜单 攻略 里保留, 不抢指令)。
    # 粘连写法(/绝区零艾莲、/抽卡绝区零)桥侧最长前缀没拆到时这里兜底拆。
    _GUIDE_DIRECT = {"原神": "", "genshin": "", "米哈游": "", "米哈遊": "",
                     "mihoyo": "", "星铁": "星铁", "星鐵": "星铁",
                     "スターレイル": "星铁", "starrail": "星铁",
                     "绝区零": "绝区零", "絕區零": "绝区零", "ゼンゼロ": "绝区零",
                     "ゼンレスゾーンゼロ": "绝区零", "zzz": "绝区零",
                     "zenless": "绝区零", "崩坏三": "崩坏三", "崩壞三": "崩坏三",
                     "崩三": "崩坏三", "崩壊3rd": "崩坏三", "bh3": "崩坏三",
                     "hi3": "崩坏三", "honkai3": "崩坏三"}
    if cmd is None and not (a.arg or "").strip():
        for _pre in sorted(list(_GUIDE_DIRECT) + ["抽卡"], key=len, reverse=True):
            if raw_cmd.startswith(_pre) and len(raw_cmd) > len(_pre):
                _rest = raw_cmd[len(_pre):]
                if _pre == "抽卡":
                    cmd, a.arg = "抽卡", _rest
                else:
                    cmd = "攻略"
                    a.arg = ((_GUIDE_DIRECT[_pre] + " ") if _GUIDE_DIRECT[_pre]
                             else "") + _rest
                break
    if cmd is None and raw_cmd in _GUIDE_DIRECT and (a.arg or "").strip():
        cmd = "攻略"
        if _GUIDE_DIRECT[raw_cmd]:
            a.arg = _GUIDE_DIRECT[raw_cmd] + " " + (a.arg or "").strip()
    # 三级菜单子分类直达: /棋牌 等价 /菜单 游戏 棋牌长局。
    # 与真指令同名的(异世界/群活动/占い/fortune/signup)不抢, resolve 命中就跳过。
    SUB_DIRECT = {"小游戏": "游戏 小游戏", "棋牌": "游戏 棋牌长局",
                  "棋牌长局": "游戏 棋牌长局", "长局": "游戏 棋牌长局",
                  "派对": "游戏 派对", "博弈": "游戏 博弈",
                  "运势占卜": "整活 运势占卜", "文案": "整活 文案",
                  "音乐": "创作 音乐", "语音": "创作 语音", "处理工具": "创作 处理工具",
                  "音乐语音": "创作 音乐", "图像视频": "创作 图像视频",
                  "闷砖": "整活 闷砖", "呆毛": "整活 呆毛", "互动关系": "整活 互动关系",
                  "文案创作": "整活 文案",
                  "图片表情": "创作 图像视频", "互动整活": "整活 互动关系",
                  "工具": "整活 工具", "报名抽奖": "活动 报名抽奖",
                  "ミニゲーム": "游戏 小游戏", "ボードゲーム": "游戏 棋牌长局",
                  "パーティー": "游戏 派对", "賭け": "游戏 博弈",
                  "ネタ文": "整活 文案", "音楽": "创作 音乐", "ボイス": "创作 语音", "処理ツール": "创作 处理工具", "音楽・ボイス": "创作 音乐",
                  "画像・動画": "创作 图像视频", "レンガ": "整活 闷砖",
                  "アホ毛": "整活 呆毛",
                  "インタラクション": "整活 互动关系", "ツール": "整活 工具",
                  "申込・抽選": "活动 报名抽奖", "グループイベント": "活动 群活动",
                  "minigames": "游戏 小游戏", "board": "游戏 棋牌长局",
                  "isekai": "游戏 异世界", "party": "游戏 派对",
                  "betting": "游戏 博弈", "writing": "整活 文案",
                  "music": "创作 音乐", "voice": "创作 语音", "processing": "创作 处理工具",
                  "music-voice": "创作 音乐", "image-video": "创作 图像视频",
                  "brick": "整活 闷砖", "ahoge": "整活 呆毛",
                  "creative": "整活 文案",
                  "images": "创作 图像视频", "interactive": "整活 互动关系",
                  "tools": "整活 工具", "raffle": "活动 报名抽奖",
                  "group-events": "活动 群活动",
                  "小遊戲": "游戏 小游戏", "棋牌長局": "游戏 棋牌长局",
                  "派對": "游戏 派对", "運勢占卜": "整活 运势占卜",
                  "音樂": "创作 音乐", "語音": "创作 语音", "處理工具": "创作 处理工具",
                  "音樂語音": "创作 音乐", "圖像視頻": "创作 图像视频",
                  "悶磚": "整活 闷砖", "互動關係": "整活 互动关系",
                  "文案創作": "整活 文案", "圖片表情": "创作 图像视频",
                  "互動整活": "整活 互动关系", "報名抽獎": "活动 报名抽奖"}
    if cmd is None and raw_cmd in SUB_DIRECT and not (a.arg or "").strip():
        cmd = "菜单"
        a.arg = SUB_DIRECT[raw_cmd]
        if raw_cmd in ("ミニゲーム", "ボードゲーム", "パーティー", "賭け", "ネタ文",
                       "音楽", "ボイス", "処理ツール", "音楽・ボイス", "画像・動画", "レンガ", "アホ毛",
                       "インタラクション", "ツール",
                       "申込・抽選", "グループイベント"):
            lang = "ja"
        elif raw_cmd.isascii():
            lang = "en"
        elif raw_cmd in ("小遊戲", "棋牌長局", "派對", "運勢占卜", "文案創作",
                         "音樂", "語音", "處理工具", "音樂語音", "圖像視頻", "悶磚", "互動關係",
                         "圖片表情", "互動整活", "報名抽獎"):
            lang = "zh-tw"
    if cmd is None and raw_cmd in ("漫剧", "漫劇"):
        # 漫剧改名动态漫(2026-12-23锐锐定): 现版是立绘分层动态漫,
        # 真漫剧后续另做; /漫剧 只指引, 带主题直接给 /动态漫 主题。
        _mj_arg = (a.arg or "").strip()
        if raw_cmd == "漫劇":
            _mj = ("🎬 現在這版叫「動態漫」（立繪+鏡頭+表情道具+配音字幕），"
                   "真漫劇後續再做。發 /動態漫 主題 就能現編一集"
                   + (f"，比如 /動態漫 {_mj_arg}" if _mj_arg else
                      "，比如 /動態漫 雨天借傘") + "。")
        else:
            _mj = ("🎬 现在这一版叫「动态漫」（立绘+镜头+表情道具+配音字幕），"
                   "真漫剧后续再做。发 /动态漫 主题 就能现编一集"
                   + (f"，比如 /动态漫 {_mj_arg}" if _mj_arg else
                      "，比如 /动态漫 雨天借伞") + "。")
        emit({"ok": True, "text": _mj})
    if cmd is None:
        # AI助手能力名不是指令(2026-12-22): 用户照菜单发 /看图识图 等拼写名,
        # 给正确用法指引不报错。看图=发图@我, 搜图/搜番是真指令。
        _ai_label_guide = {
            "看图识图": "看图直接发图@我就行，我认图读字讲内容；找出处带图发 /搜图，找番剧带截图发 /搜番。",
            "看圖識圖": "看圖直接發圖@我就行；找出處帶圖發 /搜圖，找番劇帶截圖發 /搜番。",
            "识图": "看图直接发图@我就行；圣遗物截图算分发 /截图识别，找出处带图发 /搜图。",
            "聊天答疑": "直接@我聊就行，不用指令。",
            "查攻略": "直接@我问攻略就行，比如「@锐喵 芙宁娜怎么配队」。",
            "翻译润色": "直接@我说要翻译/润色的内容就行；引用图片说翻译我会改图回图。",
            "代码助手": "直接@我贴代码或报错就行，我只写不执行。",
            "语音转文字": "发语音@我就行，我转成文字。",
            "联网查实时": "直接@我问就行，我联网查最新信息。",
            "改图": "引用图片@我说怎么改就行。",
            "看图": "发图@我就行，我认图读字讲内容。",
            "总结": "直接@我发长文或链接就行，我提炼重点。",
            "比价": "直接@我发商品或链接就行，我帮你比价。",
            "行程": "直接@我说去哪玩就行，我帮你规划路线。",
            "梗图": "直接@我说想做什么梗图就行；群友头像发我存好，画他能对上。",
            "配音": "朗读发 /说 文本；帮想配音文案直接@我。",
            "表格文档": "直接@我说要整理什么就行，我做表格文档。",
        }
        if raw_cmd in _ai_label_guide:
            emit({"ok": True, "text": _ai_label_guide[raw_cmd]})
        plain = {"你会什么": "菜单", "排行榜": "排行", "今日运势": "运势",
                 "今天吃什么": "吃什么", "功能": "菜单", "帮助": "菜单",
                 "发起报名": "报名", "退出报名": "报名", "参加抽奖": "抽奖",
                 "开奖": "抽奖", "下注": "预测"}
        if a.cmd in plain:
            cmd = plain[a.cmd]
        elif ctx.get("slash"):
            # 不存在指令安静不报错(2026-12-23锐锐定): 群里常有其他bot
            # 的指令(如 /startgame@werewolfbot), 回「没有这个指令」是
            # 抢话。各桥见 unknown+slash 直接吞掉不回、不进AI队列。
            emit({"ok": True, "unknown": True, "silent": True})
        else:
            emit({"ok": False, "unknown": True})
    ctx["trigger_lang"] = lang
    # 回复语言(menu_lang): Discord群跟随触发者语言, 只有owner本人用中文也回日文
    # (迁就频道大多数人); 其他群菜单跟群默认语言, 桥未给时中文。
    if ctx.get("platform") == "dc" and ctx.get("group_kind") != "c2c":
        ctx["menu_lang"] = "ja" if ctx.get("is_owner") else lang
    elif ctx.get("group_kind") == "c2c":
        ctx["menu_lang"] = lang
    elif not ctx.get("menu_lang"):
        ctx["menu_lang"] = "zh"
    arg = (a.arg or "").strip()
    global CURRENT_CMD, CURRENT_ARG
    CURRENT_CMD, CURRENT_ARG = cmd or "", arg
    if lang == "ja" or ctx.get("menu_lang") == "ja":
        arg = ja_normalize_arg(cmd, arg)
    if cmd != "绑定账号":
        ctx = canonicalize(ctx)
        # 跨平台绑定算同一人: 绑定主账号是信任名单(QQ member_openid 哈希)时
        # 补 rule_break, TG/DC 上的鼻毛与 QQ 同权(唱歌点歌/菜单展示等)
        if not ctx.get("rule_break"):
            try:
                trusted = (json.load(open(os.path.join(
                    BASE, "data", "trusted_users.json"), encoding="utf-8"))
                    or {}).get("trusted") or []
                trusted_uids = {hashlib.sha256(str(t.get("member_openid") or "")
                                 .encode()).hexdigest()[:16] for t in trusted}
                if str(ctx.get("uid") or "") in trusted_uids:
                    ctx["rule_break"] = True
            except Exception:
                pass
        CURRENT_CTX.clear(); CURRENT_CTX.update(ctx)
    gate = gate_check(cmd, ctx)
    if gate:
        emit({"ok": True, "text": gate})
    if cmd in BRICK_CMDS or cmd.replace("萌砖","闷砖") in BRICK_CMDS:
        finish(brick_cmd(cmd, ctx, arg), cmd, ctx, arg)
    native = native_cmd(cmd, ctx, arg)
    if native is not None:
        if cmd in ("面板", "深渊", "全部角色") and native.get("ok") \
                and native.get("text") and not native.get("prompt_cmd"):
            # 显示模式管住面板(2026-12-24 锐锐截图: 图+文字摘要混合):
            # 图片模式只发图不附文字, 文本模式只发文字不发图(角色
            # 详细卡也一样); 渲染失败才退回文本。菜单设置不影响这里。
            try:
                import image_mode as _im
                if _im.load_config().get("panel") == "image":
                    if native.get("image_path"):
                        native = dict(native); native["text"] = ""
                    else:
                        _r = run("image_mode.py", "render-panel", ctx,
                                 json.dumps(
                                     {"text": str(native["text"]),
                                      "avatar_candidates":
                                          _panel_avatar_candidates(ctx, native)},
                                     ensure_ascii=False), timeout=30)
                        if _r.get("image_path"):
                            native = dict(native)
                            native["image_path"] = _r["image_path"]
                            native["text"] = ""
                elif native.get("image_path"):
                    native = dict(native); native.pop("image_path", None)
            except Exception:
                pass  # 渲染不了退回文本
        emit(native)
    if cmd == "菜单":
        arg, _force_text = _strip_text_suffix(arg)
        if _force_text:
            ctx["force_text"] = True
        if ctx.get("balance") is None:
            bal = run_args("economy.py", ["balance", "--name", ctx.get("name", "群友"),
                                          "--uid", ctx.get("uid", "")])
            if bal.get("ok"):
                ctx["balance"] = bal.get("balance")
                ctx["streak"] = bal.get("streak")
        r = run("batch1_foundation.py", "menu", ctx, arg)
        if r.get("ok") and r.get("text"):
            r = dict(r); r["text"] = _mihoyo_menu_text(r["text"])
        if r.get("ok"):
            # 主菜单+子菜单分类页都走图片显示(2026-12-24); 只发图
            # 不带额外文字, 渲染不了退回文本菜单。
            _img = menu_image_result(ctx, arg, r.get("text") or "")
            if _img:
                emit(_img)
        if not arg:
            d = run("batch2_core.py", "daily_status", ctx, "")
            if d.get("ok") and r.get("text"):
                if isinstance(d.get("daily"), dict):
                    # 按菜单语言渲染, 别直接拼 batch2 的中文首行(日文菜单会混排)
                    r["text"] = r["text"] + "\n" + daily_core_menu_line(ctx, d["daily"])
                elif d.get("text"):
                    r["text"] = r["text"] + "\n" + str(d["text"]).split("\n")[0]
        emit(r)
    if cmd == "天选之人":
        finish(cmd_chosen(ctx, lang), cmd, ctx)
    if cmd == "我要自闭":
        finish(cmd_self_mute(ctx, arg, lang), cmd, ctx)
    if cmd == "赎身":
        emit(cmd_ransom(ctx, lang))
    if cmd == "代码":
        if not arg:
            emit({"ok": True, "text": "想让我写什么代码？比如 /代码 Python批量改文件名，或者把报错贴出来 /代码 这段报错什么意思。我只写不执行。"})
        emit({"ok": True, "needs_ai": True,
              "ai_text": f"【代码助手】{ctx.get('name','群友')} 请你帮忙：{arg}\n要求：直接给代码+简短说明，只写不执行、不跑远程命令；危险代码（删库/爬凭证/攻击等）拒绝并说明；长代码分段或发文件；按回复语言说明(Discord: 跟随触发者语言, owner中文触发也用日文, 介绍指令用对应语言的指令名)。"})
    if cmd == "模仿":
        # 模仿图片/pose/姿势生成类不是学说话(2026-12-19修误触发),走AI生图思考不拦截
        if re.search(r"(图片|pose|姿势|生图|画一|生成.*图|照片|拍照|动作|构图)", arg or "", re.I) \
                and not re.search(r"(说话|讲话|语气|口吻|口头禅)", arg or ""):
            emit({"ok": True, "needs_ai": True,
                  "ai_text": f"【生图】{ctx.get('name','群友')} 的请求：模仿 {arg}\n"
                             "这是模仿图片/pose生成图片,不是学说话模仿。按生图流程生成,不要提学我授权。"})
        if re.fullmatch(r"我(说话|讲话|的语气|语气)", (arg or "").strip()):
            ctx = dict(ctx); ctx["mentions"] = [{"uid": ctx.get("uid", ""), "name": ctx.get("name", "")}]
            arg = "随便来一句"
        r = run("batch1_foundation.py", "imitate", ctx, arg)
        if r.get("needs_ai"):
            prof = r.get("profile") or {}
            r["ai_text"] = (f"【模仿秀】用群友「{r.get('target_name','')}」的语气回复话题：{arg or '随便来一句'}\n"
                            f"语气画像：{json.dumps(prof, ensure_ascii=False)}\n"
                            f"要求：开头带「🎭模仿秀·学{r.get('target_name','')}：」标记，只模仿语气不冒充本人表态，不代办改数据/金钱/决定。")
        emit(r)
    if cmd in ("米游社签到", "便签", "树脂", "体力"):
        # 私人数据只私聊本人看, 不进群(2026-12-22锐锐定)
        if ctx.get("group_kind") != "c2c":
            emit({"ok": True, "text": "这个是私人数据，私聊我看，群里不发。"})
        platform = str(ctx.get("platform") or "qq").lower()
        who = "owner" if ctx.get("is_owner") else platform
        arg = (arg or "").strip()
        game = "genshin" if cmd == "树脂" else "starrail" if cmd == "体力" else None
        if "原神" in arg:
            game = "genshin"
        elif "星铁" in arg:
            game = "starrail"
        def _run_mys(*args):
            try:
                out = subprocess.run(["python3", (os.path.join(BASE, "mys_redeem.py") if os.path.exists(os.path.join(BASE, "mys_redeem.py")) else os.path.join(BASE, "core", "mys_redeem.py")),
                                      *args], capture_output=True, text=True,
                                     timeout=90)
                return out.stdout.strip() or "脚本没回话，稍后再试。"
            except Exception:
                return "脚本出错，稍后再试。"
        base_args = ["--platform", who, "--uid", str(ctx.get("uid") or ""),
                     "--raw-hash", _raw_hash(ctx)]
        if game:
            base_args += ["--game", game]
        if cmd == "米游社签到":
            if arg.startswith(("关", "关闭", "停")):
                emit({"ok": True, "text": _run_mys("signin-off", *base_args)})
            if arg.startswith(("开", "开启")):
                emit({"ok": True, "text": _run_mys("signin-on", *base_args)})
            emit({"ok": True, "text": "米游社签到：/米游社签到 开启 每天自动签"
                  "（原神+星铁；字符验证码先本地识别，识别不到把图片发登记邮箱看图回字符，滑动验证码发一次性链接到登记邮箱滑完自动继续签，不接打码）；"
                  "/米游社签到 关闭 停。先邮箱登记 cookie，办法发 /自动兑换 原神。"})
        emit({"ok": True, "text": _run_mys("note", *base_args)})
    if cmd in ("自动兑换", "无尽自动兑换", "寒霜自动兑换"):
        # 按群类型分游戏(2026-12-20 锐锐定): 单游戏群直接登记该游戏,
        # 兼顾群/私聊没带游戏名追问选哪个, 带游戏名按游戏名。
        # 查看: 兼顾群/私聊同时显示两款; 无参/添加进连续添加追问;
        # 玩家ID+区号/王国直达本地登记; 取消登记等走AI思考。
        arg = (arg or "").strip()
        _notify = _handle_notify_cmd(ctx, arg)
        if _notify is not None:
            emit(_notify)
        _mys = _mys_redeem_cmd(ctx, arg)
        if _mys is not None:
            emit(_mys)
        game, rest = _redeem_parse_game(arg)
        if raw_cmd == "无尽自动兑换":
            game, rest = "wujin", arg
        elif raw_cmd == "寒霜自动兑换":
            game, rest = "hanshuang", arg
        if ctx.get("redeem_followup") and ctx.get("redeem_prompt_game"):
            game, rest = ctx["redeem_prompt_game"], arg
        group_games = _redeem_group_games(ctx)
        if not game and not group_games and \
                ctx.get("group_kind") not in ("wos", "mixed", "c2c"):
            # 原神/星铁群: 无参/查看走米哈游自动兑换说明+状态。
            # 私聊四款都有, 不能只剩原神/星铁(2026-12-24 修复);
            # 带寒霜/无尽游戏名也按游戏名走, 不被米哈游截走。
            _mys = _mys_redeem_cmd(ctx, "原神 " + arg if arg else "原神")
            if _mys is not None:
                emit(_mys)
        view_words = ("查看", "我的", "状态", "查询", "看看", "確認", "確認する",
                      "check", "status", "view", "mine")
        all_games = _redeem_all_games(ctx)
        if not game and _redeem_is_mixed(ctx, all_games) and \
                (rest in view_words or rest.startswith("查看") or
                 rest in ("", "添加", "登记", "新增", "追加", "登録", "add")):
            # 私聊/兼顾群无参/查看/添加: 只绑定状态+子命令, 不堆说明
            emit({"ok": True, "text": _redeem_overview(ctx, lang, all_games)})
        if rest in view_words or rest.startswith("查看"):
            if game:
                emit(wos_redeem_self(ctx, lang, game))
            games = group_games or ["hanshuang", "wujin"]
            emit({"ok": True, "text": "\n\n".join(
                wos_redeem_self(ctx, lang, gm)["text"] for gm in games)})
        if rest in ("", "添加", "登记", "新增", "追加", "登録", "add"):
            if game:
                emit(wos_redeem_entry(ctx, lang, game))
            if len(group_games) == 1:
                emit(wos_redeem_entry(ctx, lang, group_games[0]))
            # 单系寒霜+无尽群: 两款说明一起给再追问选游戏(不列子命令)
            r = _redeem_choose_prompt(ctx)
            games = group_games or ["hanshuang", "wujin"]
            r["text"] = "\n\n".join(
                wos_redeem_self(ctx, lang, gm)["text"]
                for gm in games) + "\n\n" + r["text"]
            emit(r)
        if not game and rest.lower() in REDEEM_EXIT_WORDS:
            emit({"ok": True, "text": "好，自动兑换添加结束。", "prompt_clear": True})
        if not game:
            if len(group_games) == 1:
                game = group_games[0]
            elif re.search(r"\d{5,12}", rest):
                # 兼顾群/私聊只报ID没带游戏名: 追问, 不默认猜
                emit(_redeem_choose_prompt(ctx))
            else:
                game = "hanshuang"  # 取消登记等自然语言默认寒霜口径交AI
        r = wos_redeem_add(ctx, lang, rest, game)
        if r is not None:
            emit(r)
        g = REDEEM_GAMES[game]
        emit({"ok": True, "needs_ai": True,
              "ai_text": (f"【{g['name']}自动兑换】{ctx.get('name','群友')} 用 /自动兑换 {arg}，按自动兑换口径处理："
                          f"只登记群里公开报玩家ID+{g['kid_word']}并明确要求自动兑换的人，私聊ID不登记（指定的人私聊登记须带游戏名）；"
                          f"登记时务必把请求者身份一并记录，跑 {g['script']} register 时加 "
                          f"--platform {ctx.get('platform','qq')} --uid {ctx.get('uid','')} "
                          f"--raw-hash {_raw_hash(ctx)}，这样对方之后 /自动兑换 查看 能查到自己名下；"
                          f"回复里不要重复完整玩家ID。")})
    if cmd in ("玩家查询","玩家英雄","玩家装备","玩家兵种","玩家排名","战力构成","联盟查询","联盟成员","区排行榜"):
        import wos_player
        fn = {"玩家查询": wos_player.player_query, "玩家英雄": wos_player.heroes_query,
              "玩家装备": wos_player.gear_query, "玩家兵种": wos_player.troops_query,
              "玩家排名": wos_player.ranks_query, "战力构成": wos_player.stats_query,
              "联盟查询": wos_player.alliance_query, "联盟成员": wos_player.alliance_members,
              "区排行榜": wos_player.state_ranks}[cmd]
        emit(fn(ctx, lang, arg))
    if cmd in ("熊坑", "熔炉"):
        emit({"ok": True, "needs_ai": True,
              "ai_text": f"【{cmd}】{ctx.get('name','群友')} 用 /{cmd} {arg}，按 public_context 里熊坑/熔炉/自动兑换口径处理并发图/文案。"})
    if a.cmd in ("发起报名", "退出报名", "参加抽奖", "开奖", "下注"):
        sub = {"发起报名": "创建", "退出报名": "退出", "参加抽奖": "参加", "开奖": "开奖", "下注": "押"}[a.cmd]
        arg = (sub + " " + arg).strip()
    if cmd in ("专属功能", "专属菜单", "怼人设置"):  # /专属菜单 同义映射 /专属功能
        # 怼人模板化(2026-12-19): 只对指定的人私聊开放, 群里/普通人
        # 不露设置。自然语言设置走AI私信理解后调 diss.py CLI。
        if ctx.get("group_kind") != "c2c":
            emit({"ok": True, "text": "这个在私聊里设置，群里不聊这个。"})
        if not (ctx.get("is_owner") or ctx.get("rule_break")):
            emit({"ok": True, "text": "这个暂时只给指定的人用哦。"})
        if cmd == "怼人设置":
            arg, _ft = _strip_text_suffix(arg)
            if _ft:
                ctx["force_text"] = True
        _ex = run("diss.py", "show" if cmd == "怼人设置" else "exclusive", ctx, arg)
        emit(page_image_result(ctx, _ex))
    if cmd == "夺舍":
        # 夺舍子菜单(2026-12-20): 只认主人本人 QQ 私聊, 鼻毛/普通人/
        # 群里不露不执行. 身份核 allow.json owner_openids, 不只信 ctx.
        if ctx.get("group_kind") != "c2c" or (ctx.get("platform") or "qq") != "qq":
            emit({"ok": True, "text": "这个在私聊里设置，群里不聊这个。"})
        _allow = {}
        try:
            with open(os.path.join(BASE, "data", "allow.json")) as _f:
                _allow = json.load(_f)
        except Exception:
            pass
        if not ctx.get("from_owner") or \
                ctx.get("raw_id") not in (_allow.get("owner_openids") or []):
            emit({"ok": True, "text": "这个暂时只给指定的人用哦。"})
        _pos = run("possession.py", "cmd", ctx, arg, timeout=90)
        emit(_pos if arg else page_image_result(ctx, _pos))  # 带参结果含地址要能复制, 不走图片
    if cmd in ("生图", "生视频"):
        # /生图 /生视频 真指令(2026-12-22): 无参二级子菜单+10分钟追问,
        # 带参直接做; 四语别名在 menu_catalog 等价映射到这两个规范名。
        # 生成走 provider 层(智能体/cookie/API 按配置, 见 providers/),
        # 限额口径见 generation_gate.py 与 /生成设置; 慢任务先发等待提示。
        _gen_lang = _prompt_lang()
        if a.cmd in ("生圖", "生視頻"):  # 繁体指令名, 桥语言检测只认 zh
            _gen_lang = "zh-tw"
        _gen_arg = (arg or "").strip()
        if not _gen_arg or _gen_arg.lower() in (
                "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單"):
            _gen_texts = {
                "生图": {
                    "zh": ("🎨 生图子菜单（直接回描述就行，10分钟内有效）\n"
                           "· 比如「一只戴墨镜的猫，夜市霓虹背景」\n"
                           "· 带参考图：引用一张图再发 /生图 描述，按参考图来画\n"
                           "· 小区别：斜杠指令是模板填词、出得快；@我自由发挥更对梗图/上下文\n"
                           "生成慢一点，好了另发；限额口径见 /生成设置（指定的人私聊）"),
                    "zh-tw": ("🎨 生圖子選單（直接回描述就行，10分鐘內有效）\n"
                              "· 比如「一隻戴墨鏡的貓，夜市霓虹背景」\n"
                              "· 帶參考圖：引用一張圖再發 /生圖 描述，按參考圖來畫\n"
                              "· 小區別：斜線指令是模板填詞、出得快；@我自由發揮更對梗圖/上下文\n"
                              "生成慢一點，好了另發；限額口徑見 /生成設定（指定的人私聊）"),
                    "ja": ("🎨 画像生成サブメニュー（説明をそのまま送ってね、10分以内有効）\n"
                           "· 例：「サングラスをかけた猫、夜市のネオン背景」\n"
                           "· 参考画像：画像を引用して /画像生成 説明 で参考に描くよ\n"
                           "· 違い：スラッシュはテンプレートで速い、@で頼むとネタ/文脈に寄せて自由にやるよ\n"
                           "少し遅いので、できたら別送するね"),
                    "en": ("🎨 Image submenu (just reply with a description, valid 10 min)\n"
                           "· e.g. \"a cat in sunglasses, night-market neon background\"\n"
                           "· Reference: quote an image, then /image-gen <description>\n"
                           "· Difference: slash commands are fast template fill-ins; @ me to improvise around memes/context\n"
                           "A bit slow — sent when ready"),
                },
                "生视频": {
                    "zh": ("🎬 生视频子菜单（直接回描述就行，10分钟内有效）\n"
                           "· 比如「猫在屋顶上跳舞，镜头慢慢推近」\n"
                           "· 带源图：引用一张图再发 /生视频 描述，让图动起来\n"
                           "· 小区别：斜杠指令是模板填词、出得快；@我自由发挥更对梗图/上下文\n"
                           "生成慢一点，好了另发；限额口径见 /生成设置（指定的人私聊）"),
                    "zh-tw": ("🎬 生視頻子選單（直接回描述就行，10分鐘內有效）\n"
                              "· 比如「貓在屋頂上跳舞，鏡頭慢慢推近」\n"
                              "· 帶源圖：引用一張圖再發 /生視頻 描述，讓圖動起來\n"
                              "· 小區別：斜線指令是模板填詞、出得快；@我自由發揮更對梗圖/上下文\n"
                              "生成慢一點，好了另發；限額口徑見 /生成設定（指定的人私聊）"),
                    "ja": ("🎬 動画生成サブメニュー（説明をそのまま送ってね、10分以内有効）\n"
                           "· 例：「屋根の上で踊る猫、カメラがゆっくり寄る」\n"
                           "· 元画像：画像を引用して /動画生成 説明 で動かすよ\n"
                           "· 違い：スラッシュはテンプレートで速い、@で頼むとネタ/文脈に寄せて自由にやるよ\n"
                           "少し遅いので、できたら別送するね"),
                    "en": ("🎬 Video submenu (just reply with a description, valid 10 min)\n"
                           "· e.g. \"a cat dancing on a roof, camera slowly pushing in\"\n"
                           "· Source image: quote an image, then /video <description> to animate it\n"
                           "· Difference: slash commands are fast template fill-ins; @ me to improvise around memes/context\n"
                           "A bit slow — sent when ready"),
                },
            }
            emit(page_image_result(ctx, {"ok": True,
                  "text": _gen_texts[cmd].get(_gen_lang, _gen_texts[cmd]["zh"]),
                  "prompt_cmd": cmd}))
        emit({"ok": True, "needs_ai": True,
              "text": "好，正在生成，慢一点，好了另发。",
              "ai_text": (f"【{cmd}】{ctx.get('name','群友')} 的请求：{_gen_arg}\n"
                          "按生成设置限额口径先过 generation_gate 检查再生成；"
                          "有引用图就贴参考图/源图，没有就按描述来；"
                          "成品抓到本地再发群里，不甩临时链接；失败如实说明不装成功。" + ("这是AI生视频，不要改走本地动态漫顶替；动态漫只有明确说动态漫才走。" if cmd == "生视频" else ""))})
    if cmd in ("巡检", "兑换码巡检", "股票巡检", "邮箱巡检"):
        # 巡检2026-12-24挪专属菜单: 订阅页/群菜单/搜索不露;
        # 三项直达指令保留权限不变, /巡检 无参只私聊指定的人列三项。
        _item = {"兑换码巡检": "兑换码", "股票巡检": "股票",
                 "邮箱巡检": "邮箱"}.get(cmd)
        _arg = ((_item + " " + arg).strip() if _item else arg)
        emit(run("watch_status.py", "cmd", ctx, _arg))
    if cmd in ("显示模式", "图片模式"):
        # 显示模式(2026-12-24, 旧名/图片模式别名): 专属切换, 指定的人私聊可看、主人能改。
        emit(page_image_result(ctx, run("image_mode.py", "show", ctx, arg)))
    if cmd == "生成设置":
        # 生成设置(2026-12-20): 指定的人私聊可看, 只有主人能改,
        # 群里/普通人不露。权限判断在 generation_gate.py show 内。
        _gs = run("generation_gate.py", "show", ctx, arg)
        emit(_gs if arg else page_image_result(ctx, _gs))
    if cmd == "音源设置":
        # 音源设置(2026-12-23): 默认音源/默认回退音源, 专属私聊入口,
        # 指定的人可看、只有主人能改。权限判断在 voice_settings.py show 内。
        _vs = run("voice_settings.py", "show", ctx, arg)
        emit(_vs if arg else page_image_result(ctx, _vs))
    if cmd == "唱歌":
        emit(sing_image_result(ctx, run("sing.py", "cmd", ctx, arg)))
    if cmd == "__sing_file":
        # 带 MIDI/mp3 文件 @唱歌: 直接读文件唱(2026-12-26)
        emit(run("sing.py", "file", ctx, arg, timeout=90))
    if cmd == "编曲":
        emit(run("arrange.py", "cmd", ctx, arg))
    if cmd == "音效":
        emit(run("sfx.py", "sfx", ctx, arg))
    if cmd == "环境音":
        emit(run("sfx.py", "ambient", ctx, arg))
    if cmd == "转文字":
        emit(run("media_tools.py", "transcribe", ctx, arg))
    if cmd == "字幕":
        emit(run("media_tools.py", "subtitle", ctx, arg))
    if cmd == "压缩视频":
        emit(run("media_tools.py", "compress", ctx, arg))
    if cmd in ("像素画", "滤镜", "表情包", "动图"):
        # 本地轻量第三批(2026-12-22): Pillow 秒回, 同步出图回 image_path。
        # /表情包 原是 petpet 别名: 摸头/爬/贴贴等头像动图词仍转 petpet,
        # 其余走加字/拼图/九宫格。ascii/拼图/九宫格别名补模式参数。
        if cmd == "表情包" and arg.strip() in (
                "摸头", "摸摸头", "爬", "贴贴", "看扁", "抱抱", "戳戳",
                "举高高", "揉脸", "なでなで", "すりすり"):
            emit(run("batch2_fun.py", "petpet", ctx, arg))
        _sub = {"像素画": "pixel", "滤镜": "filter",
                "表情包": "meme", "动图": "bounce"}[cmd]
        _arg = arg
        if raw_cmd in ("字符画", "ascii") and "ascii" not in _arg.lower():
            _arg = ("ascii " + _arg).strip()
        if raw_cmd in ("拼图", "九宫格") and not _arg.startswith(raw_cmd):
            _arg = (raw_cmd + " " + _arg).strip()
        emit(run("image_tools.py", _sub, ctx, _arg, timeout=60))
    # 本地轻量第四批+剩余项(2026-12-22): OCR/文档/图片处理/图表/
    # 二维码识别/条码/小工具/单位换算/背单词/文件整理/对联/打油诗/
    # 随机生成/文字冒险/鼓机/节拍器/合唱/电台剧/变声/音频剪辑/调音器。
    _LIGHT_TOOLS = {"小工具": "tools", "单位换算": "unit", "图表": "chart",
                    "二维码识别": "qrdec", "条码": "barcode",
                    "对联": "couplet", "打油诗": "doggerel",
                    "随机生成": "random", "文字冒险": "adventure",
                    "背单词": "vocab"}
    _LIGHT_MEDIA = {"OCR": "ocr", "文档转换": "doc", "图片处理": "imgproc",
                    "文件整理": "tidy", "鼓机": "drums",
                    "节拍器": "metronome", "合唱": "chorus",
                    "电台剧": "radio", "变声": "voicechg",
                    "音频剪辑": "audioedit", "调音器": "tuner"}
    if cmd in _LIGHT_TOOLS:
        emit(run("light_tools.py", _LIGHT_TOOLS[cmd], ctx, arg, timeout=60))
    if cmd in _LIGHT_MEDIA:
        emit(run("light_media.py", _LIGHT_MEDIA[cmd], ctx, arg, timeout=85))
    if cmd == "互动剧情":
        # 互动剧情(2026-12-23): 多题材分支剧情+数值+存档+群投票,
        # 配图可选贴漫剧素材; 本地状态机秒回, story.py 自带剧本库。
        emit(run("story.py", "story", ctx, arg, timeout=30))
    if cmd == "动态漫":
        # 本地动态漫(2026-12-22上线/2026-12-23改名+现编): 任意主题
        # 现编剧本分镜+立绘分层动作+TTS字幕音效, 异步好了另发。
        # /漫剧 不是真指令, 只指引到这里(真漫剧后续另做)。
        emit(run("motion_comic.py", "motion_comic", ctx, arg, timeout=60))
    if cmd == "猜歌" and (arg or "").strip().startswith(
            ("听音", "聽音", "音频", "音頻")):
        emit(run("light_tools.py", "songguess", ctx, arg, timeout=60))
    if cmd == "唱歌编曲":
        # /唱歌编曲(2026-12-23撤重复子菜单): 无参直达音乐菜单,
        # 带参转发唱歌/编曲; 跨语种映射带明确参数(日语音源/中文音源)
        # 本地解析 target_lang, 不走 needs_ai (纯本地模式也能用)。
        _sm_lang = _prompt_lang()
        if a.cmd == "唱歌編曲":  # 日文名 歌と編曲 也含編, 不能误判繁体
            _sm_lang = "zh-tw"
        _sm_arg = (arg or "").strip()
        if not _sm_arg or _sm_arg.lower() in (
                "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單"):
            # 撤重复子菜单(2026-12-23): 无参直接给音乐菜单(与 /音乐 同页),
            # 不再自维护一份唱歌/编曲说明; 带参转发逻辑不变。
            _mctx = dict(ctx)
            if _sm_lang in ("ja", "en", "zh-tw"):
                _mctx["menu_lang"] = _sm_lang
            _mr = run("batch1_foundation.py", "menu", _mctx, "创作 音乐")
            emit(menu_image_result(_mctx, "创作 音乐",
                                   _mr.get("text") or "") or _mr)
        _m = re.match(r"^(?:唱歌|唱首歌|点歌|歌う|sing)\s*[:：]?\s*(.*)$",
                      _sm_arg, re.I | re.S)
        if _m:
            emit(run("sing.py", "cmd", ctx, _m.group(1).strip()))
        _m = re.match(r"^(?:编曲|編曲|作曲|arrange)\s*[:：]?\s*(.*)$",
                      _sm_arg, re.I | re.S)
        if _m:
            emit(run("arrange.py", "cmd", ctx, _m.group(1).strip()))
        # 工程/MIDI 导出 (可带语种: 工程 日语/中文) 本地生成映射工程;
        # 带日语音源/中文音源等明确参数的点歌落到下面默认唱歌,
        # sing.py 本地解析 target_lang, 都不走 needs_ai。
        import sing as _sing_mod
        if _sing_mod.parse_archive_arg(_sm_arg) or _sing_mod.parse_audio_arg(_sm_arg) is not False:
            emit(run("sing.py", "cmd", ctx, _sm_arg))
        # 编曲线索(电子/爵士/8bit/主音色/纯音乐)且无唱歌线索才转编曲,
        # 其余默认唱歌(主题/歌词/带伴奏/换音源/唱歌风格)。
        if re.search(r"电子|電子|爵士|8bit|钢琴|鋼琴|弦乐|弦樂|吉他|"
                     r"合成器|纯音乐|純音樂|インスト|jazz|electronic|chiptune",
                     _sm_arg, re.I) and not re.search(
                     r"带伴奏|帶伴奏|伴奏付き|歌词|歌詞|lyrics|音源|三色|"
                     r"chiaki|唱", _sm_arg, re.I):
            emit(run("arrange.py", "cmd", ctx, _sm_arg))
        emit(run("sing.py", "cmd", ctx, _sm_arg))
    if cmd in ("说", "说话"):  # /说 主名, /说话 别名(2026-12-19改名)
        emit(run("voice_cmd.py", "say", ctx, arg))
    if cmd == "语音回":
        emit(run("voice_cmd.py", "voice_reply", ctx, arg))
    if cmd == "群风格":
        emit(run("batch1_foundation.py", "group_style", ctx, arg))
    if cmd == "学我" and re.fullmatch(r"(说话|讲话|的语气|语气)", (arg or "").strip()):
        ctx2 = dict(ctx); ctx2["mentions"] = [{"uid": ctx.get("uid", ""), "name": ctx.get("name", "")}]
        r = run("batch1_foundation.py", "imitate", ctx2, "随便来一句")
        if r.get("needs_ai"):
            prof = r.get("profile") or {}
            r["ai_text"] = (f"【模仿秀】用群友「{ctx.get('name','')}」的语气随便说一句\n"
                            f"语气画像：{json.dumps(prof, ensure_ascii=False)}\n"
                            "要求：开头带「🎭模仿秀·学」标记,只模仿语气不冒充本人表态。")
        emit(r)
    if cmd in FAMILIES:
        emit(family_dispatch(cmd, ctx, arg))
    if cmd in ROUTES:
        if cmd in ("订阅", "B站订阅", "GitHub订阅"):
            arg, _force_text = _strip_text_suffix(arg)
            if _force_text:
                ctx["force_text"] = True
        script, sub, prefix = ROUTES[cmd]
        _r = run(script, sub, ctx, (prefix + arg).strip() if prefix else arg)
        # 订阅图片覆盖(2026-12-24锐锐定): 图片模式只管成页内容,
        # 订阅列表/状态/可加走图片; 开关这类短确认直接文本不走图片。
        _sub_parts = (arg or "").strip().split()
        _sub_head = _sub_parts[0] if _sub_parts else ""
        # 改名/显示名/类型无参用法页同口径跟随显示模式(2026-12-24锐锐定);
        # 带参是短确认/报错, 仍文本。
        _sub_usage_page = len(_sub_parts) == 1 and _sub_head in (
            "改名", "名前変更", "rename", "显示名", "顯示名", "表示名",
            "label", "类型", "類型", "種類", "type")
        if cmd in ("订阅", "B站订阅", "GitHub订阅") and (_sub_usage_page or _sub_head in (
                "", "列表", "list", "一覧", "清單", "清单", "状态", "status",
                "状態", "狀態", "可加", "addable", "追加可能", "可加源",
                "タイプ", "types", "可加類型")):
            _r = page_image_result(ctx, _r)
        finish(_r, cmd, ctx, arg)
    r = existing_fast(cmd, ctx, arg)
    if r is not None:
        if cmd == "签到" and r.get("ok"):
            dm = run("batch2_core.py", "daily_mark", ctx, "签到")
            if not dm.get("ok"):
                r = dict(r)
                r["text"] = str(r.get("text") or "") + "\n（每日进度同步失败，签到金币已到账，/每日 可能没记上，稍后再 /签到 一次可补同步）"
        finish(r, cmd, ctx, arg)
    emit({"ok": False, "unknown": True, "canonical": cmd})

if __name__ == "__main__":
    main()
