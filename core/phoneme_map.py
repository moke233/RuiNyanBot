#!/usr/bin/env python3
"""跨音源语种歌词映射 (2026-12-22 项目口径: 多语种相互映射, 中日优先)。

用途: 用 A 语种音源唱 B 语种歌词时, 把歌词逐音节映射成目标音源
能发音的近音写法, 生成带歌词 MIDI/USTX 工程 (VOCALOID/UTAU 可用):
  zh->ja  中文拼音 -> 日语假名近音 (日语音源唱中文)
  ja->zh  日语假名 -> 中文拼音近音 (中文音源唱日文)
  en->zh/ja 英文音素映射框架预留 (简单规则, 非词典级)

口音限制 (如实): 近音不是原音。中文 zh/ch/sh/r、ü、-ng 韵尾、
声调在日语里没有对应, 只能取最接近的假名; 日语长音/促音/拨音
在中文里也只能近似。多音字先查常用多音词词典 (长词优先匹配, 本地规则), 词典外
取本地字表首读, 生僻组合仍可能读错。
音节数严格对齐: 一个输入音节 -> 一个输出音节 (假名可 1-2 字,
如 かん/きゃ/あい, 仍占一个音符)。

字表 data/phoneme/char_pinyin.json: 44440 字无声调拼音 (本地数据,
秒回不联网; 获取/生成方式见 core/music.md)。
"""
import json, os, re

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
_PY = None


# 无声调字表丢 ü 点 (绿=lu 与 路同形), 常见 ü 字人工覆盖
_PY_OVERRIDE = {"绿": "lv", "女": "nv", "律": "lv", "旅": "lv",
                "虑": "lv", "屡": "lv", "缕": "lv", "驴": "lv",
                "略": "lve", "虐": "nve", "疟": "nve"}


def char_pinyin(ch):
    global _PY
    if _PY is None:
        try:
            with open(os.path.join(DATA, "phoneme", "char_pinyin.json"),
                      encoding="utf-8") as f:
                _PY = json.load(f)
        except Exception:
            _PY = {}
    return _PY_OVERRIDE.get(ch) or _PY.get(ch)



