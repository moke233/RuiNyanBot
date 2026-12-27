#!/usr/bin/env python3
"""模板库 + 定期补库（2026-12-23 主人定：唱歌/编曲/漫剧/互动剧情/怼人招呼等
定期多写一些入库）。

库文件 data/template_lib.json，类别：
  sing_melody      唱歌旋律骨架（风格/BPM/音级走向/节奏型，供 local_sing 参考抽选）
  sing_lyrics      歌词结构模板（主歌-副歌骨架+槽位，现编时套结构不套词；
                   带 mood/tags/rhyme 元数据，本地秒回按主题词/情绪/韵脚适配选）
  arrange_style    编曲风格变体（基础风格/和弦进行/配器/鼓型，供 arrange 参考）
  motion_comic_script     漫剧剧本（分镜表：背景/镜头/动作/台词，可转 motion_comic 工程）
  interactive_story 互动剧情剧本（多题材不限战斗：日常/恋爱/悬疑/经营/探险/校园…）
  chat             怼人/招呼/道谢/整活/祝福/鼓励文案（纯本地兜底，智能体优先临场）

补库：python3 template_lib.py replenish [--week YYYY-Www] [--per N]
  按周种子从素材池组合生成新条目，内容哈希去重、结构校验后入库，
  每类默认补 3 条；同周重跑不重复（幂等）。调度并入每周一插件数据更新 cron。
  智能体模式下每周也可先临场新写剧本/模板再用 add 入库，组合生成作兜底。
加条目：python3 template_lib.py add <类别> '<json>'   （校验+去重）
查看：  python3 template_lib.py list [类别] / pick <类别> [种子]
自测：  python3 template_lib.py --selftest
真实人名/群名不进库；怼人目标等配置不在此（见 diss.py）。
"""
import hashlib
import json
import re
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LIB_PATH = next((q for q in (os.path.join(HERE, "data", "template_lib.json"),
                              os.path.join(HERE, "..", "data", "template_lib.json"))
                 if os.path.exists(q)),
                os.path.join(HERE, "data", "template_lib.json"))
LOG_PATH = os.path.join(HERE, "data", "template_lib_replenish.log")
CATEGORIES = ["sing_melody", "sing_lyrics", "arrange_style",
              "motion_comic_script", "interactive_story", "chat"]
CAP_PER_CAT = 400
CATEGORY_ALIASES = {"manju_script": "motion_comic_script"}  # 旧类别名兼容


def _h(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False,
                                     sort_keys=True).encode()).hexdigest()[:16]


def load():
    if os.path.exists(LIB_PATH):
        with open(LIB_PATH, encoding="utf-8") as f:
            lib = json.load(f)
    else:
        lib = {"version": 1, "categories": {c: [] for c in CATEGORIES}}
    cats = lib.setdefault("categories", {})
    for old, new in CATEGORY_ALIASES.items():
        if old in cats:
            seen = {x.get("id") for x in cats.get(new, [])}
            cats[new] = cats.get(new, []) + [
                x for x in cats.pop(old) if x.get("id") not in seen]
    for c in CATEGORIES:
        cats.setdefault(c, [])
    return lib


def save(lib):
    os.makedirs(os.path.dirname(LIB_PATH), exist_ok=True)
    tmp = LIB_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(lib, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LIB_PATH)


# 韵脚家族: 家族名 -> 常用韵尾字。本地编词按主题尾字/情绪选家族,
# 模板 2/4/6 行韵尾同家族, 唱起来不散(2026-12-23 适配加强)。
RHYME_FAMILIES = {
    "ang": "光方唱长香窗江望乡霜",
    "ai": "来开海白怀拍在爱",
    "ian": "天边年甜前言眠",
    "ou": "走头口手候楼秋",
    "ing": "星晴听影明情声",
    "u": "路雾故处树雨",
    "ao": "笑跳跑高好",
    "ong": "风空梦中红",
}
MOOD_RHYME = {"cheerful": "ai", "lively": "ao", "cute": "ai",
              "fiery": "ang", "tense": "ang", "sad": "ang",
              "lonely": "ou", "lyrical": "ian", "romantic": "ian",
              "calm": "ing", "gentle": "ing", "dreamy": "ong",
              "relaxed": "ou", "steady": "u", "slow": "ian", "fast": "ao"}
# 主题词 -> (情绪, 场景, 意象)。命中即给模板打分并填槽位。
THEME_HINTS = [
    (r"雨|伞", "sad", "雨巷", "油纸伞"), (r"雪|冬", "calm", "雪地", "雪花"),
    (r"海|浪|沙滩", "cheerful", "海边", "贝壳"), (r"月亮|星空|深夜|夜晚", "dreamy", "窗边", "月光"),
    (r"春天|樱花|花开", "romantic", "花下", "花瓣"), (r"夏|蝉|汽水|西瓜", "cheerful", "夏日街角", "汽水"),
    (r"秋|落叶|枫", "lonely", "秋日小路", "落叶"), (r"生日|蛋糕|蜡烛", "cheerful", "生日桌边", "蛋糕"),
    (r"学校|校园|教室|毕业|考试", "steady", "校园", "课本"),
    (r"江湖|剑|侠|古风|江南|桃花|长安", "lyrical", "江湖路", "桃花"),
    (r"战斗|冲刺|梦想|追光|热血|比赛", "fiery", "赛场", "旗帜"),
    (r"猫|狗|宠物", "cute", "窗台", "小鱼干"), (r"吃|饭|火锅|奶茶|美食", "lively", "夜市", "热奶茶"),
    (r"思念|想你|远方|故乡|回家", "lonely", "车站", "明信片"),
    (r"朋友|一起|我们|伙伴", "cheerful", "操场", "风筝"),
    (r"工作|加班|上班|打工", "steady", "办公室", "咖啡"),
    (r"游戏|抽卡|原神|星铁", "lively", "屏幕前", "手柄"),
    (r"睡|晚安|梦", "calm", "枕边", "星星"),
]

