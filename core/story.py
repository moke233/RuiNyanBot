#!/usr/bin/env python3
"""互动剧情 (2026-12-23): 多题材分支剧情, 不限战斗。

/互动剧情 [题材|随机] [投票] [配图]   开局(无参发子菜单+追问)
/互动剧情 选 A|B|C (或直接 A)         单人推进; 投票模式里=投票
/互动剧情 推进                         投票模式结算多数票推进
/互动剧情 状态|继续|结束|列表|配图 开|关

本地状态机+剧本库, 秒回不进 AI; 纯本地模式可直接用。
剧本库: 内置 SCRIPTS + 可选 data/story_scripts_extra.json 合并
(定期补库往 extra 里加新剧本即可, 格式同 SCRIPTS 单条)。
存档按 platform:group_key 一份(群一份/私聊一份), 随时续玩。
关键场面插图(2026-12-23主人定): 只在开局/转折/结局附图,
普通段落纯文字防刷屏; 漫剧素材背景+表情合成, 按剧本+节点
缓存复用(data/story_images/), 素材不在就纯文字。/互动剧情 配图 关 可关。
"""
import argparse, fcntl, json, os, random, re, sys, time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("STORY_STATE_PATH") or os.path.join(
    DATA, "story_state.json")
EXTRA_PATH = os.environ.get("STORY_EXTRA_PATH") or os.path.join(
    DATA, "story_scripts_extra.json")
ASSETS = os.path.join(DATA, "motion_comic_assets")
SCENE_IMG = {"classroom": "bg_classroom.jpg", "street": "bg_street.jpg",
             "riverside": "bg_riverside.jpg", "bedroom": "bg_bedroom.jpg"}
# 关键场面: 开局(start)与结局(ending)自动算, 这里只标转折节点。
KEY_NODES = {("daily_cat", "s5"),
             ("love_umbrella", "s5"),
             ("mystery_library", "s5"),
             ("biz_cafe", "s5"), ("explore_island", "s5"),
             ("campus_festival", "s5"), ("battle_arena", "s5")}
GENRE_EXPR = {"日常": "expr_happy.png", "恋爱": "expr_shy.png",
              "悬疑": "expr_surprised.png", "经营": "expr_thinking.png",
              "探险": "expr_surprised.png", "校园": "expr_happy.png",
              "战斗": "expr_proud.png"}
IMG_CACHE = os.path.join(DATA, "story_images")


def _key_image(sc, node_id, node):
    """关键场面插图: 漫剧背景+表情合成, 缓存复用不重复生成。"""
    bg = SCENE_IMG.get(node.get("scene") or "")
    bg_path = os.path.join(ASSETS, bg) if bg else ""
    if not bg_path or not os.path.isfile(bg_path):
        return None
    cache = os.path.join(IMG_CACHE, f"{sc['id']}_{node_id}.jpg")
    if os.path.isfile(cache):
        return cache
    try:
        from PIL import Image
        img = Image.open(bg_path).convert("RGB")
        expr = os.path.join(ASSETS, GENRE_EXPR.get(sc["genre"], ""))
        if os.path.isfile(expr):
            fg = Image.open(expr).convert("RGBA")
            h = int(img.height * 0.72)
            fg = fg.resize((int(fg.width * h / fg.height), h))
            img.paste(fg, (img.width - fg.width - 16, img.height - h),
                      fg)
        os.makedirs(IMG_CACHE, exist_ok=True)
        tmp = cache + f".tmp{os.getpid()}.jpg"
        img.save(tmp, quality=86)
        os.replace(tmp, cache)
        return cache
    except Exception:
        return bg_path

