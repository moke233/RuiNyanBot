#!/usr/bin/env python3
"""QQ 锐喵第一批复刻【查询整活模块】——纯本地秒回，不联网。
CLI: python3 batch1_fun.py <cmd> --ctx '<json>' --arg '<参数>'
ctx: platform, group_key, group_kind, uid, name, rule_break,
     mentions[{uid,name,bot,owner}], quoted_text, quoted_name, is_owner
输出一行 JSON: {ok:true,text,image_path?} / {ok:false,error}
状态: data/batch1_fun_state.json (0600, flock + 原子写)
生成图: data/batch1/img/
金币: subprocess economy.py adjust --name --uid --delta;
      环境变量 BATCH1_DRY_COINS=1 时跳过。
二维码: 环境无 qrcode 库/qrencode，本文件纯 Python 实现 QR 编码
        (字节模式 UTF-8、纠错等级 M、版本 1-10、固定掩码 0，
         掩码由格式信息声明，扫码端均可识别)，上限 213 字节。
"""
import argparse, datetime, fcntl, hashlib, json, os, random, re, subprocess, sys, time
from zoneinfo import ZoneInfo
def _today():
    return (datetime.datetime.now(ZoneInfo("Asia/Shanghai")) - datetime.timedelta(hours=4)).date()  # 4点日界

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.path.join(BASE, "data")
STATE_PATH = os.environ.get("BATCH1_FUN_STATE_PATH") or os.path.join(DATA, "batch1_fun_state.json")
LOCK_PATH = STATE_PATH + ".lock"
IMG_DIR = os.path.join(DATA, "batch1", "img")
ECONOMY = os.path.join(BASE, "core", "economy.py")

JOKES = [
    "我问电脑为什么这么慢，它说：我也在等你发工资给我升级。",
    "程序员最怕的不是 bug，是改完 bug 之后说不清改了哪。",
    "我减肥的方法很简单：把体重秤的电池抠了，眼不见心不烦。",
    "老板说要把公司当家，我立刻申请在家办公。",
    "手机说电量不足，我说我也是，咱俩谁先充谁的？",
    "我不是懒，我是在节能减排，为地球做贡献。",
    "闹钟叫我起床，我叫闹钟闭嘴，我们互相尊重。",
    "钱包说它想减肥，我说巧了，我也想让你胖。",
    "学习使我快乐，不学习使我更快乐，快乐加倍。",
    "我对镜子说你真帅，镜子裂了，它承受不住真相。",
    "跑步能让人长寿，可跑步的时间算不算寿命？",
    "我妈说手机玩多了眼睛瞎，我说那正好不用看作业了。",
    "鱼说：我天天在水里，为什么还这么渴望自由？",
    "蚊子说：我只是想亲你一口，你却想要我的命。",
    "WiFi 断了的那一刻，我才发现家人长什么样。",
    "我不是单身，我是在等一个配得上我孤独的人。",
    "快递小哥说包裹到了，我的心比包裹先到。",
    "牙医说少吃糖，我说那我的人生就只剩苦了。",
    "猫把杯子推下桌，还看着我，仿佛在做物理实验。",
    "我给植物浇水，它给我氧气，我们是好搭档。",
    "电梯里没信号的那十秒，是我一天最安静的时光。",
    "理发师问剪多短，我说剪到我妈认不出我为止。",
    "冰箱说：你半夜开我门，到底是饿还是寂寞？",
    "我跑步追公交，公交司机看着我，像看励志电影。",
    "存钱罐说：你往我肚子里塞硬币，是把我当许愿池？",
    "老师说字如其人，我的字说：这人挺随意的。",
    "下雨天我没带伞，雨说：巧了，我也没带。",
    "我问影子为什么总跟着我，它说：因为你有光。",
]
DUJITANG = [
    "你努力的样子，像极了在跟生活讨价还价。",
    "条条大路通罗马，可有些人就生在罗马。",
    "只要肯吃苦，就有吃不完的苦。",
    "你不是一无所有，你还有病。",
    "失败并不可怕，可怕的是你还相信这句话。",
    "上帝为你关上一扇门，还会顺手把窗户也焊死。",
    "比你优秀的人还在努力，你努力还有什么用。",
    "咸鱼翻身，还是咸鱼。",
    "你全力做到最好，可能还不如别人随便搞搞。",
    "生活不止眼前的苟且，还有远方的苟且。",
    "别灰心，人生就是这样起起落落落落落落。",
    "你的对手在看书，你的仇人在磨刀，你的闺蜜在减肥。",
    "万事开头难，然后中间难，最后结尾难。",
    "你以为的极限，只是别人的起点。",
    "梦想还是要有的，万一见鬼了呢。",
    "没有人能让你放弃梦想，你自己试试就会放弃了。",
    "你瘦不下来的原因，是因为你吃得太多了。",
    "早起的鸟儿有虫吃，早起的虫儿被鸟吃。",
    "钱买不到快乐，但能买到让你快乐的东西。",
    "你并不是一无是处，你还有自知之明。",
    "世上无难事，只要肯放弃。",
    "努力不一定成功，但不努力一定很舒服。",
    "你的脸皮厚度，决定了你的人生高度。",
    "别人都在假装正经，你只好假装不正经。",
    "小时候以为长大就自由了，长大发现自由最贵。",
    "你问我为什么不回消息，因为我忙着不回别人。",
    "生活给了你一巴掌，你就应该躺下装死。",
    "机会留给有准备的人，没机会的人就别准备了。",
]
CAIHONGPI = [
    "你一出现，连空气都自动开了美颜滤镜。",
    "你的笑容是限量版，地球都想收藏。",
    "你不是星星，你是整个银河系的甲方。",
    "风都绕着你走，怕吹乱了你的好看。",
    "你的才华要是能发电，整座城市都不用交电费。",
    "你往那一站，就是行走的封面大片。",
    "月亮见了你都要请假，因为今晚你更亮。",
    "你的声音一开口，耳朵直接办了年卡。",
    "你做事的样子，靠谱得像官方认证。",
    "你的存在，就是给平凡日子加的彩蛋。",
    "云朵都想学你，软乎乎又招人喜欢。",
    "你笑一下，烦恼当场辞职不干了。",
    "你的脑子转得比风扇还快，还自带凉风。",
    "你不是运气好，你是实力强到运气都来抱大腿。",
    "花开得再好，也只是你的背景板。",
    "你一开口，智慧就有了声音。",
    "你的温柔能把冬天哄成春天。",
    "你走路带风，风里还带着好运。",
    "你的眼睛里有星辰，还有我看不懂的高级感。",
    "你就是那种别人努力一辈子想成为的样子。",
    "太阳每天升起，是想看看你今天多好看。",
    "你的气质，字典里都找不到合适的词。",
    "你办事，我放心；你出马，没意外。",
    "你的可爱是违规的，超标了都。",
    "你一认真，全世界都给你让路。",
    "你的好，值得被写进教科书当例题。",
    "你不是天才，你是天才见了都要记笔记的人。",
    "有你在，快乐就有了具体的形状。",
]

