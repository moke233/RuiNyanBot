#!/usr/bin/env python3
"""怼人模板化(2026-12-19锐锐定): 配置 data/diss_config.json(0600)。

目标名单/骂词表/指代词/形式比例/按群开关都在配置里, 不再写死某个人。
设置只走私信自然语言: 锐锐/人已魔私信说「以后某某骂你就怼回去」,
AI 理解是谁后调本脚本 CLI 落配置; 对不上账号就追问, 不硬猜。
群里不露设置过程, 普通人无权。

固定命令(主人/信任私信, 纯本地/半智能体兜底; 智能体模式直接
大白话说「以后某某骂你就怼回去」即可, 不用背命令):
  /怼人目标 添加|删除 <昵称>  /怼人形式 <文字 语音 唱歌 生图%>
  /怼人冷却 [秒|作息 秒]  /怼人文案 添加|删除 <池名> <文案>
  /怼人文案池 [列表]|查看 <池名>|新建 <池名> [触发]|删除 <池名>|恢复 <池名>
  /怼人文案池 绑定|解绑 <池名> <昵称>   (文案池注册表, 按需增减;
  默认内置 通用/作息/工作/唱歌 四池, 目标可绑多池, 纯本地可用)
  /怼人开关 开|关|群开 <群标识>|群关 <群标识>  /怼人关键词 添加|删除 [指代] <词>

CLI(供AI/维护调用, 输出JSON):
  diss.py show
  diss.py add-target <昵称> [--hash <sender_uid哈希>]
  diss.py remove-target <昵称>
  diss.py add-keyword <词> [--ref] / remove-keyword <词> [--ref]
  diss.py on|off
  diss.py pick-form [--seed N]   按 form_ratio 抽回怼形式(text/voice/sing/image)
  diss.py set-form <text,voice,sing,image 百分比>  如 70,15,5,10
  diss.py group-off <group_openid> / group-on <group_openid>
add-target 不带 --hash 时从 data/chatlog.jsonl 按 sender_name 精确匹配
找 sender_uid; 找不到/多个候选返回 ok:false + candidates, 让AI追问。
"""
import argparse, datetime, json, os, random, re, sys

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("DISS_CONFIG_PATH") or os.path.join(BASE, "data", "diss_config.json")
CHATLOG = os.path.join(BASE, "data", "chatlog.jsonl")
LEGACY = os.path.join(BASE, "data", "feilong_watch.json")

DEFAULT_INSULT = ["笨", "蠢", "废物", "垃圾", "傻逼", "傻子", "弱智", "智障",
                  "白痴", "脑残", "没脑子", "低能", "废柴", "人工智障",
                  "不会唱歌", "唱歌难听"]
DEFAULT_REF = ["AI", "muse", "缪斯", "机器人", "耗子", "老鼠", "模型"]

# 作息查房型 watch(2026-12-23): 独立于骂词的语义触发——某人总盯着
# 主人作息/催睡觉/阴阳白天出现时怼。patterns 粗筛入队, AI 精准判断
# 是不是在阴阳主人作息, 是才按 reply_templates 抽一句改口吻怼,
# 不提任何具体旧事; 说自己没睡/正常关心/聊别人作息安静不发。
SCHEDULE_WATCH = {
    "kind": "schedule_teasing",
    "cooldown_seconds": 300,
    "form": "text",
    "patterns": [
        r"(群主|锐锐|他|你).{0,6}(还不睡|怎么还不睡|不睡觉|没睡觉|还没睡|睡不睡)",
        r"(还不睡觉|还不睡|怎么还没睡|还没睡啊|还没睡呢|还没睡吗|不睡觉吗|睡不睡觉)",
        r"白天.{0,8}(还醒着|没睡|不睡|出现|冒泡|在群里|还在线)",
        r"(不是|以为|还以为).{0,6}白天.{0,4}睡",
        r"(作息|熬夜|通宵).{0,6}(群主|锐锐|他|你)",
        r"(群主|锐锐).{0,6}(作息|熬夜|通宵|白天睡)",
        # 播报起床变体(2026-12-26): 指向群主/锐锐说又起床了/起床了/
        # 醒了也算查房; 必须带群主/锐锐指向, 自述起床/聊别人不命中,
        # 且触发本身只认配置目标账号哈希, 普通人说同样的话不入队。
        r"(群主|锐锐).{0,4}(又起床了|起床了|起床啦|睡醒了|醒了|醒啦)",
        r"(又起床了|起床了|醒了).{0,4}(群主|锐锐)",
        # 固定话术变体(2026-12-26): 指向群主/锐锐问做什么工作也算查房式
        # 盯人; 必须带群主/锐锐指向, 普通问职业/修空调梗讨论不命中,
        # 且触发本身只认配置目标账号哈希, 普通人说同样的话不入队。
        r"(群主|锐锐).{0,8}(做什么工作|干什么工作|什么工作|做什么的|干啥的|干什么的)",
        r"(感兴趣|好奇).{0,6}(群主|锐锐).{0,8}(工作|做什么|干什么|干啥)",
        r"(做什么工作的|干什么工作的).{0,4}(群主|锐锐)",
        # 无「感兴趣」版(2026-12-26补充): 裸问也算, 因触发只认目标
        # 账号哈希, 普通人说不入队; 修空调梗语境在 match 里排除。
        r"(做什么工作|干什么工作|做什么工作的|干什么工作的)",
    ],
    "reply_templates": [
        "又来查房了？群主醒着犯法啊",
        "谁规定我白天必须睡，你给我排的班？",
        "作息警察下班吧，没人给你发工资",
        "你是闹钟成精了？天天催人睡觉",
        "我白天出现你难受，那你闭眼",
        "群主不睡你睡不着是吧",
        "白天冒泡还要跟你报备？",
        "你熬不住就睡，别盯着别人作息找平衡",
        "你自己不也醒着呢，查房的先交代自己作息",
        "群主起床还要跟你打卡？查房查上瘾了",
        "又来播报群主起床，你是群里的闹钟精？",
        "盯得这么紧，群主醒没醒比你自己睡没睡还重要？",
        "起床了也犯法？作息警察管得真宽",
    ],
    # 工作类单独文案池(2026-12-26): 做什么工作不是查房, 不套查房文案
    "job_reply_templates": [
        "又查户口了？群主做什么工作还要跟你报备",
        "对群主这么感兴趣，暗恋就直说",
        "群主的工作是当群主，你的工作是打听群主？",
        "问这么细，你是来应聘还是来相亲",
        "群主做什么工作关你什么事，工资又不分你",
    ],
    "note": "只怼盯作息/催睡觉/阴阳白天出现/播报群主起床/指向群主问做什么工作的固定话术, 不提具体旧事; 一句收, 冷却内不连怼",
}

def match_schedule_watch(text, watch=None):
    """作息查房语义粗筛: 命中返回 True。自述没睡不算。"""
    t = str(text or "").strip()
    if not t or re.match(r"^(我|俺|咱)(还)?(没睡|不睡|睡不着|熬夜|通宵)", t):
        return False
    if re.search(r"师傅|空调|修空调", t):  # 修空调梗正常讨论不算查房
        return False
    pats = (watch or SCHEDULE_WATCH).get("patterns") or []
    return any(re.search(pat, t) for pat in pats)


