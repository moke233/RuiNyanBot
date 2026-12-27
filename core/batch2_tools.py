#!/usr/bin/env python3
"""第二批模块D-2：游戏工具（报刀挂树/多材料刷取规划/截图识别/关注阈值
提醒/随机挑战/好感计算/活动日历）。

协调者合并方式（与 batch1 同接口）:
  python3 batch2_tools.py <sub> --ctx '<json>' --arg '<参数>'
  sub: baodao / farm / shot / watch / challenge / affection / calendar
  输出一行 JSON {ok:true,text} / {ok:false,error|unknown}
建议路由: 报刀->baodao 刷取规划->farm 截图识别->shot 关注提醒->watch
  随机挑战->challenge 好感计算->affection 活动日历->calendar
状态共用 data/batch2/sub_state.json 的 "tools" 键（0600 flock，与订阅中心
同文件同锁，避免多写一份状态；测试可用 BATCH2_STATE 覆盖）。
口径: 掉落/好感数字是本地估算表、文案标注估算非官方；寒霜活动各盟自排
不硬编码，活动日历只存群内自设时间；截图识别不登录不自动操作、提醒裁UID，
本地无 OCR 工具时规则降级明说（不假装识别过）。
"""
import argparse, hashlib, json, os, random, re, shutil, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batch2_sub as sub
import ja_content as _jac  # 刷取/截图 日文映射(2026-12-18)

TZ = ZoneInfo("Asia/Shanghai")


def ok(text, **kw):
    return {"ok": True, "text": text, **kw}


def tools_of(st):
    return st.setdefault("tools", {})


def gkey(ctx):
    return str(ctx.get("group_key") or f"{ctx.get('platform')}:{ctx.get('uid')}")


def today():
    return datetime.now(TZ).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- 报刀挂树
def cmd_baodao(ctx, arg):
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "列表"
    rest = parts[1:]
    gk, uid, name = gkey(ctx), str(ctx.get("uid") or ""), ctx.get("name") or "群友"

    def work(st):
        book = tools_of(st).setdefault("baodao", {}).setdefault(gk, [])
        # 清理 3 天前的记录
        book[:] = [r for r in book if time.time() - r.get("ts", 0) < 3 * 86400]
        if head in ("列表", "list", "一覧", ""):
            if not book:
                return ok("⚔️ 报刀板是空的。/报刀 预约 <BOSS> <时间如21:30>、"
                          "/报刀 挂树 <BOSS>、/报刀 出刀 <BOSS> <伤害>")
            lines = ["⚔️ 报刀/挂树板"]
            for r in book:
                tag = {"reserve": "预约", "tree": "挂树", "hit": "已出刀",
                       "done": "完成"}.get(r["type"], r["type"])
                extra = (f" {r['slot']}" if r.get("slot") else "") + \
                        (f" 伤害{r['damage']}" if r.get("damage") else "")
                lines.append(f"· [{tag}] {r['name']} -> {r['boss']}{extra}")
            return ok("\n".join(lines))
        if head in ("取消", "cancel"):
            mine = [r for r in book if r["uid"] == uid
                    and r["type"] in ("reserve", "tree")]
            if not mine:
                return ok("你没有可取消的预约/挂树。")
            book.remove(mine[-1])
            return ok(f"已取消你对「{mine[-1]['boss']}」的"
                      f"{'预约' if mine[-1]['type']=='reserve' else '挂树'}。")
        if head in ("完成", "done", "下树"):
            mine = [r for r in book if r["uid"] == uid and r["type"] == "tree"]
            if not mine:
                return ok("你没在挂树。")
            mine[0]["type"] = "done"
            return ok(f"{name} 下树了（{mine[0]['boss']}）。")
        if head in ("预约", "reserve", "挂树", "tree", "出刀", "报刀", "hit"):
            if not rest:
                return ok(f"用法：/报刀 {head} <BOSS名> "
                          + ("<时间21:30>" if head in ("预约", "reserve")
                             else "<伤害>" if head in ("出刀", "报刀", "hit")
                             else ""))
            boss = rest[0][:30]
            slot = rest[1] if len(rest) > 1 else ""
            if head in ("预约", "reserve"):
                if not re.fullmatch(r"\d{1,2}:\d{2}", slot or ""):
                    return ok("预约要带时间，如 /报刀 预约 一王 21:30")
                clash = [r for r in book if r["type"] == "reserve"
                         and r["boss"] == boss and r.get("slot") == slot
                         and r["uid"] != uid]
                if clash:  # 防撞
                    return ok(f"⚠️ 撞车了：{clash[0]['name']} 已经预约了 "
                              f"{slot} 的「{boss}」，换个时间或先跟他商量，"
                              "我没给你记上。")
                book[:] = [r for r in book if not (
                    r["uid"] == uid and r["type"] == "reserve"
                    and r["boss"] == boss)]
                book.append({"type": "reserve", "uid": uid, "name": name,
                             "boss": boss, "slot": slot, "ts": time.time()})
                return ok(f"✅ {name} 预约了 {slot} 的「{boss}」，"
                          "同BOSS同时间不会再让别人约（防撞）。")
            if head in ("挂树", "tree"):
                if any(r["uid"] == uid and r["type"] == "tree"
                       and r["boss"] == boss for r in book):
                    return ok(f"你已经挂在「{boss}」树上了。")
                book.append({"type": "tree", "uid": uid, "name": name,
                             "boss": boss, "ts": time.time()})
                queue = [r for r in book if r["type"] == "tree"
                         and r["boss"] == boss]
                return ok(f"🌳 {name} 挂上「{boss}」的树了，"
                          f"当前挂树 {len(queue)} 人（第 {len(queue)} 个）。"
                          "打完 /报刀 下树。")
            # 出刀/报刀
            damage = slot
            dup = [r for r in book if r["uid"] == uid and r["type"] == "hit"
                   and r["boss"] == boss
                   and datetime.fromtimestamp(r["ts"], TZ).strftime("%Y-%m-%d")
                   == today()]
            if dup:
                return ok(f"⚠️ 你今天已经报过「{boss}」的刀了"
                          f"（伤害{dup[-1].get('damage','?')}），"
                          "重复报刀没记，记错了先 /报刀 取消 再报。")
            book.append({"type": "hit", "uid": uid, "name": name,
                         "boss": boss, "damage": damage, "ts": time.time()})
            return ok(f"⚔️ {name} 对「{boss}」出刀"
                      + (f"，伤害 {damage}" if damage else "") + "，记下了。")
        return ok("用法：/报刀 列表｜预约 <BOSS> <21:30>｜挂树 <BOSS>｜"
                  "出刀 <BOSS> <伤害>｜下树｜取消")
    return sub.with_state(work)