# 藏头诗句库：首字 -> 诗句（自备常用字，缺字模板兜底）
CANGTOU_LINES = {
    "春": "春风又绿江南岸", "夏": "夏日荷花别样红", "秋": "秋水共长天一色",
    "冬": "冬雪纷飞满人间", "花": "花开时节动京城", "月": "月上柳梢头人约",
    "风": "风吹草低见牛羊", "雪": "雪山之巅云海茫", "雨": "雨打芭蕉声声慢",
    "云": "云深不知处归去", "山": "山重水复疑无路", "水": "水光潋滟晴方好",
    "天": "天生我材必有用", "地": "地势坤君子厚德", "人": "人生得意须尽欢",
    "心": "心有灵犀一点通", "梦": "梦里不知身是客", "爱": "爱莲说里君子风",
    "情": "情不知所起一往", "喜": "喜气洋洋迎新春", "乐": "乐在其中忘忧愁",
    "福": "福星高照好运来", "禄": "禄位高升步步高", "寿": "寿比南山不老松",
    "安": "安得广厦千万间", "康": "康庄大道任驰骋", "明": "明月几时有把酒",
    "光": "光阴似箭催人老", "星": "星垂平野阔江流", "海": "海内存知己天涯",
    "江": "江山代有才人出", "河": "河汉清且浅相去", "湖": "湖光秋月两相和",
    "林": "林暗草惊风将军", "森": "森林深处有鹿鸣", "松": "松下问童子言师",
    "竹": "竹外桃花三两枝", "梅": "梅须逊雪三分白", "兰": "兰生幽谷无人识",
    "菊": "菊花开时我不来", "桃": "桃花潭水深千尺", "李": "李白乘舟将欲行",
    "王": "王师北定中原日", "张": "张灯结彩庆佳节", "刘": "刘郎已恨蓬山远",
    "陈": "陈年往事随风去", "杨": "杨柳青青江水平", "黄": "黄河之水天上来",
    "周": "周游列国看山河", "吴": "吴宫花草埋幽径", "徐": "徐徐清风拂面来",
    "孙": "孙郎年少气轩昂", "胡": "胡天八月即飞雪", "朱": "朱雀桥边野草花",
    "高": "高山流水觅知音", "何": "何当共剪西窗烛", "郭": "郭外青山横北郭",
    "马": "马到成功旗开胜", "罗": "罗衣何飘飘轻裾", "梁": "梁园日暮乱飞鸦",
    "宋": "宋玉悲秋赋高唐", "郑": "郑板桥画竹千竿", "谢": "谢公宿处今尚在",
    "韩": "韩信点兵多多益", "唐": "唐诗三百首流传", "冯": "冯唐易老李广难",
    "于": "于无声处听惊雷", "董": "董狐直笔写春秋", "萧": "萧萧梧叶送寒声",
    "程": "程门立雪尊师道", "曹": "曹衣出水吴带当", "袁": "袁安卧雪守清贫",
    "邓": "邓林夸父逐日影", "许": "许身稷契意何如", "傅": "傅粉何郎貌如花",
    "沈": "沈园柳老不吹绵", "曾": "曾经沧海难为水", "彭": "彭泽归来五柳宅",
    "吕": "吕端大事不糊涂", "苏": "苏堤春晓柳如烟", "卢": "卢橘杨梅次第新",
    "蒋": "蒋径三三径菊存", "蔡": "蔡邕焦尾琴音绝", "贾": "贾岛推敲月下门",
    "丁": "丁香结子芭蕉愁", "魏": "魏武挥鞭东临碣", "薛": "薛涛笺纸寄情思",
    "叶": "叶落归根故乡情", "余": "余霞散成绮澄江", "潘": "潘安貌美掷果盈",
    "杜": "杜甫草堂诗千首", "戴": "戴月荷锄归田园", "钟": "钟山风雨起苍黄",
    "汪": "汪洋大海任鱼跃", "田": "田园将芜胡不归", "任": "任尔东西南北风",
    "姜": "姜太公钓鱼愿者", "范": "范仲淹忧乐天下", "方": "方塘一鉴开天光",
    "石": "石破天惊逗秋雨", "姚": "姚黄魏紫牡丹开", "谭": "谭嗣同变法图强",
    "熊": "熊熊烈火照夜空", "金": "金风玉露一相逢", "陆": "陆游示儿北定中",
    "孔": "孔雀东南飞五里", "白": "白日依山尽黄河", "崔": "崔颢黄鹤楼题诗",
    "毛": "毛遂自荐展锋芒", "秦": "秦时明月汉时关", "史": "史家绝唱无韵骚",
    "顾": "顾盼生辉光彩照", "侯": "侯门一入深似海", "孟": "孟母三迁择邻处",
    "龙": "龙腾虎跃庆丰年", "万": "万里长城今犹在", "雷": "雷霆万钧势如虹",
    "钱": "钱塘江上潮信来", "汤": "汤汤洪水方割民", "黎": "黎明百姓盼安康",
    "易": "易水寒风萧萧兮", "常": "常记溪亭日暮沉", "武": "武陵春色桃源洞",
    "莫": "莫愁前路无知己", "贺": "贺知章回乡偶书", "赖": "赖有诗书慰寂寥",
    "龚": "龚自珍落红护花", "文": "文章千古事得失", "锐": "锐意进取创辉煌",
    "喵": "喵星人来卖个萌", "萌": "萌芽初绽春意闹", "可": "可怜九月初三夜",
    "好": "好雨知时节当春", "美": "美人卷珠帘深坐", "丽": "丽日当空照大地",
    "帅": "帅气逼人光芒万", "酷": "酷暑难耐盼清凉", "甜": "甜蜜蜜你笑得甜",
    "香": "香炉紫烟生遥看", "快": "快马加鞭未下鞍", "慢": "慢工出细活匠心",
    "大": "大江东去浪淘尽", "小": "小荷才露尖尖角", "新": "新竹高于旧竹枝",
    "年": "年年岁岁花相似", "日": "日出江花红胜火", "夜": "夜来风雨声花落",
    "晨": "晨兴理荒秽带月", "朝": "朝辞白帝彩云间", "暮": "暮云收尽溢清寒",
    "今": "今朝有酒今朝醉", "昨": "昨日西风凋碧树", "东": "东边日出西边雨",
    "西": "西出阳关无故人", "南": "南朝四百八十寺", "北": "北国风光千里冰",
    "中": "中秋月圆人团圆", "上": "上穷碧落下黄泉", "下": "下笔如有神助兮",
    "左": "左牵黄右擎苍锦", "右": "右军书法冠古今", "前": "前不见古人后不",
    "后": "后宫佳丽三千人", "生": "生当作人杰死亦", "死": "死去元知万事空",
    "长": "长风破浪会有时", "短": "短歌行里对酒当", "低": "低头思故乡举头",
    "远": "远上寒山石径斜", "近": "近水楼台先得月", "深": "深林人不知明月",
    "浅": "浅草才能没马蹄", "清": "清风徐来水波兴", "浊": "浊酒一杯家万里",
    "红": "红豆生南国春来", "绿": "绿树村边合青山", "蓝": "蓝田日暖玉生烟",
    "紫": "紫气东来圣人出", "银": "银烛秋光冷画屏", "玉": "玉阶生白露夜久",
    "珠": "珠帘暮卷西山雨", "宝": "宝剑锋从磨砺出", "富": "富贵于我如浮云",
    "忙": "忙里偷闲且加餐", "闲": "闲来垂钓碧溪上", "冷": "冷月无声浸花枝",
    "热": "热血沸腾少年时", "暖": "暖风熏得游人醉", "凉": "凉风有信秋月无",
    "晴": "晴空一鹤排云上", "阴": "阴阴夏木啭黄鹂", "雾": "雾失楼台月迷津",
    "霜": "霜叶红于二月花", "露": "露从今夜白月是", "冰": "冰雪聪明人如玉",
    "火": "火树银花合星桥", "电": "电光石火一瞬间", "虹": "虹桥卧波水天长",
    "桥": "桥边红药年年知", "路": "路漫漫其修远兮", "船": "船到桥头自然直",
    "车": "车到山前必有路", "飞": "飞流直下三千尺", "走": "走马观花看世界",
    "笑": "笑看风云淡人生", "怒": "怒发冲冠凭栏处", "哀": "哀民生之多艰兮",
    "惊": "惊涛拍岸卷起千", "奇": "奇文共欣赏疑义", "灵": "灵台无计逃神矢",
    "魂": "魂牵梦萦故乡情", "神": "神州大地春满园", "仙": "仙人抚我顶结发",
    "佛": "佛光普照大地春", "道": "道可道非常道名", "魔": "魔高一尺道高丈",
    "鬼": "鬼斧神工造化奇", "鸟": "鸟宿池边树僧敲", "鱼": "鱼戏莲叶间东西",
    "虫": "虫声新透绿窗纱", "蝶": "蝶恋花开春意浓", "蜂": "蜂蝶纷纷过墙去",
    "燕": "燕子来时新社雨", "雁": "雁字回时月满西", "鹤": "鹤发童颜精神爽",
    "凤": "凤凰台上凤凰游", "龟": "龟虽寿犹有竟时", "虎": "虎啸龙吟震山林",
    "狼": "狼烟四起战鼓擂", "狐": "狐假虎威终被识", "兔": "兔走乌飞催人老",
    "猫": "猫儿偷腥嘴边油", "狗": "狗吠深巷中鸡鸣", "羊": "羊肠小道通幽处",
    "牛": "牛郎织女鹊桥会", "鹿": "鹿柴空山不见人", "象": "象牙塔里读书声",
    "鹰": "鹰击长空鱼翔浅", "鹏": "鹏程万里扶摇上", "鲲": "鲲鹏展翅九万里",
    "草": "草长莺飞二月天", "木": "木落雁南度北风", "根": "根深叶茂大树参",
    "枝": "枝上柳绵吹又少", "果": "果实累累丰收年", "实": "实事求是务实干",
    "种": "种瓜得瓜种豆得", "瓜": "瓜田李下避嫌疑", "豆": "豆蔻梢头二月初",
    "米": "米珠薪桂长安居", "茶": "茶余饭后话家常", "酒": "酒逢知己千杯少",
    "饭": "饭后百步走活九", "菜": "菜花黄时蝶双飞", "糖": "糖葫芦酸酸甜甜",
    "油": "油纸伞下丁香结",
}
CANGTOU_TEMPLATES = [
    "{c}字当头意气扬", "{c}来春色满人间", "{c}光潋滟映晴空",
    "{c}风徐来送清凉", "{c}月当空照大地", "{c}心一片在玉壶",
    "{c}梦成真笑开颜", "{c}情脉脉水悠悠", "{c}意盎然春满园",
    "{c}华正茂少年时",
]

