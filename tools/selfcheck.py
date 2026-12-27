#!/usr/bin/env python3
"""装完自检：缺什么如实列明，自检认文件不认来源。

只查文件存在与可导入，不查来源：下载链接过期时，使用者手动下好
放到指定目录（或候选目录任一处）即可补齐，不必改代码。

分两档：
- 必需项（Python 版本、核心文件）：缺了退出码 1，纯本地核心跑不起来。
- 可选项（pip 包、音源/音色库、ffmpeg/fluidsynth）：缺了只列明
  影响哪个功能，退出码仍为 0；加 --strict 时可选项缺失也退出码 1。

用法：
  python3 tools/selfcheck.py                 查本仓
  python3 tools/selfcheck.py --root /path    查指定目录（空目录会列明缺失）
  python3 tools/selfcheck.py --strict        可选项缺失也算失败
"""
import importlib
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from install import MANUAL_ASSETS  # noqa: E402

# 可选导入检查：模块名 -> (所属组, 影响说明)
IMPORT_CHECKS = {
    "PIL": ("core", "面板卡图渲染"),
    "pilk": ("qq-voice", "QQ 语音条 silk 转码（缺失要如实报错，"
                         "不要误归因主动发言没开）"),
    "websockets": ("ws", "OneBot 反向 WebSocket 适配器"),
    "discord": ("discord", "Discord 适配器"),
    "mido": ("arrange", "编曲 MIDI 生成"),
    "docx": ("light", "文档转换/提表格（docx 读写）"),
    "openpyxl": ("light", "文档转换/图表读 xlsx"),
    "faster_whisper": ("media", "转文字/字幕本地 Whisper 转写"
                       "（模型另下，见 core/media-tools.md）"),
}
BINARIES = {
    "ffmpeg": "音视频转码/混音",
    "fluidsynth": "编曲渲染（FluidSynth）",
    "tesseract": "OCR 图片提字",
    "soffice": "文档转换（LibreOffice）",
    "pdftotext": "pdf 提字/合并/拆分（poppler-utils）",
}
CORE_FILES = ["core/ruimiao_plugin.py", "core/templates.py",
              "providers/base.py", "providers/action_parse.py"]


def check(root):
    """返回 (必需项结果, 可选项结果)，每项 (名称, 是否齐, 说明)。"""
    required, optional = [], []

    ok = sys.version_info >= (3, 10)
    required.append((f"Python >= 3.10（当前 {sys.version.split()[0]}）",
                     ok, "" if ok else "升级 Python 后再跑"))

    for rel in CORE_FILES:
        exists = os.path.exists(os.path.join(root, rel))
        required.append((rel, exists,
                         "" if exists else "核心文件缺失，确认拉仓完整"))

    # vendor/ 里的包也要能导入（认文件不认来源：系统装的也算）
    vendor = os.path.join(root, "vendor")
    if os.path.isdir(vendor) and vendor not in sys.path:
        sys.path.insert(0, vendor)
    for mod, (group, why) in IMPORT_CHECKS.items():
        try:
            importlib.import_module(mod)
            optional.append((f"{mod}（{why}）", True, ""))
        except ImportError:
            pkg = {"PIL": "Pillow", "discord": "discord.py", "docx": "python-docx",
                   "faster_whisper": "faster-whisper"}.get(mod, mod)
            optional.append((
                f"{mod}（{why}）", False,
                f"python3 tools/install.py --group {group}"
                f"（或 pip install --target vendor {pkg}）"))

    for asset in MANUAL_ASSETS:
        if not asset["check_paths"]:
            continue
        found = None
        for rel in asset["check_paths"]:
            path = rel if os.path.isabs(rel) else os.path.join(root, rel)
            if os.path.exists(path):
                found = rel
                break
        optional.append((
            asset["name"], bool(found),
            f"在 {found}" if found else
            f"获取：{asset['get']}；放到：{asset['target']}；"
            f"授权：{asset['license']}"))

    for binary, why in BINARIES.items():
        found = shutil.which(binary)
        optional.append((f"{binary}（{why}）", bool(found),
                         found or "系统包管理器安装后放进 PATH"))
    return required, optional


def main(argv):
    root = os.path.dirname(HERE)
    strict = "--strict" in argv
    for i, a in enumerate(argv):
        if a == "--root" and i + 1 < len(argv):
            root = os.path.abspath(argv[i + 1])

    required, optional = check(root)
    print(f"自检目录：{root}")
    print("\n必需项：")
    for name, ok, note in required:
        print(f"  {'[齐]' if ok else '[缺]'} {name}"
              + (f" —— {note}" if note else ""))
    print("\n可选项（缺了只影响对应功能）：")
    for name, ok, note in optional:
        print(f"  {'[齐]' if ok else '[缺]'} {name}"
              + (f" —— {note}" if note else ""))

    req_missing = [n for n, ok, _ in required if not ok]
    opt_missing = [n for n, ok, _ in optional if not ok]
    print(f"\n结果：必需项缺 {len(req_missing)}，可选项缺 {len(opt_missing)}。")
    if req_missing:
        print("必需项不齐，纯本地核心跑不起来，先补上面标 [缺] 的必需项。")
        return 1
    if opt_missing and strict:
        print("--strict：可选项缺失也算失败，按上面说明逐项补齐"
              "（手动资产认文件不认来源，放对目录即可）。")
        return 1
    if opt_missing:
        print("核心可跑；可选项按需补（python3 tools/install.py --dry-run "
              "看自动/手动清单）。")
    else:
        print("全部齐全。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
