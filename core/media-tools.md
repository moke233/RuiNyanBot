# 转文字 + 字幕 + 压缩视频（core/media_tools）

本地轻量功能第二批：语音转文字、字幕生成、视频压缩/截 GIF。
纯本地（非智能体）模式装好依赖+模型就能跑；智能体/半智能体模式
指令与菜单不变，可在上面做摘要/翻译/润色等增强。

| 指令 | 功能 |
|---|---|
| `/转文字 [中文\|日语\|英语\|自动]` | 语音/音频/视频本地 Whisper 转稿（长稿发 txt 文件） |
| `/字幕 [srt\|vtt\|txt] [语言] [硬字幕]` | 视频/音频出字幕文件；硬字幕另烧一版带字幕 mp4 |
| `/压缩视频 [10MB\|720p\|480p\|GIF 起始秒 时长秒]` | ffmpeg 压到目标大小/分辨率，或截 GIF |

四语别名等价：日文 `/文字起こし` `/字幕作成` `/動画圧縮`、英文
`/transcribe` `/subtitle` `/compress-video`、繁体 `/轉文字` `/字幕`
`/壓縮影片`。

## 用法与口径

- 先发指令再把音频/视频发给机器人（10 分钟追问），或带附件发指令，
  或引用一条音频/视频发指令；也可以先发文件再喊指令（QQ 官方引用
  不带附件时用同群同一人最近发的一条，30 分钟内，回复会注明）。
- 转文字/字幕最长 10 分钟，压缩源最长 30 分钟，文件上限 50MB
  （各桥接下载上限更低：QQ/TG 20MB、DC 25MB，以桥接为准）。
- 所有人可用，每人冷却 60 秒（指定的人不受限）；全局单任务串行
  队列（CPU 有限，转写/转码不并行抢），等待满 3 个婉拒。
- 字幕长句按标点拆条（一条约 ≤6 秒/24 字）；压缩目标大小走码率
  控制，超了自动降码率重压一次，码率太低先降分辨率。
- 投递复用 `core/sing.py` 通道：QQ 群文件/被动回复文件、主人私聊
  文件；TG/DC 写 `data/sing_queue.jsonl` 各桥消费。

## 依赖与模型获取（不打包本体）

系统依赖：`ffmpeg`/`ffprobe`（解码、压缩、GIF、硬字幕烧录需
libass，发行版 ffmpeg 一般自带）。

Python 依赖（装进仓内 `vendor/`，不污染系统）：

```bash
python3 tools/install.py --group media
# 等价于 pip install --target vendor faster-whisper
```

模型：faster-whisper **base int8**（约 142MB，CPU 可承受；7.5 秒
中文语音实测约 3.3 秒转完含加载）。下载到 `data/models/`：

```bash
PYTHONPATH=vendor python3 -c "from huggingface_hub import snapshot_download; \
  snapshot_download('Systran/faster-whisper-base', \
    local_dir='data/models/faster-whisper-base')"
```

- 授权：Whisper 权重 MIT（OpenAI），faster-whisper / CTranslate2 MIT。
- 自检认文件不认来源：链接过期时手动下好模型目录（须含
  `model.bin`/`config.json`/`tokenizer.json`）放到
  `data/models/faster-whisper-base/` 即可，不必改代码。
- 换模型：`WHISPER_MODEL_DIR` 指到任意 faster-whisper 模型目录
  （tiny 约 75MB 更快更省、中文准确率差一截；small 约 480MB 更准
  更慢）；或 `WHISPER_MODEL=tiny|base|small` 走 HuggingFace 缓存名
  （首次运行自动下载）。
- 注意：faster-whisper 1.2.x 与 PyAV 19 的解码接口不兼容，本模块
  用 ffmpeg 解 16k 单声道 wav 后喂 numpy 数组，绕开 PyAV 解码，
  不受影响。

自检：`python3 core/media_tools.py selfcheck`（ffmpeg/ffprobe/
faster-whisper/模型四项）；本地直测：
`python3 core/media_tools.py process --arg 'transcribe /path/a.mp3'`
（`subtitle /path/v.mp4 硬字幕`、`compress /path/v.mp4 1MB`、
`compress /path/v.mp4 GIF 0 3` 同理）。

## 桥接/适配器契约

核心只认桥接已下载到本地的附件路径，不认指令参数里的路径（防群友
指任意文件），也不直接抓附件 URL（防 SSRF）。桥接把附件下载后填
ctx：`media_path`/`media_name`，或 `attachments`/`quoted_attachments`
列表（每项含 `path`/`filename`），再走 `batch1_dispatch.py` 正常
分发。追问后发媒体由桥接接住：`prompt_cmd` 为转文字/字幕/压缩视频
时，下一条带附件的消息按该指令重新 dispatch（正文作参数）。
QQ 同群最近媒体索引写 `data/group_media.jsonl`
（group_openid/sender_uid 哈希/path/filename/at），供引用不带附件
时兜底，不串群不串人。
