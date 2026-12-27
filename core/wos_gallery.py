#!/usr/bin/env python3
"""寒霜启示录/无尽冬日角色图库: 本地秒回, 形式同 gallery.py(原神)。
只带索引逻辑，不带图库数据：data/gallery_wos/index.json
（characters: 角色名->[相对路径]，hashes: ->{path,author,...}）
自备/同步生成；按角色名随机、随机池跨角色，同人附署名，
结果只回调用方所在群、不串群。目录可由 WOS_GALLERY_DIR /
WOS_GALLERY_INDEX_PATH 覆盖（自测指临时目录）。
用法: wos_gallery.py pick <角色名|寒霜美图> [--lang ja]
随机池=角色图+同人合集+官方海报, 不含_活动/_行军皮肤等小图标分类。
同人图有作者署名记录的, 文案附作者名。
"""
import json, os, random, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
GALLERY = os.environ.get("WOS_GALLERY_DIR") or os.path.join(ROOT, "data", "gallery_wos")
INDEX_F = os.environ.get("WOS_GALLERY_INDEX_PATH") or os.path.join(GALLERY, "index.json")
POOL_WORDS = ("寒霜美图", "无尽美图", "寒霜图片", "无尽图片", "ホワサバ画像", "wosimage", "")
# 随机池排除: 活动横幅/行军皮肤小图标/未分类
POOL_EXCLUDE = ("_活动", "_行军皮肤", "_未分类", "_领主形象",
                "_城皮", "_头像框", "_铭牌", "_名片", "_传送皮")
# 别名: 俗称/英文/日文 -> 图库中文名
ALIASES = {
    "熊妹": "娜塔莉娅", "火男": "弗林特", "老吴": "无名", "熊坑妹": "娜塔莉娅",
    "molly": "茉莉", "gina": "吉娜", "natalia": "娜塔莉娅", "jeronimo": "赫罗尼莫",
    "zinman": "津曼", "mia": "米娅", "reina": "玲奈", "gwen": "格温",
    "flint": "弗林特", "alonso": "阿隆索", "philly": "菲兰德", "jessie": "杰西",
    "sergey": "谢尔盖", "bahiti": "巴希提", "patrick": "帕特里克", "charlie": "查理",
    "cloris": "克劳瑞斯", "eugene": "尤金", "smith": "史密斯", "jasser": "杰塞尔",
    "seo-yoon": "书允", "seoyoon": "书允", "ling xue": "凌霜", "lingxue": "凌霜",
    "lynn": "琳恩", "norah": "诺拉", "greg": "格雷格", "logan": "罗根",
    "magnus": "马格努斯", "gordon": "哥顿", "hendrik": "亨德里克", "sonya": "索妮娅",
    "walis bokan": "卢姆波根", "wu ming": "无名",
    # 日文名核对: altema.jp/whiteoutsurvival/charalist + 实机截图
    "ジャスミン": "茉莉", "モリー": "茉莉", "ジーナ": "吉娜", "ナタリア": "娜塔莉娅",
    "ジンマン": "津曼", "ジェロニモ": "赫罗尼莫", "ミア": "米娅", "レイナ": "玲奈",
    "グエン": "格温", "グウェン": "格温", "フリント": "弗林特", "アロンゾ": "阿隆索",
    "ジェシー": "杰西", "セルゲイ": "谢尔盖", "ソユン": "书允", "ジャセル": "杰塞尔",
    "リンセツ": "凌霜", "リンソウ": "凌霜", "リンシュエ": "凌霜", "バシティ": "巴希提",
    "パトリック": "帕特里克", "チャーリー": "查理", "クラリス": "克劳瑞斯",
    "スミス": "史密斯", "ユージーン": "尤金", "ルム": "卢姆波根", "ルム・ボーガン": "卢姆波根",
    "ローガン": "罗根", "グレッグ": "格雷格", "ノラ": "诺拉", "フレンダー": "菲兰德",
    "無名": "无名", "レネ": "芮妮", "ウェイン": "韦恩", "ゴードン": "哥顿",
    "エディス": "艾迪丝", "ブラッドリー": "布拉德利", "ガト": "加托", "ソニヤ": "索妮娅",
    "ヘンドリック": "亨德里克", "シュラ": "修拉", "フレッド": "弗雷德",
    "マグヌス": "马格努斯", "グレゴリー": "格里高利", "ブランシュ": "布兰琪",
    "フレイヤ": "芙蕾雅", "エリオノーラ": "埃莱奥诺拉", "ロイド": "劳埃德",
    "ルーファス": "鲁弗斯", "ヘルヴィル": "赫尔薇尔", "カロール": "加罗尔",
    "ライジーア": "丽姬娅", "ギーゼラ": "吉赛拉", "フローラ": "弗洛拉",
    "ウルカヌス": "弗尔卡努斯", "エリーフ": "艾丽芙", "ドミニク": "多米尼克",
    "カーラ": "卡拉", "エステラ": "艾丝黛拉", "ハンク": "汉克", "ヴィヴィカ": "维薇卡",
    "アシュリン": "艾诗琳", "ウルタール": "乌尔撒", "シガー": "西格尔",
    "エイダン": "艾丹", "ベルサ": "贝尔莎", "エリノ": "埃莉诺",
    "ヘクトー": "赫克托", "アクモス": "阿赫摩斯", "リン": "琳恩",
}