def default_config():
    cfg = {
        "enabled": True,
        "targets": [],
        "insult_words": list(DEFAULT_INSULT),
        "ref_words": list(DEFAULT_REF),
        "form_ratio": {"text": 0.7, "voice": 0.15, "sing": 0.05, "image": 0.1},
        "cooldown_seconds": 45,
        "reply_templates": ["就这？骂人都没新词了", "我有名字，叫锐喵，别张口就来",
                            "嘴硬是你的本事，怼回去是我的"],
        "groups": {"default_enabled": True, "disabled_groups": []},
        "note": "怼人配置(2026-12-19模板化): 私信自然语言设置, 群里不露;"
                "目标认sender_uid哈希(sha256(member_openid)前16位)防冒充昵称",
    }
    # 旧写死名单迁移: 大叔迁入行为不变
    try:
        legacy = json.load(open(LEGACY, encoding="utf-8"))
        hashes = legacy.get("sender_uid_hashes") or []
        names = legacy.get("nicknames") or []
        if hashes or names:
            cfg["targets"].append({
                "nickname": names[0] if names else "目标",
                "sender_uid_hashes": hashes,
            })
    except Exception:
        pass
    return cfg


# ---- 文案池注册表(2026-12-26): 不固定通用/作息, 按需增减 ----
# 每池 {id,name,trigger,builtin,templates,bound[昵称]}; 目标可绑多池。
# 默认内置四池; 内置池可删(记 deleted_builtin 防自动复活), 可恢复。
# 旧字段 cfg.reply_templates / watch.reply_templates / job_reply_templates
# 与池双向同步(保存时池->旧字段), 旧代码/口径读旧字段不丢文案。
# 池 v2(2026-12-26): 池 = 触发规则(关键词/正则/语义标签) + 文案模板
# (变量 {昵称}{时段}{第几次}{关键词}{群名}) + 绑定关系。整句模板优先,
# 片段(open/close)只做可选修饰且整句校验防怪句; 权重+最近发过降权防重复。
# 纯本地模板填充, 半智能体语义标签喂模型判断, 智能体池作参考不照抄。
BUILTIN_POOLS = [
    {"id": "general", "name": "通用", "trigger": "骂人/阴阳锐喵或主人",
     "keywords": [], "patterns": [],
     "semantic_tags": ["骂锐喵", "阴阳锐喵", "骂主人", "把锐喵当没名字工具"],
     "fragments": {"open": ["哟，{昵称}，", "啧，"],
                   "close": ["下次换句新鲜的。", "记住了没？"]}},
    {"id": "schedule", "name": "作息", "trigger": "盯作息/催睡觉/阴阳白天出现/播报群主起床",
     "keywords": ["还不睡", "不睡觉", "白天睡", "作息", "熬夜", "通宵",
                  "群主又起床", "群主起床了", "群主醒了", "锐锐起床了", "锐锐醒了"],
     "patterns": SCHEDULE_WATCH["patterns"][:8],
     "semantic_tags": ["盯作息", "催睡觉", "阴阳白天出现", "播报群主起床"],
     "fragments": {"open": ["又来了，{昵称}，", "查房的来了，"],
                   "close": ["作息警察也该下班了。", "你先睡你的。"]}},
    {"id": "job", "name": "工作", "trigger": "指向群主问做什么工作",
     "keywords": ["做什么工作", "干什么工作", "什么工作", "做什么的"],
     "patterns": SCHEDULE_WATCH["patterns"][8:],
     "semantic_tags": ["问群主工作", "查户口式打听"],
     "fragments": {"open": ["又查户口了，{昵称}，", "打听得挺细啊，"],
                   "close": ["工资又不分你。", "下次换个问题。"]}},
    {"id": "singing", "name": "唱歌", "trigger": "吐槽唱歌/翻唱/编曲不行",
     "keywords": ["不会唱歌", "唱歌难听", "AI唱歌", "失败率", "翻唱",
                  "唱得不行", "唱的什么", "没变化"],
     "patterns": [r"(唱歌|翻唱|编曲).{0,8}(不行|难听|失败|没变化|太低)",
                  r"AI.{0,4}唱歌.{0,8}(失败|不行|难听)"],
     "semantic_tags": ["吐槽唱歌不行", "嫌翻唱不像", "阴阳AI唱歌"],
     "fragments": {"open": ["唱歌这事吧，{昵称}，", "先说现状，"],
                   "close": ["条件有限，先说清。", "不服你来一首。"]}},
]
_OLD_BUILTIN_TEMPLATES = {
    "general": ["就这？骂人都没新词了", "我有名字，叫锐喵，别张口就来",
                "嘴硬是你的本事，怼回去是我的"],
    "schedule": list(SCHEDULE_WATCH["reply_templates"]),
    "job": list(SCHEDULE_WATCH["job_reply_templates"]),
}
def _builtin_templates(pid):
    if pid == "general":
        return [
            "就这？{昵称}骂人都没新词了",
            "我有名字，叫锐喵，别张口就来",
            "嘴硬是你的本事，怼回去是我的",
            "{时段}就这么有精神，把劲儿用在抽卡上早出金了",
            "「{关键词}」都说出口了，{昵称}你词汇量就到这儿？",
            "这都{第几次}了，{昵称}你还挺坚持",
            "在{群名}骂我，胆子不小，词儿倒是挺旧",
            "行行行，你最会说了，我记小本本了",
        ]
    if pid == "schedule":
        return [
            "又来查房了？群主{时段}醒着犯法啊",
            "谁规定我白天必须睡，{昵称}你给我排的班？",
            "作息警察下班吧，没人给你发工资",
            "你是闹钟成精了？天天催人睡觉",
            "我{时段}出现你难受，那你闭眼",
            "群主不睡你睡不着是吧",
            "白天冒泡还要跟{昵称}报备？",
            "你熬不住就睡，别盯着别人作息找平衡",
            "你自己不也醒着呢，查房的先交代自己作息",
            "这都{第几次}查房了，{昵称}你比闹钟还准时",
            "在{群名}盯作息，你是把群当考勤机了？",
            "群主的作息归群主管，你的作息归你自己管",
            "群主起床还要跟{昵称}打卡？查房查上瘾了",
            "又来播报群主起床，{昵称}你是群里的闹钟精？",
            "盯得这么紧，群主醒没醒比你自己睡没睡还重要？",
            "起床了也犯法？作息警察管得真宽",
        ]
    if pid == "job":
        return [
            "又查户口了？群主做什么工作还要跟{昵称}报备",
            "对群主这么感兴趣，暗恋就直说",
            "群主的工作是当群主，你的工作是打听群主？",
            "问这么细，{昵称}你是来应聘还是来相亲",
            "群主做什么工作关你什么事，工资又不分你",
            "这都{第几次}问工作了，答案还是不告诉你",
            "{时段}就查户口，{昵称}你比人事还敬业",
            "在{群名}问这个，你是想给群主发 offer？",
        ]
    if pid == "singing":
        return [
            "这套是本地实现的，{昵称}，适配好是有可能的，条件有限先说清",
            "正儿八经的AI唱歌网站一般也做不到翻唱，{昵称}别拿它当标准答案",
            "这就跟调教初音、洛天依唱歌一样，要一点点调，{昵称}你调一首试试",
            "要不{昵称}你用VOCALOID弄一首出来？扒谱画音符调参数，弄完再来点评",
            "失败率100%先记账，{昵称}，等这版发出来再更新数据",
            "没扒到谱就是凭记忆还原标志段落，明说了，{昵称}别装没听见",
            "本地音源加现编伴奏，条件就这些，{昵称}嫌弃可以，装懂不行",
            "{昵称}点歌动嘴最快，真让你调教一首，怕是先投降",
            "这版不行就重唱一版，{昵称}，数据更新了你也更新下评价",
            "在{群名}嫌唱歌，{昵称}你倒是唱两句打个样",
            "打开工程画音符这事{昵称}怕是连第一步点哪都不知道，点评倒挺熟练",
            "调教歌姬是细活，{昵称}你先把一小节调顺了再来挑",
            "今晚刚优化过一轮，{昵称}，你那套旧评价也该更新了",
            "比{昵称}强多了，我至少真唱出来了，你只会动嘴",
            "谱在手里照着唱和凭空哼是两回事，{昵称}别混为一谈",
            "这版抽轨伴奏都对齐了，{昵称}，失败率数据记得改",
        ]
    return []