REN_PIN_BANDS = [
    (95, "天选之人", "人品爆棚！今天抽卡出金、走路捡钱、好事排队来敲门。"),
    (85, "上上签", "运势极佳，适合表白、抽卡、提要求，成功率翻倍。"),
    (70, "上签", "顺风顺水，小事皆成，记得把好运分给群友一点。"),
    (55, "中上签", "稳中有升，踏实做事就有回报，别贪心。"),
    (40, "中签", "平平无奇的一天，适合摸鱼、干饭、早睡。"),
    (25, "中下签", "有点小倒霉，重要决定缓一缓，喝杯奶茶压压惊。"),
    (10, "下签", "诸事不宜，抽卡必歪，建议躺平装死，明天再战。"),
    (0, "下下签", "人品触底反弹中……今天只适合睡觉，醒来就是新的人生。"),
]

# 法定假日（主要节日，写死 2026-2027，以官方公布为准）
HOLIDAYS = [
    ("2026-01-01", "元旦"), ("2026-02-17", "春节"), ("2026-04-05", "清明节"),
    ("2026-05-01", "劳动节"), ("2026-06-19", "端午节"), ("2026-09-25", "中秋节"),
    ("2026-10-01", "国庆节"),
    ("2027-01-01", "元旦"), ("2027-02-06", "春节"), ("2027-04-05", "清明节"),
    ("2027-05-01", "劳动节"), ("2027-06-09", "端午节"), ("2027-09-15", "中秋节"),
    ("2027-10-01", "国庆节"),
]

QIELU_MEMES = {
    "切噜~": "你好呀~", "切噜": "你好", "切切噜": "谢谢", "噜切": "再见",
    "切噜切噜": "好可爱", "噜噜切": "饿了想干饭", "切噜噜": "我喜欢你",
    "噜切噜": "摸鱼中，勿扰", "切切切噜": "冲鸭！", "噜噜噜": "困了想睡觉",
}
QIELU_REVERSE = {v: k for k, v in QIELU_MEMES.items()}

# 日文展示: 与 REN_PIN_BANDS / QIELU_MEMES 同序一一对应, 数值种子不因语言改变
REN_PIN_BANDS_JA = [
    ("天選の人", "人品爆発！今日はガチャで当たりを引き、歩けばお金を拾い、良いことが列をなしてやって来る。"),
    ("大吉", "運勢絶好調。告白、ガチャ、お願い事に最適。成功率2倍。"),
    ("中吉", "順風満帆、小さなことはみな成る。幸運をみんなにも少し分けてあげて。"),
    ("小吉", "安定して上昇中。地道にやれば報われる。欲張らないで。"),
    ("吉", "平凡な一日。のんびり、ごはん、早寝に向いている。"),
    ("末吉", "少しついていない。大事な決断は少し待って、ミルクティーで落ち着こう。"),
    ("凶", "万事に不向き。ガチャはすり抜ける。今日は寝て過ごして、明日また戦おう。"),
    ("大凶", "人品は底を打って反発中……今日は寝るのにだけ向いている。目覚めれば新しい人生。"),
]
assert len(REN_PIN_BANDS_JA) == len(REN_PIN_BANDS)
QIELU_MEMES_JA = {
    "チェル〜": "こんにちは〜", "チェル": "こんにちは", "チェチェル": "ありがとう",
    "ルチェ": "さようなら", "チェルチェル": "かわいい",
    "ルルチェ": "お腹すいた、ごはん食べたい", "チェルル": "好きだよ",
    "ルチェル": "のんびり中、邪魔しないで", "チェチェチェル": "行くぞー！",
    "ルルル": "眠い、寝たい",
}
assert len(QIELU_MEMES_JA) == len(QIELU_MEMES)

SENSITIVE = ["赌博", "博彩", "色情", "裸聊", "代充", "刷单", "兼职日结",
             "加微信", "加qq", "加QQ", "私聊我", "返利", "贷款", "办证"]