def validate(cat, e):
    if not isinstance(e, dict) or not e.get("name"):
        return "缺 name"
    if cat == "sing_melody":
        if not (isinstance(e.get("contour"), list) and len(e["contour"]) >= 5
                and isinstance(e.get("rhythm"), list) and e.get("style")):
            return "旋律缺 contour/rhythm/style"
    elif cat == "sing_lyrics":
        if not (isinstance(e.get("lines"), list) and len(e["lines"]) >= 4):
            return "歌词模板至少4行"
        if e.get("rhyme") and e["rhyme"] not in RHYME_FAMILIES:
            return "歌词模板 rhyme 不在韵脚表"
        if e.get("tags") is not None and not isinstance(e["tags"], list):
            return "歌词模板 tags 须为列表"
    elif cat == "arrange_style":
        if not (e.get("base_style") and isinstance(e.get("prog"), list)
                and len(e["prog"]) >= 2):
            return "编曲缺 base_style/prog"
    elif cat == "motion_comic_script":
        if not (isinstance(e.get("shots"), list) and len(e["shots"]) >= 3
                and all(s.get("dialogue") for s in e["shots"])):
            return "漫剧至少3镜且每镜有台词"
    elif cat == "interactive_story":
        if not (e.get("genre") and e.get("opening")
                and isinstance(e.get("choices"), list) and len(e["choices"]) >= 2):
            return "互动剧情缺 genre/opening/choices"
    elif cat == "chat":
        if not (e.get("kind") and e.get("text")):
            return "文案缺 kind/text"
    return None


def add(lib, cat, entry, source="manual"):
    cat = CATEGORY_ALIASES.get(cat, cat)
    err = validate(cat, entry)
    if err:
        return False, err
    body = {k: v for k, v in entry.items() if k not in ("id", "source", "added")}
    hid = _h([cat, body])
    if any(x.get("id") == hid for x in lib["categories"][cat]):
        return False, "重复"
    if len(lib["categories"][cat]) >= CAP_PER_CAT:
        return False, "已达上限"
    entry = dict(body, id=hid, source=source,
                 added=time.strftime("%Y-%m-%d"))
    lib["categories"][cat].append(entry)
    return True, hid