# ---------- 常用多音词词典 (2026-12-22 项目口径) ----------
# 歌词里常见的多音字词组: 长词优先匹配 (银行行长>银行/行长),
# 命中按词给每字拼音, 没命中才退单字首读。无声调拼音, 音节数
# 与字数严格对齐。只收本地规则表, 秒回不联网。
WORD_PINYIN = {
    # 行 hang/xing
    "银行行长": ["yin", "hang", "hang", "zhang"],
    "银行": ["yin", "hang"], "行长": ["hang", "zhang"],
    "行走": ["xing", "zou"], "行业": ["hang", "ye"],
    "行人": ["xing", "ren"], "行李": ["xing", "li"],
    "旅行": ["lv", "xing"],
    # 长 chang/zhang
    "长大": ["zhang", "da"], "长短": ["chang", "duan"],
    "长城": ["chang", "cheng"], "校长": ["xiao", "zhang"],
    "长江": ["chang", "jiang"], "长久": ["chang", "jiu"],
    "成长": ["cheng", "zhang"], "家长": ["jia", "zhang"],
    "班长": ["ban", "zhang"], "长发": ["chang", "fa"],
    # 乐 le/yue
    "音乐家": ["yin", "yue", "jia"], "音乐": ["yin", "yue"],
    "快乐": ["kuai", "le"], "乐器": ["yue", "qi"],
    "乐队": ["yue", "dui"], "欢乐": ["huan", "le"],
    "乐趣": ["le", "qu"],
    # 重 zhong/chong
    "重庆": ["chong", "qing"], "重要": ["zhong", "yao"],
    "重复": ["chong", "fu"], "重量": ["zhong", "liang"],
    "重新": ["chong", "xin"], "重逢": ["chong", "feng"],
    "沉重": ["chen", "zhong"], "尊重": ["zun", "zhong"],
    # 还 hai/huan
    "还有": ["hai", "you"], "还是": ["hai", "shi"],
    "还款": ["huan", "kuan"], "还给": ["huan", "gei"],
    "归还": ["gui", "huan"], "还原": ["huan", "yuan"],
    # 觉 jiao/jue
    "睡觉": ["shui", "jiao"], "觉得": ["jue", "de"],
    "觉悟": ["jue", "wu"],
    # 参 can/cen/shen
    "参加": ["can", "jia"], "参差": ["cen", "ci"],
    "人参": ["ren", "shen"], "参观": ["can", "guan"],
    # 的 de/di
    "目的": ["mu", "di"], "的确": ["di", "que"],
    # 了 le/liao
    "了不起": ["liao", "bu", "qi"], "了解": ["liao", "jie"],
    "好了": ["hao", "le"], "明了": ["ming", "liao"],
    # 便 bian/pian
    "方便面": ["fang", "bian", "mian"], "方便": ["fang", "bian"],
    "便宜": ["pian", "yi"],
    # 调 tiao/diao
    "空调": ["kong", "tiao"], "调动": ["diao", "dong"],
    "调皮": ["tiao", "pi"], "声调": ["sheng", "diao"],
    "调查": ["diao", "cha"],
    # 都 dou/du
    "首都": ["shou", "du"], "都是": ["dou", "shi"],
    "都市": ["du", "shi"],
    # 得 de/dei
    "得到": ["de", "dao"], "得意": ["de", "yi"],
    "记得": ["ji", "de"], "值得": ["zhi", "de"],
    # 发 fa
    "出发": ["chu", "fa"], "头发": ["tou", "fa"],
    "发现": ["fa", "xian"], "发展": ["fa", "zhan"],
    # 干 gan
    "干净": ["gan", "jing"], "干活": ["gan", "huo"],
    "干部": ["gan", "bu"], "干杯": ["gan", "bei"],
    # 识 shi
    "知识": ["zhi", "shi"], "认识": ["ren", "shi"],
    "识别": ["shi", "bie"], "识字": ["shi", "zi"],
    # 量 liang
    "质量": ["zhi", "liang"], "测量": ["ce", "liang"],
    "数量": ["shu", "liang"], "力量": ["li", "liang"],
    # 舍 she
    "舍不得": ["she", "bu", "de"], "宿舍": ["su", "she"],
    "舍得": ["she", "de"],
    # 其他常见歌词多音/易错词
    "角色": ["jue", "se"], "角落": ["jiao", "luo"],
    "差不多": ["cha", "bu", "duo"], "差别": ["cha", "bie"],
    "出差": ["chu", "chai"], "多少": ["duo", "shao"],
    "少年": ["shao", "nian"], "少女": ["shao", "nv"],
    "少数": ["shao", "shu"], "漂亮": ["piao", "liang"],
    "漂泊": ["piao", "bo"], "漂流": ["piao", "liu"],
    "没关系": ["mei", "guan", "xi"], "关系": ["guan", "xi"],
}
_WORD_MAXLEN = max(len(w) for w in WORD_PINYIN)


def text_pinyin(text):
    """逐字拼音表: 多音词长词优先匹配, 其余单字首读兜底。
    返回与 text 等长的列表 (查不到为 None)。"""
    text = text or ""
    out = [None] * len(text)
    i = 0
    while i < len(text):
        hit = None
        for ln in range(min(_WORD_MAXLEN, len(text) - i), 1, -1):
            w = text[i:i + ln]
            if w in WORD_PINYIN:
                hit = w
                break
        if hit:
            for j, py in enumerate(WORD_PINYIN[hit]):
                out[i + j] = py
            i += len(hit)
        else:
            out[i] = char_pinyin(text[i])
            i += 1
    return out