# ---------------------------------------------------------------- 刷取规划
# 本地估算表（非官方）：source -> (体力/开拓力, {材料: 每轮期望个数})
FARM_TABLE = {
    "地脉之花-摩拉": (20, {"摩拉": 60000}),
    "地脉之花-经验": (20, {"大英雄的经验": 5, "冒险家的经验": 6}),
    "天赋秘境": (20, {"天赋书绿": 3, "天赋书蓝": 2, "天赋书紫": 0.4}),
    "武器突破秘境": (20, {"武器材料绿": 3, "武器材料蓝": 2, "武器材料紫": 0.4}),
    "圣遗物秘境": (20, {"五星圣遗物": 1.07, "四星圣遗物": 2.5}),
    "周本": (30, {"周本材料": 1.5, "五星圣遗物": 1}),
    "拟造花萼-信用点": (10, {"信用点": 24000}),
    "拟造花萼-经验": (10, {"漫游指南": 5, "冒险记录": 6}),
    "行迹秘境": (10, {"行迹材料绿": 3, "行迹材料蓝": 2, "行迹材料紫": 0.5}),
    "遗器洞窟": (40, {"五星遗器": 2.1, "四星遗器": 3}),
    "凝滞虚影": (30, {"晋阶材料": 5}),
}
MATERIAL_ALIAS = {"经验书": "大英雄的经验", "天赋书": "天赋书蓝",
                  "武器材料": "武器材料蓝", "行迹材料": "行迹材料蓝"}


