#!/usr/bin/env python3
"""NoneBot 兼容层启动骨架：默认关，打开且环境就绪才拉起独立进程。

本骨架不自动安装 NoneBot2、不自动建虚拟环境：按需加装的定位就是
谁真要装插件谁自己装（步骤见同目录 README.md）。这里只做启动前
检查并如实报错；检查全过后打印将要执行的宿主命令（--exec 才真跑，
宿主入口 host_main.py 由装插件的人按 README 补齐/生成）。

崩了只重启兼容层：本进程独立于桥接本体，桥接侧用看门狗
（tools/watchdog/）单独盯它即可，不要把插件宿主塞进桥接进程。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from compat import list_plugins, load_config  # noqa: E402


def check(config):
    """返回问题列表；空列表表示可以拉起。"""
    problems = []
    if not config.get("enabled"):
        problems.append("兼容层默认关：确认要装第三方插件后，"
                        "在 config.json 里把 enabled 打开。")
        return problems
    venv_python = os.path.join(HERE, config.get("venv_dir", ".venv"),
                               "bin", "python")
    if not os.path.exists(venv_python):
        problems.append(
            f"虚拟环境不存在（{venv_python}）：先按 README 建兼容层"
            "自己的虚拟环境并装 NoneBot2，依赖不要装进本体环境。")
    plugins = list_plugins(config)
    if not plugins:
        problems.append("plugins/ 下还没有第三方插件：把要装的插件放进 "
                        "plugins/，依赖装虚拟环境，重启兼容层生效。")
    if not config.get("approved_groups"):
        problems.append("approved_groups 为空：兼容层只喂批准群事件，"
                        "先在 config.json 里填批准群。")
    return problems


def main():
    config = load_config()
    problems = check(config)
    if problems:
        for p in problems:
            print(f"[nonebot-compat] {p}")
        # 默认关是正常状态，退出码 0；打开了却没就绪才算失败
        return 0 if not config.get("enabled") else 1
    venv_python = os.path.join(HERE, config.get("venv_dir", ".venv"),
                               "bin", "python")
    host = os.path.join(HERE, "host_main.py")
    cmd = [venv_python, host]
    print("[nonebot-compat] 环境就绪，将拉起独立宿主进程：", " ".join(cmd))
    print("[nonebot-compat] 插件：", ", ".join(list_plugins(config)))
    if "--exec" not in sys.argv:
        print("[nonebot-compat] 骨架模式未真跑；补齐 host_main.py 后"
              "加 --exec 拉起（规格见 README.md）。")
        return 0
    if not os.path.exists(host):
        print("[nonebot-compat] host_main.py 还不存在：按 README 的"
              "宿主规格补齐后再 --exec。")
        return 1
    os.execv(venv_python, cmd)


if __name__ == "__main__":
    sys.exit(main())