# ---------- 罗马字 -> 假名 ----------
_KANA = {
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "sa": "さ", "shi": "し", "su": "す", "se": "せ", "so": "そ",
    "za": "ざ", "ji": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "ta": "た", "chi": "ち", "tsu": "つ", "te": "て", "to": "と",
    "da": "だ", "di": "ぢ", "du": "づ", "de": "で", "do": "ど",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "fu": "ふ", "he": "へ", "ho": "ほ",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wi": "ゐ", "we": "ゑ", "wo": "を", "n": "ん",
    "kya": "きゃ", "kyu": "きゅ", "kyo": "きょ",
    "gya": "ぎゃ", "gyu": "ぎゅ", "gyo": "ぎょ",
    "sha": "しゃ", "shu": "しゅ", "sho": "しょ",
    "ja": "じゃ", "ju": "じゅ", "jo": "じょ",
    "cha": "ちゃ", "chu": "ちゅ", "cho": "ちょ",
    "nya": "にゃ", "nyu": "にゅ", "nyo": "にょ",
    "hya": "ひゃ", "hyu": "ひゅ", "hyo": "ひょ",
    "bya": "びゃ", "byu": "びゅ", "byo": "びょ",
    "pya": "ぴゃ", "pyu": "ぴゅ", "pyo": "ぴょ",
    "mya": "みゃ", "myu": "みゅ", "myo": "みょ",
    "rya": "りゃ", "ryu": "りゅ", "ryo": "りょ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "ye": "いぇ", "wu": "う",
    "je": "じぇ", "che": "ちぇ", "she": "しぇ",
    "tsa": "つぁ", "tse": "つぇ", "tso": "つぉ",
}


def romaji_to_kana(romaji):
    s, out = (romaji or "").lower(), ""
    while s:
        for ln in (3, 2, 1):
            if s[:ln] in _KANA:
                out += _KANA[s[:ln]]
                s = s[ln:]
                break
        else:
            s = s[1:]  # 认不出的字母跳过, 不让整首崩
    return out or "あ"


# ---------- 中文拼音音节 -> 罗马字近音 ----------
# 声母: zh/ch/sh/r/ü 系取日语最近行; l->r, x->sh, q->ch, j->j
_ZH_INITIAL = {
    "zh": "j", "ch": "ch", "sh": "sh", "r": "r",
    "b": "b", "p": "p", "m": "m", "f": "f", "d": "d", "t": "t",
    "n": "n", "l": "r", "g": "g", "k": "k", "h": "h",
    "j": "j", "q": "ch", "x": "sh", "z": "z", "c": "ts", "s": "s",
    "y": "y", "w": "w", "": "",
}
# 韵母: 双元音保留两拍感 (あい/あお), -ng 韵尾并入 ん, ü->yu
_ZH_FINAL = {
    "a": "a", "o": "o", "e": "a", "i": "i", "u": "u", "v": "yu",
    "ai": "ai", "ei": "ei", "ao": "ao", "ou": "ou",
    "an": "an", "en": "en", "ang": "an", "eng": "en", "ong": "on",
    "ia": "ya", "ie": "ye", "iao": "yao", "iu": "yu", "iou": "yu",
    "ian": "yen", "in": "in", "iang": "yan", "ing": "in", "iong": "yon",
    "ua": "wa", "uai": "wai", "ui": "i", "uei": "i",
    "uan": "wan", "un": "un", "uen": "un", "uang": "wan",
    "ve": "yue", "ue": "yue", "van": "yen", "vn": "in", "er": "a",
}
# 特殊音节: 舌尖元音/ü 系整体处理
_ZH_SPECIAL = {
    "zhi": "ji", "chi": "chi", "shi": "shi", "ri": "ri",
    "zi": "zu", "ci": "tsu", "si": "su",
    "ju": "ju", "qu": "chu", "xu": "shu", "yu": "yu",
    "jue": "jue", "que": "chue", "xue": "shue", "yue": "yue",
    "jun": "jun", "qun": "chun", "xun": "shun", "yun": "yun",
    "juan": "jen", "quan": "chen", "xuan": "shen", "yuan": "yen",
    "nv": "nyu", "lv": "ryu", "nve": "nyue", "lve": "ryue",
    "yi": "i", "wu": "u", "ye": "ye", "yao": "yao", "you": "yu",
    "yan": "yen", "yin": "in", "yang": "yan", "ying": "in",
    "yong": "yon", "wa": "wa", "wo": "wo", "wai": "wai", "wei": "wi",
    "wan": "wan", "wen": "un", "wang": "wan", "weng": "on",
    "ya": "ya", "yo": "yo",
}
_INITIALS = sorted((k for k in _ZH_INITIAL if k), key=len, reverse=True)


