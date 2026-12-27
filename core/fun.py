#!/usr/bin/env python3
"""Light entertainment tools for QQ 锐喵. Pure local, no network, no credentials.

Usage:
  python3 fun.py fortune --name 昵称     每日运势（同人同日结果不变）
  python3 fun.py eat --name 昵称         今天吃什么（同人同日结果不变）
  python3 fun.py quote --text 文本 [--author 作者]   名言卡片 PNG

Output: one line of JSON, {ok:true, text, ...} or {ok:false, error}.
Deterministic results key on nickname + date in Asia/Shanghai.
"""
import argparse
import hashlib
import json
import os
import random
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def daily_rng(kind, name, seed_id=None, day_offset=0):
    from datetime import timedelta
    day = datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(hours=4) + timedelta(days=day_offset)  # 4点日界
    today = day.strftime("%Y-%m-%d")
    # Stable identity (openid hash) beats nickname: renaming must not
    # reroll today's fortune, and impersonating a nickname must not
    # copy someone else's result.
    ident = seed_id or name
    seed = hashlib.sha256(f"{kind}|{ident}|{today}".encode("utf-8")).hexdigest()
    return random.Random(seed), today


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        emit({"ok": False, "error": f"参数错误：{message}"})


# ---------------------------------------------------------------- fortune
LEVELS = [("大吉", 8), ("吉", 22), ("中吉", 28), ("小吉", 24), ("平", 14), ("末吉", 4)]
YI = ["抽卡", "摸鱼", "吃火锅", "早睡", "运动", "学习新技能", "整理房间", "给朋友发消息",
      "喝奶茶", "晒太阳", "打游戏上分", "听老歌", "写点东西", "逛超市", "撸猫", "做计划",
      "尝试新菜", "看一部电影", "散步", "夸夸自己", "清理相册", "泡个热水澡"]
JI = ["冲动消费", "熬夜", "和人抬杠", "空腹喝咖啡", "立 flag", "点外卖踩雷", "拖延",
      "刷短视频到半夜", "借钱给人", "在群里剧透", "硬撑不休息", "忘记充电", "冲动抽卡",
      "吃太撑", "对线", "翻旧账", "迟到", "丢三落四", "久坐不动", "深夜 emo"]
COLORS = ["奶油黄", "天空蓝", "薄荷绿", "樱花粉", "葡萄紫", "焦糖棕", "月亮白",
          "番茄红", "抹茶绿", "雾霾蓝", "柠檬黄", "玫瑰金", "深海蓝", "杏仁色"]
BLESSINGS = ["今天适合把好运分给身边的人", "小事顺利，大事稳住", "会有意想不到的小确幸",
             "保持节奏，好事在路上", "适合尝试一点新东西", "平平淡淡也是福",
             "记得给自己留一点休息时间", "灵感比昨天多一点"]
# 日文展示映射: 内部仍按中文池抽取, 同人同日数值/抽中项不因语言改变
YI_JA = {"抽卡": "ガチャを引く", "摸鱼": "のんびりする", "吃火锅": "鍋を食べる",
         "早睡": "早めに寝る", "运动": "運動する", "学习新技能": "新しいことを覚える",
         "整理房间": "部屋を片付ける", "给朋友发消息": "友達に連絡する",
         "喝奶茶": "ミルクティーを飲む", "晒太阳": "日光浴する",
         "打游戏上分": "ゲームでランクを上げる", "听老歌": "昔の曲を聴く",
         "写点东西": "何か書いてみる", "逛超市": "買い物に行く", "撸猫": "猫と遊ぶ",
         "做计划": "計画を立てる", "尝试新菜": "新しい料理に挑戦する",
         "看一部电影": "映画を観る", "散步": "散歩する", "夸夸自己": "自分を褒める",
         "清理相册": "写真を整理する", "泡个热水澡": "ゆっくりお風呂に入る"}