def cmd_farm(ctx, arg):
    ja = _jac.is_ja(ctx)
    text = (arg or "").strip()
    if not text:
        mats = sorted({m for _, drops in FARM_TABLE.values() for m in drops})
        if ja:
            return ok("使い方：/素材計画 <素材> <数量> [素材2 数量2…]\n"
                      f"ローカル推定表：{'、'.join(_jac.FARM_MAT_JA.get(m, m) for m in mats)}\n"
                      "例：/素材計画 天賦本・青 30 モラ 200000")
        return ok("用法：/刷取规划 <材料> <数量> [材料2 数量2…]\n"
                  f"本地估算表有：{'、'.join(mats)}\n"
                  "例：/刷取规划 天赋书蓝 30 摩拉 200000")
    tokens = re.findall(r"([^\d\s,，、]+)\s*(\d+)", text)
    if not tokens:
        return ok("何を周回するか分かりませんでした。形式：/素材計画 天賦本・青 30 モラ 200000" if ja
                  else "没看懂要刷什么，格式：/刷取规划 天赋书蓝 30 摩拉 200000")
    needs = {}
    for mat, num in tokens:
        mat = _jac.FARM_MAT_JA_INPUT.get(mat, mat)
        mat = MATERIAL_ALIAS.get(mat, mat)
        needs[mat] = needs.get(mat, 0) + int(num)
    unknown = [m for m in needs
               if not any(m in drops for _, drops in FARM_TABLE.values())]
    if unknown:
        if ja:
            return ok(f"ローカル推定表にありません：{'、'.join(unknown)}。"
                      "（手作業で維持している推定表なので、ない素材のドロップ率は作りません）")
        return ok(f"本地估算表里没有：{'、'.join(unknown)}。"
                  "（表是手维护的估算，没有的材料不瞎编掉率）")
    # 贪心优化：每轮选「单位体力覆盖剩余需求价值最高」的源，
    # 共享源同时掉多种需要的材料时自然优先（多材料最优近似）。
    remaining = dict(needs)
    plan, total_stamina = {}, 0
    for _ in range(10000):
        if all(v <= 0 for v in remaining.values()):
            break
        best, best_score = None, 0
        for src_name, (cost, drops) in FARM_TABLE.items():
            gain = sum(min(drops.get(m, 0), remaining[m]) / needs[m]
                       for m in remaining if remaining[m] > 0
                       and drops.get(m))
            score = gain / cost
            if score > best_score:
                best, best_score = src_name, score
        if not best:
            break
        cost, drops = FARM_TABLE[best]
        plan[best] = plan.get(best, 0) + 1
        total_stamina += cost
        for m, per in drops.items():
            if m in remaining:
                remaining[m] -= per
    if ja:
        lines = ["🗺️ 素材計画（ローカルドロップ推定、公式データではありません。実際は運次第）"]
        for src_name, runs in plan.items():
            cost, drops = FARM_TABLE[src_name]
            got = "、".join(f"{_jac.FARM_MAT_JA.get(m, m)}≈{drops[m]*runs:g}"
                            for m in needs if drops.get(m))
            lines.append(f"・{_jac.FARM_SRC_JA.get(src_name, src_name)} ×{runs}回"
                         f"（{cost*runs} 樹脂/開拓力）→ {got}")
        lines.append(f"合計約 {total_stamina} 樹脂/開拓力"
                     f"（≈{total_stamina/160:.1f}日分の自然回復、160/日で概算）")
        lines.append("必要数：" + "、".join(
            f"{_jac.FARM_MAT_JA.get(m, m)}×{n}" for m, n in needs.items()))
        return ok("\n".join(lines))
    lines = ["🗺️ 刷取规划（本地掉落估算，非官方数据，实际看脸）"]
    for src_name, runs in plan.items():
        cost, drops = FARM_TABLE[src_name]
        got = "、".join(f"{m}≈{drops[m]*runs:g}" for m in needs
                        if drops.get(m))
        lines.append(f"· {src_name} ×{runs} 轮（{cost*runs} 体力/开拓力）"
                     f"→ {got}")
    lines.append(f"合计约 {total_stamina} 体力/开拓力"
                 f"（≈{total_stamina/160:.1f} 天自然回复，按160/天粗算）")
    lines.append("需求：" + "、".join(f"{m}×{n}" for m, n in needs.items()))
    return ok("\n".join(lines))