# ---------------- 第一批种子（手写） ----------------
def seed_entries():
    S = []
    melodies = [
        ("江边晚风调", "中国风小调", 86, [0, 1, 2, 1, 0, -1, 0, 1], ["1/4", "1/4", "1/2", "1/4", "1/4"], "舒缓"),
        ("蹦跳糖果调", "欢快儿歌", 136, [0, 2, 4, 2, 4, 2, 0, 2], ["1/8", "1/8", "1/4", "1/8", "1/8", "1/4"], "欢快"),
        ("窗边月光调", "抒情慢歌", 78, [2, 3, 4, 3, 2, 1, 2, 0], ["1/2", "1/4", "1/4", "3/4"], "温柔"),
        ("冲刺热血调", "摇滚快歌", 152, [0, 0, 3, 4, 3, 2, 0, -1], ["1/8"] * 6 + ["1/4"], "热血"),
        ("桃花渡口调", "古风", 82, [0, 2, 1, 0, -1, 0, 1, 2], ["1/2", "1/4", "3/4", "1/4"], "悠远"),
        ("心跳舞台调", "流行副歌", 120, [0, 1, 2, 3, 4, 3, 2, 3], ["1/4", "1/8", "1/8", "1/4", "1/2"], "闪耀"),
        ("雨后小巷调", "中国风小调", 90, [2, 1, 0, 1, 2, 3, 2, 1], ["3/8", "1/8", "1/4", "1/4", "1/2"], "清新"),
        ("星星摇篮调", "抒情慢歌", 72, [0, -1, 0, 1, 2, 1, 0, -1], ["3/4", "1/4", "1/2", "1/2"], "安眠"),
        ("嘴硬进行曲", "摇滚快歌", 144, [4, 3, 2, 3, 4, 4, 3, 2], ["1/4", "1/8", "1/8", "1/8", "1/8", "1/4"], "整活"),
        ("夏日汽水调", "流行副歌", 124, [2, 3, 4, 4, 3, 2, 3, 4], ["3/8", "1/8", "3/8", "1/8", "1/4"], "清爽"),
    ]
    for name, style, bpm, contour, rhythm, mood in melodies:
        S.append(("sing_melody", {"name": name, "style": style, "bpm": bpm,
                                  "contour": contour, "rhythm": rhythm, "mood": mood}))
    lyrics = [
        ("日常小确幸", ["{scene}的风轻轻吹过", "{name}笑着说今天不错",
                        "把烦恼都丢到脑后", "快乐就藏在{thing}里头",
                        "啦啦啦一起唱吧", "把日子过成一首歌"]),
        ("怼人整活歌", ["{name}又开始嘴硬了", "说的话比{thing}还硬",
                        "我唱一首送给你", "听完不许再装酷",
                        "嘴上说不要不要", "脚底下拍子打得响"]),
        ("思念慢歌", ["月亮爬上{scene}", "我想起{name}的模样",
                      "说好的{thing}还没兑现", "等你回来慢慢讲",
                      "风把思念吹向远方", "愿你一切都安好"]),
        ("热血冲刺歌", ["冲呀冲向{scene}", "{name}的脚步不停下",
                        "汗水洒在{thing}上", "梦想就在前方发光",
                        "不怕跌倒不怕输", "站起来就是赢家"]),
        ("古风江湖歌", ["{scene}桃花开满枝", "{name}仗剑走天涯",
                        "一壶{thing}敬故人", "江湖路远莫相忘",
                        "山高水长情义在", "归来仍是少年郎"]),
        ("生日祝福歌", ["今天是{name}的生日", "蛋糕上插满蜡烛",
                        "许个愿望吹口气", "好运全都围着你",
                        "唱首歌把祝福送", "岁岁年年都开心"]),
        ("干饭人之歌", ["肚子咕咕叫起来", "{scene}飘来饭菜香",
                        "{name}端起{thing}", "大口吃才最过瘾",
                        "干饭人干饭魂", "吃饱了才有力气玩"]),
        ("晚安摇篮歌", ["星星眨着眼睛", "{scene}安静下来",
                        "{name}盖好小被子", "梦里有{thing}陪你",
                        "晚安啦做个好梦", "明天又是新一天"]),
    ]
    for name, lines in lyrics:
        S.append(("sing_lyrics", {"name": name, "structure": "主歌4行+副歌2行",
                                  "slots": ["scene", "name", "thing"], "lines": lines}))
    # 适配型种子: mood/tags/rhyme 齐全, 2/4/6 行同韵尾
    rich = [
        ("晴天拍手歌", "cheerful", ["晴", "朋友", "一起", "快乐"], "ai",
         ["{scene}的阳光洒下来", "{name}笑着跑过来", "把{thing}举得高高", "快乐在心里盛开",
          "拍拍手一起唱", "好运马上就来"]),
        ("雨巷思念歌", "sad", ["雨", "思念", "远方"], "ang",
         ["{scene}的雨落窗上", "{name}的名字在心上", "撑着{thing}慢慢走", "思念飘向远方",
          "风把话吹向远方", "愿你眼里有光"]),
        ("花下心动歌", "romantic", ["花", "春", "喜欢", "心动"], "ian",
         ["{scene}花瓣落肩前", "{name}回头笑得甜", "把{thing}悄悄藏好", "心跳漏了一拍在春天",
          "慢慢靠近一点点", "喜欢写在眉眼间"]),
        ("追光冲刺歌", "fiery", ["梦想", "冲刺", "战斗", "追光"], "ang",
         ["{scene}的号角吹响", "{name}的脚步向前方", "握紧{thing}不退让", "梦想在前方发光",
          "跌倒了再站起来", "我们一起去远方"]),
        ("夜色安眠歌", "calm", ["夜", "睡", "晚安", "星"], "ing",
         ["{scene}的灯火安静", "{name}闭上眼睛听", "抱着{thing}慢慢睡", "梦里有满天星",
          "晚安啦轻轻唱", "明天醒来天放晴"]),
        ("江湖桃花歌", "lyrical", ["江湖", "桃花", "江南", "剑"], "ang",
         ["{scene}桃花开满江", "{name}仗剑走四方", "一壶{thing}敬故人", "江湖路远情义长",
          "山高水长莫相忘", "归来仍少年模样"]),
        ("软糖小猫歌", "cute", ["猫", "可爱", "软糖"], "ai",
         ["{scene}的小猫醒来", "{name}伸个懒腰真可爱", "抱着{thing}蹭一蹭", "软乎乎像云朵开",
          "喵呜喵呜一起唱", "快乐马上就到来"]),
        ("夜市干饭歌", "lively", ["吃", "夜市", "奶茶", "热闹"], "ao",
         ["{scene}的灯火真热闹", "{name}端着{thing}笑", "香味飘满整条街", "大口吃才最过瘾要趁早",
          "干饭人一起唱", "吃饱了开心跳一跳"]),
    ]
    for name, mood, tags, rhyme, lines in rich:
        S.append(("sing_lyrics", {"name": name, "structure": "主歌4行+副歌2行",
                                  "slots": ["scene", "name", "thing"], "lines": lines,
                                  "mood": mood, "tags": tags, "rhyme": rhyme}))
    arrange = [
        ("江南丝竹版", "guofeng", 80, ["Dm", "Bb", "F", "C"], "笛子主音+古筝琶音", "soft"),
        ("咖啡馆钢琴版", "ballad", 70, ["C", "Am", "F", "G"], "钢琴主音+弦乐垫", "soft"),
        ("夜店电音版", "electronic", 130, ["Am", "F", "C", "G"], "合成器主音+贝斯律动", "dance"),
        ("热血乐队版", "rock", 145, ["Am", "F", "C", "G"], "电吉他主音+失真和弦", "rock"),
        ("老唱片爵士版", "jazz", 108, ["Dm7", "G7", "Cmaj7", "Am7"], "萨克斯主音+钢琴和弦", "jazz"),
        ("游戏机8bit版", "chiptune", 152, ["C", "G", "Am", "F"], "方波主音+脉冲琶音", "chip"),
        ("海边民谣版", "guofeng", 88, ["G", "Em", "C", "D"], "木吉他扫弦+口琴", "soft"),
        ("星空氛围版", "ballad", 66, ["Fmaj7", "Em7", "Dm7", "Cmaj7"], "电钢+氛围垫+铃声", "soft"),
        ("运动会进行曲版", "rock", 132, ["C", "F", "G", "C"], "小号主音+军鼓", "rock"),
        ("雨天lofi版", "jazz", 82, ["Dm9", "G13", "Cmaj9", "A7"], "电钢+黑胶噪点", "jazz"),
    ]
    for name, base, bpm, prog, inst, drums in arrange:
        S.append(("arrange_style", {"name": name, "base_style": base, "bpm": bpm,
                                    "prog": prog, "instruments": inst, "drums": drums}))
    motion_comic = [
        ("锐喵的日常·便利店夜宵", "日常", [
            ("夜晚街道", "推近", "走路", "肚子饿了，去便利店看看。"),
            ("便利店", "横摇", "挑选", "关东煮还是饭团呢……都想要。"),
            ("便利店门口", "固定", "吃东西", "夜宵的快乐，就是这么简单。"),
            ("夜晚卧室", "拉远", "挥手", "吃饱啦，晚安！")]),
        ("锐喵的日常·雨天借伞", "日常", [
            ("校门口樱花街道", "固定", "淋雨发愁", "啊，下雨了，没带伞……"),
            ("校门口樱花街道", "推近", "惊讶", "咦，伞？谁放我书包旁边的？"),
            ("河边夕阳", "横摇", "走路", "雨停了，彩虹出来啦。"),
            ("夜晚卧室", "固定", "思考", "明天把伞洗干净还回去，还要说谢谢。")]),
        ("锐喵的日常·社团招新", "校园", [
            ("黄昏教室", "横摇", "看海报", "社团招新，选哪个呢？"),
            ("黄昏教室", "推近", "得意叉腰", "就决定是音乐社了，我可是会唱歌的！"),
            ("校门口樱花街道", "跟拍走路", "走路", "明天去报名，冲呀！")]),
        ("锐喵的日常·阳台种花", "日常", [
            ("夜晚卧室", "固定", "浇水", "小苗苗，快快长大。"),
            ("河边夕阳", "推近", "惊讶", "开花了！是小小的黄色花！"),
            ("夜晚卧室", "拉远", "开心挥手", "以后阳台就是我的小花园啦。")]),
        ("锐喵的日常·考试前夜", "校园", [
            ("夜晚卧室", "推近", "思考", "这道题……再看一遍笔记。"),
            ("夜晚卧室", "固定", "打哈欠", "不行了，先睡，睡醒脑子更清楚。"),
            ("黄昏教室", "横摇", "得意叉腰", "考完啦，感觉还不错！")]),
        ("锐喵的日常·河边放风筝", "日常", [
            ("河边夕阳", "拉远", "跑动", "风来啦，风筝飞起来了！"),
            ("河边夕阳", "仰拍", "挥手", "飞得好高，像一只小鸟。"),
            ("河边夕阳", "推近", "开心挥手", "下次带大家一起来放。")]),
    ]
    for title, genre, shots in motion_comic:
        S.append(("motion_comic_script", {"name": title, "genre": genre, "shots": [
            {"bg": b, "camera": c, "action": a, "dialogue": d}
            for b, c, a, d in shots]}))
    stories = [
        ("便利店夜班", "经营", ["金币", "人气", "体力"],
         "你接手了一家深夜便利店，第一晚就下起大雨，门口站着个浑身湿透的客人。",
         [("递上毛巾和热饮", {"人气": 2, "金币": -1}, "客人道谢，说明天带朋友来。"),
          ("推荐雨伞和关东煮", {"金币": 2}, "客人买了伞，临走说这店不错。"),
          ("先整理货架再说", {"体力": -1, "金币": 1}, "货架整齐了，客人自己挑了东西结账。")]),
        ("樱花树下的约定", "恋爱", ["好感", "勇气"],
         "放学后，樱花树下站着你暗恋的人，手里捏着一封信，好像在等人。",
         [("走过去打招呼", {"勇气": 1, "好感": 1}, "对方眼睛一亮，说正想找你。"),
          ("假装路过偷看", {"好感": 0}, "你绕了一圈，对方已经走了，信掉在地上。"),
          ("捡起掉落的书签递过去", {"好感": 2}, "对方红着脸说谢谢，约你周末去图书馆。")]),
        ("旧书店的秘密", "悬疑", ["线索", "胆量"],
         "旧书店老板失踪三天了，你在他常坐的位置发现一本没有书名的笔记本。",
         [("翻开笔记本", {"线索": 2}, "里面记着一串日期，最后一个是今天。"),
          ("先报警", {"胆量": 1}, "警察说老板只是回乡探亲，但笔记本的事没解释。"),
          ("问隔壁花店老板娘", {"线索": 1, "胆量": 1}, "她说老板最近总念叨一棵老槐树。")]),
        ("星际快递员", "探险", ["燃料", "声望", "货物完好"],
         "你的飞船载着一箱会唱歌的种子，要送到三光年外的花园星，燃料只够走捷径。",
         [("穿过小行星带", {"燃料": -1, "声望": 2}, "惊险穿过，种子们唱得更欢了。"),
          ("绕远路稳扎稳打", {"燃料": -2, "货物完好": 1}, "慢是慢了点，但一颗种子没磕坏。"),
          ("在中途站接个私活", {"燃料": 1, "声望": -1}, "赚了燃料，但迟到半天，客户有点不高兴。")]),
        ("社团存亡大作战", "校园", ["部员", "经费", "人气"],
         "音乐社只剩三个人，学生会说招不到十人就解散，离招新结束还有一周。",
         [("在校门口现场唱歌招新", {"部员": 3, "人气": 2}, "围了一圈人，当场报名五个。"),
          ("做精美海报贴满公告栏", {"经费": -1, "部员": 2}, "海报被夸好看，来了几个新生。"),
          ("去其他社团挖人", {"部员": 1, "人气": -1}, "挖来一个贝斯手，但被话剧社记仇了。")]),
        ("山间小屋的冬天", "日常", ["柴火", "食物", "心情"],
         "大雪封山，你在山间小屋要待一周，柴火和食物都得省着用，窗外有只小狐狸看着你。",
         [("分一点食物给小狐狸", {"食物": -1, "心情": 2}, "小狐狸第二天叼来一串野果放在门口。"),
          ("省吃俭用先囤柴", {"柴火": 2, "心情": -1}, "屋里暖和了，就是有点无聊。"),
          ("冒雪去溪边钓鱼", {"食物": 2, "心情": 1}, "钓到两条鱼，晚饭有着落了。")]),
        ("机甲维修学徒", "探险", ["零件", "技术", "信任"],
         "你是机甲维修站的学徒，王牌机师的机甲明天要出任务，引擎却发出怪声。",
         [("拆开引擎仔细排查", {"技术": 2, "零件": -1}, "找到一颗松动的螺丝，怪声消失了。"),
          ("请教师傅", {"信任": 1, "技术": 1}, "师傅点点头，说你问得正是时候。"),
          ("先换备用引擎", {"零件": -2, "信任": 1}, "稳妥是稳妥，就是备用引擎有点老。")]),
        ("夜市摆摊记", "经营", ["金币", "人气", "体力"],
         "你第一次在夜市摆摊卖手作饰品，旁边摊位的大叔卖烤串，香气一直飘过来。",
         [("和大叔搞联名活动", {"人气": 2, "金币": 1}, "买烤串送小饰品，两边生意都火了。"),
          ("专心吆喝自己的摊", {"体力": -1, "金币": 2}, "嗓子哑了，但卖出不少。"),
          ("现场定制刻字服务", {"金币": 3, "体力": -2}, "排起小队，收摊时手都酸了。")]),
    ]
    for title, genre, stats, opening, choices in stories:
        S.append(("interactive_story", {
            "name": title, "genre": genre, "stats": stats, "opening": opening,
            "choices": [{"text": t, "effects": e, "result": r}
                        for t, e, r in choices]}))
    chat = [
        ("diss", "哟，嘴这么硬，是刚啃完{thing}吗？"),
        ("diss", "你再说两句，我就把这段编成歌唱给你听哦。"),
        ("diss:ai_name", "叫{bot_name}，两个字，记住了下次答应得更快。"),
        ("greeting", "来啦，今天群里正热闹，坐。"),
        ("greeting", "冒泡了？先来一发签到沾沾好运。"),
        ("thanks", "嘿嘿，不客气，夸得我尾巴都要翘起来了。"),
        ("thanks", "小事一桩，下次还找我。"),
        ("fun", "今日份快乐已送达，请签收，过期不候哦。"),
        ("fun", "冷场不可怕，可怕的是没人点歌。"),
        ("encourage", "慢慢来，你已经比昨天厉害一点了。"),
        ("encourage", "累了就歇会儿，我陪你聊聊天。"),
        ("festival", "节日快乐，好运和好吃的都归你。"),
        ("welcome", "欢迎{name}加入，先混个脸熟，点歌唱歌都行。"),
        ("goodnight", "晚安啦，梦里也要开开心心的。"),
    ]
    for kind, text in chat:
        S.append(("chat", {"name": f"{kind}:{text[:12]}", "kind": kind, "text": text}))
    return S


