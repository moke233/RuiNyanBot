#!/usr/bin/env python3
"""纯本地安装脚本：能自动的自动装，授权受限/体积大的提示手动放。

- pip 包装进仓内 vendor/（pip install --target vendor），不污染系统
  Python；桥接/核心启动时把 vendor/ 加进 sys.path 即可。
- 音源/音色库不硬塞、不打包本体：只给获取链接、目标目录与授权标注，
  使用者手动下载放好。下载链接过期也没关系——自检认文件不认来源，
  手动下好放到指定目录即可补齐，不必改代码（tools/selfcheck.py）。
- 装完跑自检，缺什么如实列明。

用法：
  python3 tools/install.py --dry-run          只看将要执行的命令与手动清单
  python3 tools/install.py                    装全部 pip 组到 vendor/
  python3 tools/install.py --group core,ws    只装指定组
  python3 tools/install.py --list             列依赖清单与授权
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(ROOT, "vendor")

# pip 组：组名 -> [(包名, 用途)]
PIP_GROUPS = {
    "core": [("Pillow", "面板卡图渲染")],
    "qq-voice": [("pilk", "QQ 语音条 silk 转码，装 vendor/；缺失时语音条"
                           "发不出要如实报错，不要误归因主动发言没开")],
    "ws": [("websockets", "OneBot 反向 WebSocket 适配器")],
    "discord": [("discord.py", "Discord 适配器")],
    "arrange": [("mido", "编曲 MIDI 生成")],
    "light": [("python-docx", "文档转换/提表格（docx 读写）"),
              ("openpyxl", "文档转换/图表读 xlsx")],
    "media": [("faster-whisper", "转文字/字幕本地 Whisper 转写"
               "（CTranslate2 int8 CPU 跑，模型另下见 core/media-tools.md）")],
}

# 手动资产：授权受限或体积大，不自动下载、不打包本体。
# check_paths 是自检认的候选位置（相对仓根，任一存在即算齐）；
# 放到别处也可以，改这里或用环境变量指过去，自检认文件不认来源。
MANUAL_ASSETS = [
    {
        "name": "OpenUtau-Chiaki 引擎 + CHiAKi 音源（唱歌默认音源）",
        "get": "https://github.com/chiakich/OpenUtau-chiaki/releases"
               "（下 CLI 包，内含 CHiAKi 音源；官方站 https://chiaki.ch ）",
        "target": "assets/openutau/（引擎）与 assets/singers/Chiaki/（音源）",
        "license": "免费，作品可商用，须标 credit「Vocal: CHiAKi "
                   "(DiffSinger)」；音源本身不可单独再分发/贩售，"
                   "分享贴官方下载页（以音源包内 terms 为准）",
        "check_paths": ["assets/openutau/OpenUtau.Cli",
                        "assets/singers/Chiaki",
                        "ou/OpenUtau.Cli", "singers/Chiaki"],
    },
    {
        "name": "三色零歌 / 三色彩歌（UTAU 中文备选音源）",
        "get": "官方站 https://harujpg.wixsite.com/sanshoku 的配布所"
               "（链接可能变动，以官网当前页面为准）",
        "target": "assets/singers/reika/ 与 assets/singers/ayaka/",
        "license": "免费非商用；作品公开时尽量在易确认处标音源名；"
                   "音源文件不可无联系再分发/贩售；商业活动相关用途"
                   "事前联系作者（以官网利用規約为准）",
        "check_paths": ["assets/singers/reika", "assets/singers/ayaka",
                        "singers/reika", "singers/ayaka"],
    },
    {
        "name": "FluidSynth + Fluid R3 GM 音色库（编曲渲染）",
        "get": "系统包管理器装 fluidsynth 与 fluid-soundfont-gm"
               "（如 apt install fluidsynth fluid-soundfont-gm），"
               "再把 FluidR3_GM.sf2 复制到目标目录持久化",
        "target": "assets/soundfonts/FluidR3_GM.sf2",
        "license": "Fluid R3 GM 为 MIT 授权（以包内 copyright 文件为准）",
        "check_paths": ["assets/soundfonts/FluidR3_GM.sf2",
                        "soundfonts/FluidR3_GM.sf2",
                        "/usr/share/sounds/sf2/FluidR3_GM.sf2"],
    },
    {
        "name": "faster-whisper base 模型（转文字/字幕，约142MB）",
        "get": "https://huggingface.co/Systran/faster-whisper-base"
               "（snapshot_download 到目标目录，命令见 core/media-tools.md；"
               "tiny 更省/small 更准也可，WHISPER_MODEL_DIR 指过去）",
        "target": "data/models/faster-whisper-base/（含 model.bin）",
        "license": "Whisper 权重 MIT（OpenAI），faster-whisper/CTranslate2 MIT",
        "check_paths": ["data/models/faster-whisper-base/model.bin"],
    },
    {
        "name": "tesseract（OCR 图片提字）",
        "get": "系统包管理器安装（如 apt install tesseract-ocr "
               "tesseract-ocr-chi-sim，日文图再加 tesseract-ocr-jpn）",
        "target": "PATH 里能找到 tesseract 即可",
        "license": "Apache-2.0",
        "check_paths": [],  # 靠 PATH 查，见 selfcheck 的 binaries
    },
    {
        "name": "LibreOffice（文档转换 PDF/Word/Excel 互转）",
        "get": "系统包管理器安装（如 apt install libreoffice），"
               "或从 libreoffice.org 下载",
        "target": "PATH 里能找到 soffice 即可",
        "license": "MPL-2.0",
        "check_paths": [],
    },
    {
        "name": "poppler 工具（pdf 提字/合并/拆分/渲染）",
        "get": "系统包管理器安装（如 apt install poppler-utils）",
        "target": "PATH 里能找到 pdftotext/pdfunite/pdfseparate/pdftoppm",
        "license": "GPL",
        "check_paths": [],
    },
    {
        "name": "ffmpeg（音视频转码/混音）",
        "get": "系统包管理器安装（如 apt install ffmpeg），"
               "或从 ffmpeg.org 下静态包放进 PATH",
        "target": "PATH 里能找到 ffmpeg 即可",
        "license": "LGPL/GPL（以所装构建为准）",
        "check_paths": [],  # 靠 PATH 查，见 selfcheck 的 binaries
    },
]


def pip_command(packages):
    return [sys.executable, "-m", "pip", "install",
            "--target", VENDOR] + packages


def print_manual():
    print("\n手动资产（授权受限/体积大，不自动下载、不打包本体）：")
    for a in MANUAL_ASSETS:
        print(f"\n- {a['name']}")
        print(f"  获取：{a['get']}")
        print(f"  放到：{a['target']}")
        print(f"  授权：{a['license']}")
    print("\n链接过期不用慌：手动下好放到上面目录即可，"
          "自检认文件不认来源（python3 tools/selfcheck.py）。")


def decode_b64_assets(dry_run=False):
    """成品素材 .b64 文本版解码还原（GitHub 文本通道用）。

    data/bear_layout 与 data/gallery 下每个成品另带同名 .b64；
    本体缺失时解码生成，已有本体不覆盖。认文件不认来源。
    """
    import base64
    done = []
    for sub in ("data/bear_layout", "data/gallery"):
        root = os.path.join(ROOT, sub)
        for dirpath, _dirs, files in os.walk(root):
            for fn in sorted(files):
                if not fn.endswith(".b64"):
                    continue
                src = os.path.join(dirpath, fn)
                dst = src[:-4]
                if os.path.exists(dst):
                    continue
                if dry_run:
                    done.append(dst + " (dry-run)")
                    continue
                data = base64.b64decode(open(src, encoding="utf-8").read())
                with open(dst, "wb") as f:
                    f.write(data)
                done.append(dst)
    return done


def main(argv):
    if "--list" in argv:
        for group, pkgs in PIP_GROUPS.items():
            for name, why in pkgs:
                print(f"[{group}] {name} —— {why}")
        print_manual()
        return 0

    groups = list(PIP_GROUPS)
    for i, a in enumerate(argv):
        if a == "--group" and i + 1 < len(argv):
            groups = [g.strip() for g in argv[i + 1].split(",") if g.strip()]
    unknown = [g for g in groups if g not in PIP_GROUPS]
    if unknown:
        print(f"未知组 {unknown}，可选：{list(PIP_GROUPS)}", file=sys.stderr)
        return 2
    packages = [name for g in groups for name, _ in PIP_GROUPS[g]]
    cmd = pip_command(packages)

    if "--dry-run" in argv:
        for p in decode_b64_assets(dry_run=True):
            print("将解码素材：", p)
        print("将执行（dry-run，未真装）：")
        print(" ", " ".join(cmd))
        for g in groups:
            for name, why in PIP_GROUPS[g]:
                print(f"  [{g}] {name} —— {why}")
        print_manual()
        print("\n装完自检：python3 tools/selfcheck.py")
        return 0

    for p in decode_b64_assets():
        print("已解码素材：", p)
    print("执行：", " ".join(cmd))
    rc = subprocess.call(cmd)
    if rc != 0:
        print(f"pip 安装失败（退出码 {rc}），看上面 pip 输出；"
              "网络/源问题换源重试，或手动 pip install --target vendor 包名。",
              file=sys.stderr)
        return rc
    print_manual()
    print("\n装完自检：python3 tools/selfcheck.py")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
