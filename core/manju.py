#!/usr/bin/env python3
"""旧名兼容入口: 已改名 motion_comic.py (动态漫), 本文件只转发。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from motion_comic import *  # noqa: F401,F403
from motion_comic import main

if __name__ == "__main__":
    main()