def ensure_pools(cfg):
    """旧配置迁移建池(不丢文案) + 补齐结构。返回是否改动。"""
    changed = False
    pools = cfg.get("pools")
    if not isinstance(pools, list):
        pools = []
        watch_names = [t.get("nickname") for t in cfg.get("targets") or [] if t.get("watch")]
        plain_names = [t.get("nickname") for t in cfg.get("targets") or [] if not t.get("watch")]
        def merged(key):
            out = []
            for t in cfg.get("targets") or []:
                for x in ((t.get("watch") or {}).get(key) or []):
                    if x not in out: out.append(x)
            return out
        seeds = {"general": (list(cfg.get("reply_templates") or []) or _builtin_templates("general"), plain_names),
                 "schedule": (merged("reply_templates") or _builtin_templates("schedule"), watch_names),
                 "job": (merged("job_reply_templates") or _builtin_templates("job"), watch_names),
                 "singing": (_builtin_templates("singing"), plain_names)}
        for b in BUILTIN_POOLS:
            tpl, bound = seeds[b["id"]]
            pools.append({**b, "builtin": True, "templates": tpl,
                          "bound": [n for n in bound if n]})
        cfg["pools"] = pools; changed = True
    for pool in pools:
        for k, v in (("templates", []), ("bound", []), ("trigger", "自定义"),
                     ("builtin", False), ("keywords", []), ("patterns", []),
                     ("semantic_tags", []),
                     ("fragments", {"open": [], "close": []})):
            if k not in pool:
                pool[k] = v; changed = True
        b = next((x for x in BUILTIN_POOLS if x["id"] == pool.get("id")), None)
        if b and pool.get("builtin"):
            for k in ("keywords", "patterns", "semantic_tags", "fragments"):
                if not pool.get(k):
                    pool[k] = json.loads(json.dumps(b[k])); changed = True
            cur = [template_text(x) for x in pool.get("templates") or []]
            old = _OLD_BUILTIN_TEMPLATES.get(b["id"], [])
            if cur and all(x in old for x in cur) and cur != _builtin_templates(b["id"]):
                pool["templates"] = _builtin_templates(b["id"]); changed = True
            elif cur and not any("{" in x for x in cur):
                extra = [x for x in cur if x not in old]
                pool["templates"] = _builtin_templates(b["id"]) + extra
                changed = True
    # 一次性迁移(2026-12-26 播报群主起床): 旧配置池/watch 已有 patterns
    # 不会被上面的空值补齐覆盖, 这里按标记补一次新触发与文案; 之后用户
    # 删掉不复活。只补内置作息池与已有 watch, 不新建目标/绑定。
    # 唱歌池补齐(2026-12-26): 旧配置没有唱歌池且没删过就补, 绑定跟通用池
    if not any(x.get("id") == "singing" for x in pools) and \
            "singing" not in (cfg.get("deleted_builtin_pools") or []):
        b = next(x for x in BUILTIN_POOLS if x["id"] == "singing")
        gen = next((x for x in pools if x.get("id") == "general"), None)
        bound = list((gen or {}).get("bound") or []) or \
            [t.get("nickname") for t in cfg.get("targets") or [] if not t.get("watch")]
        pools.append({**json.loads(json.dumps(b)), "builtin": True,
                      "templates": _builtin_templates("singing"),
                      "bound": [n for n in bound if n]})
        changed = True
    migrations = cfg.setdefault("diss_migrations", [])
    if "schedule_wake_20261226" not in migrations:
        sched = next((x for x in pools if x.get("id") == "schedule"), None)
        builtin_sched = next(x for x in BUILTIN_POOLS if x["id"] == "schedule")
        if sched is not None:
            for k in ("keywords", "patterns", "semantic_tags"):
                cur = sched.setdefault(k, [])
                for v in builtin_sched[k]:
                    if v not in cur:
                        cur.append(v)
            if sched.get("trigger") == "盯作息/催睡觉/阴阳白天出现":
                sched["trigger"] = builtin_sched["trigger"]
            cur_tpl = [template_text(x) for x in sched.get("templates") or []]
            for tpl in _builtin_templates("schedule")[-4:]:
                if tpl not in cur_tpl:
                    sched.setdefault("templates", []).append(tpl)
        for t in cfg.get("targets") or []:
            w = t.get("watch")
            if w:
                cur = w.setdefault("patterns", [])
                for pat in SCHEDULE_WATCH["patterns"][:8]:
                    if pat not in cur:
                        cur.append(pat)
        migrations.append("schedule_wake_20261226")
        changed = True
    if "singing_rotate_20261227" not in migrations:
        sing_pool = next((x for x in pools if x.get("id") == "singing"), None)
        if sing_pool is not None:
            cur_tpl = [template_text(x) for x in sing_pool.get("templates") or []]
            for tpl in _builtin_templates("singing"):
                if tpl not in cur_tpl:
                    sing_pool.setdefault("templates", []).append(tpl)
        migrations.append("singing_rotate_20261227"); changed = True
    if cfg.get("pool_version") != 2:
        cfg["pool_version"] = 2; changed = True
    return changed

def sync_legacy(cfg):
    """池 -> 旧字段, 供仍读旧字段的代码/口径。"""
    by_id = {p.get("id"): p for p in cfg.get("pools") or []}
    if "general" in by_id:
        cfg["reply_templates"] = [template_text(x) for x in by_id["general"].get("templates") or []]
    for t in cfg.get("targets") or []:
        w = t.get("watch")
        if w:
            if "schedule" in by_id:
                w["reply_templates"] = [template_text(x) for x in by_id["schedule"].get("templates") or []]
            if "job" in by_id:
                w["job_reply_templates"] = [template_text(x) for x in by_id["job"].get("templates") or []]

def find_pool(cfg, name):
    name = (name or "").strip()
    for pool in cfg.get("pools") or []:
        if name in (pool.get("name"), pool.get("id")):
            return pool
    return None

def pool_names(cfg):
    return "、".join(p.get("name", "?") for p in cfg.get("pools") or []) or "（无）"



# ---- 池 v2 引擎: 变量渲染 / 触发匹配 / 加权防重复抽句 ----
POOL_VARS = ("昵称", "时段", "第几次", "关键词", "群名")

def template_text(entry):
    if isinstance(entry, dict):
        return str(entry.get("text") or "")
    return str(entry or "")

def template_weight(entry):
    if isinstance(entry, dict):
        try:
            return max(0.01, float(entry.get("weight", 1)))
        except Exception:
            return 1.0
    return 1.0

def validate_template(text):
    t = str(text or "").strip()
    if not t:
        return "文案是空的"
    if len(t) > 80:
        return "文案太长了（80字内，一句收）"
    for var in re.findall(r"\{([^{}]*)\}", t):
        if var not in POOL_VARS:
            return "变量 {%s} 不认，只认：" % var + " ".join("{%s}" % v for v in POOL_VARS)
    if t.count("{") != t.count("}"):
        return "变量括号没配平"
    if re.search(r"^[，。！？、；：]", t):
        return "开头是标点，读着怪"
    if re.search(r"([，。！？])\1", t):
        return "标点重复了，读着怪"
    return None