# ---------------------------------------------------------------- 截图识别
STAT_PATTERNS = [
    ("暴击率", r"暴击率\s*[:：]?\s*([\d.]+)\s*%"),
    ("暴击伤害", r"暴击伤害\s*[:：]?\s*([\d.]+)\s*%"),
    ("攻击力%", r"攻击力\s*[:：]?\s*([\d.]+)\s*%"),
    ("生命值%", r"生命值\s*[:：]?\s*([\d.]+)\s*%"),
    ("防御力%", r"防御力\s*[:：]?\s*([\d.]+)\s*%"),
    ("元素充能效率", r"(?:元素充能效率|充能效率|充能)\s*[:：]?\s*([\d.]+)\s*%"),
    ("元素精通", r"元素精通\s*[:：]?\s*([\d.]+)"),
    ("速度", r"速度\s*[:：]?\s*([\d.]+)"),
    ("击破特效", r"击破特效\s*[:：]?\s*([\d.]+)\s*%"),
    ("效果命中", r"效果命中\s*[:：]?\s*([\d.]+)\s*%"),
    ("伤害", r"(?:总伤害|(?<!暴击)伤害)\s*[:：]\s*([\d,]{4,})"),
    # 日文ステータス名(スクショ認識 ja 入力)
    ("暴击率", r"会心率\s*[:：]?\s*([\d.]+)\s*%"),
    ("暴击伤害", r"会心ダメージ\s*[:：]?\s*([\d.]+)\s*%"),
    ("攻击力%", r"攻撃力\s*[:：]?\s*([\d.]+)\s*%"),
    ("生命值%", r"(?:HP|生命値)\s*[:：]?\s*([\d.]+)\s*%"),
    ("防御力%", r"防御力\s*[:：]?\s*([\d.]+)\s*%"),
    ("元素充能效率", r"(?:元素チャージ効率|チャージ効率)\s*[:：]?\s*([\d.]+)\s*%"),
    ("元素精通", r"元素熟知\s*[:：]?\s*([\d.]+)"),
    ("击破特效", r"撃破特効\s*[:：]?\s*([\d.]+)\s*%"),
    ("效果命中", r"効果命中\s*[:：]?\s*([\d.]+)\s*%"),
    ("伤害", r"ダメージ\s*[:：]\s*([\d,]{4,})"),
]


def parse_stats(text):
    stats = {}
    for label, pat in STAT_PATTERNS:
        m = re.search(pat, text or "")
        if m:
            stats[label] = float(m.group(1).replace(",", ""))
    return stats


def ocr_image(path):
    """本地 OCR（tesseract 若可用）；返回 (text|None, 说明)。"""
    exe = shutil.which("tesseract")
    if not exe:
        return None, "本机没装 tesseract（OCR工具），规则降级"
    if not path or not os.path.isfile(path):
        return None, "没收到图片文件"
    root = os.path.realpath(path)
    allowed = (os.path.realpath(os.path.expanduser("~/workspace")), "/tmp")
    if not any(root.startswith(a + os.sep) for a in allowed):
        return None, "图片路径不在允许目录"
    with open(root, "rb") as f:
        head = f.read(12)
    if not (head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8")
            or head[:4] == b"RIFF"):
        return None, "不是图片文件"
    try:
        out = subprocess.run([exe, root, "stdout", "-l", "chi_sim+eng"],
                             capture_output=True, text=True, timeout=20)
        return out.stdout, "tesseract OCR"
    except Exception as e:
        return None, f"OCR失败（{type(e).__name__}）"