# ---------------- 每周补库素材池 ----------------
POOLS = {
    "sing_melody": {
        "scene": ["清晨", "黄昏", "雨后", "雪夜", "海边", "山间", "巷口", "桥头", "田野", "星空下"],
        "thing": ["微风", "汽水", "铃铛", "纸飞机", "小船", "萤火虫", "棉花糖", "风筝", "列车", "月亮"],
        "style": ["中国风小调", "欢快儿歌", "抒情慢歌", "摇滚快歌", "古风", "流行副歌"],
        "mood": ["舒缓", "欢快", "温柔", "热血", "悠远", "闪耀", "清新", "整活"]},
    "sing_lyrics": {
        "scene": ["小巷", "操场", "河边", "教室", "夜市", "车站", "山顶", "海边",
                  "花下", "窗边", "桥头", "田野"],
        "thing": ["汽水", "风筝", "蛋糕", "小鱼干", "明信片", "铃铛", "热奶茶", "纸飞机",
                  "油纸伞", "贝壳", "桃花", "咖啡"],
        "mood": ["cheerful", "sad", "romantic", "fiery", "calm", "lonely",
                 "cute", "lively", "lyrical", "dreamy", "steady"]},
    "arrange_style": {
        "base": [("guofeng", "中国风"), ("ballad", "抒情"), ("rock", "摇滚"),
                 ("electronic", "电子"), ("jazz", "爵士"), ("chiptune", "8bit")],
        "scene": ["清晨", "午后", "雨夜", "海边", "山间", "都市", "田野", "星空"],
        "prog": [["C", "Am", "F", "G"], ["Am", "F", "C", "G"], ["Dm", "G", "C", "Am"],
                 ["G", "Em", "C", "D"], ["F", "G", "Em", "Am"], ["Dm7", "G7", "Cmaj7", "Am7"]],
        "inst": ["钢琴主音+弦乐垫", "笛子主音+琶音", "电吉他主音+鼓组",
                 "合成器主音+贝斯", "萨克斯主音+钢琴", "木吉他+口琴", "电钢+氛围垫"]},
    "motion_comic_script": {
        "theme": ["晨跑", "做便当", "修自行车", "看流星", "大扫除", "学新歌",
                  "逛花市", "喂流浪猫", "下棋", "拼拼图"],
        "bg": ["校门口樱花街道", "河边夕阳", "黄昏教室", "夜晚卧室"],
        "act": ["走路", "挥手", "思考", "惊讶", "得意叉腰", "开心挥手", "跑动"]},
    "interactive_story": {
        "genre": ["日常", "恋爱", "悬疑", "经营", "探险", "校园", "美食", "旅行"],
        "place": ["小镇", "海边", "山里", "旧城区", "校园", "夜市", "车站", "岛上"],
        "thing": ["一封信", "一把钥匙", "一本笔记", "一只小猫", "一张地图", "一台旧相机"]},
    "chat": {
        "kind": ["diss", "greeting", "thanks", "fun", "encourage", "goodnight"],
    },
}
CHAT_POOL = {
    "diss": ["说得这么起劲，抽卡的时候怎么没这气势？",
             "行，你厉害，我先去唱首歌冷静一下。",
             "嘴硬一时爽，点歌的时候还不是得求我。"],
    "greeting": ["在呢在呢，刚热完身，今天玩什么？",
                 "欢迎冒泡，群里正缺你这一份热闹。"],
    "thanks": ["不客气，记在小本本上，下次加倍还你好运。",
               "应该的，能帮上忙我也开心。"],
    "fun": ["气氛组已就位，就差有人开口点歌了。",
            "今天的快乐额度还没用完，大家抓紧。"],
    "encourage": ["一步一步来，你走的每一步都算数。",
                  "别灰心，好运正在排队赶来的路上。"],
    "goodnight": ["晚安，好梦，明天见。", "早点睡，星星替我看着你。"],
}


