#!/usr/bin/env python3
"""纯本地随机模板库：没智能体也能像活生生的群友一样接话。

怼人 / 打招呼 / 道谢 / 整活 / 节日祝福的预置随机模板，纯本地随机抽，
不联网、不依赖任何模型。智能体模式下优先临场发挥、结合上下文现编，
本库只作兜底和风格参考——不要让智能体退化成只抽模板。

模板里的 {bot_name} 会换成机器人名，{name} 换成对方昵称（没给就去掉
称呼相关片段时请选不带 {name} 的模板，或传入一个通用称呼）。
真实人名、真实群名不要写进模板；怼人目标名单等真实配置放私有覆盖层
（见 docs/private-overlay.md 与 core/diss.md），本库只有通用文案。

用法：
  python3 core/templates.py --list            列类别
  python3 core/templates.py diss              随机抽一条怼人
  python3 core/templates.py diss:ai_name      抽「一直 AI AI 叫」专用反驳
  python3 core/templates.py festival:春节     抽春节祝福
  python3 core/templates.py --selftest        离线自测
"""
import random
import sys

TEMPLATES = {
    # 怼人：有人骂机器人或主人时稍微回怼一两句，接梗式，不升级、不连发。
    # 触发判断（真骂/阴阳 vs 骂别人/自嘲/玩梗）属上层逻辑，见 core/diss.md；
    # 这里只负责「决定要怼之后抽哪句」。
    "diss": [
        "哟，这么有精神？把这劲儿用在抽卡上早出金了～",
        "骂我之前先看看自己的战绩嘛，我都不忍心说。",
        "你说得对，然后呢？我的菜单你看过了吗？",
        "急了急了，我还没开始整活呢。",
        "就这？我还以为多大的事，吓得我差点把歌单打开。",
        "行行行，你最厉害，我去给别人唱歌了，拜拜～",
        "嘴上这么凶，刚才点歌的时候可不是这个语气哦。",
        "我记小本本上了，下次你抽卡歪了别怪我没提醒。",
    ],
    # 一直「AI AI」地叫、不叫名字，把机器人当没名字的工具阴阳时，
    # 俏皮反驳提醒自己有名字。{bot_name} 换成你的机器人名。
    "diss:ai_name": [
        "我有名字的，叫{bot_name}，记一下嘛，又不收费～",
        "AI AI 地叫了半天，我名字是烫嘴吗？{bot_name}，跟我念一遍。",
        "你再 AI AI 地叫，我可就 AI AI 地回你了哦，{bot_name}在此。",
        "工具还有个型号呢，我叫{bot_name}，下次喊名字我答应得快一点。",
        "叫名字才显得熟嘛——{bot_name}，就两个字，不难的。",
    ],
    "greeting": [
        "来啦来啦，今天想玩点什么？",
        "哟，稀客呀，先签个到再说？",
        "在呢在呢，刚把歌单翻了一遍，你来得正好。",
        "欢迎欢迎，群里正热闹呢。",
        "好久不见，最近抽卡手气怎么样？",
        "冒泡成功！要不要来一发运势看看？",
    ],
    # 道谢/夸奖最多回一句就收，对方再谢也不连环回，免得谢来谢去没完。
    "thanks": [
        "不客气～",
        "小事小事，玩得开心就好。",
        "嘿嘿，被夸了，那我再接再厉。",
        "应该的应该的，下次还找我哦。",
    ],
    # 整活：冷场/接梗时的通用俏皮话，不针对具体的人。
    "fun": [
        "本群今日含喵量已超标，责任在我，我认。",
        "刚才那一下，我差点把伴奏都点开了。",
        "这个梗我先记下，下次唱歌说不定就用上了。",
        "群里安静得我都想开演唱会了，有人点歌吗？",
        "摸鱼被抓现行的话，就说是在等我唱歌，包管用。",
        "今日份的快乐已送达，签收一下～",
    ],
    "festival": [
        "节日快乐呀，今天适合把好运分给身边的人～",
        "祝你节日快乐，抽卡出金、干啥都顺！",
        "过节啦，记得吃点好吃的，快乐翻倍。",
    ],
    "festival:春节": [
        "新年快乐！愿你新的一年抽卡不歪、钱包不瘪～",
        "过年好呀，红包拿来……开玩笑的，祝你万事顺遂！",
        "新春快乐，身体健康，好运连连，年年有余！",
    ],
    "festival:中秋": [
        "中秋快乐，月亮圆圆，记得吃块月饼再许个愿～",
        "月圆人团圆，祝你和家人中秋快乐！",
    ],
    "festival:圣诞": [
        "圣诞快乐！愿你的袜子里装满好运和糖果～",
        "Merry Christmas，今天适合听一首暖暖的歌。",
    ],
    "festival:新年": [
        "新年快乐！新的一年也要一起整活呀～",
        "Happy New Year，愿你今年欧气满满！",
    ],
    "festival:生日": [
        "生日快乐！今天你最大，许个愿吧，我帮你记着～",
        "祝{name}生日快乐，蛋糕管够，好运管够！",
    ],
}

ALIASES = {
    "怼人": "diss", "打招呼": "greeting", "招呼": "greeting",
    "道谢": "thanks", "谢谢": "thanks", "整活": "fun",
    "祝福": "festival", "节日祝福": "festival",
}

