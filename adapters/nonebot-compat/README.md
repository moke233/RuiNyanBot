# NoneBot 插件兼容层（按需加装，默认不带、默认关）

长尾插件不为凑全塞爆本体：已复刻的插件尽量完善，没复刻到的，
靠这层兼容按需装第三方 NoneBot2 插件。本目录是**规格 + 骨架**，
默认不带任何第三方插件、不装 NoneBot2；谁真有要装的插件，
谁按下面步骤装并验证。

注意与 `adapters/nonebot/` 的区别：那个是「把秒回核心做成
NoneBot 插件」装进别人的 NoneBot 项目；本目录反过来，
是「在本体内宿主第三方 NoneBot 插件」。

## 架构规格

```
桥接（QQ/TG/DC）──批准群事件──> compat.py 转换 OneBot 格式
                                      │
                        独立进程：NoneBot2 宿主（自己的虚拟环境）
                        加载 plugins/ 下第三方插件
                                      │
插件回复 send_group_msg ──> ReplyGate 闸门 ──> 转回桥接发送
```

- **独立进程 + 自己的虚拟环境**：配置 `enabled` 打开才拉起
  （`run_compat.py`）；插件依赖装虚拟环境，不进本体环境；
  崩了只重启兼容层，不拖垮桥接本体（看门狗单独盯它）。
- **只喂批准群事件**：桥接把批准群消息转 OneBot v11 群消息事件
  喂兼容层（`compat.bridge_event_to_onebot`）；未批准群直接丢弃，
  连主人在未批准群发的也不喂。
- **插件回复转回**：插件的 `send_group_msg` 过 `ReplyGate` 闸门
  （批准群 / 主动发言开关 / 同群防刷屏间隔）后转回桥接发送。
- **指令冲突**：同名指令内置优先；外装插件要覆盖内置指令，
  须在配置 `override_commands` 里逐条开（`compat.resolve_command`）。
- **插件定时/主动发言**：走同一套批准群与防刷屏口径，
  `proactive_enabled` 默认关，逐群批准后再开。
- **拿不到凭证与私人状态**：喂进去的事件只带群/用户/文本等
  插件必需字段，不带 token、cookie、账本、信任名单；
  插件目录与虚拟环境隔离在本目录下。

## 装一个插件的步骤（使用者自己做）

```bash
cd adapters/nonebot-compat
cp config.example.json config.json   # 改占位符，enabled 先别开
python3 -m venv .venv
.venv/bin/pip install nonebot2       # 及插件自己的依赖，都装虚拟环境
# 把第三方插件 .py 放进 plugins/
# 按下面宿主规格补 host_main.py
# config.json 里 enabled=true、填 approved_groups
python3 run_compat.py               # 先看检查结果
python3 run_compat.py --exec        # 真拉起独立宿主进程
```

重启兼容层 = 重启宿主进程，新插件/新依赖才生效。

## 宿主规格（host_main.py 要做的事）

骨架不预装 NoneBot2，宿主入口由装插件的人补齐，规格如下：

1. 在虚拟环境里初始化 NoneBot2，加载 `plugins/` 下插件；
2. 与桥接之间用本地通道（stdin/stdout 逐行 JSON 或 localhost
   socket，只绑 127.0.0.1）收发：入站是 compat.py 转好的
   OneBot 事件，出站是插件的 OneBot 动作；
3. 出站动作先过 `ReplyGate` 再交桥接，不要绕过闸门直发；
4. 宿主不读本体配置/凭证/状态文件，只认自己的 config.json。

## 文件

| 文件 | 内容 |
|---|---|
| `compat.py` | 事件转换、指令冲突判定、回复闸门、配置加载（可离线测） |
| `run_compat.py` | 启动骨架：默认关直接退出；打开但环境没就绪如实报错 |
| `config.example.json` | 配置模板（默认关） |
| `plugins/` | 第三方插件占位目录（默认空，只有说明） |

## 自测（离线，不装 NoneBot2）

```bash
python3 adapters/nonebot-compat/compat.py --selftest
python3 adapters/nonebot-compat/run_compat.py   # 默认关，提示后退出码 0
```