def _gen(cat, rng):
    p = POOLS[cat]
    if cat == "sing_melody":
        name = f"{rng.choice(p['scene'])}{rng.choice(p['thing'])}调"
        contour = [0]
        for _ in range(7):
            contour.append(max(-2, min(4, contour[-1] + rng.choice([-2, -1, -1, 0, 1, 1, 2]))))
        return {"name": name, "style": rng.choice(p["style"]),
                "bpm": rng.choice([72, 80, 86, 92, 104, 118, 126, 138, 148]),
                "contour": contour,
                "rhythm": rng.choice([["1/4", "1/4", "1/2", "1/4"],
                                       ["1/8", "1/8", "1/4", "1/4", "1/2"],
                                       ["3/8", "1/8", "1/4", "1/2"],
                                       ["1/2", "1/4", "1/4", "3/4"]]),
                "mood": rng.choice(p["mood"])}
    if cat == "sing_lyrics":
        # 每周补的也是适配型: mood/tags/rhyme 齐全, 韵尾同家族,
        # 句式按情绪换, 不再同一套词只换场景名。
        scene, thing = rng.choice(p["scene"]), rng.choice(p["thing"])
        mood = rng.choice(p["mood"])
        rhyme = MOOD_RHYME.get(mood, "ai")
        tail = {"ang": "有光", "ai": "就来", "ian": "在眉眼间",
                "ou": "慢慢走", "ing": "天放晴", "u": "有归处",
                "ao": "笑一笑", "ong": "在梦中"}[rhyme]
        openers = {
            "sad": ["{scene}的雨轻轻落", "{scene}的风有点凉"],
            "calm": ["{scene}安安静静", "{scene}的灯火微亮"],
            "fiery": ["{scene}的号角吹响", "{scene}的脚步铿锵"],
            "romantic": ["{scene}花瓣轻轻飘", "{scene}的风带着甜香"],
            "cute": ["{scene}软乎乎的", "{scene}的小太阳醒了"],
        }.get(mood, ["{scene}的风轻轻吹", "{scene}的阳光正好",
                     "{scene}的故事开场"])
        middles = {
            "sad": ["把心事藏进{thing}", "想说的话还在路上"],
            "fiery": ["握紧{thing}不退让", "汗水洒在路上"],
            "romantic": ["把{thing}悄悄藏好", "心跳声藏不住啦"],
            "lonely": ["一个人抱着{thing}", "影子陪我慢慢走"],
        }.get(mood, ["口袋里装着{thing}", "把快乐都收好",
                     "哼着小调慢慢走"])
        closers = {
            "sad": ["愿你眼里有光", "等风把思念送到远方"],
            "calm": ["晚安啦做个好梦", "明天醒来天放晴"],
            "fiery": ["梦想就在前方", "站起来就是赢家"],
            "cheerful": ["好运马上就来", "快乐一起盛开"],
        }.get(mood, ["一起唱到天亮", "明天也会有好天气",
                     "把日子过成一首歌"])
        lines = [rng.choice(openers), "{name}笑着走过来" if mood in
                 ("cheerful", "cute", "lively") else "{name}慢慢走过来",
                 rng.choice(middles), rng.choice(closers),
                 "啦啦啦一起唱吧", rng.choice(closers)]
        # 2/4/6 行韵尾对齐家族(已同韵的不动, 否则补韵尾字收束)
        for i in (1, 3, 5):
            core = lines[i].rstrip("，。！？")
            if not core or core[-1] not in RHYME_FAMILIES[rhyme]:
                lines[i] = core + "，" + tail
        tags = [scene, thing] + [w for pat, m, sc, th in THEME_HINTS
                                 if m == mood for w in pat.split("|")[:1]]
        return {"name": f"{scene}{thing}·{mood}歌",
                "structure": "主歌4行+副歌2行",
                "slots": ["scene", "name", "thing"], "lines": lines,
                "mood": mood, "tags": sorted(set(tags)), "rhyme": rhyme}
    if cat == "arrange_style":
        base, base_name = rng.choice(p["base"])
        return {"name": f"{rng.choice(p['scene'])}{base_name}版", "base_style": base,
                "bpm": rng.choice([66, 72, 80, 88, 96, 108, 120, 132, 144]),
                "prog": rng.choice(p["prog"]), "instruments": rng.choice(p["inst"]),
                "drums": rng.choice(["soft", "rock", "dance", "jazz", "chip"])}
    if cat == "motion_comic_script":
        theme = rng.choice(p["theme"])
        lines = [f"今天的主题是{theme}，出发！", "咦，好像比想象中难一点。",
                 "没关系，慢慢来，我可以的。", "完成啦，成就感满满！"]
        return {"name": f"锐喵的日常·{theme}", "genre": "日常", "shots": [
            {"bg": rng.choice(p["bg"]), "camera": rng.choice(["推近", "横摇", "固定", "拉远"]),
             "action": rng.choice(p["act"]), "dialogue": d} for d in lines]}
    if cat == "interactive_story":
        genre, place, thing = (rng.choice(p["genre"]), rng.choice(p["place"]),
                               rng.choice(p["thing"]))
        return {"name": f"{place}的{thing}", "genre": genre,
                "stats": ["好感", "勇气", "运气"],
                "opening": f"你在{place}偶然发现{thing}，故事从这里开始。",
                "choices": [
                    {"text": "仔细查看", "effects": {"勇气": 1},
                     "result": "你发现了意想不到的线索，故事继续展开。"},
                    {"text": "找人商量", "effects": {"好感": 1},
                     "result": "对方很感兴趣，决定和你一起行动。"},
                    {"text": "先收好再说", "effects": {"运气": 1},
                     "result": "你把东西收好，总觉得之后会派上用场。"}]}
    if cat == "chat":
        kind = rng.choice(p["kind"])
        text = rng.choice(CHAT_POOL[kind])
        return {"name": f"{kind}:{text[:12]}", "kind": kind, "text": text}
    raise ValueError(cat)