# 节点: text / scene / choices[(label,next,{数值:增减})] / ending(+variants)
# variants: [(数值,>=阈值,结局文本)] 先命中先用, 否则 text。
SCRIPTS = [
 {"id": "daily_cat", "genre": "日常", "title": "放学后的小猫",
  "stats": {"心情": 5, "体力": 5, "零花钱": 3}, "start": "s1", "nodes": {
   "s1": {"scene": "classroom", "text": "放学铃响了。窗外夕阳正好，书包里还剩半块没吃完的面包。回家的路有两条，河边那条远一点，但风景好。",
     "choices": [("走河边小路", "s2", {"心情": 1}), ("抄近路回家", "s3", {"体力": 1}), ("先去小卖部买果汁", "s4", {"零花钱": -1, "心情": 1})]},
   "s2": {"scene": "riverside", "text": "河边草丛里传来细细的叫声。一只橘色小猫蹲在那儿，盯着你的书包，尾巴尖轻轻晃。",
     "choices": [("掰一半面包喂它", "s5", {"心情": 2}), ("蹲下陪它玩一会儿", "s5", {"心情": 1, "体力": -1}), ("拍张照发群里", "s6", {"心情": 1})]},
   "s3": {"scene": "street", "text": "近路要穿过老街。卖糖葫芦的爷爷招呼你：「最后一串，便宜卖啦。」",
     "choices": [("买一串边走边吃", "s6", {"零花钱": -1, "心情": 2}), ("笑着摆摆手赶路", "s7", {"体力": 1})]},
   "s4": {"scene": "street", "text": "小卖部阿姨说果汁第二瓶半价。你想起同桌今天帮你记了笔记。",
     "choices": [("买两瓶，明天带给同桌", "s6", {"零花钱": -2, "心情": 1}), ("就买一瓶", "s6", {"心情": 1})]},
   "s5": {"scene": "riverside", "text": "小猫吃完面包，在你脚边蹭了蹭，又回头看你，像是认路了。天色渐暗，路灯一盏盏亮起来。",
     "choices": [("带它去宠物店问问有没有主人", "e1", {"心情": 1, "体力": -1}), ("跟它约好明天还来", "e2", {"心情": 2})]},
   "s6": {"scene": "street", "text": "走着走着，晚风把白天的疲惫都吹散了。手机里群友在刷屏，你忍不住笑出声。",
     "choices": [("慢慢晃回家", "e2", {"心情": 1}), ("小跑一段，赶在晚饭前到家", "e3", {"体力": -1})]},
   "s7": {"scene": "bedroom", "text": "到家时饭菜刚上桌。今天没什么大事，但心里莫名踏实。",
     "choices": [("吃完饭写日记", "e3", {"心情": 1}), ("洗个澡早点睡", "e3", {"体力": 2})]},
   "e1": {"scene": "street", "ending": True, "text": "🌇 结局·新朋友：宠物店说没人找猫，还送了你一小袋猫粮。从今晚起，河边多了个等你放学的小家伙。"},
   "e2": {"scene": "riverside", "ending": True, "text": "🌇 结局·小确幸：没有惊天动地，就是夕阳、晚风和一点甜。这样的日子，值得好好过。"},
   "e3": {"scene": "bedroom", "ending": True, "text": "🌙 结局·安稳一天：吃饱、睡好，明天又是新的一天。平平淡淡也是福气。"}}},
 {"id": "love_umbrella", "genre": "恋爱", "title": "雨天的伞",
  "stats": {"好感": 0, "勇气": 3, "体贴": 3}, "start": "s1", "nodes": {
   "s1": {"scene": "street", "text": "放学突然下起大雨。你只有一把伞，校门口站着没带伞的她，正望着雨幕发愁。你们平时只是点头之交。",
     "choices": [("走过去问要不要一起走", "s2", {"勇气": 1, "好感": 2}), ("把伞塞给她，自己跑回家", "s3", {"体贴": 2, "好感": 1}), ("等雨小了再走", "s4", {})]},
   "s2": {"scene": "street", "text": "她愣了一下，笑着钻进伞下。伞有点小，你的左肩很快湿透了。她小声说：「你往这边靠一点。」",
     "choices": [("把伞往她那边倾，自己淋着", "s5", {"体贴": 2, "好感": 2}), ("真的靠过去一点", "s5", {"勇气": 1, "好感": 2}), ("聊聊今天的课缓解尴尬", "s5", {"好感": 1})]},
   "s3": {"scene": "street", "text": "你把伞塞给她转身就跑，淋成了落汤鸡。第二天，她把伞还回来，伞柄上挂着一包感冒药和一张纸条：「谢谢你，傻瓜。」",
     "choices": [("回纸条约她喝奶茶", "s6", {"勇气": 2, "好感": 2}), ("收下药，笑着说没事", "s6", {"好感": 1})]},
   "s4": {"scene": "classroom", "text": "雨越下越大。她回头看见你，主动走过来：「一起走吗？我家在地铁站那边。」",
     "choices": [("撑开伞：「走吧。」", "s2", {"勇气": 1, "好感": 1}), ("紧张得说不出话，只点头", "s2", {"好感": 1})]},
   "s5": {"scene": "riverside", "text": "到她家楼下时雨刚好停了。夕阳从云缝里漏出来，她说：「今天谢谢你。明天……还会下雨吗？」",
     "choices": [("「下不下雨，我都带伞。」", "e1", {"勇气": 2, "好感": 2}), ("「天气预报说会，我送你。」", "e1", {"体贴": 1, "好感": 1}), ("傻笑着挠头", "e2", {"好感": 1})]},
   "s6": {"scene": "street", "text": "奶茶店里，她捧着杯子问你为什么那天跑那么快。你说怕她拒绝。她笑得眼睛弯弯的。",
     "choices": [("认真说想多了解她", "e1", {"勇气": 2, "好感": 2}), ("开玩笑带过", "e2", {"好感": 1})]},
   "e1": {"scene": "street", "ending": True, "variants": [("好感", 6, "💗 结局·伞下心动：从那天起，你的伞永远为两个人撑。雨季还没过完，你们已经约好了晴天的出游。")],
     "text": "💗 结局·好感萌芽：她开始会在走廊里跟你打招呼了。故事才刚开始，慢慢来。"},
   "e2": {"scene": "street", "ending": True, "text": "🌦️ 结局·雨过天晴：那把伞成了你们之间的小默契。下次下雨，记得勇敢一点。"}}},
 {"id": "mystery_library", "genre": "悬疑", "title": "图书馆的第七层",
  "stats": {"线索": 0, "理智": 5, "胆量": 3}, "start": "s1", "nodes": {
   "s1": {"scene": "classroom", "text": "市图书馆只有六层，但电梯按钮里多了一个「7」。管理员说那是故障，千万别按。夜里闭馆前，你又站在了电梯前。",
     "choices": [("按下 7", "s2", {"胆量": 2}), ("先查图书馆的历史资料", "s3", {"线索": 1}), ("问管理员当年的事", "s4", {"线索": 1})]},
   "s2": {"scene": "bedroom", "text": "电梯缓缓上升，数字跳过 6，停在 7。门外是一间旧阅览室，桌上摊着一本没有书名的书，书页自己翻动着。",
     "choices": [("走近看书上的字", "s5", {"胆量": 1, "理智": -1}), ("拍照留证", "s5", {"线索": 1}), ("退回电梯", "s6", {"理智": 1})]},
   "s3": {"scene": "classroom", "text": "资料显示：图书馆原址是旧书院，三十年前一场火烧掉了顶层。档案里夹着一张照片，照片里的人都看着镜头外同一个方向。",
     "choices": [("放大照片看细节", "s4", {"线索": 2, "理智": -1}), ("去顶楼看看", "s2", {"胆量": 1})]},
   "s4": {"scene": "street", "text": "管理员沉默很久：「第七层是给『还没读完的书』留的。上去的人，要替一本书读完最后一页。」",
     "choices": [("「我去读。」", "s2", {"胆量": 2}), ("「读完会怎样？」", "s5", {"线索": 1})]},
   "s5": {"scene": "bedroom", "text": "书上写着你的名字，和今天的日期。下一行正在慢慢浮现，像是有人在另一端书写。最后一页只剩一句话的位置。",
     "choices": [("拿起旁边的笔，写下自己的结局", "e1", {"胆量": 2}), ("合上书，默念自己的名字", "e2", {"理智": 2}), ("把书带走", "e3", {"线索": 1, "理智": -2})]},
   "s6": {"scene": "street", "text": "电梯门合上时，你听见楼上传来翻书声。走出图书馆，夜风很凉，手机时间停在闭馆那一刻，整整十分钟没走。",
     "choices": [("第二天再来查清楚", "s3", {"胆量": 1}), ("就当没发生过", "e2", {"理智": 1})]},
   "e1": {"scene": "bedroom", "ending": True, "variants": [("胆量", 5, "📖 结局·执笔人：你写下「他合上书，走回人间」。第七层的灯熄了。从此你读的每本书，最后一页都有你的批注。")],
     "text": "📖 结局·读完的人：故事合上了，管理员在楼下等你，递来一杯热茶：「读完了？那就没事了。」"},
   "e2": {"scene": "street", "ending": True, "text": "🌙 结局·全身而退：有些书不该读完。你走进夜色，身后图书馆的灯一盏盏熄灭，像什么都没发生。"},
   "e3": {"scene": "bedroom", "ending": True, "text": "🕯️ 结局·带走的书：书在你包里越来越重。夜里它自己翻页，写到哪一页，你就做哪一页的梦。明天，还是还回去吧。"}}},
 {"id": "biz_cafe", "genre": "经营", "title": "巷口咖啡馆",
  "stats": {"资金": 5, "口碑": 3, "精力": 5}, "start": "s1", "nodes": {
   "s1": {"scene": "street", "text": "你盘下了巷口小小的咖啡馆，开业第一周。菜单还没定，街坊都在观望。先主打什么？",
     "choices": [("平价拿铁走量", "s2", {"资金": 1, "口碑": 1}), ("手冲精品小众路线", "s3", {"口碑": 2, "资金": -1}), ("咖啡+手作甜点", "s4", {"精力": -1, "口碑": 1})]},
   "s2": {"scene": "street", "text": "上班族排起了队，但利润薄。隔壁便利店也开始卖咖啡，还比你便宜两块。",
     "choices": [("推出会员卡锁客", "s5", {"资金": 1, "口碑": 1}), ("降价硬拼", "s5", {"资金": -2}), ("主打现磨新鲜，贴出豆子产地", "s5", {"口碑": 2})]},
   "s3": {"scene": "bedroom", "text": "懂咖啡的客人来了，拍照发帖小火了一把。但工作日上午店里空荡荡。",
     "choices": [("上午开咖啡教学小课", "s5", {"资金": 2, "精力": -1}), ("推出平价晨间套餐", "s5", {"资金": 1, "口碑": 1})]},
   "s4": {"scene": "street", "text": "甜点卖爆了，每天不到下午就售罄。你一个人又做咖啡又烤蛋糕，快累趴了。",
     "choices": [("招个兼职帮忙", "s5", {"资金": -1, "精力": 2}), ("限量供应，涨价一点", "s5", {"资金": 2, "口碑": -1}), ("咬牙自己扛", "s5", {"精力": -2, "资金": 1})]},
   "s5": {"scene": "street", "text": "一个月过去，房东说下季度房租要涨。街对面新开的商场在招咖啡品牌入驻，给了你一个摊位名额。",
     "choices": [("守住小店，做街坊生意", "e1", {"口碑": 2}), ("去商场开分店", "e2", {"资金": -2, "精力": -1}), ("谈判降租，不行再说", "e3", {"资金": 1})]},
   "e1": {"scene": "street", "ending": True, "variants": [("口碑", 6, "☕ 结局·街坊的客厅：小店成了这条巷子的客厅。谁家有事都来坐坐，你的咖啡馆不只是卖咖啡的地方了。")],
     "text": "☕ 结局·稳扎稳打：小店活下来了，不赚大钱，但每天都有熟客。细水长流也是经营。"},
   "e2": {"scene": "street", "ending": True, "variants": [("资金", 6, "🏬 结局·扩张成功：商场店客流爆棚，两家店互相导流。你从店主变成了小老板。")],
     "text": "🏬 结局·扩张的代价：分店摊薄了精力，两边都顾不全。好在及时止损，退回小店重新打磨。"},
   "e3": {"scene": "street", "ending": True, "text": "🤝 结局·谈判桌上：房东被你的账本和街坊联名信说服，房租不涨了。会算账，也会做人。"}}},
 {"id": "explore_island", "genre": "探险", "title": "雾岛灯塔",
  "stats": {"体力": 5, "物资": 3, "方向感": 3}, "start": "s1", "nodes": {
   "s1": {"scene": "riverside", "text": "小船在雾里搁浅了。远处山顶有座灯塔，忽明忽暗。船上还剩些干粮和一盏提灯。",
     "choices": [("带齐物资朝灯塔走", "s2", {"物资": 1}), ("先沿海岸探路", "s3", {"方向感": 1, "体力": -1}), ("在船上等雾散", "s4", {"体力": 1})]},
   "s2": {"scene": "street", "text": "山路被藤蔓盖住，路边立着块褪色的木牌：「灯塔守夜人，夜里不要回头。」身后传来脚步声。",
     "choices": [("不回头，加快脚步", "s5", {"体力": -1, "方向感": 1}), ("回头看个究竟", "s6", {"体力": -1}), ("举起提灯照向身后", "s5", {"物资": -1})]},
   "s3": {"scene": "riverside", "text": "海岸边有座废弃小屋，屋里有张岛屿地图和半箱罐头。地图上灯塔的位置画了个红圈。",
     "choices": [("带上地图和罐头上山", "s2", {"物资": 2, "方向感": 1}), ("在小屋过夜", "s4", {"体力": 2})]},
   "s4": {"scene": "bedroom", "text": "雾不但没散，反而更浓。灯塔的光扫过海面，像在数人头。你听见远处有船笛声。",
     "choices": [("点火堆发信号", "e1", {"物资": -1}), ("摸黑上灯塔", "s2", {"体力": -2, "方向感": 1})]},
   "s5": {"scene": "street", "text": "终于到灯塔下。门虚掩着，楼梯上每层都放着一双湿鞋印，越往上越新。顶层传来哼歌声。",
     "choices": [("上楼敲门", "e2", {"体力": -1}), ("在塔下喊话", "e2", {}), ("先绕塔检查一圈", "s6", {"方向感": 1})]},
   "s6": {"scene": "riverside", "text": "身后什么都没有，只有雾和自己的影子。再回头，灯塔的光正好照在你身上，像被谁注视着。",
     "choices": [("硬着头皮继续上山", "s5", {"体力": -1}), ("退回海岸小屋", "s4", {"体力": 1})]},
   "e1": {"scene": "riverside", "ending": True, "text": "🚢 结局·获救：火光引来了巡逻船。船员说这岛的灯塔三十年前就停用了——那昨晚的光，是谁点的？"},
   "e2": {"scene": "street", "ending": True, "variants": [("方向感", 5, "🗼 结局·守夜人：顶层坐着位老人，笑着给你倒茶：「等了三十年，终于有人走对路了。」天亮时雾散了，船就在礁石边完好无损。")],
     "text": "🗼 结局·灯塔之夜：塔里空无一人，只有热茶和一本日志，最后一页写着今天的日期。天亮后你乘船离开，再没回头。"}}},
 {"id": "campus_festival", "genre": "校园", "title": "学园祭前夜",
  "stats": {"人气": 3, "进度": 2, "体力": 5}, "start": "s1", "nodes": {
   "s1": {"scene": "classroom", "text": "学园祭只剩三天，你是班级摊位负责人。主题还没定，班里吵成一团：女仆咖啡、鬼屋、还是小吃摊？",
     "choices": [("鬼屋，刺激吸睛", "s2", {"人气": 2, "进度": -1}), ("小吃摊，稳赚不赔", "s3", {"进度": 2}), ("投票决定，少数服从多数", "s4", {"人气": 1, "进度": 1})]},
   "s2": {"scene": "classroom", "text": "鬼屋道具缺个关键机关，美术社有，但要拿你们的宣传位换。时间不等人。",
     "choices": [("换！效果优先", "s5", {"人气": 2, "进度": 1}), ("自己动手做机关", "s5", {"体力": -2, "进度": 1})]},
   "s3": {"scene": "street", "text": "小吃摊试吃大成功，但隔壁班也要卖同款章鱼烧，价格战一触即发。",
     "choices": [("研发独家口味", "s5", {"人气": 2, "体力": -1}), ("主打量大管饱", "s5", {"进度": 1})]},
   "s4": {"scene": "classroom", "text": "投票结果：鬼屋+小吃二合一——「恐怖食堂」。创意拉满，工作量也拉满。全班熬夜赶工。",
     "choices": [("分工明确，轮班休息", "s5", {"进度": 2, "体力": -1}), ("全员通宵冲刺", "s5", {"进度": 3, "体力": -3})]},
   "s5": {"scene": "street", "text": "学园祭当天，摊位前排起长队。校长路过，笑眯眯地问能不能插个队。评委也快到了。",
     "choices": [("请校长免费体验，顺便拉票", "e1", {"人气": 2}), ("一视同仁，请校长排队", "e2", {"人气": 1}), ("给评委留最佳位置", "e1", {"人气": 1, "进度": 1})]},
   "e1": {"scene": "street", "ending": True, "variants": [("人气", 7, "🏆 结局·最佳摊位：你们班拿下学园祭最佳摊位，奖杯摆在教室后排。合影里每个人都笑得没心没肺——青春就该这样。")],
     "text": "🎪 结局·圆满落幕：没拿奖，但摊位口碑爆棚。散场时全班在夕阳下吃剩下的章鱼烧，约定明年再战。"},
   "e2": {"scene": "classroom", "ending": True, "text": "🎪 结局·公正的传说：校长乖乖排队的事传遍全校，你们班成了「最有原则的摊位」。人气不降反升。"}}},
 {"id": "battle_arena", "genre": "战斗", "title": "竞技场新星",
  "stats": {"生命": 6, "攻击": 3, "技巧": 3}, "start": "s1", "nodes": {
   "s1": {"scene": "street", "text": "竞技场新人赛，你抽到种子选手「铁壁」巴顿。他防御惊人，但移动缓慢。观众席一片嘘声。",
     "choices": [("游走消耗，找破绽", "s2", {"技巧": 1}), ("正面强攻试探", "s3", {"生命": -1}), ("言语挑衅激怒他", "s4", {"技巧": 1})]},
   "s2": {"scene": "street", "text": "你绕着他打转，他转身越来越慢，盾牌下沿露出空当。机会只有一瞬。",
     "choices": [("滑铲攻击下盘", "s5", {"攻击": 1}), ("假动作骗他举盾再突刺", "s5", {"技巧": 2})]},
   "s3": {"scene": "street", "text": "你的重击被盾牌弹开，手臂发麻。他趁机一记盾击，你踉跄后退，观众惊呼。",
     "choices": [("借力翻滚拉开距离", "s2", {"技巧": 1}), ("咬牙再攻一轮", "s5", {"生命": -2, "攻击": 1})]},
   "s4": {"scene": "street", "text": "巴顿果然怒了，举着盾牌冲过来，脚步大乱。看台上有人喊：「就是现在！」",
     "choices": [("侧身闪避，绊他一脚", "s5", {"技巧": 2}), ("迎上去硬碰硬", "s5", {"生命": -2, "攻击": 2})]},
   "s5": {"scene": "street", "text": "巴顿单膝跪地，盾牌脱手。裁判开始读秒。他抬头看你，眼神里没有恨，只有不甘。",
     "choices": [("收招，伸手拉他起来", "e1", {"技巧": 1}), ("补上最后一击锁定胜局", "e2", {"攻击": 1})]},
   "e1": {"scene": "street", "ending": True, "variants": [("技巧", 6, "🏟️ 结局·武道之心：全场起立鼓掌。巴顿握住你的手：「下次我不会输。」你赢了比赛，也赢了对手。")],
     "text": "🏟️ 结局·新星诞生：裁判举起你的手。没人再记得你是新人，只记得这一战。"},
   "e2": {"scene": "street", "ending": True, "variants": [("生命", 3, "🏟️ 结局·惨胜：你赢了，但伤得不轻。医务室里巴顿来看你，带了瓶酒：「打得好。养好伤再战。」")],
     "text": "🏟️ 结局·险胜：最后一击落下，全场沸腾。冠军之路，才刚开始。"}}},
]

