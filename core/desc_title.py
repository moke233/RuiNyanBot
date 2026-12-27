#!/usr/bin/env python3
"""唱歌/编曲描述处理 (2026-12-22 项目口径)。

描述不整体当主题/标题, 分三步本地规则处理(不调 AI, 秒回):
1. 摘情绪/速度修饰词(欢快/慢一点/燃/抒情/忧伤/安静/热闹...)调参数:
   BPM 增减 + 情绪标记(供风格倾向), 修饰词不进标题。
2. 剩下的描述生成主题/标题: 明确主题/歌名(东风破/生日快乐/怼人)
   原样当标题不乱改名; 描述句(下雨天一个人走路)按场景关键词映射
   凝练成标题(雨天独行); 摘完没剩(只有「欢快一点」)按情绪起标题
   (晴空小跳)。
3. 标题用生成的名字; 描述原文只作种子和歌词素材, 不上书名号。
4. 纯歌词(没给主题)时从整首歌词里找副歌/钩子句当标题
   (title_from_lyrics), 不拿首句盲截前4字凑怪名
   (2026-12-22 实测: 首句「阿强走进群里来」截成《阿强走》,
   而反复出现的钩子句「阿强是最靓的」才是完整标题)。
"""
import re

# (正则, 情绪key, BPM增减) —— 长词在前, 避免「慢一点」先被「慢」吃掉。
# 注意: 抒情/欢快/燃等词也可能是风格词, 调用方先摘显式风格,
# 剩下的再进这里当修饰词; 风格词被摘走时调用方可传 style_mood 补情绪。
MODIFIERS = [
    (r"慢一点|慢一些|慢点|放慢|再慢|slow down", "slow", -12),
    (r"快一点|快一些|快点|加快|再快|speed up", "fast", 12),
    (r"欢快|歡快|轻快|輕快|明快", "cheerful", 10),
    (r"热闹|熱鬧|热烈|熱烈", "lively", 10),
    (r"热血|熱血|激昂|燃起来|燃爆|燃", "fiery", 14),
    (r"抒情|抒情版|深情", "lyrical", -8),
    (r"忧伤|憂傷|伤感|傷感|悲伤|悲傷|难过|難過", "sad", -8),
    (r"安静|安靜|宁静|寧靜|静谧|靜謐", "calm", -10),
    (r"舒缓|舒緩|放松|放鬆|慵懒|慵懶", "relaxed", -8),
    (r"温柔|溫柔|柔和", "gentle", -6),
    (r"开心|開心|快乐|快樂|高兴|高興", "cheerful", 8),
    (r"可爱|可愛|萌萌|萌系", "cute", 6),
    (r"忧郁|憂鬱|孤独|孤獨|寂寞", "lonely", -8),
    (r"浪漫|甜蜜|甜甜", "romantic", -4),
    (r"空灵|空靈|梦幻|夢幻", "dreamy", -6),
    (r"紧张|緊張|刺激", "tense", 10),
    (r"沉稳|沉穩|稳重|穩重", "steady", -6),
    (r"cheerful|happy|upbeat", "cheerful", 10),
    (r"slow|gentle|calm", "slow", -10),
    (r"fast|energetic", "fast", 12),
    (r"sad|lonely", "sad", -8),
]

# 情绪 -> (标题, 歌词主题)。摘完没剩描述时用。
MOOD_TITLES = {
    "cheerful": ("晴空小跳", "晴空"),
    "fast": ("追风小跑", "追风"),
    "slow": ("清风慢调", "清风"),
    "lyrical": ("月下慢歌", "月光"),
    "sad": ("雨落心事", "心事"),
    "calm": ("夜色安然", "夜色"),
    "lively": ("灯火热闹", "灯火"),
    "fiery": ("燃情战歌", "热血"),
    "gentle": ("晚风温柔", "晚风"),
    "relaxed": ("午后慵懒", "午后"),
    "cute": ("软糖小调", "软糖"),
    "lonely": ("独行夜路", "夜路"),
    "romantic": ("心动信号", "心动"),
    "dreamy": ("云端梦境", "梦境"),
    "tense": ("心跳加速", "心跳"),
    "steady": ("岁月静好", "岁月"),
}
# 情绪组合优先(慢+抒情 -> 月下慢歌, 而不是清风慢调)
MOOD_COMBOS = [
    ({"slow", "lyrical"}, ("月下慢歌", "月光")),
    ({"sad", "slow"}, ("雨落心事", "心事")),
    ({"cheerful", "fast"}, ("晴空小跳", "晴空")),
    ({"fiery", "fast"}, ("燃情战歌", "热血")),
    ({"calm", "gentle"}, ("夜色安然", "夜色")),
]

