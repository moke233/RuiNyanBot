# 像素画/滤镜/表情包/动图（core/image_tools）

本地轻量功能第三批：像素画/ASCII 字符画、图片滤镜、表情包制作、
GIF 文字弹跳。纯本地 Pillow 同步秒回（不进队列、不花积分）；
纯本地/非智能体模式装好 Pillow 就能跑，智能体/半智能体模式
指令与菜单不变，可在上面做文案/梗图创意等增强。

| 指令 | 功能 |
|---|---|
| `/像素画 [名字\|粗\|细\|ascii]` | 头像/图片转像素风；ascii 出字符画文本 |
| `/滤镜 胶片\|漫画网点\|故障\|老照片\|随机` | 给图片套滤镜 |
| `/表情包 文字` | 图片加字（上/下/中间），没图做文字卡 |
| `/表情包 拼图` / `/表情包 九宫格` | 多图拼格 / 单图切九宫格 |
| `/动图 [抖动\|彩虹] 文字` | GIF 文字弹跳表情 |

四语别名等价：日文 `/ドット絵` `/フィルター` `/スタンプ作成`
`/文字アニメ`、英文 `/pixel` `/filter` `/meme` `/bounce`、繁体
`/像素畫` `/濾鏡` `/表情包` `/動圖`。`/表情包` 原是 petpet 别名：
摸头/爬/贴贴等头像动图词仍转 `/petpet`，其余走加字/拼图。

## 用法与口径

- 带图发指令、先发指令再发图（10 分钟追问，参数先存本地，
  如先 `/滤镜 胶片` 再发图）、引用图片发指令都可以；也可以先发图
  再喊指令（QQ 官方引用不带附件时用同群同一人最近一张，
  30 分钟内，回复会注明）。
- 像素画取图顺序：附件/引用图 > @人的头像（TG/DC 桥能给）>
  本地头像库存按名字查（`data/reference/avatar_index.json`，
  自己维护、默认不带真实库存；QQ 官方机器人拿不到头像，库存没有
  就明说请对方发头像图，不乱猜）> 发送者头像 > 最近图。
- 所有人可用，每人冷却 10 秒（指定的人不受限）；输入图上限
  20MB，处理前缩到长边 ≤1600px 防大图拖慢秒回。
- 成品图存 `data/image_tools_archive/`（0600，滚动保留 200 张），
  同步回 `image_path` 由各桥发送；ASCII 字符画直接回文本。

## 依赖

Python 依赖只有 Pillow（面板卡图同款，安装组 `core` 已含）：

```bash
python3 tools/install.py --group core
# 等价于 pip install --target vendor Pillow
```

字体用系统 Noto Sans CJK（表情包/动图加字），没有时退 Pillow
默认字体（中文会变方块，建议装 `fonts-noto-cjk`）。

自检：`python3 core/image_tools.py selfcheck`（Pillow/字体两项）；
本地直测：`python3 core/image_tools.py process --arg 'pixel /path/a.jpg'`
（`filter /path/a.jpg 胶片`、`meme /path/a.jpg 今天也要加油`、
`meme - 今天也要加油` 无图文字卡、`bounce 加油` 同理）。

## 桥接/适配器契约

核心只认桥接已下载到本地的附件路径，不认指令参数里的路径
（防群友指任意文件），也不直接抓附件 URL（头像 URL 例外：
桥接给的 `avatar_url` 才抓，限 4MB/4 秒）。桥接把附件下载后填
ctx：`attachments`/`quoted_attachments`（每项含 `path`/`filename`）
或 `image_path`，再走 `batch1_dispatch.py` 正常分发。追问后发图
由桥接接住：`prompt_cmd` 为像素画/滤镜/表情包时，下一条带附件
的消息按该指令重新 dispatch（正文作参数）；追问后回文字同理
（滤镜名/表情包文字/动图文字/像素画名字）。QQ 同群最近图索引
写 `data/group_images.jsonl`，供先发图再喊指令时兜底，
不串群不串人。