def load_index():
    try:
        return json.load(open(INDEX_F, encoding="utf-8"))
    except Exception:
        return {"hashes": {}, "characters": {}}


def resolve(name, chars):
    name = (name or "").strip()
    if name in POOL_WORDS:
        return None  # 随机池
    if name in chars:
        return name
    low = name.lower()
    if low in ALIASES and ALIASES[low] in chars:
        return ALIASES[low]
    if name in ALIASES and ALIASES[name] in chars:
        return ALIASES[name]
    # 模糊: 角色名包含/被包含(不匹配下划线分类)
    cands = [c for c in chars if not c.startswith("_") and (name in c or c in name)]
    if len(cands) == 1:
        return cands[0]
    if cands:
        return sorted(cands, key=len)[0]
    return ""


def pick(name, lang="zh"):
    idx = load_index()
    chars = idx.get("characters", {})
    by_path = {}
    for v in idx.get("hashes", {}).values():
        if v.get("path"):
            by_path[v["path"]] = v
    char = resolve(name, chars)
    if char == "":
        if lang == "ja":
            return {"ok": False, "char": name,
                    "error": f"調べましたが、「{name}」の画像は見つかりませんでした。例: /画像 ジャスミン"}
        return {"ok": False, "char": name,
                "error": f"查过了，寒霜图库里没找到「{name}」的图，换个英雄名试试，比如 /图片 茉莉"}
    # 俗称目录与正名目录合并池(熊妹=娜塔莉娅)
    MERGE = {"娜塔莉娅": ["熊妹"], "熊妹": ["娜塔莉娅"]}
    if char in MERGE:
        paths = list(chars[char])
        for extra in MERGE[char]:
            paths += chars.get(extra, [])
        rel = random.choice(paths)
        p = os.path.join(GALLERY, rel)
        meta = by_path.get(rel, {})
        author = meta.get("author")
        text = (f"{char}の画像です" if lang == "ja" else f"{char}图片来啦")
        if author:
            text += f"（作者: {author}）" if lang == "ja" else f"（作者：{author}）"
        return {"ok": True, "char": char, "image_path": p, "text": text,
                "author": author or ""}
    if char is None:  # 随机池
        # 同一张图可同时标多个角色+保留合集目录, 随机池按路径去重防多人图权重膨胀;
        # 优先用角色名作标签, 合集标签只作兜底
        pool_map = {}
        for c, paths in chars.items():
            if c in POOL_EXCLUDE:
                continue
            for p in paths:
                if p not in pool_map or pool_map[p].startswith("_"):
                    pool_map[p] = c
        pool = [(c, p) for p, c in pool_map.items()]
        if not pool:
            return {"ok": False, "error": "寒霜图库还是空的。"}
        char, rel = random.choice(pool)
    else:
        rel = random.choice(chars[char])
    p = os.path.join(GALLERY, rel)
    if not os.path.exists(p):
        return {"ok": False, "error": "图库索引对不上文件，找主人处理。"}
    meta = by_path.get(rel, {})
    author = meta.get("author")
    label = char.lstrip("_")
    if label.startswith("同人合集"):
        label = "同人图" if lang != "ja" else "ファンアート"
    if lang == "ja":
        text = f"{label}の画像です"
        if author:
            text += f"（作者: {author}）"
    else:
        text = f"{label}图片来啦"
        if author:
            text += f"（作者：{author}）"
    return {"ok": True, "char": char, "image_path": p, "text": text,
            "author": author or ""}


if __name__ == "__main__":
    args = sys.argv[1:]
    lang = "ja" if "--lang" in args and args[args.index("--lang") + 1] == "ja" else "zh"
    args = [a for a in args if a not in ("--lang", "ja", "zh")]
    if args and args[0] == "pick":
        print(json.dumps(pick(" ".join(args[1:]), lang), ensure_ascii=False))
    elif args and args[0] == "stats":
        idx = load_index()
        print(json.dumps({"chars": len(idx.get("characters", {})),
                          "images": len({p for v in idx.get("characters", {}).values() for p in v})},
                         ensure_ascii=False))
    else:
        print(json.dumps({"ok": False, "error": "usage: wos_gallery.py pick <角色>|stats"},
                         ensure_ascii=False))