def pinyin_to_romaji(py):
    py = (py or "").lower().replace("ü", "v").replace("u:", "v")
    if py in _ZH_SPECIAL:
        return _ZH_SPECIAL[py]
    for ini in _INITIALS:
        if py.startswith(ini) and py[len(ini):] in _ZH_FINAL:
            onset, final = _ZH_INITIAL[ini], _ZH_FINAL[py[len(ini):]]
            # j/q/x + i 系: ji/chi/shi 行拗音化 (jia->ja, xiao->shao)
            if onset in ("j", "ch", "sh") and final.startswith("y"):
                final = final[1:]
                if final.startswith("e"):
                    final = "e"
                return onset + final
            if onset in ("j", "ch", "sh") and final == "i":
                return {"j": "ji", "ch": "chi", "sh": "shi"}[onset]
            # n/l + v: nyu/ryu
            if final == "yu" and onset in ("n", "r"):
                return onset + "yu"
            return onset + final
    return _ZH_FINAL.get(py, py)


def zh_char_to_kana(ch):
    """单汉字 -> 假名近音; 查不到返回 None。"""
    py = char_pinyin(ch)
    if not py:
        return None
    return romaji_to_kana(pinyin_to_romaji(py))


# ---------- 假名 -> 罗马字 -> 中文拼音近音 ----------
_KANA_ROMAJI = {v: k for k, v in _KANA.items()}
_KANA_ROMAJI.update({"ゔ": "vu", "ー": "-", "っ": "tsu_small",
                     "ッ": "tsu_small"})
# 片假名转平假名
def _to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c
                   for c in s)


def kana_to_romaji(token):
    s = _to_hiragana(token or "")
    out = []
    i = 0
    while i < len(s):
        if s[i:i + 2] in _KANA_ROMAJI:
            out.append(_KANA_ROMAJI[s[i:i + 2]])
            i += 2
        elif s[i] in _KANA_ROMAJI:
            out.append(_KANA_ROMAJI[s[i]])
            i += 1
        else:
            i += 1
    return out  # 每元素一个假名音节的罗马字