def replenish(week=None, per=3, lib=None, save_it=True):
    week = week or time.strftime("%Y-W%W")
    lib = lib if lib is not None else load()
    if week in lib.get("replenished_weeks", []):
        return {c: 0 for c in CATEGORIES}
    added = {}
    for cat in CATEGORIES:
        rng = random.Random(f"template-lib-{week}-{cat}")
        n = 0
        for _ in range(per * 12):  # 多试几次避开重复
            if n >= per:
                break
            ok, _ = add(lib, cat, _gen(cat, rng), source=f"weekly-{week}")
            n += ok
        added[cat] = n
    lib.setdefault("replenished_weeks", []).append(week)
    if save_it:
        save(lib)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M')} week={week} "
                    f"added={added} total="
                    f"{ {c: len(lib['categories'][c]) for c in CATEGORIES} }\n")
    return added


def pick(cat, seed=""):
    cat = CATEGORY_ALIASES.get(cat, cat)
    lib = load()
    items = lib["categories"].get(cat) or []
    if not items:
        return None
    return random.Random(seed or None).choice(items)


def _infer_meta(entry):
    """旧条目没 mood/tags/rhyme 时按名字+歌词推断, 不改库文件。"""
    text = (entry.get("name") or "") + "".join(entry.get("lines") or [])
    mood = entry.get("mood")
    tags = list(entry.get("tags") or [])
    if not mood:
        for pat, m, _sc, _th in THEME_HINTS:
            if re.search(pat, text):
                mood = m
                break
    if not tags:
        tags = [w for pat, _m, _sc, _th in THEME_HINTS
                for w in pat.split("|") if w and w in text]
    rhyme = entry.get("rhyme")
    if not rhyme:
        ends = [ln.rstrip("，。！？")[-1:] for ln in (entry.get("lines") or [])]
        best, best_n = None, 0
        for fam, chars in RHYME_FAMILIES.items():
            n = sum(1 for c in ends if c and c in chars)
            if n > best_n:
                best, best_n = fam, n
        rhyme = best if best_n >= 2 else MOOD_RHYME.get(mood or "", "ai")
    return mood, tags, rhyme


