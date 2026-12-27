#!/usr/bin/env python3
"""大脑切换/凭证管理指令逻辑入口（实现见 providers/brain_menu.py）。

桥侧把 /大脑 /大脑帮助 /上传Cookie /删除凭证 /凭证状态 /测大脑
转发到 handle_command，ctx 带 from_owner/group_kind 认账号不认昵称。
同名模块用 importlib 按文件加载，避免 core/providers 循环导入。
"""
import importlib.util
import os
import sys

_impl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "..", "providers", "brain_menu.py")
_spec = importlib.util.spec_from_file_location("brain_menu_impl", _impl_path)
_impl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_impl)
handle_command = _impl.handle_command
handle_attachment = _impl.handle_attachment
handle_text = _impl.handle_text
render_help = _impl.render_help
render_help_zhipu = _impl.render_help_zhipu
render_help_kimi = _impl.render_help_kimi
help_sections = _impl.help_sections
ensure_state_config = _impl.ensure_state_config
render_menu = _impl.render_menu
render_status_table = _impl.render_status_table

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_impl._selftest())
    print(__doc__)
