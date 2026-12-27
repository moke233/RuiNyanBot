#!/usr/bin/env python3
"""旧名兼容入口: 已改名 motion_comic_assets_build.py, 本文件只转发。"""
import os, runpy, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":
    runpy.run_module("motion_comic_assets_build", run_name="__main__")