def adapt_lyrics(theme, moods=None, desc=None, seed_text="", title=None):
    """本地秒回编词适配: 按主题词/情绪/韵脚给歌词模板打分选最贴的,
    填 scene/name/thing/theme 槽位。返回歌词字符串, 库空返回 None。
    同主题同结果(哈希种子), 不同主题尽量不撞同一套。"""
    import re as _re
    lib = load()
    items = lib["categories"].get("sing_lyrics") or []
    if not items:
        return None
    text = f"{theme or ''} {desc or ''}".strip()
    moods = list(moods or [])
    scene = thing = keyword = None
    hits = []
    for pat, m, sc, th in THEME_HINTS:
        mm = _re.search(pat, text)
        if mm:
            hits.append((len(mm.group(0)), m, sc, th, mm.group(0)))
    # 情绪按命中词长(具体优先), 场景/意象按提示表顺序(具体场景在前,
    # 免得「思念」的车站盖过「雨」的雨巷)
    if hits:
        scene, thing, keyword = hits[0][2], hits[0][3], hits[0][4]
    for _ln, m, sc, th, kw in sorted(hits, key=lambda x: -x[0]):
        if m not in moods:
            moods.append(m)
    core = _re.sub(r"[，。！？、；：,.!?;:\s]+", "", theme or "") or "好心情"
    if len(core) > 6:  # 描述句不当人名填槽, 用凝练标题/主题词
        core = (title or keyword or core[:4])[:8]
    # 主题尾字定韵脚优先, 否则情绪定韵脚
    want_rhyme = None
    for fam, chars in RHYME_FAMILIES.items():
        if core and core[-1] in chars:
            want_rhyme = fam
            break
    if not want_rhyme and moods:
        want_rhyme = MOOD_RHYME.get(moods[0])
    scored = []
    for e in items:
        mood, tags, rhyme = _infer_meta(e)
        score = 0
        if mood and mood in moods:
            score += 5 if moods and mood == moods[0] else 3
        score += 4 * sum(1 for t in tags if t and t in text)
        if want_rhyme and rhyme == want_rhyme:
            score += 3
        if scene and scene in "".join(e.get("lines") or []):
            score += 1
        if e.get("mood") and e.get("tags") and e.get("rhyme"):
            score += 2  # 适配型条目优先于旧无元数据条目
        # 同分时按主题哈希打散, 免得永远第一条
        tie = int(hashlib.sha256(
            f"{seed_text or text}|{e.get('id') or e.get('name')}".encode()
        ).hexdigest()[:8], 16) % 100 / 100.0
        scored.append((score + tie, e))
    scored.sort(key=lambda x: -x[0])
    entry = scored[0][1]
    _mood, _tags, rhyme = _infer_meta(entry)
    slots = {"scene": scene or "小巷", "name": core,
             "thing": thing or "风筝", "theme": core}
    lines = []
    for ln in entry.get("lines") or []:
        out = ln
        for k, v in slots.items():
            out = out.replace("{" + k + "}", v)
        out = _re.sub(r"\{[a-z_]+\}", core, out)
        lines.append(out.rstrip("，。！？"))
    # 韵脚收束: 偶数行尾字不在家族里就补家族韵尾, 唱起来不散
    chars = RHYME_FAMILIES.get(rhyme or "", "")
    if chars:
        tail = {"ang": "有光", "ai": "就来", "ian": "在眉眼间",
                "ou": "慢慢走", "ing": "天放晴", "u": "有归处",
                "ao": "笑一笑", "ong": "在梦中"}.get(rhyme, chars[0])
        for i in range(1, len(lines), 2):
            if lines[i] and lines[i][-1] not in chars:
                lines[i] = lines[i] + "，" + tail
    return "。".join(lines) + "，喵呜！"