def _period(hour=None):
    h = datetime.datetime.now().hour if hour is None else int(hour)
    if h < 5: return "深夜"
    if h < 8: return "早上"
    if h < 11: return "上午"
    if h < 13: return "中午"
    if h < 18: return "下午"
    if h < 23: return "晚上"
    return "深夜"

def render_template(text, ctx=None):
    ctx = ctx or {}
    vals = {
        "昵称": str(ctx.get("昵称") or ctx.get("nickname") or "这位"),
        "时段": str(ctx.get("时段") or _period(ctx.get("hour"))),
        "第几次": "第%d次" % int(ctx.get("count") or ctx.get("第几次") or 1),
        "关键词": str(ctx.get("关键词") or ctx.get("keyword") or ""),
        "群名": str(ctx.get("群名") or ctx.get("group") or "这个群"),
    }
    out = str(text or "")
    for k, v in vals.items():
        out = out.replace("{%s}" % k, v)
    return out.strip()

def validate_rendered(text):
    t = str(text or "").strip()
    if not t or "{" in t or "}" in t:
        return False
    if re.search(r"^[，。！？、；：]|[，。！？]{2}|「」|『』", t):
        return False
    return len(t) <= 90

def _safe_search(pat, t):
    try:
        return bool(re.search(pat, t))
    except Exception:
        return False

def match_pools(cfg, text, nickname=None):
    ensure_pools(cfg)
    t = str(text or "")
    if re.search(r"师傅|空调|修空调", t):
        return []
    out = []
    for pool in cfg.get("pools") or []:
        if nickname and nickname not in (pool.get("bound") or []):
            continue
        kw_hit = next((k for k in pool.get("keywords") or [] if k and k in t), "")
        pat_hit = any(_safe_search(pat, t) for pat in pool.get("patterns") or [])
        if kw_hit or pat_hit:
            out.append({"pool": pool.get("name"), "pool_id": pool.get("id"),
                        "keyword": kw_hit, "score": 2 if kw_hit else 1,
                        "semantic_tags": pool.get("semantic_tags") or []})
    return sorted(out, key=lambda x: -x["score"])

def pick_reply(cfg, pool_name, ctx=None, rng=None, record=False):
    ensure_pools(cfg)
    pool = find_pool(cfg, pool_name)
    if not pool:
        return None
    ctx = dict(ctx or {})
    rng = rng or random
    recent = (cfg.get("diss_recent") or {}).get(pool.get("id")) or []
    if not ctx.get("count"):
        ctx["count"] = len(recent) + 1
    cands = []
    for entry in pool.get("templates") or []:
        tpl = template_text(entry)
        if "{关键词}" in tpl and not (ctx.get("关键词") or ctx.get("keyword")):
            continue
        rendered = render_template(tpl, ctx)
        if not validate_rendered(rendered):
            continue
        w = template_weight(entry)
        if rendered in recent[-3:]:
            w *= 0.03
        elif rendered in recent:
            w *= 0.2
        # 同一句式梗连用像复制粘贴(2026-12-27 VOCALOID句教训):
        # 最近3句出现过的标志词(VOCALOID/调教/失败率)本轮降权轮换
        for _mark in ("VOCALOID", "调教", "失败率", "打开工程"):
            if _mark in rendered and any(_mark in r for r in recent[-3:]):
                w *= 0.02
        cands.append((rendered, w))
    if not cands:
        return None
    if len(cands) > 1 and recent:
        fresh = [c for c in cands if c[0] != recent[-1]]
        if fresh:
            cands = fresh
    total = sum(w for _, w in cands)
    x = rng.random() * total; acc = 0.0; picked = cands[-1][0]
    for text, w in cands:
        acc += w
        if x < acc:
            picked = text; break
    frag = pool.get("fragments") or {}
    opens = [render_template(o, ctx) for o in frag.get("open") or []]
    closes = [render_template(c, ctx) for c in frag.get("close") or []]
    if opens and rng.random() < 0.3 and not picked.startswith(("哟", "啧", "又")):
        cand = rng.choice(opens) + picked
        if validate_rendered(cand):
            picked = cand
    if closes and rng.random() < 0.25:
        close = rng.choice(closes)
        if close not in picked:
            base = picked if picked[-1:] in "。！？" else picked + "。"
            cand = base + close
            if validate_rendered(cand):
                picked = cand
    if record:
        hist = cfg.setdefault("diss_recent", {}).setdefault(pool.get("id"), [])
        hist.append(picked)
        del hist[:-8]
    return picked

def pool_semantic_hint(cfg, nickname=None):
    ensure_pools(cfg)
    out = []
    for pool in cfg.get("pools") or []:
        if nickname and nickname not in (pool.get("bound") or []):
            continue
        out.append({"pool": pool.get("name"),
                    "semantic_tags": pool.get("semantic_tags") or [],
                    "style_examples": [template_text(x) for x in
                                       (pool.get("templates") or [])[:3]]})
    return out

def load():
    try:
        cfg = json.load(open(CONFIG, encoding="utf-8"))
        if isinstance(cfg, dict) and "targets" in cfg:
            r = cfg.get("form_ratio") or {}
            if "image" not in r:  # 2026-12-21 加生图整人: 旧默认80/15/5迁70/15/5/10
                if abs(r.get("text",0)-0.8)<1e-9 and abs(r.get("voice",0)-0.15)<1e-9 and abs(r.get("sing",0)-0.05)<1e-9:
                    cfg["form_ratio"] = {"text":0.7,"voice":0.15,"sing":0.05,"image":0.1}
                else:
                    r["image"] = 0.0; cfg["form_ratio"] = r
                save(cfg)
            if "cooldown_seconds" not in cfg:
                cfg["cooldown_seconds"] = 45
            if ensure_pools(cfg):
                save(cfg)
            return cfg
    except Exception:
        pass
    cfg = default_config()
    save(cfg)
    return cfg