GENRE_ALIASES = {"日常": "日常", "恋爱": "恋爱", "戀愛": "恋爱", "悬疑": "悬疑",
                 "懸疑": "悬疑", "推理": "悬疑", "经营": "经营", "經營": "经营",
                 "探险": "探险", "探險": "探险", "冒险": "探险", "校园": "校园",
                 "校園": "校园", "学园": "校园", "戰鬥": "战斗", "战斗": "战斗",
                 "daily": "日常", "romance": "恋爱", "love": "恋爱",
                 "mystery": "悬疑", "business": "经营", "explore": "探险",
                 "school": "校园", "battle": "战斗",
                 "日常系": "日常", "恋愛": "恋爱", "ミステリー": "悬疑",
                 "経営": "经营", "探検": "探险", "学園": "校园", "バトル": "战斗"}

TEXTS = {
 "zh": {"menu": ("📖 互动剧情子菜单（直接回我就行，10分钟内有效）\n"
                 "· 开局：回题材名或「随机」，题材有 日常/恋爱/悬疑/经营/探险/校园/战斗\n"
                 "· 群里投票：回「恋爱 投票」开投票局，大家 /互动剧情 选 A 投票，/互动剧情 推进 结算\n"
                 "· 单人：开局后 /互动剧情 选 A（或直接 A）推进，数值随题材变\n"
                 "· 配图：开局/转折/结局等关键场面自动附插图，普通段落纯文字；/互动剧情 配图 关 可关\n"
                 "· 存档自动记，/互动剧情 继续 续玩，状态/结束 随时查"),
        "list": "📖 剧本库（{n}套）：{items}\n开局：/互动剧情 <题材>，随机来一套：/互动剧情 随机",
        "no_save": "还没开局。/互动剧情 随机 或 /互动剧情 恋爱 开一局。",
        "ended": "这局已经到结局了。/互动剧情 随机 再来一局。",
        "vote_only": "这是投票局，选了算投票，/互动剧情 推进 结算多数票。",
        "not_vote": "这局是单人局，开局者选就行；想投票玩发 /互动剧情 <题材> 投票 重开。",
        "no_votes": "还没人投票。大家先 /互动剧情 选 A/B/C，投完再 /互动剧情 推进。",
        "bad_choice": "选 A、B 还是 C？",
        "not_starter": "这局是{who}开的单人局，由开局者选；想一起玩可以开投票局：/互动剧情 <题材> 投票",
        "closed": "📖 这局结束了。/互动剧情 随机 随时再来。",
        "img_on": "🖼️ 配图开了，开局/转折/结局等关键场面附插图。", "img_off": "配图关了，纯文字推进。",
        "start": "📖 开局！《{title}》（{genre}）{mode}",
        "vote_mode": "·投票局，大家选 A/B/C 投票，/互动剧情 推进 结算",
        "solo_mode": "·单人局，开局者选 A/B/C",
        "voted": "🗳️ {who} 投了 {c}。当前票数 {tally}，投完发 /互动剧情 推进 结算。",
        "settled": "🗳️ 结算：{tally}，选 {c} 推进！",
        "stats": "数值", "choose_hint": "（/互动剧情 选 A/B/C）",
        "vote_hint": "（投票：/互动剧情 选 A/B/C，结算：/互动剧情 推进）",
        "again": "（/互动剧情 随机 再来一局）"},
 "zh-tw": {"menu": ("📖 互動劇情子選單（直接回我就行，10分鐘內有效）\n"
                 "· 開局：回題材名或「隨機」，題材有 日常/戀愛/懸疑/經營/探險/校園/戰鬥\n"
                 "· 群裡投票：回「戀愛 投票」開投票局，大家 /互動劇情 選 A 投票，/互動劇情 推進 結算\n"
                 "· 單人：開局後 /互動劇情 選 A 推進，數值隨題材變\n"
                 "· 配圖：開局加「配圖」貼漫劇素材圖；存檔自動記，/互動劇情 繼續 續玩"),
        "list": "📖 劇本庫（{n}套）：{items}\n開局：/互動劇情 <題材>，隨機：/互動劇情 隨機",
        "no_save": "還沒開局。/互動劇情 隨機 或 /互動劇情 戀愛 開一局。",
        "ended": "這局已經到結局了。/互動劇情 隨機 再來一局。",
        "vote_only": "這是投票局，選了算投票，/互動劇情 推進 結算多數票。",
        "not_vote": "這局是單人局；想投票玩發 /互動劇情 <題材> 投票 重開。",
        "no_votes": "還沒人投票。先 /互動劇情 選 A/B/C，投完再 /互動劇情 推進。",
        "bad_choice": "選 A、B 還是 C？",
        "not_starter": "這局是{who}開的單人局，由開局者選；一起玩開投票局：/互動劇情 <題材> 投票",
        "closed": "📖 這局結束了。/互動劇情 隨機 隨時再來。",
        "img_on": "🖼️ 配圖開了。", "img_off": "配圖關了，純文字推進。",
        "start": "📖 開局！《{title}》（{genre}）{mode}",
        "vote_mode": "·投票局", "solo_mode": "·單人局",
        "voted": "🗳️ {who} 投了 {c}。票數 {tally}，/互動劇情 推進 結算。",
        "settled": "🗳️ 結算：{tally}，選 {c}！",
        "stats": "數值", "choose_hint": "（/互動劇情 選 A/B/C）",
        "vote_hint": "（投票 /互動劇情 選 A/B/C，結算 /互動劇情 推進）",
        "again": "（/互動劇情 隨機 再來一局）"},
 "ja": {"menu": ("📖 インタラクティブストーリー（そのまま返信してね、10分以内有効）\n"
                 "· 開始：ジャンル名か「ランダム」。日常/恋愛/ミステリー/経営/探検/学園/バトル\n"
                 "· 投票： 「恋愛 投票」で投票モード、みんなで選んで /インタラクティブストーリー 進める で集計\n"
                 "· ソロ：開始後 A/B/C を選んで進める。数値はジャンルで変わる\n"
                 "· 画像：開始時に「画像」を付けると素材画像付き。セーブ自動、続きから再開可\n"
                 "※ストーリー本文は中国語だよ"),
        "list": "📖 シナリオ（{n}本）：{items}",
        "no_save": "まだ始まってないよ。/インタラクティブストーリー ランダム で開始。",
        "ended": "この話は終わったよ。もう一回やる？",
        "vote_only": "投票モードだよ。集計は「進める」。",
        "not_vote": "ソロモードだよ。投票は開始時に「投票」を付けてね。",
        "no_votes": "まだ投票がないよ。先に A/B/C を選んでね。",
        "bad_choice": "A、B、C のどれ？",
        "not_starter": "これは{who}のソロだよ。一緒にやるなら投票モードで開始してね。",
        "closed": "📖 終了。またね。",
        "img_on": "🖼️ 画像オン。", "img_off": "画像オフ。",
        "start": "📖 スタート！《{title}》（{genre}）{mode}",
        "vote_mode": "・投票モード", "solo_mode": "・ソロ",
        "voted": "🗳️ {who} が {c} に投票。現在 {tally}",
        "settled": "🗳️ 集計：{tally}、{c} で進める！",
        "stats": "数値", "choose_hint": "（A/B/C を選んでね）",
        "vote_hint": "（投票して「進める」で集計）",
        "again": "（もう一回はランダムで開始）"},
 "en": {"menu": ("📖 Interactive story submenu (just reply, valid 10 min)\n"
                 "· Start: reply a genre or \"random\" — daily/romance/mystery/business/explore/school/battle\n"
                 "· Group vote: \"romance vote\" starts a voting game; everyone picks A/B/C, then \"advance\" to tally\n"
                 "· Solo: after starting, pick A/B/C to advance; stats vary by genre\n"
                 "· Pictures: add \"pic\" when starting for scene art; progress auto-saves, \"continue\" resumes\n"
                 "Note: story text is in Chinese."),
        "list": "📖 Scripts ({n}): {items}",
        "no_save": "No game yet. /interactive-story random to start.",
        "ended": "This story already ended. Start another with random.",
        "vote_only": "Voting game — picks are votes; advance to tally.",
        "not_vote": "Solo game. Start with \"vote\" for group voting.",
        "no_votes": "No votes yet. Pick A/B/C first.",
        "bad_choice": "Pick A, B or C?",
        "not_starter": "This is {who}'s solo game. Start a voting game to play together.",
        "closed": "📖 Game closed. Start again anytime.",
        "img_on": "🖼️ Pictures on.", "img_off": "Pictures off.",
        "start": "📖 Start! \"{title}\" ({genre}){mode}",
        "vote_mode": " · voting", "solo_mode": " · solo",
        "voted": "🗳️ {who} voted {c}. Tally {tally}",
        "settled": "🗳️ Tally: {tally} — going with {c}!",
        "stats": "Stats", "choose_hint": "(pick A/B/C)",
        "vote_hint": "(vote A/B/C, then advance)",
        "again": "(random to play again)"},
}