# 罗马字音节 -> 拼音近音 (中文音源能唱的写法)
_ROMAJI_PINYIN = {
    "a": "a", "i": "yi", "u": "wu", "e": "e", "o": "o",
    "ka": "ka", "ki": "ki", "ku": "ku", "ke": "ke", "ko": "kou",
    "ga": "ga", "gi": "gi", "gu": "gu", "ge": "ge", "go": "gou",
    "sa": "sa", "shi": "xi", "su": "su", "se": "se", "so": "sou",
    "za": "za", "ji": "ji", "zu": "zi", "ze": "ze", "zo": "zou",
    "ta": "ta", "chi": "qi", "tsu": "ci", "te": "te", "to": "tou",
    "da": "da", "di": "ji", "du": "zi", "de": "de", "do": "dou",
    "na": "na", "ni": "ni", "nu": "nu", "ne": "ne", "no": "nuo",
    "ha": "ha", "hi": "xi", "fu": "fu", "he": "he", "ho": "hou",
    "ba": "ba", "bi": "bi", "bu": "bu", "be": "be", "bo": "bo",
    "pa": "pa", "pi": "pi", "pu": "pu", "pe": "pe", "po": "po",
    "ma": "ma", "mi": "mi", "mu": "mu", "me": "me", "mo": "mo",
    "ya": "ya", "yu": "yu", "yo": "you",
    "ra": "la", "ri": "li", "ru": "lu", "re": "le", "ro": "luo",
    "wa": "wa", "wi": "wei", "we": "wei", "wo": "wo", "n": "en",
    "kya": "kia", "kyu": "kiu", "kyo": "kiou",
    "gya": "gia", "gyu": "giu", "gyo": "giou",
    "sha": "xia", "shu": "xiu", "sho": "xiou",
    "ja": "jia", "ju": "jiu", "jo": "jiou",
    "cha": "qia", "chu": "qiu", "cho": "qiou",
    "nya": "nia", "nyu": "niu", "nyo": "niou",
    "hya": "xia", "hyu": "xiu", "hyo": "xiou",
    "bya": "bia", "byu": "biu", "byo": "biou",
    "pya": "pia", "pyu": "piu", "pyo": "piou",
    "mya": "mia", "myu": "miu", "myo": "miou",
    "rya": "lia", "ryu": "liu", "ryo": "liou",
    "fa": "fa", "fi": "fi", "fe": "fei", "fo": "fou",
    "va": "wa", "vi": "wei", "vu": "wu", "ve": "wei", "vo": "wo",
    "ye": "ye", "wu": "wu", "tsu_small": "ci", "-": "a",
}


def kana_token_to_pinyin(token):
    """一个假名音节 token (きょ/か/ん) -> 拼音近音。"""
    parts = kana_to_romaji(token)
    if not parts:
        return "a"
    # 长音 ー 并入前一音节不另占音符时 token 内处理; 这里取拼接近音
    return "".join(_ROMAJI_PINYIN.get(p, "a") for p in parts
                   if p != "-") or "a"


# ---------- 英文框架 (预留, 简单规则非词典级) ----------
# ARPAbet 音素 -> 中/日近音; 无词典时按字母组合粗拆, 只作框架。
EN_PHONEME_MAP = {
    "AA": ("a", "あ"), "AE": ("a", "あ"), "AH": ("a", "あ"),
    "AO": ("ao", "お"), "AW": ("ao", "あう"), "AY": ("ai", "あい"),
    "EH": ("e", "え"), "ER": ("er", "あ"), "EY": ("ei", "えい"),
    "IH": ("yi", "い"), "IY": ("yi", "い"), "OW": ("ou", "おう"),
    "OY": ("ao yi", "おい"), "UH": ("wu", "う"), "UW": ("wu", "う"),
    "B": ("b", "b"), "CH": ("q", "ch"), "D": ("d", "d"),
    "DH": ("z", "z"), "F": ("f", "f"), "G": ("g", "g"),
    "HH": ("h", "h"), "JH": ("j", "j"), "K": ("k", "k"),
    "L": ("l", "r"), "M": ("m", "m"), "N": ("n", "n"),
    "NG": ("ng", "ん"), "P": ("p", "p"), "R": ("r", "r"),
    "S": ("s", "s"), "SH": ("x", "sh"), "T": ("t", "t"),
    "TH": ("s", "s"), "V": ("w", "v"), "W": ("w", "w"),
    "Y": ("y", "y"), "Z": ("z", "z"), "ZH": ("r", "j"),
}


def en_word_map(word, target):
    """英文单词粗映射 (框架): 元音组拆音节, 返回近音串。"""
    w = re.sub(r"[^a-z]", "", (word or "").lower())
    if not w:
        return "a" if target == "zh" else "あ"
    # 粗拆: 子音+元音组
    sylls = re.findall(r"[^aeiouy]*[aeiouy]+(?:[^aeiouy](?![aeiouy]))?",
                       w) or [w]
    out = []
    for s in sylls:
        if target == "ja":
            out.append(romaji_to_kana(
                s.replace("l", "r").replace("v", "b")
                 .replace("th", "s").replace("x", "kusu")))
        else:
            out.append(s.replace("th", "s").replace("v", "w"))
    return "".join(out)