JI_JA = {"冲动消费": "衝動買い", "熬夜": "夜更かし", "和人抬杠": "言い争い",
         "空腹喝咖啡": "空腹でコーヒー", "立 flag": "フラグを立てる",
         "点外卖踩雷": "デリバリーで外す", "拖延": "先延ばし",
         "刷短视频到半夜": "夜中まで動画を見続ける", "借钱给人": "お金を貸す",
         "在群里剧透": "ネタバレする", "硬撑不休息": "無理して休まない",
         "忘记充电": "充電を忘れる", "冲动抽卡": "衝動ガチャ",
         "吃太撑": "食べ過ぎ", "对线": "ネットで言い合う", "翻旧账": "昔の話を持ち出す",
         "迟到": "遅刻", "丢三落四": "忘れ物", "久坐不动": "座りっぱなし",
         "深夜 emo": "深夜に落ち込む"}
COLORS_JA = {"奶油黄": "クリームイエロー", "天空蓝": "スカイブルー",
             "薄荷绿": "ミントグリーン", "樱花粉": "桜ピンク", "葡萄紫": "グレープパープル",
             "焦糖棕": "キャラメルブラウン", "月亮白": "ムーンホワイト",
             "番茄红": "トマトレッド", "抹茶绿": "抹茶グリーン", "雾霾蓝": "スモーキーブルー",
             "柠檬黄": "レモンイエロー", "玫瑰金": "ローズゴールド",
             "深海蓝": "ディープブルー", "杏仁色": "アーモンド色"}
BLESSINGS_JA = {"今天适合把好运分给身边的人": "今日は幸運を周りに分けると良さそう",
                "小事顺利，大事稳住": "小さなことは順調に、大きなことは落ち着いて",
                "会有意想不到的小确幸": "思いがけない小さな幸せがありそう",
                "保持节奏，好事在路上": "自分のペースでいけば、良いことが近づいてくる",
                "适合尝试一点新东西": "新しいことを少し試すのに向いている日",
                "平平淡淡也是福": "穏やかな一日も立派な幸運",
                "记得给自己留一点休息时间": "少しは休む時間を残しておいてね",
                "灵感比昨天多一点": "昨日より少しひらめきが増えそう"}
SUBS_JA = {"财运": "金運", "桃花": "恋愛運", "健康": "健康運", "学业": "勉強運"}


def cmd_fortune(args):
    name = args.name.strip()
    if not name:
        emit({"ok": False, "error": "--name 不能为空"})
    if len(name) > 30:
        emit({"ok": False, "error": "--name 太长了（≤30字）"})
    rng, today = daily_rng("fortune", name, args.seed_id)
    level = rng.choices([l for l, _ in LEVELS], weights=[w for _, w in LEVELS])[0]
    score = {"大吉": rng.randint(92, 100), "吉": rng.randint(82, 91),
             "中吉": rng.randint(72, 81), "小吉": rng.randint(62, 71),
             "平": rng.randint(50, 61), "末吉": rng.randint(38, 49)}[level]
    yi = rng.sample(YI, 2)
    # Avoid self-contradicting pairs like 宜抽卡 / 忌冲动抽卡.
    conflicts = {"抽卡": "冲动抽卡", "吃火锅": "吃太撑", "喝奶茶": "冲动消费",
                 "打游戏上分": "刷短视频到半夜", "早睡": "熬夜"}
    banned = {conflicts[y] for y in yi if y in conflicts}
    ji = rng.sample([j for j in JI if j not in banned], 2)
    # Sub-indices correlate with the overall score instead of floating free.
    subs = {k: max(5, min(100, score + rng.randint(-15, 15)))
            for k in ("财运", "桃花", "健康", "学业")}
    lucky_num = rng.randint(1, 99)
    lucky_color = rng.choice(COLORS)
    blessing = rng.choice(BLESSINGS)
    if getattr(args, "lang", "zh") == "ja":
        sub_text = " ".join(f"{SUBS_JA[k]}{v}" for k, v in subs.items())
        text = (
            f"🔮 {name}の今日の運勢（{today}）：{level}、運勢指数 {score}（{sub_text}）\n"
            f"やると良いこと：{'、'.join(YI_JA[y] for y in yi)}／避けたいこと：{'、'.join(JI_JA[j] for j in ji)}\n"
            f"ラッキーナンバー {lucky_num}、ラッキーカラー {COLORS_JA[lucky_color]}。{BLESSINGS_JA[blessing]}。\n"
            f"（お遊びなので、気にしすぎないでね）"
        )
    else:
        sub_text = " ".join(f"{k}{v}" for k, v in subs.items())
        text = (
            f"🔮 {name} 的今日运势（{today}）：{level}，运势指数 {score}（{sub_text}）\n"
            f"宜：{'、'.join(yi)}；忌：{'、'.join(ji)}\n"
            f"幸运数字 {lucky_num}，幸运色 {lucky_color}。{blessing}。\n"
            f"（娱乐一下，别当真，日子还是自己过）"
        )
    emit({"ok": True, "text": text, "level": level, "score": score, "subs": subs})