def cmd_shot(ctx, arg):
    ja = _jac.is_ja(ctx)
    text = (arg or "").strip() or (ctx.get("quoted_text") or "")
    note = ""
    if ctx.get("image_path"):
        ocr_text, note = ocr_image(ctx["image_path"])
        if ocr_text:
            text = ocr_text + "\n" + text
    stats = parse_stats(text)
    if ja:
        note_ja = {
            "本机没装 tesseract（OCR工具），规则降级":
                "この端末にtesseract（OCRツール）がないため、ルールベースに切り替え",
            "没收到图片文件": "画像ファイルを受け取っていません",
            "图片路径不在允许目录": "画像パスが許可ディレクトリ外です",
            "不是图片文件": "画像ファイルではありません",
            "tesseract OCR": "tesseract OCR",
        }.get(note)
        if note_ja is None and note.startswith("OCR失败"):
            note_ja = "OCR失敗" + note[len("OCR失败"):]
        note = note_ja if note_ja is not None else note
        remind = ("リマインダー：スクショを送る前にUIDなどの個人情報を切り取ってください。"
                  "画像を見るだけで、ログインやアカウントの自動操作はしません。")
        if not stats:
            return ok(f"📸 スクショ認識：{note or '認識できる文字がありません'}。"
                      "ステータスは認識できませんでした（認識したふりはしません）。\n"
                      "代替方法：ステータスを文字で送ってください。例：/スクショ認識 会心率 10.5% "
                      "会心ダメージ 21% 攻撃力 5.8%。ルールでスコア計算します。\n" + remind)
        lines = ["📸 認識したステータス" + (f"（{note}）" if note else "（文字ルール解析）")]
        for k, v in stats.items():
            num = f"{v:,.0f}" if v >= 10000 else f"{v:g}"
            lines.append(f"・{_jac.STAT_JA.get(k, k)} {num}" + ("%" if k not in
                         ("元素精通", "速度", "伤害") else ""))
        if "暴击率" in stats or "暴击伤害" in stats:
            score = stats.get("暴击率", 0) * 2 + stats.get("暴击伤害", 0)
            lines.append(f"会心スコア≈{score:.1f}（会心率×2＋会心ダメージ、"
                         "大まかな計算でメインステータス/セットは含まない）")
        lines.append(remind)
        return ok("\n".join(lines))
    remind = "提醒：发截图前裁掉UID等个人信息；我只看图不登录、不自动操作账号。"
    if not stats:
        return ok(f"📸 截图识别：{note or '没拿到可识别的文字'}，"
                  "没识别出词条（不假装识别过）。\n"
                  "降级办法：把词条打字发我，如 /截图识别 暴击率 10.5% "
                  "暴击伤害 21% 攻击力 5.8%，我按规则算分。\n" + remind)
    lines = ["📸 识别到的词条" + (f"（{note}）" if note else "（文字规则解析）")]
    for k, v in stats.items():
        num = f"{v:,.0f}" if v >= 10000 else f"{v:g}"
        lines.append(f"· {k} {num}" + ("%" if k not in
                     ("元素精通", "速度", "伤害") else ""))
    if "暴击率" in stats or "暴击伤害" in stats:
        score = stats.get("暴击率", 0) * 2 + stats.get("暴击伤害", 0)
        lines.append(f"双爆分≈{score:.1f}（暴率×2+暴伤，粗算不含主词条/套装）")
    lines.append(remind)
    return ok("\n".join(lines))


# ---------------------------------------------------------------- 关注阈值
def cmd_watch(ctx, arg):
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "列表"
    uid, name = str(ctx.get("uid") or ""), ctx.get("name") or "群友"

    def work(st):
        watches = tools_of(st).setdefault("watch", {}).setdefault(uid, [])
        if head in ("列表", "list", ""):
            if not watches:
                return ok("👀 你还没关注任何东西。/关注提醒 加 <关键词> "
                          "[阈值]，如 /关注提醒 加 芙宁娜复刻、"
                          "/关注提醒 加 示例标的 7.5（破价提醒，私人事项建议私聊用）")
            lines = ["👀 你的关注列表（变化时提醒，不播报行情）"]
            for i, w in enumerate(watches, 1):
                lines.append(f"{i}. {w['keyword']}"
                             + (f"（阈值 {w['threshold']}）"
                                if w.get("threshold") else ""))
            return ok("\n".join(lines))
        if head in ("加", "add", "添加"):
            if len(parts) < 2:
                return ok("用法：/关注提醒 加 <关键词> [阈值数字]")
            kw = parts[1][:40]
            threshold = None
            if len(parts) > 2:
                try:
                    threshold = float(parts[2])
                except ValueError:
                    return ok("阈值要是数字，如 /关注提醒 加 示例标的 7.5")
            if any(w["keyword"] == kw for w in watches):
                return ok(f"已经关注「{kw}」了。")
            if len(watches) >= 20:
                return ok("关注列表满了（20个），先删几个。")
            watches.append({"keyword": kw, "threshold": threshold,
                            "name": name, "group_key": gkey(ctx),
                            "ts": time.time(), "last_notified": 0})
            return ok(f"👀 已关注「{kw}」"
                      + (f"，破阈值 {threshold} 时提醒" if threshold
                         else "，有变化时提醒")
                      + "。检查走 /关注提醒 检查（推送接线由订阅轮询统一走）。")
        if head in ("删", "del", "删除"):
            kw = parts[1] if len(parts) > 1 else ""
            before = len(watches)
            watches[:] = [w for w in watches if w["keyword"] != kw]
            return ok(f"已取消关注「{kw}」。" if len(watches) < before
                      else f"关注列表里没有「{kw}」。")
        if head in ("检查", "check"):
            # 本地可判定的：材料日（周几刷什么，粗表）/生日（本地角色表无
            # 生日字段时如实说）。其余关键词靠订阅源命中，poll 接线后推。
            weekday = datetime.now(TZ).isoweekday()
            due = []
            for w in watches:
                if "材料" in w["keyword"] and weekday in (1, 4):
                    due.append(f"「{w['keyword']}」：今天周{'一' if weekday==1 else '四'}，"
                               "部分天赋/行迹材料秘境开放（粗表，以游戏内为准）")
            if due:
                return ok("👀 关注提醒检查：\n" + "\n".join(due))
            return ok("👀 检查过了，你关注的暂时没触发。"
                      "（复刻/价格类靠订阅源与行情检查，触发才提醒不刷屏）")
        return ok("用法：/关注提醒 列表｜加 <关键词> [阈值]｜删 <关键词>｜检查")
    return sub.with_state(work)