POEM_IMAGERY = {
    "月": ["明月", "月华", "清辉", "桂魄"], "风": ["清风", "晚风", "春风", "长风"],
    "花": ["落花", "桃花", "梅花", "繁花"], "山": ["青山", "远山", "空山", "寒山"],
    "水": ["流水", "江水", "秋水", "碧水"], "春": ["春光", "春意", "春色", "阳春"],
    "秋": ["秋意", "秋风", "清秋", "金秋"], "雪": ["飞雪", "白雪", "暮雪", "残雪"],
    "雨": ["细雨", "夜雨", "春雨", "烟雨"], "云": ["白云", "流云", "暮云", "浮云"],
    "夜": ["长夜", "静夜", "良夜", "夜色"], "梦": ["旧梦", "清梦", "浮梦", "归梦"],
    "人": ["故人", "行人", "佳人", "归人"], "心": ["寸心", "素心", "归心", "痴心"],
    "default": ["清风", "明月", "落花", "流云", "远山", "流水"],
}
POEM_VERBS = ["照", "拂", "映", "伴", "随", "入", "临", "过"]
POEM_PLACES = ["小楼", "长亭", "江边", "林间", "桥头", "窗前", "山外", "天涯"]
POEM_FEELINGS = ["思故乡", "忆故人", "叹流年", "醉清风", "望归途", "听雨声", "看云起", "候归人"]
POEM_ENDINGS = ["意悠悠", "梦难收", "水东流", "月如钩", "思无休", "泪空流", "共白头", "几时休"]

# ---------------------------------------------------------------- 状态
def default_state():
    return {"cooldowns": {}, "last_joke": {}, "bottles": [], "quotes": [],
            "essence": [], "suggests": [], "birthdays": {},
            "seq": {"bottle": 0, "quote": 0, "essence": 0, "suggest": 0},
            "daily": {}}

def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
        d = default_state()
        d.update(s)
        return d
    except Exception:
        return default_state()

def save_state(s):
    os.makedirs(DATA, exist_ok=True)
    tmp = STATE_PATH + f".tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_PATH)
    os.chmod(STATE_PATH, 0o600)

def adjust_coins(ctx, delta):
    """金币走 economy.py adjust；BATCH1_DRY_COINS=1 跳过。返回说明文本。"""
    if os.environ.get("BATCH1_DRY_COINS") == "1" and os.environ.get("BATCH1_FUN_STATE_PATH"):
        return f"（干跑模式，未实际发放 {delta} 金币）"
    try:
        r = subprocess.run(
            [sys.executable, ECONOMY, "adjust", "--name", ctx.get("name") or "群友",
             "--uid", str(ctx.get("uid") or ""), "--delta", str(delta)],
            capture_output=True, text=True, timeout=10, cwd=BASE)
        try:
            res = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:
            res = {}
        if res.get("ok"):
            return f"奖励 {delta} 金币已发放。"
        return f"（金币未到账：{res.get('error') or (r.stderr or r.stdout).strip()[:80]}）"
    except Exception as e:
        return f"（金币发放失败：{e}）"

def cooldown(state, key, seconds):
    now = time.time()
    last = state["cooldowns"].get(key, 0)
    if now - last < seconds:
        return int(seconds - (now - last)) + 1
    state["cooldowns"][key] = now
    return 0

def daily_count(state, key):
    today = _today().isoformat()
    d = state["daily"].setdefault(today, {})
    for k in list(state["daily"]):
        if k != today:
            del state["daily"][k]
    return d.get(key, 0)

def daily_inc(state, key):
    today = _today().isoformat()
    d = state["daily"].setdefault(today, {})
    d[key] = d.get(key, 0) + 1

def group_of(ctx):
    return str(ctx.get("group_key") or ctx.get("platform") or "default")

def seed_int(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16], 16)

def ok(text, image_path=None):
    r = {"ok": True, "text": text}
    if image_path:
        r["image_path"] = image_path
    return r

def err(msg):
    return {"ok": False, "error": msg}

def _is_ja(ctx):
    return (ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
            and (ctx.get("trigger_lang") == "ja" or ctx.get("platform") == "dc")))

# ---------------------------------------------------------------- 字体/图卡
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

def get_font(size):
    from PIL import ImageFont
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return None

def wrap_text(draw, text, font, max_w):
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if draw.textlength(cur + ch, font=font) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines

def make_card(title, big, body_lines, filename, accent=(255, 140, 66)):
    """生成图卡 PNG，返回路径；无字体/PIL 失败返回 None（降级纯文本）。"""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    f_title, f_big, f_body = get_font(44), get_font(120), get_font(34)
    if not f_title or not f_body:
        return None
    W, H = 800, 1000
    img = Image.new("RGB", (W, H), (255, 248, 238))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([24, 24, W - 24, H - 24], radius=36, outline=accent, width=6)
    d.rectangle([24, 24, W - 24, 150], fill=accent)
    tw = d.textlength(title, font=f_title)
    d.text(((W - tw) / 2, 62), title, font=f_title, fill=(255, 255, 255))
    y = 200
    if big:
        bw = d.textlength(big, font=f_big)
        d.text(((W - bw) / 2, y), big, font=f_big, fill=(60, 40, 20))
        y += 190
    for line in body_lines:
        line = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", line).strip()
        for sub in wrap_text(d, line, f_body, W - 140):
            lw = d.textlength(sub, font=f_body)
            d.text(((W - lw) / 2, y), sub, font=f_body, fill=(80, 60, 40))
            y += 52
        y += 10
    os.makedirs(IMG_DIR, exist_ok=True)
    path = os.path.join(IMG_DIR, filename)
    img.save(path, "PNG")
    return path

# ---------------------------------------------------------------- QR 纯 Python 实现
# 字节模式 / 纠错 M / 版本 1-10
_QR_EC_M = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]),
            4: (18, [(2, 32)]), 5: (24, [(2, 43)]), 6: (16, [(4, 27)]),
            7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
            9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)])}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30],
             6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46],
             10: [6, 28, 50]}
_QR_REMAINDER = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]

def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]

def _poly_mul(p, q):
    r = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        for j, b in enumerate(q):
            r[i + j] ^= _gf_mul(a, b)
    return r

def _rs_ec(data, n_ec):
    gen = [1]
    for i in range(n_ec):
        gen = _poly_mul(gen, [1, _GF_EXP[i]])
    res = list(data) + [0] * n_ec
    for i in range(len(data)):
        coef = res[i]
        if coef:
            for j in range(len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]