def selftest():
    lib = {"version": 1, "categories": {c: [] for c in CATEGORIES}}
    for cat, e in seed_entries():
        ok, why = add(lib, cat, e, source="seed")
        assert ok, (cat, e.get("name"), why)
    counts = {c: len(lib["categories"][c]) for c in CATEGORIES}
    # 去重
    cat, e = seed_entries()[0]
    ok, why = add(lib, cat, e)
    assert not ok and why == "重复", why
    # 补库幂等：同周第二次不新增（或只补到 per 上限内不重复条目）
    a1 = replenish(week="2099-W01", per=3, lib=lib, save_it=False)
    ids1 = {x["id"] for c in CATEGORIES for x in lib["categories"][c]}
    a2 = replenish(week="2099-W01", per=3, lib=lib, save_it=False)
    ids2 = {x["id"] for c in CATEGORIES for x in lib["categories"][c]}
    assert ids1 <= ids2 and len(ids2) == len(ids1) + sum(a2.values())
    assert all(v == 3 for v in a1.values()), a1
    # 示例原样：每类 pick 一条并校验
    for c in CATEGORIES:
        e = lib["categories"][c][0]
        assert validate(c, e) is None, (c, e)
    # 适配: 主题/情绪/韵脚选词不空、槽位填满、偶数行同韵家族
    _orig_load = globals()["load"]
    globals()["load"] = lambda: lib
    try:
        for theme, moods in [("雨天思念", ["sad"]), ("海边朋友", ["cheerful"]),
                             ("江湖桃花", ["lyrical"]), ("晚安", ["calm"])]:
            out = adapt_lyrics(theme, moods=moods, desc=theme)
            assert out and "{" not in out, (theme, out)
    finally:
        globals()["load"] = _orig_load
    print("selftest OK seed=", counts, "replenish=", a1)
    return counts


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    if argv and argv[0] == "seed":
        lib = load()
        n = {}
        for cat, e in seed_entries():
            ok, _ = add(lib, cat, e, source="seed")
            n[cat] = n.get(cat, 0) + ok
        save(lib)
        print("seed added", n, "total",
              {c: len(lib["categories"][c]) for c in CATEGORIES})
        return 0
    if argv and argv[0] == "replenish":
        week = argv[argv.index("--week") + 1] if "--week" in argv else None
        per = int(argv[argv.index("--per") + 1]) if "--per" in argv else 3
        print("replenish", replenish(week=week, per=per))
        return 0
    if argv and argv[0] == "add" and len(argv) >= 3:
        lib = load()
        ok, why = add(lib, argv[1], json.loads(argv[2]), source="agent")
        if ok:
            save(lib)
        print("added" if ok else f"rejected: {why}")
        return 0 if ok else 1
    if argv and argv[0] == "pick" and len(argv) >= 2:
        print(json.dumps(pick(argv[1], argv[2] if len(argv) > 2 else ""),
                         ensure_ascii=False))
        return 0
    lib = load()
    cats = [CATEGORY_ALIASES.get(argv[1], argv[1])] if len(argv) > 1 and argv[0] == "list" else CATEGORIES
    for c in cats:
        items = lib["categories"][c]
        print(c, len(items), [x["name"] for x in items[:6]])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