# 描述句场景 -> 凝练标题(按序匹配, 具体在前)
SCENE_TITLES = [
    (r"雨.*(走|独|一個人|一个人|街|路)", "雨天独行"),
    (r"雨.*夜|夜.*雨", "雨夜听风"),
    (r"下雨|雨天|雨里|雨中", "雨落屋檐"),
    (r"月.*(海|湖|江|河)", "月映湖光"),
    (r"海边|海邊|大海|海浪", "海风轻拂"),
    (r"樱花|櫻花|春天|春日|春风|春風", "春风花开"),
    (r"夏天|夏日|夏夜|蝉|蟬", "夏日清风"),
    (r"秋天|秋日|落叶|落葉|枫|楓", "秋叶飘零"),
    (r"冬天|冬日|下雪|雪天|雪花", "雪落无声"),
    (r"清晨|早上|晨光|日出", "晨光初醒"),
    (r"黄昏|黃昏|夕阳|夕陽|日落", "夕阳晚照"),
    (r"深夜|夜晚|夜里|夜裡|半夜", "夜色未央"),
    (r"江南|水乡|水鄉", "江南烟雨"),
    (r"山.*水|山间|山間|林间|林間", "山水之间"),
    (r"城市|街头|街頭|街道", "街头漫步"),
    (r"回家|归途|歸途|回乡|回鄉", "归途有光"),
    (r"思念|想念|想你|牵挂|牽掛", "思念成歌"),
    (r"梦想|夢想|追梦|追夢|追光", "追光而行"),
    (r"青春|少年|少女", "青春有你"),
    (r"战斗|戰鬥|战歌|戰歌|战场|戰場", "燃情战歌"),
    (r"咖啡|咖啡馆|咖啡館", "咖啡时光"),
    (r"生日", "生日快乐"),
    (r"星空|星星|银河|銀河", "星河滚烫"),
    (r"风.*(吹|过|過)|微风|微風|晚风|晚風", "风过耳畔"),
    (r"一个人|一個人|独自|獨自|独行|獨行", "独行时光"),
    (r"走路|散步|漫步|行走", "漫步时光"),
]

# 凝练兜底: 按出现顺序摘场景名词拼标题
SCENE_WORDS = ["雨", "月", "风", "風", "雪", "花", "海", "山", "江", "湖",
               "夜", "星", "云", "雲", "梦", "夢", "心", "光", "路", "街",
               "城", "乡", "鄉", "桥", "橋", "船", "灯", "燈", "茶", "酒",
               "琴", "剑", "劍", "青春", "夏天", "冬天", "春天", "秋天",
               "江南", "故乡", "故鄉", "江湖", "桃花", "明月", "长安", "長安"]

# 明确主题保护: 这些词组里的字不算修饰词(生日快乐的「快乐」不摘)
PROTECTED = [r"生日快乐|生日快樂", r"快乐源泉|快樂源泉", r"热闹非凡|熱鬧非凡"]

FILLER_RE = re.compile(
    r"^(?:来一首|來一首|唱一首|编一首|編一首|来一段|來一段|一首|一段|"
    r"关于|關於|主题是|主題是|就叫|叫做|叫)\s*|"
    r"(?:一点点|一点|一些|一下|吧|呀|啊|啦|哦|喔|嘛)+$|"
    r"^(?:的|了|着|著|在|是)\s*")
SENTENCE_MARKERS = re.compile(
    r"一个人|一個人|一起|我们|我們|我想|我要|走路|散步|的时候|的時候|"
    r"在.+里|在.+中|的.+[了着著]|想.+[去来來]|去.+[看听聽玩]")


def _clean(text):
    text = re.sub(r"\s+", " ", (text or "")).strip(" ，,、。．.！!？?：:；;")
    return text


def extract_modifiers(text):
    """摘修饰词, 返回 (剩余描述, bpm_delta, moods)。"""
    rest = _clean(text)
    # 保护词组先占位, 摘完再还原
    protected = []
    for pat in PROTECTED:
        def _stash(m):
            protected.append(m.group(0))
            return f"\x00{len(protected) - 1}\x00"
        rest = re.sub(pat, _stash, rest)
    moods, delta = [], 0
    # 按出现位置逐个摘(同位置取最长), 避免「欢快一点」里的
    # 「快一点」抢先匹配、剩个「欢」。
    while True:
        best = None
        for pat, mood, d in MODIFIERS:
            m = re.search(rf"(?:{pat})(?:版|一点|一些|点)?", rest, re.I)
            if m and (best is None or m.start() < best[0].start()
                      or (m.start() == best[0].start()
                          and m.end() > best[0].end())):
                best = (m, mood, d)
        if not best:
            break
        m, mood, d = best
        rest = rest[:m.start()] + " " + rest[m.end():]
        if mood not in moods:
            moods.append(mood)
            delta += d
    for i, word in enumerate(protected):
        rest = rest.replace(f"\x00{i}\x00", word)
    rest = _clean(rest)
    # 摘完剩下的语气填充(一点/一下/吧)清掉
    prev = None
    while rest and rest != prev:
        prev = rest
        rest = _clean(FILLER_RE.sub("", rest))
    delta = max(-20, min(20, delta))
    return rest, delta, moods