# ---------------------------------------------------------------- 随机挑战
CHALLENGES = {
    "acg": ["只用四星角色打满深渊一层", "不带奶妈过一个周本",
            "用初始三人组清一个秘境", "全程不冲刺跑完一条探索路线",
            "随机抽3个角色组队打日常", "不用大招打完一轮地脉花",
            "只用普攻打一个精英怪", "带个没养过的角色打满委托",
            "遗器全卸打一轮拟造花萼", "只用同属性队伍过模拟宇宙一层"],
    "wos": ["今天集结只带T1兵种打一次熊", "不用加速道具升一个建筑",
            "给盟友捐满联盟科技", "探险只用没上阵过的英雄打一关",
            "今天采集只采一种资源采满", "帮一个盟友守一次城/驻防"],
    "all": ["今天签到后去群里夸一个人", "用随机表情包回下一条消息",
            "把今天的运势截图发群里", "给群友的语录点个赞"],
}


def cmd_challenge(ctx, arg):
    kind = ctx.get("group_kind") or "unknown"
    pool = CHALLENGES.get(kind, CHALLENGES["all"]) + CHALLENGES["all"]
    uid = str(ctx.get("uid") or "")
    reroll = (arg or "").strip() in ("换一个", "reroll")
    seed_src = f"{uid}|{today()}|{'reroll' if reroll else ''}"
    seed = int(hashlib.sha1(seed_src.encode()).hexdigest()[:8], 16)
    pick = random.Random(seed).choice(pool)
    return ok(f"🎲 {ctx.get('name') or '群友'} 今日随机挑战：{pick}\n"
              "做完了在群里报一声；不喜欢可以 /随机挑战 换一个（每天一次机会）。")


# ---------------------------------------------------------------- 好感计算
# 原神好感经验估算表（累计，社区数据粗值，标注估算）
AFFECTION_CUM = [0, 1000, 3000, 6000, 10000, 15000, 21000, 28000, 36000,
                 45000]  # 到达 1..10 级累计（10级满）


def cmd_affection(ctx, arg):
    m = re.findall(r"[\d.]+", arg or "")
    if not m:
        return ok("用法：/好感计算 <当前等级> [当前累计经验] [每天好感经验]\n"
                  "例：/好感计算 7 12000（估算表：满10级约45000经验；"
                  "每日委托+树脂+对话默认约600/天）")
    level = max(1, min(10, int(float(m[0]))))
    exp = float(m[1]) if len(m) > 1 else AFFECTION_CUM[level - 1]
    daily = float(m[2]) if len(m) > 2 else 600
    if daily <= 0:
        return ok("每天经验要大于0。")
    full = AFFECTION_CUM[-1]
    if exp >= full:
        return ok("🎀 好感已经满10级了，名片到手。")
    days = (full - exp) / daily
    eta = (datetime.now(TZ) + timedelta(days=days)).strftime("%Y-%m-%d")
    lines = [f"🎀 好感计算（估算）：当前{level}级/{exp:g}经验，"
             f"满10级还差 {full-exp:g} 经验"]
    for lv in range(level, 10):
        need = AFFECTION_CUM[lv] - exp
        if need > 0:
            lines.append(f"· 到{lv+1}级：还差 {need:g}，约 {need/daily:.1f} 天")
    lines.append(f"按每天 {daily:g} 经验，约 {days:.1f} 天满级（{eta} 前后）。"
                 "实际看委托/树脂/对话给多少，数字是估算。")
    return ok("\n".join(lines))