def lang_of(ctx):
    lang = ctx.get("trigger_lang") or ctx.get("menu_lang") or "zh"
    if ctx.get("is_owner") and str(ctx.get("platform") or "").lower() == "dc":
        lang = "ja"
    return lang if lang in TEXTS else "zh"


def load_scripts():
    scripts = list(SCRIPTS)
    try:
        extra = json.load(open(EXTRA_PATH, encoding="utf-8"))
        ids = {s["id"] for s in scripts}
        for s in extra if isinstance(extra, list) else []:
            if s.get("id") not in ids and s.get("nodes") and s.get("start"):
                scripts.append(s)
    except Exception:
        pass
    return scripts


def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            state = json.load(open(STATE_PATH, encoding="utf-8"))
        except Exception:
            state = {}
        result = fn(state)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _scope(ctx):
    return f"{ctx.get('platform')}:{ctx.get('group_key')}"


def _script(sid):
    for s in load_scripts():
        if s["id"] == sid:
            return s
    return None


def _render(sess, T):
    sc = _script(sess["script"])
    node = sc["nodes"][sess["node"]]
    text = node["text"]
    if node.get("ending"):
        for stat, th, alt in node.get("variants") or []:
            if sess["stats"].get(stat, 0) >= th:
                text = alt
                break
    lines = [f"《{sc['title']}》·{sc['genre']}", text,
             f"📊 {T['stats']}：" + " · ".join(
                 f"{k} {v}" for k, v in sess["stats"].items())]
    if node.get("ending"):
        lines.append(T["again"])
    else:
        for i, ch in enumerate(node["choices"]):
            lines.append(f"{'ABC'[i]}. {ch[0]}")
        lines.append(T["vote_hint"] if sess.get("mode") == "vote"
                     else T["choose_hint"])
    out = {"ok": True, "text": "\n".join(lines)}
    # 插图防刷屏(2026-12-23主人定): 只开局/大转折/结局, 且与上一张
    # 至少隔几段(步数差>=3; 结局放宽>=2免得短路径没结局图),
    # 同一节点重复查看(状态/继续)不重复发。
    _is_key = (node.get("ending") or sess["node"] == sc["start"]
               or (sc["id"], sess["node"]) in KEY_NODES)
    _gap = sess.get("steps", 0) - sess.get("last_image_step", -99)
    _min_gap = 2 if node.get("ending") else 3
    if (sess.get("pic", True) and _is_key and _gap >= _min_gap
            and sess.get("last_image_node") != sess["node"]):
        path = _key_image(sc, sess["node"], node)
        if path:
            out["image_path"] = path
            sess["last_image_step"] = sess.get("steps", 0)
            sess["last_image_node"] = sess["node"]
    return out