# ---------------------------------------------------------------- eat
DISHES = [
    "麻婆豆腐", "红烧肉", "糖醋排骨", "宫保鸡丁", "鱼香肉丝", "回锅肉", "水煮鱼", "酸菜鱼",
    "麻辣香锅", "干锅花菜", "地三鲜", "锅包肉", "小鸡炖蘑菇", "猪肉炖粉条", "大盘鸡",
    "黄焖鸡米饭", "卤肉饭", "咖喱鸡饭", "番茄牛腩", "土豆炖牛肉", "清蒸鲈鱼", "红烧带鱼",
    "油焖大虾", "蒜蓉粉丝蒸扇贝", "白灼菜心", "蚝油生菜", "手撕包菜", "干煸豆角",
    "番茄炒蛋", "韭菜炒鸡蛋", "青椒肉丝", "木须肉", "京酱肉丝", "蚂蚁上树", "麻婆茄子",
    "红烧茄子", "虎皮青椒", "凉拌黄瓜", "拍黄瓜拌木耳", "口水鸡", "夫妻肺片", "凉皮",
    "肉夹馍", "羊肉泡馍", "兰州拉面", "重庆小面", "担担面", "炸酱面", "热干面", "螺蛳粉",
    "桂林米粉", "过桥米线", "酸辣粉", "炒河粉", "炒米粉", "扬州炒饭", "蛋炒饭", "煲仔饭",
    "石锅拌饭", "寿司拼盘", "拉面", "乌冬面", "咖喱乌冬", "意面", "披萨", "汉堡",
    "炸鸡", "烤串", "火锅", "麻辣烫", "冒菜", "串串香", "烤鱼", "小龙虾", "饺子",
    "馄饨", "包子", "生煎包", "煎饼果子", "鸡蛋灌饼", "手抓饼", "葱油拌面", "阳春面",
    "皮蛋瘦肉粥", "海鲜粥", "小米粥配咸菜", "豆腐脑", "胡辣汤", "酸辣汤", "玉米排骨汤",
    "冬瓜排骨汤", "紫菜蛋花汤", "罗宋汤", "沙拉轻食", "三明治", "牛排", "烤鸡翅",
    "可乐鸡翅", "盐焗鸡", "白切鸡", "烧鸭饭", "叉烧饭", "海南鸡饭", "猪脚饭", "隆江猪脚饭",
]
# 日文展示映射: 内部仍按中文池抽取/记历史, 同人同日抽中项不因语言改变
DISHES_JA = {
    "麻婆豆腐": "麻婆豆腐", "红烧肉": "豚バラ肉の醤油煮込み",
    "糖醋排骨": "スペアリブの甘酢あん", "宫保鸡丁": "宮保鶏丁（鶏肉とピーナッツの唐辛子炒め）",
    "鱼香肉丝": "魚香肉絲（豚肉細切りの四川風炒め）", "回锅肉": "回鍋肉（ホイコーロー）",
    "水煮鱼": "水煮魚（白身魚の激辛煮込み）", "酸菜鱼": "酸菜魚（高菜と白身魚のスープ煮）",
    "麻辣香锅": "麻辣香鍋（具だくさん麻辣炒め鍋）",
    "干锅花菜": "カリフラワーのピリ辛炒め鍋",
    "地三鲜": "地三鮮（じゃがいも・なす・ピーマンの炒め物）",
    "锅包肉": "鍋包肉（豚肉の甘酢揚げ）", "小鸡炖蘑菇": "鶏肉ときのこの煮込み",
    "猪肉炖粉条": "豚肉と春雨の煮込み",
    "大盘鸡": "大盤鶏（鶏肉とじゃがいものピリ辛煮込み）",
    "黄焖鸡米饭": "鶏肉の醤油煮込みご飯", "卤肉饭": "魯肉飯（ルーローハン）",
    "咖喱鸡饭": "チキンカレーご飯", "番茄牛腩": "トマトと牛すじの煮込み",
    "土豆炖牛肉": "じゃがいもと牛肉の煮込み", "清蒸鲈鱼": "スズキの蒸し物",
    "红烧带鱼": "タチウオの醤油煮付け", "油焖大虾": "大エビの甘辛炒め",
    "蒜蓉粉丝蒸扇贝": "ホタテと春雨のニンニク蒸し", "白灼菜心": "菜心の湯引き",
    "蚝油生菜": "レタスのオイスターソース炒め", "手撕包菜": "キャベツの手ちぎり炒め",
    "干煸豆角": "インゲンの干し炒め", "番茄炒蛋": "トマトと卵の炒め物",
    "韭菜炒鸡蛋": "ニラと卵の炒め物", "青椒肉丝": "青椒肉絲（チンジャオロースー）",
    "木须肉": "木須肉（豚肉ときくらげの卵炒め）",
    "京酱肉丝": "京醤肉絲（豚肉細切りの甘味噌炒め）",
    "蚂蚁上树": "蟻上樹（ひき肉と春雨の炒め物）", "麻婆茄子": "麻婆茄子（マーボーナス）",
    "红烧茄子": "なすの醤油煮込み", "虎皮青椒": "ピーマンの丸焼き醤油風味",
    "凉拌黄瓜": "きゅうりの和え物", "拍黄瓜拌木耳": "きゅうりときくらげの和え物",
    "口水鸡": "よだれ鶏", "夫妻肺片": "夫妻肺片（牛もつの四川風和え）",
    "凉皮": "涼皮（リャンピー）", "肉夹馍": "肉夾饃（ロージャーモー）",
    "羊肉泡馍": "羊肉泡饃（羊肉スープとちぎりパン）", "兰州拉面": "蘭州牛肉麺",
    "重庆小面": "重慶小麺（重慶風ピリ辛麺）", "担担面": "担々麺",
    "炸酱面": "ジャージャー麺", "热干面": "熱乾麺（ごまだれ和え麺）",
    "螺蛳粉": "螺螄粉（タニシ出汁の米粉麺）", "桂林米粉": "桂林米粉（桂林風米麺）",
    "过桥米线": "過橋米線（雲南風米麺スープ）", "酸辣粉": "酸辣粉（酸っぱ辛い春雨麺）",
    "炒河粉": "炒河粉（平打ち米麺炒め）", "炒米粉": "ビーフン炒め",
    "扬州炒饭": "揚州チャーハン", "蛋炒饭": "卵チャーハン",
    "煲仔饭": "煲仔飯（土鍋炊き込みご飯）", "石锅拌饭": "石焼ビビンバ",
    "寿司拼盘": "寿司盛り合わせ", "拉面": "ラーメン", "乌冬面": "うどん",
    "咖喱乌冬": "カレーうどん", "意面": "パスタ", "披萨": "ピザ",
    "汉堡": "ハンバーガー", "炸鸡": "フライドチキン", "烤串": "串焼き",
    "火锅": "火鍋", "麻辣烫": "麻辣湯（マーラータン）",
    "冒菜": "冒菜（具だくさん麻辣スープ煮）", "串串香": "串串香（串の麻辣鍋）",
    "烤鱼": "焼き魚", "小龙虾": "ザリガニのピリ辛炒め", "饺子": "餃子",
    "馄饨": "ワンタン", "包子": "肉まん", "生煎包": "焼き小籠包（生煎包）",
    "煎饼果子": "煎餅果子（中華クレープ）", "鸡蛋灌饼": "卵入り中華パンケーキ",
    "手抓饼": "手抓餅（中華ねぎパイ）", "葱油拌面": "葱油拌麺（ねぎ油和え麺）",
    "阳春面": "陽春麺（あっさり醤油麺）", "皮蛋瘦肉粥": "ピータンと豚肉のお粥",
    "海鲜粥": "海鮮粥", "小米粥配咸菜": "粟粥と漬物",
    "豆腐脑": "豆腐脳（豆腐スープ）", "胡辣汤": "胡辣湯（とろみピリ辛スープ）",
    "酸辣汤": "酸辣湯（サンラータン）",
    "玉米排骨汤": "とうもろこしとスペアリブのスープ",
    "冬瓜排骨汤": "冬瓜とスペアリブのスープ", "紫菜蛋花汤": "海苔と卵のスープ",
    "罗宋汤": "ボルシチ", "沙拉轻食": "軽めのサラダプレート",
    "三明治": "サンドイッチ", "牛排": "ステーキ", "烤鸡翅": "焼き手羽先",
    "可乐鸡翅": "コーラ手羽先煮", "盐焗鸡": "塩焼き鶏（塩焗鶏）",
    "白切鸡": "白切鶏（蒸し鶏のねぎ生姜だれ）", "烧鸭饭": "焼き鴨ご飯",
    "叉烧饭": "チャーシューご飯", "海南鸡饭": "海南鶏飯（シンガポールチキンライス）",
    "猪脚饭": "豚足ご飯", "隆江猪脚饭": "隆江豚足ご飯",
}
assert set(DISHES_JA) == set(DISHES) and len(DISHES_JA) == len(DISHES)