# ---------------------------------------------------------------- 活动日历
def cmd_calendar(ctx, arg):
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "列表"
    gk = gkey(ctx)

    def work(st):
        events = tools_of(st).setdefault("calendar", {}).setdefault(gk, [])
        now = time.time()
        events[:] = [e for e in events if e.get("ts", 0) > now - 86400]
        if head in ("列表", "list", ""):
            if not events:
                return ok("📅 本群活动日历是空的（活动时间各群/各盟自排，"
                          "不硬编码官方时间）。/活动日历 加 <名称> "
                          "<MM-DD HH:MM>，如 /活动日历 加 熊坑 12-20 21:00")
            lines = ["📅 本群活动日历（群内自设）"]
            for e in sorted(events, key=lambda x: x["ts"]):
                when = datetime.fromtimestamp(e["ts"], TZ)
                left = e["ts"] - now
                left_txt = (f"还有{left/3600:.1f}小时" if left > 0
                            else "已开始/刚过")
                lines.append(f"· {when:%m-%d %H:%M} {e['name']}（{left_txt}）"
                             f" by {e.get('by','')}")
            return ok("\n".join(lines))
        if head in ("加", "add", "添加"):
            if len(parts) < 4:
                return ok("用法：/活动日历 加 <名称> <MM-DD> <HH:MM>")
            name = parts[1][:40]
            try:
                when = datetime.strptime(
                    f"{datetime.now(TZ).year}-{parts[2]} {parts[3]}",
                    "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
            except ValueError:
                return ok("时间格式不对，如 /活动日历 加 熊坑 12-20 21:00")
            if when.timestamp() < now - 3600:  # 过了就排明年同日
                when = when.replace(year=when.year + 1)
            if any(e["name"] == name and abs(e["ts"] - when.timestamp()) < 60
                   for e in events):
                return ok(f"「{name}」这个时间已经在日历里了。")
            events.append({"name": name, "ts": when.timestamp(),
                           "by": ctx.get("name") or "", "remind_min": 30})
            return ok(f"📅 已加活动「{name}」{when:%m-%d %H:%M}，"
                      "开始前30分钟提醒（推送走订阅队列接线）。")
        if head in ("删", "del", "删除"):
            name = parts[1] if len(parts) > 1 else ""
            before = len(events)
            events[:] = [e for e in events if e["name"] != name]
            return ok(f"已删活动「{name}」。" if len(events) < before
                      else f"日历里没有「{name}」。")
        if head in ("检查", "check"):
            soon = [e for e in events
                    if 0 <= e["ts"] - now <= e.get("remind_min", 30) * 60]
            if not soon:
                return ok("📅 近30分钟内没有要开始的活动。")
            return ok("📅 快开始了：\n" + "\n".join(
                f"· {e['name']} {datetime.fromtimestamp(e['ts'], TZ):%H:%M}"
                for e in soon))
        return ok("用法：/活动日历 列表｜加 <名称> <MM-DD> <HH:MM>｜"
                  "删 <名称>｜检查")
    return sub.with_state(work)


COMMANDS = {"baodao": cmd_baodao, "farm": cmd_farm, "shot": cmd_shot,
            "watch": cmd_watch, "challenge": cmd_challenge,
            "affection": cmd_affection, "calendar": cmd_calendar}


def main():
    p = argparse.ArgumentParser(description="游戏工具 batch2")
    p.add_argument("cmd", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a, _ = p.parse_known_args()
    if a.cmd not in COMMANDS:
        print(json.dumps({"ok": False, "unknown": True,
                          "error": f"未知子命令 {a.cmd}，可用："
                                   f"{', '.join(COMMANDS)}"},
                         ensure_ascii=False))
        return
    ctx = sub.parse_ctx(a.ctx)
    try:
        print(json.dumps(COMMANDS[a.cmd](ctx, a.arg or ""),
                         ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"ok": False,
                          "error": f"游戏工具出错（{type(e).__name__}），稍后再试。"},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