def _advance(sess, idx):
    sc = _script(sess["script"])
    node = sc["nodes"][sess["node"]]
    label, nxt, delta = node["choices"][idx]
    for k, v in (delta or {}).items():
        sess["stats"][k] = sess["stats"].get(k, 0) + v
    sess["node"] = nxt
    sess["steps"] = sess.get("steps", 0) + 1
    sess["votes"] = {}
    sess["at"] = time.time()
    if sc["nodes"][nxt].get("ending"):
        sess["finished"] = True
    return label


def _parse_choice(s):
    m = re.search(r"(?<![A-Za-z])([ABCabc123])(?![A-Za-z])", s or "")
    if not m:
        return None
    c = m.group(1).upper()
    return {"A": 0, "B": 1, "C": 2, "1": 0, "2": 1, "3": 2}[c]


def cmd_story(ctx, arg):
    T = TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    scope = _scope(ctx)
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    name = str(ctx.get("name") or "玩家")
    low = a.lower()

    if a in ("", "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單"):
        return {"ok": True, "text": T["menu"], "prompt_cmd": "互动剧情"}
    if a in ("列表", "题材", "題材", "剧本", "劇本", "list", "シナリオ"):
        scripts = load_scripts()
        items = "、".join(f"{s['genre']}《{s['title']}》" for s in scripts)
        return {"ok": True, "text": T["list"].format(n=len(scripts), items=items)}

    # 配图开关(有存档改存档, 没存档记偏好)
    m = re.fullmatch(r"(?:配图|配圖|画像|pic|picture)\s*(开|開|关|關|on|off)?", low)
    if m and a.split()[0] in ("配图", "配圖", "画像", "pic", "picture"):
        on = (m.group(1) or "开") in ("开", "開", "on")
        def fn(state):
            sess = (state.get("story") or {}).get(scope)
            if sess:
                sess["pic"] = on
            state.setdefault("story_pic_pref", {})[scope] = on
            return {"ok": True, "text": T["img_on"] if on else T["img_off"]}
        return with_state(fn)

    # 开局: [开局] [题材|随机|剧本名] [投票] [配图]
    vote = bool(re.search(r"投票|vote", low))
    pic = bool(re.search(r"配图|配圖|画像|pic", low))
    core = re.sub(r"开局|開局|开始|開始|start|投票|vote|配图|配圖|画像|pic",
                  " ", low).strip()
    genre = GENRE_ALIASES.get(core)
    scripts = load_scripts()
    by_title = next((s for s in scripts if core and core in s["title"]), None)
    is_random = core in ("随机", "隨機", "random", "ランダム", "")
    start_words = bool(re.search(r"开局|開局|开始|開始|start", low))
    if genre or by_title or (is_random and (start_words or vote or pic
                                            or core in ("随机", "隨機",
                                                        "random", "ランダム"))):
        if by_title:
            sc = by_title
        elif genre:
            pool = [s for s in scripts if s["genre"] == genre]
            sc = random.choice(pool)
        else:
            sc = random.choice(scripts)
        def fn(state):
            pref = (state.get("story_pic_pref") or {}).get(scope, True)
            sess = {"script": sc["id"], "node": sc["start"],
                    "stats": dict(sc["stats"]), "mode": "vote" if vote else "solo",
                    "starter": uid, "starter_name": name, "votes": {},
                    "pic": pref, "steps": 0, "finished": False,
                    "at": time.time()}
            state.setdefault("story", {})[scope] = sess
            out = _render(sess, T)
            head = T["start"].format(
                title=sc["title"], genre=sc["genre"],
                mode=T["vote_mode"] if vote else T["solo_mode"])
            out["text"] = head + "\n" + out["text"]
            return out
        return with_state(fn)

    if a in ("结束", "結束", "終了", "end", "放弃", "放棄", "quit"):
        def fn(state):
            (state.get("story") or {}).pop(scope, None)
            return {"ok": True, "text": T["closed"]}
        return with_state(fn)

    if a in ("状态", "狀態", "状態", "status", "继续", "繼續", "續玩",
             "continue", "存档", "存檔", "続き"):
        def fn(state):
            sess = (state.get("story") or {}).get(scope)
            return _render(sess, T) if sess else {"ok": True, "text": T["no_save"]}
        return with_state(fn)

    if a in ("推进", "推進", "结算", "結算", "advance", "tally", "進める", "集計"):
        def fn(state):
            sess = (state.get("story") or {}).get(scope)
            if not sess:
                return {"ok": True, "text": T["no_save"]}
            if sess.get("mode") != "vote":
                return {"ok": True, "text": T["not_vote"]}
            if sess.get("finished"):
                return {"ok": True, "text": T["ended"]}
            votes = sess.get("votes") or {}
            if not votes:
                return {"ok": True, "text": T["no_votes"]}
            tally = [0, 0, 0]
            for v in votes.values():
                tally[v] += 1
            best = max(tally)
            winners = [i for i, n in enumerate(tally) if n == best]
            idx = random.choice(winners)
            _advance(sess, idx)
            out = _render(sess, T)
            tally_s = " ".join(f"{'ABC'[i]}:{tally[i]}" for i in range(3))
            out["text"] = (T["settled"].format(tally=tally_s, c="ABC"[idx])
                           + "\n" + out["text"])
            return out
        return with_state(fn)

    # 选择/投票: 选 A / 投票 A / 直接 A
    choice = _parse_choice(re.sub(r"选|選|选择|選擇|投票|vote|choose|選ぶ",
                                  " ", a, flags=re.I))
    if choice is not None or re.search(r"选|選|投票|choose", a):
        if choice is None:
            return {"ok": True, "text": T["bad_choice"]}
        def fn(state):
            sess = (state.get("story") or {}).get(scope)
            if not sess:
                return {"ok": True, "text": T["no_save"]}
            if sess.get("finished"):
                return {"ok": True, "text": T["ended"]}
            sc = _script(sess["script"])
            node = sc["nodes"][sess["node"]]
            if choice >= len(node.get("choices") or []):
                return {"ok": True, "text": T["bad_choice"] + "\n"
                        + _render(sess, T)["text"]}
            if sess.get("mode") == "vote":
                sess.setdefault("votes", {})[uid] = choice
                tally = [0, 0, 0]
                for v in sess["votes"].values():
                    tally[v] += 1
                tally_s = " ".join(f"{'ABC'[i]}:{tally[i]}" for i in range(3))
                return {"ok": True, "text": T["voted"].format(
                    who=name, c="ABC"[choice], tally=tally_s)}
            if sess.get("starter") != uid and ctx.get("group_kind") not in (
                    None, "c2c"):
                return {"ok": True, "text": T["not_starter"].format(
                    who=sess.get("starter_name") or "开局者")}
            _advance(sess, choice)
            return _render(sess, T)
        return with_state(fn)

    return {"ok": True, "text": T["menu"], "prompt_cmd": "互动剧情"}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    if a.sub == "selfcheck":
        scripts = load_scripts()
        bad = []
        for s in scripts:
            for nid, node in s["nodes"].items():
                for ch in node.get("choices") or []:
                    if ch[1] not in s["nodes"]:
                        bad.append(f"{s['id']}:{nid}->{ch[1]}")
            if not any(n.get("ending") for n in s["nodes"].values()):
                bad.append(f"{s['id']}:no-ending")
        print(json.dumps({"ok": not bad, "scripts": len(scripts),
                          "genres": sorted({s['genre'] for s in scripts}),
                          "bad": bad}, ensure_ascii=False))
        return
    if a.sub in ("story", "process"):
        ctx = json.loads(a.ctx) if a.sub == "story" else {
            "platform": "qq", "group_key": "test", "group_kind": "group",
            "uid": "test", "name": "测试", "menu_lang": "zh"}
        try:
            print(json.dumps(cmd_story(ctx, a.arg), ensure_ascii=False))
        except Exception as e:
            print(json.dumps({"ok": True, "text": "这局没开成，稍后再试。"},
                             ensure_ascii=False))
            print(f"story error: {type(e).__name__} {e}", file=sys.stderr)
        return
    print(json.dumps({"ok": False, "error": "unknown sub"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