def _mood_title(moods):
    mood_set = set(moods)
    for combo, pair in MOOD_COMBOS:
        if combo <= mood_set:
            return pair
    for mood in moods:
        if mood in MOOD_TITLES:
            return MOOD_TITLES[mood]
    return None


TAIL_PARTICLES = "呀啊啦哦喔嘛呢吧"
# 自然边界: 长句凝练时只能在这些虚词/趋向词之前断开, 不硬截字数。
BOUNDARY_CHARS = "的了着著在是把被让讓给給向从從到和与與就都也还還又再很太会會要想去来來进進出上下里裡中后後前时時没沒不看听聽说說笑哭走跑飞飛唱跳过過"
# 凝练前缀不能以这些字悬空结尾(「阿强是那个每天都」「…都在群」都算怪名)
DANGLING_END = re.compile(
    r"[都也还還又再很太就是的了着著在把被让讓给給向从從到和与與没沒不]$"
    r"|(?:在|把|被|让|讓|给|給|向|从|從|到).$"
    r"|(?:没有|沒有|还没|還沒|从没|從沒|不曾|从来|從來)$")
BAD_STARTS = ("然后", "但是", "所以", "因为", "如果", "可是", "我们", "你们",
              "他们", "她们", "他", "她", "它", "我", "你", "却", "就",
              "也", "还", "又", "再", "这", "那")


def _display_len(text):
    """标题长度口径: 汉字/假名算1, 拉丁字母/空格算0.5(人名不截一半)。"""
    return sum(0.5 if ch.isascii() else 1 for ch in text)


def _strip_tail(text):
    text = _clean(text)
    while len(text) > 4 and text[-1] in TAIL_PARTICLES:
        text = text[:-1]
    return text


def _whole_clause_title(text):
    """完整短分句整句当标题; 太长只在自然边界凝练, 找不到返回 None。

    不盲截前N字: 「阿强走进群里来」截前4字成《阿强走》、
    「阿强在天上飞」删字拼凑、拉丁人名截一半, 都是这么来的。
    """
    core = _strip_tail(re.sub(r"[，。！？、；：,.!?;:]+", "", text or ""))
    core = re.sub(r"\s+", " ", core).strip()
    if _display_len(core) < 2:
        return None
    if _display_len(core) <= 12:
        return core
    best = None
    for i in range(2, len(core)):
        if core[i] not in BOUNDARY_CHARS and core[i] != " ":
            continue
        prefix = core[:i].rstrip()
        # 断点不能落在拉丁词中间(人名/英文词原样保留)
        if prefix and prefix[-1].isascii() and prefix[-1].isalnum() \
                and core[i].isascii() and core[i].isalnum():
            continue
        # 断在「的」前的前缀是完整修饰语, 可略长一点
        limit = 14 if core[i] == "的" else 12
        if 4 <= _display_len(prefix) <= limit \
                and not DANGLING_END.search(prefix):
            best = prefix  # 取最长的自然边界前缀
    return best


def _condense(rest, moods):
    """描述句 -> 凝练标题。场景映射优先, 其次完整短分句整句用,
    太长才按场景词/自然边界凝练, 实在不行用情绪标题, 不盲截。"""
    for pat, title in SCENE_TITLES:
        if re.search(pat, rest):
            return title
    whole = _whole_clause_title(rest)
    if whole:
        return whole
    picked = []
    for word in SCENE_WORDS:
        pos = rest.find(word)
        if pos >= 0:
            picked.append((pos, word))
    picked.sort()
    words = []
    for _, w in picked:
        if w not in words and not any(w in x or x in w for x in words):
            words.append(w)
        if sum(len(x) for x in words) >= 4:
            break
    if words:
        title = "".join(words)[:6]
        if len(title) >= 2:
            return title
    pair = _mood_title(moods)
    return pair[0] if pair else "即兴小曲"


def _lcs_len(a, b):
    """最长公共子串长度(歌词分句都很短, 直接 DP)。"""
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(a) + 1)
    best = 0
    for ch in b:
        cur = [0]
        for i, ca in enumerate(a, 1):
            cur.append(prev[i - 1] + 1 if ca == ch else 0)
            best = max(best, cur[-1])
        prev = cur
    return best