def cmd_eat(args):
    name = args.name.strip()
    if not name:
        emit({"ok": False, "error": "--name 不能为空"})
    if len(name) > 30:
        emit({"ok": False, "error": "--name 太长了（≤30字）"})
    import fcntl as _fcntl
    state_f = os.path.join(BASE_DIR, "data", "eat_state.json")
    ident = args.seed_id or name
    lock = open(state_f + ".lock", "a+"); _fcntl.flock(lock, _fcntl.LOCK_EX)
    try:
        hist = json.load(open(state_f, encoding="utf-8"))
    except Exception:
        hist = {}
    rec = hist.get(ident, {})
    if rec.get("date") != datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d"):
        rec = {"date": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d"),
               "rerolls": 0, "today": []}
    if args.reroll:
        rec["rerolls"] = rec.get("rerolls", 0) + 1
    rng, today = daily_rng("eat", name, args.seed_id)
    for _ in range(rec.get("rerolls", 0)):
        rng.random()  # advance stream per reroll, deterministic per day
    exclude = set(rec.get("history", [])[-7:]) | set(rec.get("today", []))
    pool = [d for d in DISHES if d not in exclude] or DISHES
    picks = rng.sample(pool, 3)
    rec["today"] = list(dict.fromkeys(rec.get("today", []) + picks))
    rec["history"] = (rec.get("history", []) + [picks[0]])[-14:]
    hist[ident] = rec
    tmp = f"{state_f}.tmp.{os.getpid()}"
    json.dump(hist, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.chmod(tmp, 0o600); os.replace(tmp, state_f)
    if getattr(args, "lang", "zh") == "ja":
        shown = [DISHES_JA[p] for p in picks]
        text = (
            f"🍚 {name}の今日のごはん（{today}）：おすすめは【{shown[0]}】、"
            f"候補は {shown[1]} / {shown[2]}。気に入らなければ /何食べる 変えて で引き直せます（最近食べたものは避けます）。"
        )
        emit({"ok": True, "text": text, "main": shown[0], "alternatives": shown[1:]})
    text = (
        f"🍚 {name} 今天吃什么（{today}）：主推【{picks[0]}】，"
        f"备选 {picks[1]} / {picks[2]}。不满意发 /吃什么 换一个（避开最近吃过的）。"
    )
    emit({"ok": True, "text": text, "main": picks[0], "alternatives": picks[1:]})


# ---------------------------------------------------------------- quote
def cmd_quote(args):
    text_in = args.text.strip()
    author = (args.author or "佚名").strip() or "佚名"
    if not text_in:
        emit({"ok": False, "error": "--text 不能为空"})
    if len(text_in) > 200:
        emit({"ok": False, "error": f"--text 太长了（{len(text_in)}字，上限200字）"})
    if len(author) > 30:
        emit({"ok": False, "error": "--author 太长了（≤30字）"})

    from PIL import Image, ImageDraw, ImageFont

    W, H = 1200, 675
    img = Image.new("RGB", (W, H), (18, 20, 32))
    d = ImageDraw.Draw(img, "RGBA")
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(18 + 22 * t), int(20 + 16 * t), int(32 + 30 * t)))
    d.ellipse([-220, -260, 420, 380], fill=(255, 190, 90, 36))
    d.ellipse([W - 460, H - 340, W + 200, H + 300], fill=(110, 140, 255, 36))
    d.rounded_rectangle([70, 60, W - 70, H - 60], radius=36,
                        fill=(255, 255, 255, 22), outline=(255, 255, 255, 70), width=2)

    font_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    bold_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
    if not os.path.exists(font_path):
        font_path = bold_path = "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"

    def font(size, bold=False):
        return ImageFont.truetype(bold_path if bold else font_path, size)

    d.text((120, 92), "“", font=font(110, bold=True), fill=(255, 205, 110, 220))

    box_w = W - 300
    box_y, box_h = 205, H - 205 - 150

    def wrap(fnt):
        lines, cur = [], ""
        for ch in text_in:
            if ch == "\n":
                lines.append(cur)
                cur = ""
            elif d.textlength(cur + ch, font=fnt) > box_w and cur:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
        return lines

    chosen = None
    for size in range(58, 23, -2):
        fnt = font(size, bold=True)
        lines = wrap(fnt)
        line_h = int(size * 1.45)
        if len(lines) * line_h <= box_h:
            chosen = (fnt, lines, line_h)
            break
    if chosen is None:
        fnt = font(24, bold=True)
        chosen = (fnt, wrap(fnt), int(24 * 1.45))
    fnt, lines, line_h = chosen
    total_h = len(lines) * line_h
    y = box_y + max(0, (box_h - total_h) // 2)
    for line in lines:
        w = d.textlength(line, font=fnt)
        d.text(((W - w) / 2, y), line, font=fnt, fill=(245, 246, 250))
        y += line_h

    author_text = f"—— {author}"
    af = font(34)
    aw = d.textlength(author_text, font=af)
    d.text((W - 130 - aw, H - 128), author_text, font=af, fill=(200, 205, 220))

    out_dir = os.path.join(BASE_DIR, "data", "fun")
    os.makedirs(out_dir, exist_ok=True)
    digest = hashlib.sha256(f"{text_in}|{author}".encode("utf-8")).hexdigest()[:12]
    out_path = os.path.join(out_dir, f"quote-{digest}.png")
    img.save(out_path)
    emit({"ok": True, "text": f"名言卡片已生成：「{text_in}」—— {author}",
          "image_path": out_path})


def main():
    parser = JsonArgumentParser(description="娱乐小功能")
    sub = parser.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fortune", help="每日运势")
    f.add_argument("--name", required=True)
    f.add_argument("--seed-id", default=None)
    f.add_argument("--lang", default="zh", choices=["zh", "ja"])
    f.set_defaults(func=cmd_fortune)

    e = sub.add_parser("eat", help="今天吃什么")
    e.add_argument("--name", required=True)
    e.add_argument("--seed-id", default=None)
    e.add_argument("--reroll", action="store_true")
    e.add_argument("--lang", default="zh", choices=["zh", "ja"])
    e.set_defaults(func=cmd_eat)

    q = sub.add_parser("quote", help="名言卡片")
    q.add_argument("--text", required=True)
    q.add_argument("--author", default="佚名")
    q.set_defaults(func=cmd_quote)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
