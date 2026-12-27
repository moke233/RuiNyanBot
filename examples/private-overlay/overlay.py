#!/usr/bin/env python3
"""私有配置覆盖层加载器示例：公开 core 默认配置 + 私有目录覆盖。

约定（详见 docs/private-overlay.md）：
- 公开仓带默认配置与配置格式说明，拉下来用默认配置就能跑；
- 使用者把真实配置（群路由、信任名单、怼人目标、生成设置、
  定时任务口径等）和状态文件（经济账本等）放进约定的本地私有
  目录，.gitignore 挡住，不进公开仓；
- core 启动时私有覆盖默认：字典深合并，列表/标量整项替换；
- 私有目录不存在或某个文件缺失时，逐项回退默认，不报错；
- 覆盖报告只列被覆盖的键路径，不打印值（防凭证进日志）。

私有目录位置：环境变量 RUINYAN_PRIVATE_DIR，或仓根 private/。
切非智能体模式时把私有配置和状态拷过去就能跑，不用重写。

离线自测：python3 examples/private-overlay/overlay.py --selftest
"""
import copy
import json
import os
import sys
import tempfile


def deep_merge(defaults, override, path="", overridden=None):
    """字典深合并；列表/标量整项替换。overridden 收集被覆盖的键路径。"""
    if overridden is None:
        overridden = []
    if not isinstance(defaults, dict) or not isinstance(override, dict):
        if defaults != override:
            overridden.append(path or "(root)")
        return copy.deepcopy(override)
    merged = copy.deepcopy(defaults)
    for key, value in override.items():
        child = f"{path}.{key}" if path else key
        if key in merged:
            merged[key] = deep_merge(merged[key], value, child, overridden)
        else:
            merged[key] = copy.deepcopy(value)
            overridden.append(child)
    return merged


def load_overlay(defaults, private_dir=None, filename="config.json"):
    """defaults 是默认配置 dict；私有目录里 filename 存在则覆盖。

    返回 (生效配置, 被覆盖的键路径列表, 私有文件是否找到)。
    私有目录缺失/文件缺失 -> 原样返回默认配置，完整可跑。
    """
    private_dir = private_dir or os.environ.get("RUINYAN_PRIVATE_DIR")
    if not private_dir:
        return copy.deepcopy(defaults), [], False
    path = os.path.join(private_dir, filename)
    if not os.path.exists(path):
        return copy.deepcopy(defaults), [], False
    with open(path, encoding="utf-8") as f:
        override = json.load(f)
    overridden = []
    merged = deep_merge(defaults, override, overridden=overridden)
    return merged, overridden, True


def _selftest():
    defaults = {
        "groups": {"default_kind": "acg", "push_codes": False},
        "trust": {"user_hashes": []},
        "generation": {"image": {"who": "all", "daily_limit": 0},
                       "video": {"who": "all", "daily_limit": 5}},
        "schedule": {"codes_watch_minutes": 10},
    }

    # 1) 无私有目录：默认配置完整跑通（环境变量可能被外层设置，先清掉）
    saved = os.environ.pop("RUINYAN_PRIVATE_DIR", None)
    try:
        cfg, overridden, found = load_overlay(defaults)
    finally:
        if saved is not None:
            os.environ["RUINYAN_PRIVATE_DIR"] = saved
    assert cfg == defaults and overridden == [] and found is False
    cfg, _, found = load_overlay(defaults, private_dir="/不存在的目录")
    assert cfg == defaults and found is False

    # 2) 有私有目录：覆盖生效，未覆盖项保留默认，列表整项替换
    with tempfile.TemporaryDirectory() as tmp:
        private = {
            "groups": {"push_codes": True},
            "trust": {"user_hashes": ["YOUR_HASH_1", "YOUR_HASH_2"]},
            "generation": {"video": {"daily_limit": 2}},
            "providers": {"chat": {"api_key": "YOUR_API_KEY"}},
        }
        with open(os.path.join(tmp, "config.json"), "w",
                  encoding="utf-8") as f:
            json.dump(private, f)
        cfg, overridden, found = load_overlay(defaults, private_dir=tmp)
    assert found is True
    assert cfg["groups"] == {"default_kind": "acg", "push_codes": True}
    assert cfg["trust"]["user_hashes"] == ["YOUR_HASH_1", "YOUR_HASH_2"]
    assert cfg["generation"]["video"] == {"who": "all", "daily_limit": 2}
    assert cfg["generation"]["image"]["daily_limit"] == 0
    assert cfg["schedule"]["codes_watch_minutes"] == 10
    assert "groups.push_codes" in overridden
    assert "providers" in overridden
    # 覆盖报告只有键路径，不带值（防凭证进日志）
    assert all("YOUR_" not in o for o in overridden)

    print("overlay selftest OK：无私有目录默认跑通、有私有目录覆盖生效、"
          "深合并/列表替换/报告不带值")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