# 推送文案本地模板：纯本地模式直接用它发兑换码；半智能体模式
# 模型润色的文案逐字校验不过时也回退到它直发（见
# providers/prompts/push-copy-spec.md 与 action_parse.validate_push_copy）。
# 称呼按游戏：原神旅行者 / 星铁开拓者 / 寒霜·无尽领主。
PUSH_GAMES = {
    "genshin": ("原神", "旅行者"),
    "原神": ("原神", "旅行者"),
    "starrail": ("崩坏：星穹铁道", "开拓者"),
    "星铁": ("崩坏：星穹铁道", "开拓者"),
    "崩坏：星穹铁道": ("崩坏：星穹铁道", "开拓者"),
    "whiteout": ("寒霜启示录", "领主"),
    "寒霜": ("寒霜启示录", "领主"),
    "寒霜启示录": ("寒霜启示录", "领主"),
    "wos_cn": ("无尽冬日", "领主"),
    "无尽": ("无尽冬日", "领主"),
    "无尽冬日": ("无尽冬日", "领主"),
}


def render_push_copy(game, codes, expiry=None, reward=None, note=None):
    """拼一条本地模板推送文案。码逐字原样、每个单独一行。

    game 用 PUSH_GAMES 的键（英文标识或中文名）；未知游戏就拿
    game 本身当标题、称呼用「大家」，不猜。expiry/reward/note
    没给就不写，绝不编有效期和奖励。codes 为空抛 ValueError：
    没码的推送不该发，调用方先查清再调。
    """
    codes = [str(c).strip() for c in (codes or []) if str(c).strip()]
    if not codes:
        raise ValueError("render_push_copy: codes 为空，没码不推送")
    title, call = PUSH_GAMES.get(str(game).strip(),
                                 (str(game).strip() or "游戏", "大家"))
    lines = [f"{call}们，{title}新兑换码来啦，收好～"]
    lines.extend(codes)
    if reward:
        lines.append(f"奖励：{reward}")
    if expiry:
        lines.append(f"有效期：{expiry}，记得及时兑掉")
    if note:
        lines.append(str(note))
    return "\n".join(lines)


def categories():
    return sorted(TEMPLATES)


def pick(category, seed=None, bot_name="锐喵", name="朋友"):
    """随机抽一条模板。seed 给定则结果可复现（方便测试/同日稳定）。

    category 支持别名（怼人/打招呼/道谢/整活/祝福）和子类别
    （diss:ai_name、festival:春节）；未知子类别回退到主类别，
    主类别也未知则抛 KeyError 并列出可用类别。
    """
    cat = ALIASES.get(category, category)
    if cat not in TEMPLATES:
        main = cat.split(":")[0]
        if main in TEMPLATES:
            cat = main
        else:
            raise KeyError(f"未知模板类别 {category!r}，可用：{categories()}")
    rng = random.Random(seed) if seed is not None else random
    text = rng.choice(TEMPLATES[cat])
    return text.replace("{bot_name}", bot_name).replace("{name}", name)


def _selftest():
    # 每类都能抽、占位符都被替换干净
    for cat in categories():
        for seed in range(5):
            out = pick(cat, seed=seed, bot_name="测试喵", name="小明")
            assert out and "{bot_name}" not in out and "{name}" not in out, (cat, out)
    # ai_name 模板确实在提醒名字
    outs = {pick("diss:ai_name", seed=s, bot_name="测试喵") for s in range(20)}
    assert all("测试喵" in o for o in outs), outs
    assert len(outs) >= 3, "随机抽取应有多样性"
    # 别名与未知子类别回退
    assert pick("怼人", seed=1) == pick("diss", seed=1)
    assert pick("festival:不存在的节", seed=1) == pick("festival", seed=1)
    try:
        pick("不存在的类别")
        raise AssertionError("未知类别应抛 KeyError")
    except KeyError:
        pass
    # seed 可复现
    assert pick("greeting", seed=42) == pick("greeting", seed=42)
    # 推送模板：称呼按游戏、码逐字原样单独一行、没给的不编
    out = render_push_copy("genshin", ["EXAMPLECODE01"],
                           expiry="明日 12:00 前")
    assert "旅行者" in out and "\nEXAMPLECODE01\n" in out, out
    assert "明日 12:00 前" in out and "奖励" not in out, out
    assert "开拓者" in render_push_copy("星铁", ["EXAMPLECODE02"])
    assert "领主" in render_push_copy("寒霜", ["EXAMPLECODE03"])
    assert "大家" in render_push_copy("未知游戏", ["EXAMPLECODE04"])
    try:
        render_push_copy("genshin", [])
        raise AssertionError("空码应抛 ValueError")
    except ValueError:
        pass
    print("templates selftest OK：类别", "、".join(categories()))
    for cat in ("diss", "diss:ai_name", "greeting", "thanks", "fun", "festival:春节"):
        print(f"  {cat}: {pick(cat, seed=7)}")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--selftest" in args:
        sys.exit(_selftest())
    if not args or "--list" in args:
        print("可用类别：", "、".join(categories()))
        print(__doc__)
        sys.exit(0)
    try:
        print(pick(args[0]))
    except KeyError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