def save(cfg):
    if isinstance(cfg.get("pools"), list):
        sync_legacy(cfg)
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG)


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def resolve_nickname(name):
    """chatlog 里按 sender_name 精确匹配 sender_uid, 返回 {uid: count}。"""
    found = {}
    try:
        with open(CHATLOG, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if e.get("sender_name") == name and e.get("sender_uid"):
                    found[e["sender_uid"]] = found.get(e["sender_uid"], 0) + 1
    except Exception:
        pass
    return found


def _form_text(cfg):
    ratio = cfg.get("form_ratio") or {}
    return (f"文字{round(ratio.get('text',0)*100)}%/语音{round(ratio.get('voice',0)*100)}%"
            f"/唱歌{round(ratio.get('sing',0)*100)}%/生图{round(ratio.get('image',0)*100)}%")

def _watch_cooldown(cfg, bound=None):
    cd = 300
    for t in cfg.get("targets") or []:
        if bound is not None and t.get("nickname") not in bound:
            continue
        if (t.get("watch") or {}).get("cooldown_seconds"):
            return t["watch"]["cooldown_seconds"]
    return cd

def render_settings(cfg=None, sub=""):
    """怼人设置主菜单(疏排版, 2026-12-26): 主页只状态+池概览+子菜单入口,
    详情拆 文案池/形式/冷却/命令 子菜单, 不再一页塞满。"""
    cfg = cfg or load()
    ensure_pools(cfg)
    sub = (sub or "").strip()
    # 文字版后缀在 dispatch 已剥; 直接调 CLI 时也认
    for suf in (" 文字", " 文本", " text"):
        if sub.endswith(suf):
            sub = sub[:-len(suf)].strip()
    targets = cfg.get("targets") or []
    pools = cfg.get("pools") or []
    if sub in ("文案池", "池", "pools"):
        lines = ["/怼人设置 · 文案池", "━━━━━━━━",
                 "按需增减，目标可绑多池、池可绑多人。", ""]
        for pool in pools:
            bound = pool.get("bound") or []
            lines.append(f"【{pool.get('name')}池{'（内置）' if pool.get('builtin') else ''}】"
                         f"{len(pool.get('templates') or [])}句 · 绑定{len(bound)}人")
            lines.append(f"触发：{pool.get('trigger')}")
            kw = pool.get("keywords") or []; tags = pool.get("semantic_tags") or []
            lines.append(f"关键词{len(kw)}个 · 语义标签：{'、'.join(tags) or '无'}")
            lines.append(f"/怼人文案池 查看 {pool.get('name')}　文案内容+绑定谁")
            lines.append("")
        lines += ["/怼人文案池　无参列表",
                  "/怼人设置　回主菜单",
                  "复制指令：/怼人设置 文案池 文字"]
        return "\n".join(lines).rstrip()
    if sub in ("形式", "form"):
        return "\n".join([
            "/怼人设置 · 形式", "━━━━━━━━", "",
            f"通用池形式：{_form_text(cfg)}",
            "作息/工作池：文字（watch 独立触发）", "",
            "【改形式】",
            "/怼人形式 70 15 5 10　文字/语音/唱歌/生图百分比",
            "/怼人形式　看当前比例", "",
            "/怼人设置　回主菜单",
            "复制指令：/怼人设置 形式 文字"])
    if sub in ("冷却", "cooldown"):
        return "\n".join([
            "/怼人设置 · 冷却", "━━━━━━━━", "",
            f"通用冷却：{cfg.get('cooldown_seconds', 45)}秒",
            f"watch 冷却：{_watch_cooldown(cfg)}秒（作息/工作独立）", "",
            "【改冷却】",
            "/怼人冷却 45　通用冷却秒数",
            "/怼人冷却 作息 300　watch 冷却秒数",
            "/怼人冷却　看当前冷却", "",
            "/怼人设置　回主菜单",
            "复制指令：/怼人设置 冷却 文字"])
    if sub in ("命令", "固定命令", "commands"):
        return "\n".join([
            "/怼人设置 · 命令", "━━━━━━━━",
            "固定命令是纯本地/半智能体兜底；智能体模式直接大白话说就行。", "",
            "【目标与开关】",
            "/怼人目标 添加 昵称",
            "/怼人目标 删除 昵称",
            "/怼人开关 开　/怼人开关 关　/怼人开关 群关 群标识", "",
            "【文案池】",
            "/怼人文案池　无参列表",
            "/怼人文案池 查看 池名　文案内容+绑定谁",
            "/怼人文案池 新建 池名　/怼人文案池 删除 池名　/怼人文案池 恢复 通用",
            "/怼人文案池 绑定 池名 昵称　/怼人文案池 解绑 池名 昵称",
            "/怼人文案 添加 池名 文案",
            "变量 {昵称}{时段}{第几次}{关键词}{群名}",
            "/怼人文案池 关键词 添加 池名 词",
            "/怼人文案池 语义 添加 池名 标签",
            "/怼人关键词 添加 词　/怼人关键词 添加 指代 词", "",
            "【形式与冷却】",
            "/怼人形式 70 15 5 10　文字/语音/唱歌/生图百分比",
            "/怼人冷却 45　/怼人冷却 作息 300", "",
            "/怼人设置　回主菜单",
            "复制指令：/怼人设置 命令 文字"])
    lines = [
        "/怼人设置",
        "━━━━━━━━",
        "智能体模式直接大白话说就行，如「以后某某骂你就怼回去」。",
        f"状态：{'开着' if cfg.get('enabled') else '关着'} · 目标{len(targets)}人",
        "",
        "【文案池】",
    ]
    for pool in pools:
        lines.append(f"· {pool.get('name')}池{'（内置）' if pool.get('builtin') else ''}"
                     f"　{len(pool.get('templates') or [])}句 · 绑定{len(pool.get('bound') or [])}人")
    lines += [
        "",
        "【子菜单】",
        "/怼人设置 文案池　触发/关键词/绑定详情",
        "/怼人设置 形式　文字/语音/唱歌/生图比例",
        "/怼人设置 冷却　通用与 watch 冷却",
        "/怼人设置 命令　固定命令列表",
        "",
        "复制指令：/怼人设置 文字",
        "（设置只在私信，群里不露）",
    ]
    if sub:
        lines.insert(3, f"没有「{sub}」子菜单，看下面入口。")
    return "\n".join(lines)

def _pool_view(cfg, pool, page=1):
    bound = pool.get("bound") or []
    per = 10
    pages = max(1, (len(bound) + per - 1) // per)
    page = min(max(1, page), pages)
    names = bound[(page-1)*per:page*per]
    out = [f"【{pool.get('name')}池{'（内置）' if pool.get('builtin') else ''}"
           f" {len(pool.get('templates') or [])}句】",
           f"触发：{pool.get('trigger')}",
           f"关键词：{'、'.join(pool.get('keywords') or []) or '无'}"
           f"　语义标签：{'、'.join(pool.get('semantic_tags') or []) or '无'}",
           f"绑定{len(bound)}人" + (f"（第{page}/{pages}页）：{'、'.join(names)}" if bound else "")]
    if pages > 1:
        out.append(f"看下一页：/怼人文案池 查看 {pool.get('name')} {page+1 if page < pages else 1}")
    out += [f"{i+1}. {template_text(x)}" for i, x in enumerate(pool.get("templates") or [])]
    out.append("变量可用：{昵称}{时段}{第几次}{关键词}{群名}")
    return "\n".join(out)

def handle_pool_command(cfg, parts):
    ensure_pools(cfg)
    act = parts[0] if parts else "列表"
    if act in ("列表", "list"):
        out = ["【怼人文案池】按需增减，目标可绑多池"]
        for p in cfg.get("pools") or []:
            out.append(f"· {p.get('name')}池{'（内置）' if p.get('builtin') else ''}"
                       f" {len(p.get('templates') or [])}句 · 触发：{p.get('trigger')}"
                       f" · 绑定{len(p.get('bound') or [])}人")
        out.append("查看内容：/怼人文案池 查看 池名　新建：/怼人文案池 新建 池名")
        return "\n".join(out)
    if act in ("查看", "看") and len(parts) > 1:
        pool = find_pool(cfg, parts[1])
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        return _pool_view(cfg, pool, page) if pool else f"没有「{parts[1]}」池，现在有：{pool_names(cfg)}"
    if act in ("关键词", "语义") and len(parts) > 3:
        sub, pool = parts[1], find_pool(cfg, parts[2])
        if not pool:
            return f"没有「{parts[2]}」池，现在有：{pool_names(cfg)}"
        key = "keywords" if act == "关键词" else "semantic_tags"
        word = " ".join(parts[3:]).strip()
        words = pool.setdefault(key, [])
        if sub in ("添加", "加"):
            if word not in words: words.append(word)
            save(cfg); return f"「{pool['name']}」池{act}加上「{word}」了（共{len(words)}个）。"
        if sub in ("删除", "删"):
            if word in words: words.remove(word)
            save(cfg); return f"「{pool['name']}」池{act}去掉「{word}」了（剩{len(words)}个）。"
        return f"用法：/怼人文案池 {act} 添加 池名 词　/怼人文案池 {act} 删除 池名 词"
    if act in ("新建", "加") and len(parts) > 1:
        name = parts[1]
        if find_pool(cfg, name):
            return f"「{name}」池已经有了，发 /怼人文案池 查看 {name} 看内容。"
        trigger = " ".join(parts[2:]).strip() or "自定义（绑定目标命中时智能体判断选用）"
        cfg["pools"].append({"id": "pool_" + name, "name": name, "trigger": trigger,
                             "builtin": False, "templates": [], "bound": [],
                             "keywords": [], "patterns": [], "semantic_tags": [],
                             "fragments": {"open": [], "close": []}})
        save(cfg)
        return (f"新建「{name}」池了。加文案：/怼人文案 添加 {name} 文案；"
                f"绑人：/怼人文案池 绑定 {name} 昵称")
    if act in ("删除", "删") and len(parts) > 1:
        pool = find_pool(cfg, parts[1])
        if not pool:
            return f"没有「{parts[1]}」池，现在有：{pool_names(cfg)}"
        cfg["pools"].remove(pool)
        if pool.get("builtin"):
            cfg.setdefault("deleted_builtin_pools", [])
            if pool["id"] not in cfg["deleted_builtin_pools"]:
                cfg["deleted_builtin_pools"].append(pool["id"])
        save(cfg)
        extra = f"内置池可恢复：/怼人文案池 恢复 {pool['name']}" if pool.get("builtin") else ""
        return f"「{pool['name']}」池删了（{len(pool.get('templates') or [])}句）。{extra}"
    if act == "恢复" and len(parts) > 1:
        b = next((x for x in BUILTIN_POOLS if parts[1] in (x["name"], x["id"])), None)
        if not b:
            return "只能恢复内置池：通用、作息、工作、唱歌。"
        if find_pool(cfg, b["name"]):
            return f"「{b['name']}」池还在，不用恢复。"
        watch_names = [t.get("nickname") for t in cfg.get("targets") or [] if t.get("watch")]
        plain_names = [t.get("nickname") for t in cfg.get("targets") or [] if not t.get("watch")]
        bound = plain_names if b["id"] in ("general", "singing") else watch_names
        cfg["pools"].append({**json.loads(json.dumps(b)), "builtin": True,
                             "templates": _builtin_templates(b["id"]),
                             "bound": [n for n in bound if n]})
        if b["id"] in (cfg.get("deleted_builtin_pools") or []):
            cfg["deleted_builtin_pools"].remove(b["id"])
        save(cfg)
        return f"「{b['name']}」池恢复了（默认{len(_builtin_templates(b['id']))}句）。"
    if act in ("绑定", "解绑") and len(parts) > 2:
        pool = find_pool(cfg, parts[1])
        if not pool:
            return f"没有「{parts[1]}」池，现在有：{pool_names(cfg)}"
        nick = " ".join(parts[2:]).strip()
        if nick not in [t.get("nickname") for t in cfg.get("targets") or []]:
            return (f"目标里没有「{nick}」，先 /怼人目标 添加 {nick}，"
                    "再绑池。现有目标：" + "、".join(
                        t.get("nickname", "?") for t in cfg.get("targets") or []))
        bound = pool.setdefault("bound", [])
        if act == "绑定":
            if nick not in bound: bound.append(nick)
            save(cfg); return f"「{pool['name']}」池绑上「{nick}」了，现在绑{len(bound)}人"
        if nick in bound: bound.remove(nick)
        save(cfg); return f"「{pool['name']}」池解绑「{nick}」了，现在绑{len(bound)}人"
    return ("用法：/怼人文案池（无参列表）　/怼人文案池 查看 池名　/怼人文案池 新建 池名 [触发]\n"
            "/怼人文案池 删除 池名　/怼人文案池 恢复 通用　/怼人文案池 绑定 池名 昵称　/怼人文案池 解绑 池名 昵称")


def handle_fixed_command(cmd, arg):
    """固定命令入口(/怼人形式等), 返回回复文本。权限由调用方把关。"""
    cfg = load()
    parts = (arg or "").strip().split()
    if cmd == "怼人形式":
        if not parts:
            r = cfg.get("form_ratio") or {}
            return (f"当前形式：文字{round(r.get('text',0)*100)}%/语音{round(r.get('voice',0)*100)}%"
                    f"/唱歌{round(r.get('sing',0)*100)}%/生图{round(r.get('image',0)*100)}%\n"
                    "改：/怼人形式 70 15 5 10")
        try:
            vals = [float(v) for v in re.split(r"[,，\s]+", (arg or "").strip()) if v]
            assert len(vals) == 4 and all(v >= 0 for v in vals) and sum(vals) > 0
        except Exception:
            return "格式：/怼人形式 文字 语音 唱歌 生图 百分比，如 /怼人形式 70 15 5 10"
        tot = sum(vals)
        cfg["form_ratio"] = {k: round(v/tot, 4)
                             for k, v in zip(("text","voice","sing","image"), vals)}
        save(cfg)
        return handle_fixed_command("怼人形式", "")
    if cmd == "怼人冷却":
        watch_cd = [str((t.get("watch") or {}).get("cooldown_seconds", 300))
                    for t in cfg.get("targets") or [] if t.get("watch")]
        if not parts:
            return (f"通用冷却 {cfg.get('cooldown_seconds', 45)} 秒"
                    + (f"，watch 冷却 {'/'.join(watch_cd)} 秒" if watch_cd else "")
                    + "\n改：/怼人冷却 60　watch：/怼人冷却 作息 300")
        kind = "作息" if parts[0] in ("作息", "watch") else ""
        num = parts[1] if kind and len(parts) > 1 else parts[0]
        try:
            secs = int(num); assert 0 <= secs <= 86400
        except Exception:
            return "格式：/怼人冷却 60　或　/怼人冷却 作息 300"
        if kind:
            n = 0
            for t in cfg.get("targets") or []:
                if t.get("watch"):
                    t["watch"]["cooldown_seconds"] = secs; n += 1
            if not n:
                return "还没有 watch 目标，先加作息 watch 再改冷却。"
            save(cfg); return f"watch 冷却改成 {secs} 秒了（{n}个目标）。"
        cfg["cooldown_seconds"] = secs; save(cfg)
        return f"通用怼人冷却改成 {secs} 秒了。"
    if cmd == "怼人文案池":
        return handle_pool_command(cfg, parts)
    if cmd == "怼人文案":
        ensure_pools(cfg)
        if not parts or parts[0] in ("列表", "list"):
            if len(parts) > 1:
                pool = find_pool(cfg, parts[1])
                return _pool_view(cfg, pool) if pool else f"没有「{parts[1]}」池，现在有：{pool_names(cfg)}"
            return handle_pool_command(cfg, ["列表"])
        act = parts[0]
        if act not in ("添加", "加", "删除", "删"):
            return "用法：/怼人文案 添加 池名 文案　/怼人文案 删除 池名 文案或编号　/怼人文案 列表 [池名]"
        rest = parts[1:]
        pool = find_pool(cfg, rest[0]) if rest else None
        if pool:
            rest = rest[1:]
        else:
            pool = find_pool(cfg, "通用")
            if not pool:
                return f"没说清哪个池，现在有：{pool_names(cfg)}。格式：/怼人文案 {act} 池名 文案"
        text = " ".join(rest).strip()
        if not text:
            return f"没说文案。格式：/怼人文案 {act} {pool['name']} 文案"
        tpl = pool.setdefault("templates", [])
        if act in ("添加", "加"):
            err = validate_template(text)
            if err:
                return f"这句没加上：{err}。变量可用：{{昵称}}{{时段}}{{第几次}}{{关键词}}{{群名}}"
            if text not in [template_text(x) for x in tpl]:
                tpl.append(text)
            save(cfg); return f"「{pool['name']}」池加上「{text}」了（共{len(tpl)}句）。"
        hit = next((x for x in tpl if template_text(x) == text), None)
        if hit is not None:
            tpl.remove(hit)
        elif text.isdigit() and 1 <= int(text) <= len(tpl):
            text = template_text(tpl.pop(int(text) - 1))
        else:
            return f"「{pool['name']}」池里没找到「{text}」，发 /怼人文案池 查看 {pool['name']} 看编号。"
        save(cfg); return f"「{pool['name']}」池删掉「{text}」了（剩{len(tpl)}句）。"
    if cmd == "怼人开关":
        if not parts:
            dis = (cfg.get("groups") or {}).get("disabled_groups") or []
            return (f"怼人{'开着' if cfg.get('enabled') else '关着'}"
                    f"（单独关掉的群 {len(dis)} 个）\n"
                    "改：/怼人开关 开|关　单群：/怼人开关 群关 群标识")
        if parts[0] in ("开", "打开", "on"):
            cfg["enabled"] = True; save(cfg); return "怼人打开了。"
        if parts[0] in ("关", "关掉", "off"):
            cfg["enabled"] = False; save(cfg); return "怼人关掉了，安静挨骂。"
        if parts[0] in ("群开", "群关") and len(parts) > 1:
            groups = cfg.setdefault("groups", {"default_enabled": True, "disabled_groups": []})
            dis = groups.setdefault("disabled_groups", [])
            gid = parts[1]
            if parts[0] == "群关" and gid not in dis:
                dis.append(gid)
            if parts[0] == "群开" and gid in dis:
                dis.remove(gid)
            save(cfg)
            return f"这个群怼人已{'关' if parts[0]=='群关' else '开'}。"
        return "用法：/怼人开关 开|关　/怼人开关 群关 群标识　/怼人开关 群开 群标识"
    if cmd == "怼人关键词":
        if not parts or parts[0] in ("列表", "list"):
            return (f"骂词{len(cfg.get('insult_words') or [])}个：{'、'.join(cfg.get('insult_words') or [])}\n"
                    f"指代词：{'、'.join(cfg.get('ref_words') or [])}\n"
                    "加：/怼人关键词 添加 词　指代：/怼人关键词 添加 指代 词")
        act, rest = parts[0], parts[1:]
        ref = bool(rest and rest[0] == "指代")
        if ref:
            rest = rest[1:]
        word = " ".join(rest).strip()
        if act not in ("添加", "加", "删除", "删") or not word:
            return "用法：/怼人关键词 添加 [指代] 词　/怼人关键词 删除 [指代] 词"
        words = cfg.setdefault("ref_words" if ref else "insult_words", [])
        if act in ("添加", "加"):
            if word not in words:
                words.append(word)
            save(cfg); return f"怼人{'指代' if ref else ''}关键词加上「{word}」了。"
        if word in words:
            words.remove(word); save(cfg)
            return f"怼人关键词去掉「{word}」了。"
        return f"关键词里没有「{word}」。"
    return "没这个怼人命令。"


def render_exclusive(owner=False):
    lines = [
        "/专属功能",
        "━━━━━━━━",
        "/唱歌 suno 主题　Suno完整编曲版点歌（默认指定的人，生成设置可改；本地音源版所有人可点）",
        "/怼人设置　怼人目标/关键词/开关（私信设置）",
    ]
    if owner:  # 夺舍/大脑只给主人本人, 鼻毛版不露 (2026-12-20/26)
        lines.append("/大脑　大脑切换（智能体/API/cookie各站/纯本地）与凭证管理，/大脑帮助 看取 cookie与智谱填法")
        lines.append("/夺舍　锐喵CQ 夺舍状态与隧道开关")
    lines.append("/群迁移　私信选目标群迁移旧群设置（导出/导入兜底）")
    lines.append("/待批准群　看待批准新群，/批准群 编号 /拒绝群 编号")
    lines.append("/信任名单　信任名单增删（加/删 昵称）")
    lines.append("/重启桥接　重启桥接（可带 qq|tg|dc|微信）")
    lines.append("/清缓存　清本地缓存")
    lines.append("/备份导出　导出配置/状态备份（不含凭证）")
    lines.append("/怼人目标　怼人目标增删（加/删 昵称）")
    lines.append("/更新　插件数据/图库/模板/Agent WeChat 更新（备份，失败自动回退）")
    lines.append("/微信登录　拉 Agent WeChat 扫码二维码（重推 开|关，默认关）")
    lines.append("/生成设置　本地唱歌/Suno唱歌/生视频/生图的限制开关")
    try:
        sys.path.insert(0, BASE)
        import local_sing
        _vs = local_sing.voice_settings()
        lines.append(f"/音源设置　默认音源 {_vs['default_name']} / "
                     f"默认回退 {_vs['fallback_name']}"
                     f"（挑选 {_vs['fallback_pick_seconds']} 秒）")
    except Exception:
        lines.append("/音源设置　默认音源/默认回退音源")
    try:
        import image_mode as _im
        _cfg = _im.load_config()
        _lb = {"image": "图片", "text": "文本"}
        lines.append(f"/显示模式　菜单{_lb[_cfg['menu']]}/面板{_lb[_cfg['panel']]}（主人改）")
    except Exception:
        lines.append("/显示模式　菜单/面板 图片或文本切换")
    # 巡检三项全专属(2026-12-24): 订阅页不再显示, 只在私聊专属菜单列状态与开关
    lines.append("━━━━━━━━")
    lines.append("巡检（开关只有指定的人能改，加 开|关）：")
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import watch_status as _ws
        for _item, _cmd in (("codes", "/兑换码巡检"), ("stock", "/股票巡检"),
                            ("mail", "/邮箱巡检")):
            lines.append(f"{_cmd}　{'已开启' if _ws.switch_enabled(_item) else '已关闭'}"
                         f" · {_ws.state_text(_item, 'zh')}")
    except Exception:
        lines += ["/兑换码巡检　看状态，加 开|关 改开关",
                  "/股票巡检　看状态，加 开|关 改开关",
                  "/邮箱巡检　看状态，加 开|关 改开关"]
    lines += [
        "━━━━━━━━",
        "这些只对指定的人开放，群里不点名。",
    ]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action")
    p.add_argument("arg", nargs="?", default="")
    p.add_argument("--hash", default="")
    p.add_argument("--ref", action="store_true")
    p.add_argument("--ctx", default="{}")  # dispatch run() 统一传参, 本脚本不用
    p.add_argument("--arg", default="")
    p.add_argument("--seed", type=int, default=None)
    a = p.parse_args()
    cfg = load()
    if a.action == "show":
        emit({"ok": True, "text": render_settings(cfg, a.arg),
              "targets": [t.get("nickname") for t in cfg.get("targets") or []],
              "enabled": bool(cfg.get("enabled"))})
    if a.action == "exclusive":
        try:
            _ctx = json.loads(a.ctx)
        except Exception:
            _ctx = {}
        emit({"ok": True, "text": render_exclusive(
            owner=bool(_ctx.get("from_owner")))})
    if a.action == "add-target":
        name = a.arg.strip()
        if not name:
            emit({"ok": False, "error": "没说清是谁，追问一下昵称"})
        hashes = [a.hash] if a.hash else []
        if not hashes:
            found = resolve_nickname(name)
            if not found:
                emit({"ok": False, "need_confirm": True,
                      "error": f"群记录里没找到叫「{name}」的发言账号，追问确认是哪个群的谁"})
            if len(found) > 1:
                emit({"ok": False, "need_confirm": True,
                      "error": f"叫「{name}」的有{len(found)}个账号，追问确认是哪一个"})
            hashes = list(found)
        for t in cfg["targets"]:
            if set(t.get("sender_uid_hashes") or []) & set(hashes):
                t["nickname"] = name
                save(cfg)
                emit({"ok": True, "text": f"「{name}」已经在怼人目标里了，昵称已更新。"})
        cfg["targets"].append({"nickname": name, "sender_uid_hashes": hashes})
        save(cfg)
        emit({"ok": True, "text": f"好，以后「{name}」骂我/阴阳我，我就怼回去。群里不提这事。"})
    if a.action == "remove-target":
        name = a.arg.strip()
        before = len(cfg["targets"])
        cfg["targets"] = [t for t in cfg["targets"] if t.get("nickname") != name]
        if len(cfg["targets"]) == before:
            emit({"ok": False, "error": f"目标里没有「{name}」，现在有："
                  + "、".join(t.get("nickname", "?") for t in cfg["targets"])})
        save(cfg)
        emit({"ok": True, "text": f"好，不怼「{name}」了。"})
    if a.action in ("add-keyword", "remove-keyword"):
        key = "ref_words" if a.ref else "insult_words"
        word = a.arg.strip()
        if not word:
            emit({"ok": False, "error": "没说清加哪个词"})
        words = cfg.setdefault(key, [])
        if a.action == "add-keyword":
            if word not in words:
                words.append(word)
            save(cfg)
            emit({"ok": True, "text": f"怼人{'指代' if a.ref else ''}关键词加上「{word}」了。"})
        if word in words:
            words.remove(word)
            save(cfg)
            emit({"ok": True, "text": f"怼人关键词去掉「{word}」了。"})
        emit({"ok": False, "error": f"关键词里没有「{word}」"})
    if a.action == "add-schedule-watch":
        name = a.arg.strip()
        if not name:
            emit({"ok": False, "error": "没说清是谁"})
        hashes = [a.hash] if a.hash else []
        if not hashes:
            found = resolve_nickname(name)
            if len(found) != 1:
                emit({"ok": False, "need_confirm": True,
                      "error": f"群记录里「{name}」账号候选{len(found)}个, 追问确认"})
            hashes = list(found)
        for t in cfg["targets"]:
            if set(t.get("sender_uid_hashes") or []) & set(hashes):
                t["nickname"] = name; t["watch"] = SCHEDULE_WATCH
                save(cfg)
                emit({"ok": True, "text": f"好, 以后「{name}」盯作息催睡觉我就怼回去。"})
        cfg["targets"].append({"nickname": name, "sender_uid_hashes": hashes,
                               "watch": SCHEDULE_WATCH})
        save(cfg)
        emit({"ok": True, "text": f"好, 以后「{name}」盯作息催睡觉我就怼回去。"})
    if a.action == "check-watch":
        emit({"ok": True, "hit": match_schedule_watch(a.arg)})
    if a.action == "pick-form":
        ratio = cfg.get("form_ratio") or {}
        forms = [(k, max(0.0, float(ratio.get(k, 0)))) for k in ("text","voice","sing","image")]
        total = sum(w for _, w in forms)
        if total <= 0:
            emit({"ok": True, "form": "text"})
        rng = random.Random(a.seed) if a.seed is not None else random
        x = rng.random() * total; acc = 0.0
        for k, w in forms:
            acc += w
            if x < acc:
                emit({"ok": True, "form": k})
        emit({"ok": True, "form": "text"})
    if a.action == "set-form":
        try:
            vals = [float(v) for v in a.arg.replace("，", ",").split(",")]
            assert len(vals) == 4 and all(v >= 0 for v in vals) and sum(vals) > 0
        except Exception:
            emit({"ok": False, "error": "格式：set-form 文字,语音,唱歌,生图 百分比，如 70,15,5,10"})
        tot = sum(vals)
        cfg["form_ratio"] = {k: round(v/tot, 4) for k, v in zip(("text","voice","sing","image"), vals)}
        save(cfg)
        emit({"ok": True, "text": render_settings(cfg), "form_ratio": cfg["form_ratio"]})
    if a.action in ("on", "off"):
        cfg["enabled"] = a.action == "on"
        save(cfg)
        emit({"ok": True, "text": "怼人打开了。" if cfg["enabled"] else "怼人关掉了，安静挨骂。"})
    if a.action in ("group-on", "group-off"):
        groups = cfg.setdefault("groups", {"default_enabled": True, "disabled_groups": []})
        disabled = groups.setdefault("disabled_groups", [])
        if a.action == "group-off" and a.arg not in disabled:
            disabled.append(a.arg)
        if a.action == "group-on" and a.arg in disabled:
            disabled.remove(a.arg)
        save(cfg)
        emit({"ok": True, "text": "这个群怼人已" + ("关" if a.action == "group-off" else "开") + "。"})
    if a.action == "pick-reply":
        try:
            ctx = json.loads(a.ctx) if a.ctx and a.ctx != "{}" else {}
        except Exception:
            ctx = {}
        rng = random.Random(a.seed) if a.seed is not None else random
        text = pick_reply(cfg, a.arg, ctx, rng=rng, record=True)
        if text:
            save(cfg)
        emit({"ok": bool(text), "text": text or "", "pool": a.arg})
    if a.action == "match-pool":
        emit({"ok": True, "matches": match_pools(cfg, a.arg, a.hash or None),
              "semantic_hint": pool_semantic_hint(cfg, a.hash or None)})
    if a.action == "selftest":
        import copy
        cfg2 = copy.deepcopy(cfg); ensure_pools(cfg2)
        rng = random.Random(42)
        samples = []
        for name in ("通用", "作息", "工作", "唱歌"):
            for i in range(10):
                t = pick_reply(cfg2, name,
                               {"昵称": "小明", "关键词": "笨", "群名": "示例群",
                                "hour": 9 + i}, rng=rng, record=True)
                assert t and validate_rendered(t), (name, t)
                samples.append(t)
        assert match_pools(cfg2, "群主还不睡觉"), "schedule match"
        assert any(m["pool_id"] == "schedule"
                   for m in match_pools(cfg2, "群主又起床了")), "wake match"
        assert any(m["pool_id"] == "schedule"
                   for m in match_pools(cfg2, "群主醒了")), "woke match"
        assert not match_pools(cfg2, "我起床了"), "self wake excluded"
        assert match_schedule_watch("群主又起床了"), "watch wake match"
        assert match_pools(cfg2, "感兴趣群主是做什么工作的"), "job match"
        assert not match_pools(cfg2, "师傅你是做什么工作的"), "ac meme excluded"
        assert any(m["pool_id"] == "singing"
                   for m in match_pools(cfg2, "AI唱歌失败率100%")), "singing match"
        assert validate_template("{昵称}你好") is None
        assert validate_template("{未知}你好") is not None
        emit({"ok": True, "samples": samples,
              "unique": len(set(samples)), "total": len(samples)})
    emit({"ok": False, "error": f"未知动作 {a.action}"})


if __name__ == "__main__":
    main()
