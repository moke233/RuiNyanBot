#!/usr/bin/env python3
"""海龟汤 local soup bank + per-group state.

Start/reveal/hint are fast local replies. Yes/no judging of player
questions stays on the thinking path, which reads the state file.
Soups are light/original-leaning to avoid heavy gore defaults.
"""
import hashlib
import json
import os
import random
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_F = os.path.join(BASE, "data", "soup_state.json")

SOUPS = [
    {"title": "雨天的伞",
     "face": "男人每天下雨都带伞出门，晴天却淋得湿透回家。为什么？",
     "bottom": "他是洒水车司机，晴天要上路洒水，车窗漏水把他淋湿；下雨天不用出车，带伞只是顺手。",
     "hints": ["和他的工作有关", "晴天他反而更忙"]},
    {"title": "多出来的椅子",
     "face": "一家三口吃饭，桌边永远摆四把椅子，从没人坐第四把，也没人撤掉它。为什么？",
     "bottom": "第四把椅子是给猫的，猫每天蹲在椅子上陪他们吃饭，家里人都默认那是它的座位。",
     "hints": ["第四个成员不是人", "它每天都在场"]},
    {"title": "关掉的闹钟",
     "face": "她把闹钟关掉后，反而每天都准时醒来。为什么？",
     "bottom": "邻居家的公鸡每天天亮打鸣，声音正好传进她卧室，比闹钟还准。",
     "hints": ["叫醒她的不是电器", "声音来自窗外"]},
    {"title": "空钱包",
     "face": "他钱包里一分钱没有，却每天都去银行存钱。为什么？",
     "bottom": "他在银行上班，负责把客户的现金存入保险柜，存的不是自己的钱。",
     "hints": ["钱不是他的", "这是他的工作流程"]},
    {"title": "倒着走的人",
     "face": "雪地里只有一串倒着的脚印，走到悬崖边就消失了，人却平安回到了家。怎么回事？",
     "bottom": "他倒退着走是为了不让别人顺着脚印找到他的藏身处，走到悬崖边绕路从另一侧下山回家。",
     "hints": ["脚印是故意留成这样的", "他没掉下去"]},
    {"title": "不会响的电话",
     "face": "电话铃从来没响过，她却每天都能接到电话。为什么？",
     "bottom": "她把手机调成了震动放在桌上，靠震动和屏幕亮起接电话，铃声一直是关的。",
     "hints": ["电话是好的", "提醒方式不是声音"]},
    {"title": "最后一页",
     "face": "他把一本小说的最后一页撕掉，朋友看完却说结局很完整。为什么？",
     "bottom": "那本书最后一页是空白页和广告，故事在倒数第二页就结束了。",
     "hints": ["撕掉的内容和故事无关", "朋友没发现少了东西"]},
    {"title": "两杯水",
     "face": "桌上两杯水，一杯冰的一杯热的，他只喝冰的，热的那杯每天都见底。为什么？",
     "bottom": "热的那杯是给阳台植物晾的凉白开，每天浇花用完，他自己只喝冰水。",
     "hints": ["热水的去处不是人", "和阳台有关"]},
]


def load_state():
    try:
        with open(STATE_F, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception:
        print(json.dumps({"ok": False, "text": "海龟汤状态文件损坏，已停下没敢覆盖，找主人处理。"}, ensure_ascii=False))
        sys.exit(0)


def save_state(state):
    tmp = f"{STATE_F}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_F)


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "start"
    scope = sys.argv[2] if len(sys.argv) > 2 else "default"
    starter = sys.argv[3] if len(sys.argv) > 3 else ""
    key = hashlib.sha256(scope.encode()).hexdigest()[:16]
    import fcntl
    _lock = open(STATE_F + ".lock", "a+")
    fcntl.flock(_lock, fcntl.LOCK_EX)
    state = load_state()
    cur = state.get(key)
    now = time.time()
    # Expire by last activity, not start time: an active game lives on.
    if cur and now - cur.get("last_active", cur.get("at", 0)) > 7200:
        cur = None
        state.pop(key, None)
    if action == "start":
        if cur:
            soup = SOUPS[cur["idx"]]
            text = (f"海龟汤进行中：《{soup['title']}》（已问{cur.get('questions',0)}个问题）\n{soup['face']}\n"
                    "用能回答是/不是的问题问我。提示 /海龟汤 提示，揭晓 /海龟汤 揭晓。")
        else:
            # Shuffle-bag per scope: never the same soup twice in a row,
            # cycle through the whole bank before repeating.
            bag_rec = state.get(key + ":bag", {})
            bag = [i for i in bag_rec.get("bag", []) if 0 <= i < len(SOUPS)]
            if not bag:
                bag = list(range(len(SOUPS)))
                random.shuffle(bag)
                if bag and bag[-1] == bag_rec.get("last"):
                    bag[0], bag[-1] = bag[-1], bag[0]
            idx = bag.pop()
            state[key + ":bag"] = {"bag": bag, "last": idx}
            state[key] = {"idx": idx, "at": now, "last_active": now,
                          "hints": 0, "questions": 0, "starter": starter}
            save_state(state)
            soup = SOUPS[idx]
            text = (f"🐢 海龟汤：《{soup['title']}》\n{soup['face']}\n"
                    "玩法：轮流问能用「是/不是/无关」回答的问题拼真相。"
                    "提示 /海龟汤 提示（最多2次），揭晓 /海龟汤 揭晓。")
        print(json.dumps({"ok": True, "text": text}, ensure_ascii=False))
    elif action == "hint":
        if not cur:
            print(json.dumps({"ok": True, "text": "还没开局，发 /海龟汤 开始。"}, ensure_ascii=False)); return
        soup = SOUPS[cur["idx"]]
        if cur.get("hints", 0) >= len(soup["hints"]):
            print(json.dumps({"ok": True, "text": "提示用完了，靠提问拼吧；实在不行 /海龟汤 揭晓。"}, ensure_ascii=False)); return
        n = cur.get("hints", 0)
        cur["hints"] = n + 1; cur["last_active"] = now
        save_state(state)
        print(json.dumps({"ok": True, "text": f"提示{n+1}/{len(soup['hints'])}：{soup['hints'][n]}"}, ensure_ascii=False))
    elif action == "reveal":
        if not cur:
            print(json.dumps({"ok": True, "text": "还没开局，发 /海龟汤 开始。"}, ensure_ascii=False)); return
        is_starter = starter and starter == cur.get("starter")
        if not is_starter and cur.get("questions", 0) < 3 and now - cur.get("at", now) < 600:
            print(json.dumps({"ok": True,
                "text": f"先别急着揭晓，已经问了{cur.get('questions',0)}个问题，再问几个试试（问满3个或开局10分钟后可揭晓，开局的人随时可揭晓）。"},
                ensure_ascii=False)); return
        soup = SOUPS[cur["idx"]]
        del state[key]
        save_state(state)
        print(json.dumps({"ok": True, "text": f"汤底：《{soup['title']}》\n{soup['bottom']}"}, ensure_ascii=False))
    elif action in ("peek", "ask"):  # judging (thinking) path only
        if not cur:
            print(json.dumps({"ok": False}, ensure_ascii=False)); return
        if action == "ask":
            cur["questions"] = cur.get("questions", 0) + 1
            cur["last_active"] = now
            save_state(state)
        soup = SOUPS[cur["idx"]]
        print(json.dumps({"ok": True, "title": soup["title"], "face": soup["face"],
                          "bottom": soup["bottom"], "questions": cur.get("questions", 0)},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