def title_from_lyrics(lyrics, default="小调"):
    """纯歌词取标题: 整首里找副歌/钩子句, 不拿首句截字凑名。

    钩子判定: 分句与其它分句共享的核心片段越多(副歌反复出现、
    核心词反复唱), 分越高; 完整陈述句(带「是」)加分, 代词/
    连词开头、太短(只有核心词本身)扣分, 长度以 4-10 为宜。
    例: 「阿强走进群里来，…最靓的，最靓的，阿强是最靓的，…」
    -> 《阿强是最靓的》, 而不是首句截出的《阿强走》。
    没钩子时: 首句命中场景映射用场景名, 否则完整短分句整句用,
    拉丁/日文人名原样不截一半。
    """
    clauses = []
    for raw in re.split(r"[，。！？、；：,.!?;:\n\r]+", lyrics or ""):
        clause = _strip_tail(raw)
        if _display_len(clause) >= 2 \
                and not re.fullmatch(r"(.)\1{2,}", clause):
            clauses.append(clause)
    if not clauses:
        return default
    best, best_score, best_support = None, None, 0
    for first_idx, cand in enumerate(dict.fromkeys(clauses)):
        dlen = _display_len(cand)
        if dlen < 3 or dlen > 12:
            continue
        support, skipped_self = 0, False
        for other in clauses:
            if other == cand and not skipped_self:
                skipped_self = True
                continue
            shared = _lcs_len(cand, other)
            if shared >= 3:
                support += min(shared, 6)
        # 同等钩子支持时靠前的分句优先(首句/主歌先出现)
        score = support + max(0.0, 2.0 - 0.25 * first_idx)
        if re.search(r"是|就是|叫做|叫作", cand):
            score += 3
        if cand.startswith(BAD_STARTS):
            score -= 2
        if dlen < 4:
            score -= 4 * (4 - dlen)
        elif dlen > 11:
            score -= 2 * (dlen - 11)
        if best_score is None or score > best_score:
            best, best_score, best_support = cand, score, support
    if best is not None and best_support >= 4:
        return best
    first = clauses[0]
    for pat, title in SCENE_TITLES:
        if re.search(pat, first):
            return title
    whole = _whole_clause_title(first)
    if whole:
        return whole
    for clause in clauses:
        whole = _whole_clause_title(clause)
        if whole:
            return whole
    return analyze(first, default_title=default)["title"]


def _is_explicit(rest):
    """明确主题/歌名: 短名词短语且不是描述句, 原样当标题。"""
    if not rest:
        return False
    if SENTENCE_MARKERS.search(rest):
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]", rest))
    if cjk:
        return cjk <= 6 and len(rest) <= 10
    return len(rest.split()) <= 3 and len(rest) <= 24


def analyze(text, default_title="即兴小曲", default_theme=None, style_mood=None):
    """描述 -> dict(title, theme, desc, bpm_delta, moods, explicit)。

    theme: 歌词主题/种子素材(明确主题=原样, 描述句=剩余描述,
           只有修饰词=情绪主题); desc: 原始描述(种子用)。
    style_mood: 风格词被调用方摘走时补的情绪(如欢快->erge 风格),
                仅在描述摘完没剩时生效, 并补 BPM 增减。
    """
    desc = _clean(text)
    if not desc:
        moods, delta = [], 0
        if style_mood:
            moods, delta = [style_mood], _mood_delta(style_mood)
            pair = _mood_title(moods)
            if pair:
                return {"title": pair[0], "theme": pair[1], "desc": desc,
                        "bpm_delta": delta, "moods": moods, "explicit": False}
        return {"title": default_title,
                "theme": default_theme or default_title, "desc": desc,
                "bpm_delta": 0, "moods": [], "explicit": False}
    rest, delta, moods = extract_modifiers(desc)
    if not rest:
        if not moods and style_mood:
            moods = [style_mood]
            delta += _mood_delta(style_mood)
        pair = _mood_title(moods)
        if pair:
            return {"title": pair[0], "theme": pair[1], "desc": desc,
                    "bpm_delta": delta, "moods": moods, "explicit": False}
        return {"title": default_title,
                "theme": default_theme or default_title, "desc": desc,
                "bpm_delta": delta, "moods": moods, "explicit": False}
    if _is_explicit(rest):
        return {"title": rest, "theme": rest, "desc": desc,
                "bpm_delta": delta, "moods": moods, "explicit": True}
    return {"title": _condense(rest, moods), "theme": rest, "desc": desc,
            "bpm_delta": delta, "moods": moods, "explicit": False}


def _mood_delta(mood):
    for _, m, d in MODIFIERS:
        if m == mood:
            return d
    return 0