def qr_matrix(text):
    """返回 (version, matrix)；超长抛 ValueError。"""
    data = text.encode("utf-8")
    version = None
    for v in range(1, 11):
        n_ec, groups = _QR_EC_M[v]
        data_cw = sum(c * n for c, n in groups)
        count_bits = 8 if v <= 9 else 16
        if 4 + count_bits + len(data) * 8 <= data_cw * 8:
            version = v
            break
    if version is None:
        raise ValueError(f"内容太长（{len(data)} 字节），二维码上限 213 字节，缩短点再试")
    n_ec, groups = _QR_EC_M[version]
    data_cw = sum(c * n for c, n in groups)
    bits = []

    def push(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)
    push(len(data), 8 if version <= 9 else 16)
    for b in data:
        push(b, 8)
    cap = data_cw * 8
    push(0, min(4, cap - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    pad = [0xEC, 0x11]
    i = 0
    while len(bits) < cap:
        push(pad[i % 2], 8)
        i += 1
    codewords = []
    for i in range(0, cap, 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        codewords.append(byte)
    blocks, pos = [], 0
    for count, size in groups:
        for _ in range(count):
            blk = codewords[pos:pos + size]
            pos += size
            blocks.append((blk, _rs_ec(blk, n_ec)))
    final = []
    for i in range(max(len(b[0]) for b in blocks)):
        for blk, _ in blocks:
            if i < len(blk):
                final.append(blk[i])
    for i in range(n_ec):
        for _, ec in blocks:
            final.append(ec[i])
    final_bits = []
    for b in final:
        final_bits.extend((b >> k) & 1 for k in range(7, -1, -1))
    final_bits.extend([0] * _QR_REMAINDER[version])

    size = 17 + 4 * version
    m = [[None] * size for _ in range(size)]

    def finder(x0, y0):
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                x, y = x0 + dx, y0 + dy
                if not (0 <= x < size and 0 <= y < size):
                    continue
                if dx in (-1, 7) or dy in (-1, 7):
                    m[y][x] = False
                elif dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4):
                    m[y][x] = True
                else:
                    m[y][x] = False

    finder(0, 0)
    finder(size - 7, 0)
    finder(0, size - 7)
    for i in range(8, size - 8):
        m[6][i] = (i % 2 == 0)
        m[i][6] = (i % 2 == 0)
    centers = _QR_ALIGN[version]
    for iy, cy in enumerate(centers):
        for ix, cx in enumerate(centers):
            if (ix, iy) in ((0, 0), (0, len(centers) - 1), (len(centers) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    m[cy + dy][cx + dx] = max(abs(dx), abs(dy)) != 1
    for i in range(9):
        if m[8][i] is None:
            m[8][i] = False
        if m[i][8] is None:
            m[i][8] = False
    for i in range(8):
        if m[8][size - 1 - i] is None:
            m[8][size - 1 - i] = False
        if m[size - 1 - i][8] is None:
            m[size - 1 - i][8] = False
    m[size - 8][8] = True
    if version >= 7:
        for i in range(6):
            for j in range(3):
                m[i][size - 11 + j] = False
                m[size - 11 + j][i] = False
    idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for y in rows:
            for x in (col, col - 1):
                if m[y][x] is None:
                    bit = final_bits[idx] if idx < len(final_bits) else 0
                    idx += 1
                    if (y + x) % 2 == 0:
                        bit ^= 1
                    m[y][x] = bool(bit)
        upward = not upward
        col -= 2
    fmt_data = (0b00 << 3) | 0
    rem = fmt_data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    fmt = ((fmt_data << 10) | rem) ^ 0x5412
    fmt_bits = [(fmt >> i) & 1 for i in range(15)]  # LSB first
    pos1 = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    pos2 = [(size - 1 - i, 8) for i in range(8)] + \
           [(8, size - 15 + i) for i in range(8, 15)]
    for (x, y), b in zip(pos1, fmt_bits):
        m[y][x] = bool(b)
    for (x, y), b in zip(pos2, fmt_bits):
        m[y][x] = bool(b)
    m[size - 8][8] = True
    if version >= 7:
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vinfo = (version << 12) | rem
        for i in range(18):
            bit = bool((vinfo >> i) & 1)
            m[i // 3][size - 11 + i % 3] = bit
            m[size - 11 + i % 3][i // 3] = bit
    return version, [[bool(c) for c in row] for row in m]

def make_qrcode_png(text):
    version, matrix = qr_matrix(text)
    from PIL import Image
    scale, border = 12, 4
    n = len(matrix)
    img = Image.new("RGB", ((n + border * 2) * scale,) * 2, (255, 255, 255))
    px = img.load()
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            if cell:
                for dy in range(scale):
                    for dx in range(scale):
                        px[(x + border) * scale + dx, (y + border) * scale + dy] = (0, 0, 0)
    os.makedirs(IMG_DIR, exist_ok=True)
    name = "qr_" + hashlib.sha256(text.encode()).hexdigest()[:12] + ".png"
    path = os.path.join(IMG_DIR, name)
    img.save(path, "PNG")
    return version, path

# ---------------------------------------------------------------- 功能
def cmd_joke(state, ctx, arg):
    kind = arg.strip() or "笑话"
    banks = {"笑话": JOKES, "毒鸡汤": DUJITANG, "彩虹屁": CAIHONGPI}
    if kind not in banks:
        return err("用法：/笑话、/毒鸡汤、/彩虹屁，选一个")
    wait = cooldown(state, f"joke:{ctx.get('uid')}", 10)
    if wait:
        return err(f"太快啦，{wait} 秒后再来一条")
    bank = banks[kind]
    key = f"{ctx.get('uid')}:{kind}"
    last = state["last_joke"].get(key, -1)
    idx = random.randrange(len(bank))
    while len(bank) > 1 and idx == last:
        idx = random.randrange(len(bank))
    state["last_joke"][key] = idx
    return ok(bank[idx])

def cmd_renpin(state, ctx, arg):
    today = _today()
    value = seed_int(ctx.get("uid"), today.isoformat(), "renpin") % 101
    idx = next(i for i, b in enumerate(REN_PIN_BANDS) if value >= b[0])
    band = REN_PIN_BANDS[idx]
    if _is_ja(ctx):
        name = ctx.get("name") or "メンバー"
        title_ja, body_ja = REN_PIN_BANDS_JA[idx]
        text = (f"🔮 {name}の今日のおみくじ：{value}/100【{title_ja}】\n{body_ja}\n"
                f"（{today.isoformat()}、1日1回、また明日）")
        path = make_card("今日のおみくじ", f"{value}",
                         [f"【{title_ja}】", body_ja, f"{name} · {today.isoformat()}"],
                         f"renpin_{hashlib.sha256(str(ctx.get('uid')).encode()).hexdigest()[:10]}_{today.isoformat()}_ja.png")
        return ok(text, path)
    name = ctx.get("name") or "群友"
    text = (f"🔮 {name} 今日人品：{value}/100【{band[1]}】\n{band[2]}\n"
            f"（{today.isoformat()}，一天一签，明天再来）")
    path = make_card("今日人品", f"{value}",
                     [f"【{band[1]}】", band[2], f"{name} · {today.isoformat()}"],
                     f"renpin_{hashlib.sha256(str(ctx.get('uid')).encode()).hexdigest()[:10]}_{today.isoformat()}.png")
    return ok(text, path)

def cmd_cangtou(state, ctx, arg):
    word = re.sub(r"\s+", "", arg.strip())
    if not (2 <= len(word) <= 8):
        return err("藏头诗给 2-8 个字的词，比如：/藏头诗 春暖花开")
    if re.search(r"[ぁ-んァ-ヶー]", word):  # 日文折句: 假名开头逐行
        rng = random.Random(seed_int(word, _today().isoformat()))
        tails = ["の風がそっと吹く", "の空に星が光る", "の夢を抱いて歩く",
                 "の声が遠く響く", "の花が静かに咲く", "の月が夜を照らす"]
        lines = [c + rng.choice(tails) for c in word]
        return ok(f"📜 折句「{word}」\n" + "\n".join(lines))
    if not all("\u4e00" <= c <= "\u9fff" for c in word):
        return err("藏头诗要用汉字哦")
    rng = random.Random(seed_int(word, _today().isoformat()))
    lines = []
    for c in word:
        line = CANGTOU_LINES.get(c)
        if not line:
            line = rng.choice(CANGTOU_TEMPLATES).format(c=c)
        lines.append(line)
    return ok(f"📜 藏头诗「{word}」\n" + "\n".join(lines))

def cmd_qrcode(state, ctx, arg):
    text = arg.strip()
    if not text:
        return err("用法：/二维码 <文本或链接>")
    try:
        version, path = make_qrcode_png(text)
    except ValueError as e:
        return err(str(e))
    except Exception as e:
        return err(f"二维码生成失败：{e}")
    return ok(f"📱 二维码已生成（内容：{text[:40]}）", path)

def cmd_moyu(state, ctx, arg):
    today = _today()
    wd = ["一", "二", "三", "四", "五", "六", "日"][today.weekday()]
    to_weekend = 0 if today.weekday() >= 5 else 5 - today.weekday()
    if today.day <= 15:
        pay = today.replace(day=15)
    else:
        pay = (today.replace(day=28) + datetime.timedelta(days=4)).replace(day=15)
    to_pay = (pay - today).days
    next_holiday = None
    for ds, name in HOLIDAYS:
        d = datetime.date.fromisoformat(ds)
        if d >= today:
            next_holiday = (d, name)
            break
    idx = seed_int(ctx.get("uid"), today.isoformat(), "moyu") % 101
    lines = [f"📅 {today.isoformat()} 星期{wd}"]
    lines.append("🎉 今天就是周末，合法摸鱼！" if to_weekend == 0
                 else f"🏖️ 距离周末还有 {to_weekend} 天")
    lines.append("💰 今天发薪日（15号）！" if to_pay == 0
                 else f"💰 距离发薪日（15号）还有 {to_pay} 天")
    if next_holiday:
        d, name = next_holiday
        lines.append(f"🎊 距离{name}（{d.isoformat()}）还有 {(d - today).days} 天")
    lines.append(f"🐟 你今日摸鱼指数：{idx}/100" +
                 ("，天选摸鱼人！" if idx >= 85 else "，适合带薪发呆。" if idx >= 55
                  else "，今天怕是要认真干活了。"))
    lines.append("（假日日期以官方公布为准）")
    text = "\n".join(lines)
    path = make_card("摸鱼日历", f"{idx}", lines[1:-1] + [f"{today.isoformat()} 星期{wd}"],
                     f"moyu_{today.isoformat()}_{hashlib.sha256(str(ctx.get('uid')).encode()).hexdigest()[:8]}.png",
                     accent=(66, 165, 245))
    return ok(text, path)

def _qieluyu_decode(code):
    """切噜(切=0/噜=1)与チェル語(チェ=0/ル=1)两种字母都认, 每 token 8 位=1 字节。
    成功返回原文, 失败返回 None。"""
    tokens = [t for t in re.split(r"[~～〜\s]+", code) if t]
    if tokens and tokens[0] in ("切噜", "チェル"):
        tokens = tokens[1:]
    if not tokens:
        return None
    try:
        byts = bytearray()
        for t in tokens:
            if len(t) == 8 and all(c in "切噜" for c in t):
                bits = [1 if c == "噜" else 0 for c in t]
            else:
                bits, i = [], 0
                while i < len(t):
                    if t.startswith("チェ", i):
                        bits.append(0); i += 2
                    elif t[i] == "ル":
                        bits.append(1); i += 1
                    else:
                        raise ValueError
                if len(bits) != 8:
                    raise ValueError
            byte = 0
            for bit in bits:
                byte = (byte << 1) | bit
            byts.append(byte)
        return byts.decode("utf-8")
    except Exception:
        return None

def cmd_qieluyu(state, ctx, arg):
    text = arg.strip()
    ja = _is_ja(ctx)
    if not text:
        return err("使い方：/チェル語 <テキスト> でエンコード、/チェル語 解読 <チェル文> でデコード"
                   if ja else "用法：/切噜语 <文本> 编码；/切噜语 解 <切噜文> 解码")
    if ja:
        # 日文模式: チェル/切噜两种梗都给日文释义; 编码一律チェル語(チェ=0/ル=1)
        if text in QIELU_MEMES_JA:
            return ok(f"チェル語翻訳：「{text}」= {QIELU_MEMES_JA[text]}")
        if text in QIELU_MEMES:
            meaning = list(QIELU_MEMES_JA.values())[list(QIELU_MEMES).index(text)]
            return ok(f"チェル語翻訳：「{text}」= {meaning}")
        code = None
        for prefix in ("解読", "デコード", "解"):
            if text.startswith(prefix):
                code = text[len(prefix):].strip().lstrip("：:").strip()
                break
        if code is None and (text.startswith("チェル〜") or text.startswith("チェル~")
                             or text.startswith("切噜~") or text.startswith("切噜～")):
            code = text  # 编码文原样贴回直接解码
        if code is not None:
            if code in QIELU_MEMES_JA:
                return ok(f"チェル語翻訳：「{code}」= {QIELU_MEMES_JA[code]}")
            if code in QIELU_MEMES:
                meaning = list(QIELU_MEMES_JA.values())[list(QIELU_MEMES).index(code)]
                return ok(f"チェル語翻訳：「{code}」= {meaning}")
            plain = _qieluyu_decode(code)
            if plain is None:
                return err("このチェル語は解読できません。全部コピーできているか確認してください")
            return ok(f"チェル語翻訳：{plain}")
        if len(text) > 60:
            return err("長すぎます。チェル語は最大60文字までエンコードできます")
        tokens = []
        for b in text.encode("utf-8"):
            tokens.append("".join("ル" if (b >> k) & 1 else "チェ"
                                  for k in range(7, -1, -1)))
        return ok("チェル〜" + "〜".join(tokens))
    if text in QIELU_MEMES:
        return ok(f"切噜语翻译：「{text}」= {QIELU_MEMES[text]}")
    if text in QIELU_REVERSE:
        return ok(f"切噜语：「{text}」= {QIELU_REVERSE[text]}")
    if text.startswith("解"):
        code = text[1:].strip().lstrip("：:").strip()
        if code in QIELU_MEMES:
            return ok(f"切噜语翻译：「{code}」= {QIELU_MEMES[code]}")
        if code in QIELU_MEMES_JA:
            return ok(f"切噜语翻译：「{code}」= {QIELU_MEMES_JA[code]}")
        plain = _qieluyu_decode(code)
        if plain is None:
            return err("这串切噜语解不出来，检查一下是不是复制全了")
        return ok(f"切噜语翻译：{plain}")
    if len(text) > 60:
        return err("太长啦，切噜语最多编码 60 个字")
    tokens = []
    for b in text.encode("utf-8"):
        tokens.append("".join("噜" if (b >> k) & 1 else "切" for k in range(7, -1, -1)))
    return ok("切噜~" + "~".join(tokens))

def _bottle_filter(content):
    if not (2 <= len(content) <= 200):
        return "漂流瓶内容要 2-200 字"
    if re.search(r"https?://|www\.|\.com|\.cn|1[3-9]\d{9}|\d{6,}", content):
        return "漂流瓶里不能放链接/联系方式/长数字串"
    low = content.lower()
    if any(w.lower() in low for w in SENSITIVE):
        return "这内容不太合适，换一句吧"
    return None

def cmd_bottle(state, ctx, arg):
    text = arg.strip()
    uid = str(ctx.get("uid") or "")
    if text.startswith("扔"):
        content = text[1:].strip().lstrip("：:").strip()
        bad = _bottle_filter(content)
        if bad:
            return err(bad)
        wait = cooldown(state, f"bottle_throw:{uid}", 60)
        if wait:
            return err(f"扔太快啦，{wait} 秒后再扔")
        state["seq"]["bottle"] += 1
        state["bottles"].append({"id": state["seq"]["bottle"], "uid": uid,
                                  "content": content,
                                  "date": _today().isoformat(),
                                  "picked": 0})
        return ok("🍾 漂流瓶扔进海里啦，愿有缘人捞到它")
    if text.startswith("捞") or text == "":
        wait = cooldown(state, f"bottle_pick:{uid}", 30)
        if wait:
            return err(f"捞太快啦，{wait} 秒后再捞")
        pool = [b for b in state["bottles"] if b["uid"] != uid] or list(state["bottles"])
        if not pool:
            return err("海里还没有漂流瓶，先扔一个吧：/漂流瓶 扔 <内容>")
        b = random.choice(pool)
        b["picked"] = b.get("picked", 0) + 1
        return ok(f"🍾 捞到一个漂流瓶（{b['date']} 扔的）：\n「{b['content']}」")
    return err("用法：/漂流瓶 扔 <内容> 或 /漂流瓶 捞")

def _author_of(ctx):
    if ctx.get("quoted_name"):
        return ctx["quoted_name"]
    for m in ctx.get("mentions") or []:
        if not m.get("bot"):
            return m.get("name") or "群友"
    return ctx.get("name") or "群友"

def cmd_quote_add(state, ctx, arg):
    content = (ctx.get("quoted_text") or arg or "").strip()
    if not content:
        return err("引用一条消息再 /语录 收藏，或 /语录 收藏 <内容>")
    if len(content) > 300:
        return err("语录太长啦（上限 300 字）")
    state["seq"]["quote"] += 1
    q = {"id": state["seq"]["quote"], "group": group_of(ctx), "content": content,
         "author": _author_of(ctx), "adder_uid": str(ctx.get("uid") or ""),
         "adder_name": ctx.get("name") or "", "date": _today().isoformat()}
    state["quotes"].append(q)
    return ok(f"📖 语录 #{q['id']} 已收藏（{q['author']}）：「{content[:60]}」")

def _group_quotes(state, ctx):
    return [q for q in state["quotes"] if q["group"] == group_of(ctx)]

def cmd_quote_random(state, ctx, arg):
    qs = _group_quotes(state, ctx)
    if not qs:
        return err("本群还没有语录，引用消息 /语录 收藏 第一条吧")
    q = random.choice(qs)
    return ok(f"📖 语录 #{q['id']}：「{q['content']}」—— {q['author']}（{q['date']}）")

def cmd_quote_by(state, ctx, arg):
    name = arg.strip()
    if not name:
        return err("用法：/语录 查 <人名>")
    qs = [q for q in _group_quotes(state, ctx) if name in q["author"]]
    if not qs:
        return err(f"没找到「{name}」的语录")
    q = random.choice(qs)
    return ok(f"📖 {q['author']} 的语录 #{q['id']}：「{q['content']}」（共 {len(qs)} 条，随机一条）")

def cmd_quote_del(state, ctx, arg):
    m = re.search(r"\d+", arg)
    if not m:
        return err("用法：/语录 删除 <编号>")
    qid = int(m.group())
    q = next((x for x in state["quotes"] if x["id"] == qid), None)
    if not q:
        return err(f"没有语录 #{qid}")
    if not (q["adder_uid"] == str(ctx.get("uid") or "") or ctx.get("is_owner")
            or ctx.get("rule_break")):
        return err("只能删自己收藏的语录（或找主人）")
    state["quotes"].remove(q)
    return ok(f"🗑️ 语录 #{qid} 已删除")

def cmd_quote_list(state, ctx, arg):
    qs = _group_quotes(state, ctx)
    if not qs:
        return err("本群还没有语录")
    lines = [f"📖 本群语录（共 {len(qs)} 条，最近 10 条）"]
    for q in qs[-10:]:
        lines.append(f"#{q['id']} {q['author']}：「{q['content'][:40]}」")
    return ok("\n".join(lines))

def cmd_essence_add(state, ctx, arg):
    text = arg.strip()
    if text.startswith("投票"):
        return cmd_essence_vote(state, ctx, text[2:].strip())
    content = (ctx.get("quoted_text") or text).strip()
    if content.startswith("上墙") and not ctx.get("quoted_text"):
        content = content[2:].strip()
    if not content:
        return err("引用一条消息再 /精华 上墙，或 /精华 上墙 <内容>")
    if len(content) > 300:
        return err("精华内容太长啦（上限 300 字）")
    uid = str(ctx.get("uid") or "")
    if daily_count(state, f"essence_add:{uid}") >= 3:
        return err("今天提名精华已达上限（3 条），明天再来")
    daily_inc(state, f"essence_add:{uid}")
    state["seq"]["essence"] += 1
    e = {"id": state["seq"]["essence"], "group": group_of(ctx), "content": content,
         "author": _author_of(ctx), "proposer_uid": uid, "votes": [],
         "on_wall": False, "date": _today().isoformat()}
    state["essence"].append(e)
    return ok(f"🌟 精华提名 #{e['id']}：「{content[:60]}」—— {e['author']}\n"
              f"集齐 3 票上墙，群友发 /精华 投票 {e['id']} 附议（提名者不能投自己）")

def cmd_essence_vote(state, ctx, arg):
    m = re.search(r"\d+", arg)
    if not m:
        return err("用法：/精华 投票 <编号>")
    eid = int(m.group())
    e = next((x for x in state["essence"] if x["id"] == eid), None)
    if not e:
        return err(f"没有精华提名 #{eid}")
    if e["on_wall"]:
        return err(f"#{eid} 已经在精华墙上啦")
    uid = str(ctx.get("uid") or "")
    if uid == e["proposer_uid"]:
        return err("不能投自己的提名，拉群友来附议吧")
    if uid in e["votes"]:
        return err("你已经投过这一条啦")
    if daily_count(state, f"essence_vote:{uid}") >= 5:
        return err("今天投票已达上限（5 票）")
    daily_inc(state, f"essence_vote:{uid}")
    e["votes"].append(uid)
    if len(e["votes"]) >= 3:
        e["on_wall"] = True
        return ok(f"🏆 精华 #{eid} 集齐 3 票，正式上墙！\n「{e['content']}」—— {e['author']}")
    return ok(f"✅ 已附议精华 #{eid}，现在 {len(e['votes'])}/3 票")

def cmd_essence_list(state, ctx, arg):
    g = group_of(ctx)
    wall = [e for e in state["essence"] if e["group"] == g and e["on_wall"]]
    pending = [e for e in state["essence"] if e["group"] == g and not e["on_wall"]]
    if not wall and not pending:
        return err("精华墙还空着，引用好消息 /精华 上墙 提名吧")
    lines = ["🌟 精华墙"]
    for e in wall[-10:]:
        lines.append(f"#{e['id']} 「{e['content'][:60]}」—— {e['author']}")
    if pending:
        lines.append("— 待附议 —")
        for e in pending[-5:]:
            lines.append(f"#{e['id']} 「{e['content'][:40]}」{len(e['votes'])}/3 票")
    return ok("\n".join(lines))

def cmd_suggest_add(state, ctx, arg):
    content = arg.strip()
    if not (2 <= len(content) <= 300):
        return err("用法：/建议 <内容>（2-300 字）")
    state["seq"]["suggest"] += 1
    s = {"id": state["seq"]["suggest"], "group": group_of(ctx), "content": content,
         "uid": str(ctx.get("uid") or ""), "name": ctx.get("name") or "群友",
         "votes": [], "status": "待处理", "date": _today().isoformat()}
    state["suggests"].append(s)
    return ok(f"📮 建议 #{s['id']} 已收进建议箱，群友可 /建议 投票 {s['id']} 支持")

def cmd_suggest_list(state, ctx, arg):
    ss = [s for s in state["suggests"] if s["group"] == group_of(ctx)]
    if not ss:
        return err("建议箱还空着")
    lines = ["📮 建议箱"]
    for s in ss[-10:]:
        lines.append(f"#{s['id']} [{s['status']}] {s['content'][:50]}"
                     f"（{s['name']}，{len(s['votes'])} 票）")
    return ok("\n".join(lines))

def cmd_suggest_vote(state, ctx, arg):
    m = re.search(r"\d+", arg)
    if not m:
        return err("用法：/建议 投票 <编号>")
    sid = int(m.group())
    s = next((x for x in state["suggests"] if x["id"] == sid), None)
    if not s:
        return err(f"没有建议 #{sid}")
    if s["status"] != "待处理":
        return err(f"建议 #{sid} 已{s['status']}")
    uid = str(ctx.get("uid") or "")
    if uid in s["votes"]:
        return err("你已经支持过这条建议啦")
    s["votes"].append(uid)
    return ok(f"✅ 已支持建议 #{sid}，现在 {len(s['votes'])} 票")

def cmd_suggest_close(state, ctx, arg):
    if not (ctx.get("is_owner") or ctx.get("rule_break")):
        return err("只有主人能采纳/拒绝建议")
    m = re.search(r"(\d+)\s*(采纳|拒绝)", arg)
    if not m:
        return err("用法：/建议 处理 <编号> 采纳|拒绝")
    sid, action = int(m.group(1)), m.group(2)
    s = next((x for x in state["suggests"] if x["id"] == sid), None)
    if not s:
        return err(f"没有建议 #{sid}")
    s["status"] = "已采纳" if action == "采纳" else "已拒绝"
    return ok(f"📮 建议 #{sid} 已{action}：「{s['content'][:60]}」")

def cmd_birthday_set(state, ctx, arg):
    m = re.fullmatch(r"(\d{1,2})[-/.月](\d{1,2})日?", arg.strip())
    if not m:
        return err("用法：/生日 登记 MM-DD，比如 /生日 登记 03-15（只存月日）")
    month, day = int(m.group(1)), int(m.group(2))
    try:
        datetime.date(2024, month, day)
    except ValueError:
        return err("这个日期不存在，检查一下月日")
    uid = str(ctx.get("uid") or "")
    rec = state["birthdays"].get(uid)
    first = rec is None
    if first:
        rec = {"name": ctx.get("name") or "群友", "groups": [], "rewarded": False}
        state["birthdays"][uid] = rec
    rec["month"], rec["day"] = month, day
    rec["name"] = ctx.get("name") or rec["name"]
    g = group_of(ctx)
    if g not in rec["groups"]:
        rec["groups"].append(g)
    msg = f"🎂 生日已登记：{month:02d}-{day:02d}，到时候群里给你庆生"
    if first and not rec.get("rewarded"):
        rec["rewarded"] = True
        msg += "\n" + adjust_coins(ctx, 20)
    return ok(msg)

def _group_birthdays(state, ctx):
    g = group_of(ctx)
    return {u: r for u, r in state["birthdays"].items() if g in r.get("groups", [])}

def cmd_birthday_list(state, ctx, arg):
    today = _today()
    recs = [(r["day"], r["name"]) for r in _group_birthdays(state, ctx).values()
            if r["month"] == today.month]
    if not recs:
        return ok(f"🎂 本月（{today.month}月）本群没有登记生日的群友")
    recs.sort()
    return ok("🎂 本月生日：\n" + "\n".join(
        f"{today.month:02d}-{d:02d} {n}" for d, n in recs))

def cmd_birthday_today(state, ctx, arg):
    today = _today()
    names = [r["name"] for r in _group_birthdays(state, ctx).values()
             if r["month"] == today.month and r["day"] == today.day]
    if not names:
        return ok("🎂 今天本群没有人生日")
    return ok("🎂🎉 今天生日的是：" + "、".join(names) + "，生日快乐！")

def cmd_poem(state, ctx, arg):
    theme = arg.strip() or "月"
    if ctx.get("menu_lang") == "ja" or ctx.get("trigger_lang") == "ja":
        rng = random.Random(seed_int(theme, ctx.get("uid"), _today().isoformat()))
        imgs = ["桜の花びら", "春の風", "月の光", "星空", "朝の光", "夕焼け"]
        lines = [f"{theme}の{img}が舞う" if i % 2 == 0 else rng.choice(
            ["遠くの山に霞がかかる", "静かな夜に夢を見る", "心にそっと春が来る"])
            for i, img in enumerate(rng.sample(imgs, 4))]
        return ok(f"📜 「{theme}」（テンプレートで作った短い詩です）\n" + "\n".join(lines))
    if len(theme) > 10:
        return err("主题太长啦，给个短词比如：/作诗 秋月")
    rng = random.Random(seed_int(theme, ctx.get("uid"), _today().isoformat()))
    imagery = []
    for ch in theme:
        imagery.extend(POEM_IMAGERY.get(ch, []))
    if not imagery:
        imagery = POEM_IMAGERY["default"]
    lines = []
    for i in range(4):
        img = rng.choice(imagery)
        if i % 2 == 0:
            line = f"{img}{rng.choice(POEM_VERBS)}{rng.choice(POEM_PLACES)}{rng.choice(['边', '畔', '外', '中'])}"
        elif rng.random() < 0.5:
            line = f"{rng.choice(POEM_FEELINGS)}{rng.choice(POEM_ENDINGS)}"
        else:
            line = f"{theme[:2]}{rng.choice(POEM_FEELINGS)}{rng.choice(['时', '处', '里'])}"
        lines.append(line[:7].ljust(5, "兮") if len(line) < 5 else line)
    return ok(f"📜 《{theme}》（本地模板拼的，打油诗一首）\n" + "\n".join(lines))

# ---------------------------------------------------------------- 入口
COMMANDS = {
    "joke": cmd_joke, "renpin": cmd_renpin, "cangtou": cmd_cangtou,
    "qrcode": cmd_qrcode, "moyu": cmd_moyu, "qieluyu": cmd_qieluyu,
    "bottle": cmd_bottle,
    "quote_add": cmd_quote_add, "quote_random": cmd_quote_random,
    "quote_by": cmd_quote_by, "quote_del": cmd_quote_del,
    "quote_list": cmd_quote_list,
    "essence_add": cmd_essence_add, "essence_vote": cmd_essence_vote,
    "essence_list": cmd_essence_list,
    "suggest_add": cmd_suggest_add, "suggest_list": cmd_suggest_list,
    "suggest_vote": cmd_suggest_vote, "suggest_close": cmd_suggest_close,
    "birthday_set": cmd_birthday_set, "birthday_list": cmd_birthday_list,
    "birthday_today": cmd_birthday_today, "poem": cmd_poem,
}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    try:
        ctx = json.loads(a.ctx) if a.ctx else {}
    except Exception:
        print(json.dumps(err("ctx 不是合法 JSON"), ensure_ascii=False))
        return
    fn = COMMANDS.get(a.cmd)
    if not fn:
        print(json.dumps(err(f"未知命令 {a.cmd}"), ensure_ascii=False))
        return
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(IMG_DIR, exist_ok=True)
    lock_fd = os.open(LOCK_PATH, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        state = load_state()
        try:
            result = fn(state, ctx, a.arg or "")
        except Exception as e:
            result = err(f"出错了：{e}")
        save_state(state)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    print(json.dumps(result, ensure_ascii=False))

if __name__ == "__main__":
    main()
