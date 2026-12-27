#!/usr/bin/env python3
"""锐喵秒回插件通用入口（独立版，无需 QQ 官方机器人桥）。

单次调用:
  python3 core/ruimiao_plugin.py "/运势" --name 昵称 --user-id 稳定ID --group 群名
常驻模式（接 OneBot/go-cqhttp/其他框架）:
  python3 core/ruimiao_plugin.py --serve
  stdin 逐行 JSON: {"text":"/运势","name":"昵称","user_id":"123","group":"群名"}
  stdout 逐行 JSON: {"ok":true,"text":"..."}（可能带 image_path / action）
  闷砖指令另认 mentions / prev_speakers / mute_supported 字段，见 core/brick.md

--user-id 请传稳定身份（QQ号/openid哈希等），改名不重抽、记账不串号；
不传则退化为用昵称。状态文件写在仓库根 data/ 下，首次运行自动创建。
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root

MENU = (
    "🐱 锐喵功能菜单\n"
    "🎮 游戏：/面板 UID [角色]、/面板 星铁 UID、/材料 [角色名]、/攻略 角色名、/兑换码 [游戏]\n"
    "🎲 娱乐：/运势 /吃什么 /塔罗 [问题] /算卦 [问题] /海龟汤 /抽卡 [角色名] /闷砖\n"
    "💰 经济：/签到 /余额 /打工 /排行 /轮盘 金额 /21点 金额\n"
    "🎤 创作：/唱歌编曲 /生图 /生视频（无参看子菜单）\n"
    "🔍 订阅：/兑换码巡检（兑换码状态公开查，巡检项在订阅类）\n"
    "🐻 寒霜/无尽：/熊坑 [单熊坑|双熊坑]、/熔炉 起 止、/活动\n"
    "完整菜单（250 条）发 /菜单 看分类；不加斜杠直接发指令词也可以，# 前缀同样认。"
)

GAME_ALIASES = {"原神": "genshin", "星铁": "starrail", "崩铁": "starrail",
                "无尽": "wujin", "无尽冬日": "wujin",
                "寒霜": "hanshuang", "寒霜启示录": "hanshuang"}


def run_script(script, args):
    try:
        p = subprocess.run([sys.executable, os.path.join(BASE, "core", script), *args],
                           capture_output=True, text=True, timeout=60, cwd=BASE)
        out = (p.stdout or "").strip().splitlines()
        if out:
            return json.loads(out[-1])
    except Exception as e:
        return {"ok": False, "error": f"{script} 运行失败：{e}"}
    return {"ok": False, "error": f"{script} 无输出"}


def run_text_script(script, args):
    try:
        p = subprocess.run([sys.executable, os.path.join(BASE, "core", script), *args],
                           capture_output=True, text=True, timeout=60, cwd=BASE)
        text = (p.stdout or "").strip() or (p.stderr or "").strip()
        return {"ok": bool(text), "text": text[:3500]}
    except Exception as e:
        return {"ok": False, "error": f"{script} 运行失败：{e}"}


def seed_id(user_id, name):
    raw = str(user_id or name or "guest")
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


BRICK_CMDS = ("闷砖", "抽闷砖", "敲闷砖", "送闷砖", "偷闷砖", "抢闷砖",
              "合成闷砖", "埋闷砖", "我的闷砖", "护砖符", "买护砖符")

_KNOWN_CMDS = ("材料", "面板", "攻略", "兑换码", "运势", "吃什么", "塔罗",
               "算卦", "海龟汤", "签到", "余额", "打工", "排行", "轮盘",
               "21点", "抽卡", "熊坑", "熔炉", "活动", "菜单", "唱歌编曲",
               "唱歌", "编曲", "生图", "生视频", "天气", "翻译", "闷砖",
               "抽闷砖", "敲闷砖", "我的闷砖", "玩家查询", "联盟查询",
               "自动兑换", "生成设置", "语音回", "说", "巡检", "巡檢", "巡回", "watch",
               "兑换码巡检", "股票巡检", "邮箱巡检", "巡查", "兑换码巡查",
               "股票巡查", "邮箱巡查", "显示模式", "图片模式")


def dispatch_full(cmd, arg, name, user_id, group, mentions, prev_speakers,
                  mute_supported, raw_id, platform="qq", menu_lang=None,
                  is_owner=False, group_kind=None, quoted_text=None,
                  image_path=None):
    """全量指令调度：batch1_dispatch 统一入口（250 条菜单指令）。

    纯本地/半智能体/智能体三套模式共用这条秒回受理路径；返回
    needs_ai 时由上层（智能体或 provider 大脑）接手 ai_text。
    dispatch 不认识或出错时返回 None，调用方退回内置子集。
    """
    ctx = {
        "platform": platform or "qq",
        "group_key": str(group or "dm"),
        "group_kind": group_kind or "acg",
        "uid": seed_id(user_id, name),
        "raw_id": str(raw_id or user_id or ""),
        "name": name,
        "is_owner": bool(is_owner),
        "mentions": mentions or [],
        "prev_speakers": prev_speakers or [],
        "menu_lang": menu_lang or "zh",
        "quoted_text": quoted_text or "",
        "image_path": image_path or "",
        "caps": {"mute_supported": bool(mute_supported)},
    }
    try:
        p = subprocess.run(
            [sys.executable, os.path.join(BASE, "core", "batch1_dispatch.py"),
             "--cmd", cmd, "--arg", arg or "",
             "--ctx", json.dumps(ctx, ensure_ascii=False)],
            capture_output=True, text=True, timeout=120, cwd=BASE)
        out = (p.stdout or "").strip().splitlines()
        if out:
            r = json.loads(out[-1])
            if isinstance(r, dict) and not r.get("unknown"):
                if r.get("needs_ai") and not r.get("text"):
                    r["text"] = "收到，正在处理，稍等一下。"
                return r
    except Exception:
        return None
    return None


def handle(text, name="群友", user_id=None, group=None, mentions=None,
           prev_speakers=None, mute_supported=False, raw_id=None,
           platform="qq", menu_lang=None, is_owner=False,
           group_kind=None, quoted_text=None, image_path=None):
    text = (text or "").strip().replace("／", "/")
    if text[:1] in ("/", "#"):
        text = text[1:].strip()
    if not text:
        return {"ok": True, "text": MENU}
    parts = text.split()
    cmd, arg = parts[0], " ".join(parts[1:]).strip()
    # 斜杠粘连参数（如 /材料芙宁娜、/面板100000001）：按已知指令名最长前缀拆
    if cmd not in _KNOWN_CMDS:
        _low = cmd.lower()
        for _known in sorted(_KNOWN_CMDS, key=len, reverse=True):
            if len(cmd) > len(_known) and (cmd.startswith(_known)
                    or (_known.isascii()
                        and _low.startswith(_known.lower()))):
                _rest = cmd[len(_known):].strip()
                cmd, arg = _known, (_rest + " " + arg).strip() if arg else _rest
                break
    sid = seed_id(user_id, name)
    if text != "__brick_step__":
        _full = dispatch_full(cmd, arg, name, user_id, group, mentions,
                              prev_speakers, mute_supported, raw_id,
                              platform=platform, menu_lang=menu_lang,
                              is_owner=is_owner, group_kind=group_kind,
                              quoted_text=quoted_text, image_path=image_path)
        if _full is not None:
            return _full
    scope = group or user_id or name or "default"

    if cmd in ("菜单", "你会什么", "功能", "帮助", "help"):
        return {"ok": True, "text": MENU}
    if cmd in ("运势", "今日运势"):
        return run_script("fun.py", ["fortune", "--name", name, "--seed-id", sid])
    if cmd in ("吃什么", "今天吃什么"):
        args = ["eat", "--name", name, "--seed-id", sid]
        if arg in ("换一个", "换", "重抽"):
            args.append("--reroll")
        return run_script("fun.py", args)
    if cmd == "塔罗":
        args = ["tarot", "--name", name, "--seed-id", sid]
        if arg:
            args += ["--question", arg]
        return run_script("fun2.py", args)
    if cmd == "算卦":
        args = ["suangua", "--name", name, "--seed-id", sid]
        if arg:
            args += ["--question", arg]
        return run_script("fun2.py", args)
    if cmd == "海龟汤":
        action = {"提示": "hint", "揭晓": "reveal"}.get(arg, "start")
        return run_script("soup.py", [action, str(scope), sid])
    if cmd in ("签到", "余额", "打工", "排行", "排行榜"):
        sub = {"签到": "signin", "余额": "balance", "打工": "work",
               "排行": "rank", "排行榜": "rank"}[cmd]
        return run_script("economy.py", [sub, "--name", name, "--uid", sid])
    if cmd in ("轮盘", "俄罗斯轮盘", "21点", "blackjack"):
        sub = "blackjack" if cmd in ("21点", "blackjack") else "russian"
        bet = arg.split()[0] if arg else ""
        if not bet.isdigit():
            return {"ok": True, "text": f"用法：/{cmd} 金额，比如 /{cmd} 50（先 /签到 攒金币）"}
        return run_script("economy.py",
                          [sub, "--name", name, "--uid", sid, "--bet", bet])
    if cmd == "抽卡":
        if arg == "重置":
            return run_script("gacha.py", ["sim", "--uid", sid, "--reset"])
        args = ["sim", "--uid", sid]
        if arg:
            args += ["--up5", arg.split()[0]]
        return run_script("gacha.py", args)
    if cmd in ("材料", "攻略"):
        if not arg:
            if cmd == "材料":
                return run_script("guide.py", ["daily"])
            return {"ok": True, "text": "查谁的攻略？比如 /攻略 芙宁娜，星铁加前缀 /攻略 星铁 黄泉"}
        game, who = "genshin", arg
        first, _, rest = arg.partition(" ")
        if first in ("星铁", "崩铁") and rest:
            game, who = "starrail", rest
        args = [game, who] + (["--materials"] if cmd == "材料" else [])
        return run_script("guide.py", args)
    if cmd == "面板":
        if not arg:
            return {"ok": True, "text": "发我 UID 查面板，比如 /面板 123456789 芙宁娜；星铁 /面板 星铁 UID"}
        game, rest = "genshin", arg
        first, _, tail = arg.partition(" ")
        if first in ("星铁", "崩铁") and tail:
            game, rest = "starrail", tail
        bits = rest.split()
        uid = bits[0] if bits else ""
        if not uid.isdigit():
            return {"ok": True, "text": "UID 要是数字，比如 /面板 123456789 芙宁娜"}
        if len(uid) == 8:
            return {"ok": True, "text": "这是 8 位数，UID 一般 9 位，是不是少打了一位？"}
        script = "starrail_panel.py" if game == "starrail" else "genshin_panel.py"
        return run_script(script, bits[:2])
    if cmd == "兑换码":
        game = GAME_ALIASES.get(arg) if arg else None
        if arg and not game:
            return {"ok": True, "text": "支持：/兑换码 原神|星铁|无尽|寒霜，不带参数看全部"}
        r = run_script("codes_latest.py", ["all"] + ([game] if game else []))
        if isinstance(r, dict):
            lines = []
            for gname, rows in r.items():
                if isinstance(rows, list) and rows:
                    lines.append(f"【{gname}】" + "、".join(x["code"] for x in rows))
            if lines:
                return {"ok": True, "text": "最新兑换码：\n" + "\n".join(lines)}
        return {"ok": True, "text": "暂时没有有效兑换码（独立版不带巡检状态，"
                                     "需要自己往 data/codes_state.json 填或接巡检脚本）"}
    if cmd in ("熊坑", "熊坑布局"):
        dual = "双" in arg
        lang = "ja" if "日" in arg else "en" if "英" in arg else "zh"
        fname = ("dual" if dual else "modified") + "_naigai_" + \
                ("" if lang == "zh" else lang + "_") + "display.png"
        path = os.path.join(BASE, "data", "bear_layout", lang, fname)
        label = "双熊坑版" if dual else "单熊坑修改版"
        if os.path.exists(path):
            return {"ok": True, "text": f"🐻 {label}布局图（奶盖甜品配色）",
                    "image_path": path}
        return {"ok": True, "text": f"{label}布局图素材缺失，请按 data/bear_layout/index.json 放素材"}
    if cmd == "熔炉":
        bits = arg.split()
        if len(bits) < 2:
            return {"ok": True, "text": "用法：/熔炉 起始 目标，比如 /熔炉 25 30 或 /熔炉 FC1 FC5（估算，只算熔炉本体）"}
        return run_text_script("wos_furnace.py", ["--from", bits[0], "--to", bits[1]])
    if cmd in ("活动", "活动日历"):
        return run_text_script("wos_events.py", ["today"])
    brick_cmd = cmd.replace("萌砖", "闷砖")
    if brick_cmd in BRICK_CMDS:
        args = [brick_cmd, "--name", name, "--uid", sid, "--arg", arg]
        if group:
            args += ["--group", str(group)]
        if mentions:
            # mentions 的 uid 同样哈希成稳定身份，与 economy 记账一致；
            # raw_id 原样透传给桥接层执行禁言
            people = [dict(m, uid=seed_id(m.get("uid"), m.get("name")))
                      for m in mentions if isinstance(m, dict) and m.get("uid")]
            args += ["--mentions-json", json.dumps(people, ensure_ascii=False)]
        if prev_speakers:
            people = [dict(m, uid=seed_id(m.get("uid"), m.get("name")))
                      for m in prev_speakers
                      if isinstance(m, dict) and m.get("uid")]
            args += ["--prev-json", json.dumps(people, ensure_ascii=False)]
        if raw_id:
            args += ["--raw-id", str(raw_id)]
        if mute_supported:
            args.append("--mute-supported")
        return run_script("brick.py", args)
    if text == "__brick_step__":
        # 埋砖踩中检查（内部接口）：桥接层在群里每条普通发言时调用，
        # 返回空 text 不要发消息。见 core/brick.md。
        args = ["step", "--name", name, "--uid", sid]
        if group:
            args += ["--group", str(group)]
        if raw_id:
            args += ["--raw-id", str(raw_id)]
        if mute_supported:
            args.append("--mute-supported")
        return run_script("brick.py", args)
    return {"ok": False, "error": f"没这个指令「{cmd}」，发 /菜单 看全部功能"}


def serve():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle(req.get("text", ""), req.get("name") or "群友",
                          req.get("user_id"), req.get("group"),
                          mentions=req.get("mentions"),
                          prev_speakers=req.get("prev_speakers"),
                          mute_supported=bool(req.get("mute_supported")),
                          is_owner=bool(req.get("is_owner")),
                          raw_id=req.get("raw_id"))
        except Exception as e:
            resp = {"ok": False, "error": str(e)}
        print(json.dumps(resp, ensure_ascii=False), flush=True)


def main():
    ap = argparse.ArgumentParser(description="锐喵秒回插件通用入口")
    ap.add_argument("text", nargs="?", default="", help='指令，如 "/运势"')
    ap.add_argument("--name", default="群友")
    ap.add_argument("--user-id", default=None)
    ap.add_argument("--group", default=None)
    ap.add_argument("--target-id", default=None,
                    help="闷砖目标稳定身份（等价 mentions 里一个人）")
    ap.add_argument("--target-name", default="群友")
    ap.add_argument("--prev-id", default=None,
                    help="上一位发言者稳定身份（不 @ 敲楼上）")
    ap.add_argument("--prev-name", default="群友")
    ap.add_argument("--mute-supported", action="store_true",
                    help="桥接层能执行 mute action 时才传")
    ap.add_argument("--is-owner", action="store_true",
                    help="发言者是主人时传（桥接层按 owner 身份判定）")
    ap.add_argument("--serve", action="store_true",
                    help="stdin/stdout 逐行 JSON 常驻模式")
    a = ap.parse_args()
    if a.serve:
        serve()
        return
    mentions = ([{"uid": a.target_id, "name": a.target_name,
                  "raw_id": a.target_id}] if a.target_id else None)
    prev = ([{"uid": a.prev_id, "name": a.prev_name,
              "raw_id": a.prev_id}] if a.prev_id else None)
    print(json.dumps(handle(a.text, a.name, a.user_id, a.group,
                            mentions=mentions, prev_speakers=prev,
                            mute_supported=a.mute_supported,
                            is_owner=a.is_owner,
                            raw_id=a.user_id),
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