# ---------- 音节级映射 (对齐保证) ----------
def map_token(token, src, dst):
    """单音节 token 映射; 休止/英文/未知原样或兜底, 不丢音节。"""
    if token in ("R", "-", ""):
        return token
    if src == dst:
        return token
    if src == "zh" and dst == "ja":
        if re.fullmatch(r"[A-Za-z']+", token):
            return en_word_map(token, "ja")
        return zh_char_to_kana(token) or "あ"
    if src == "ja" and dst == "zh":
        if re.fullmatch(r"[A-Za-z']+", token):
            return en_word_map(token, "zh")
        if re.search(r"[\u3040-\u30ff]", token):
            return kana_token_to_pinyin(token)
        return char_pinyin(token) or token
    if src == "en" and dst in ("zh", "ja"):
        return en_word_map(token, dst)
    if src == "zh" and dst == "en":
        py = char_pinyin(token)
        return py or token
    if src == "ja" and dst == "en":
        return "".join(kana_to_romaji(token)) or token
    return token


def map_notes(notes, src, dst):
    """notes=[[歌词,音高,时值],...] 逐音节映射, 数量/音高/时值不变。
    zh 源先把连续单汉字 token 拼回词串做多音词长词优先匹配
    (银行/长城/音乐/重庆等读对), 再逐音节映射; 休止/英文断串。"""
    if src == "zh" and dst in ("ja", "en"):
        out = [None] * len(notes)
        i = 0
        while i < len(notes):
            tok = notes[i][0]
            if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
                j = i
                while j < len(notes) and len(notes[j][0]) == 1 \
                        and "\u4e00" <= notes[j][0] <= "\u9fff":
                    j += 1
                pys = text_pinyin("".join(n[0] for n in notes[i:j]))
                for k in range(i, j):
                    py = pys[k - i]
                    if dst == "ja":
                        mapped = romaji_to_kana(pinyin_to_romaji(py)) \
                            if py else "あ"
                    else:
                        mapped = py or notes[k][0]
                    out[k] = [mapped, notes[k][1], notes[k][2]]
                i = j
            else:
                out[i] = [map_token(tok, src, dst),
                          notes[i][1], notes[i][2]]
                i += 1
        return out
    return [[map_token(n[0], src, dst), n[1], n[2]] for n in notes]


def coverage(lyrics, src, dst):
    """映射覆盖率: 能查到读音的音节占比 (zh->ja 查字表)。"""
    toks = [t for t in re.findall(r"[A-Za-z]+|.", lyrics or "")
            if t.strip() and t not in "，。！？、；：,.!?;:"]
    if not toks:
        return 0.0, 0, 0
    if src == "zh" and dst == "ja":
        hit = sum(1 for t in toks
                  if re.fullmatch(r"[A-Za-z']+", t) or char_pinyin(t))
    elif src == "ja" and dst == "zh":
        hit = sum(1 for t in toks
                  if re.search(r"[\u3040-\u30ffA-Za-z]", t))
    else:
        hit = len(toks)
    return hit / len(toks), hit, len(toks)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="跨语种歌词映射")
    ap.add_argument("--lyrics", required=True)
    ap.add_argument("--from", dest="src", default="zh")
    ap.add_argument("--to", dest="dst", default="ja")
    a = ap.parse_args()
    toks = [t for t in re.findall(r"[A-Za-z]+|.", a.lyrics)
            if t.strip() and t not in "，。！？、；：,.!?;:"]
    # 假名拗音合并
    merged = []
    for t in toks:
        if merged and re.fullmatch(r"[ゃゅょぁぃぅぇぉャュョァィゥェォー]", t):
            merged[-1] += t
        else:
            merged.append(t)
    print(" ".join(n[0] for n in map_notes(
        [[t, "", ""] for t in merged], a.src, a.dst)))
    cov, hit, total = coverage(a.lyrics, a.src, a.dst)
    print(f"coverage {hit}/{total} = {cov:.1%}")
