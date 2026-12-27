# 看门狗：桥接掉线自动恢复

机器人经常掉线、群里没反应才发现？这套看门狗每分钟巡检每个桥接的
真实连接状态，掉线自动重启，只在持续掉线或恢复时喊人。主看门狗 +
备用巡检双层，主的停摆了备的兜底。

## 为什么进程活着还会掉线（实测教训）

- **网关断了心跳还在刷**：桥接进程没死、心跳文件照常更新，但和
  平台的网关连接已经断了，群里就是没反应。健康判断必须看网关
  连接状态，不能只看进程在不在。Telegram 更坑：daemon 轮询失败时
  心跳照样每轮刷新，只看心跳能把 4 小时掉线盖住——必须看
  `connected`，断开后给 180 秒宽限等首个长轮询完成。
- **QQ 沙箱回落**：QQ 官方机器人被限频等原因会回落到沙箱环境，
  网关连着、健康看着正常，但群事件收不到。检测到 `api_base` 是
  沙箱时，清掉正式环境重试计时并重启，逼它重试正式环境。**节流
  5 分钟一次**，不然越重启越限频。重启瞬间可能漏一条群消息，
  取舍是漏一瞬好过整段收不到。
- **机器更换丢 unit**：虚拟机更换/重装后 `/etc/systemd/system`
  里的 unit 文件会消失，服务静默没了。所以 unit 文件本体放在
  workspace 里跟着仓库走，看门狗每次重启前先把 unit 从 workspace
  重装（cp + daemon-reload），unit 自愈。
- **短暂抖动别刷屏**：机器切换会让渠道短暂掉线又自愈。掉线先
  自动重启，持续超过 10 分钟才喊人，重复报警至少隔 2 小时；
  恢复只在报过警时才报。没报过警的抖动全程安静。

## 组成

| 文件 | 作用 |
|---|---|
| `bridge_watchdog.py` | 主巡检：判断健康、重启、沙箱恢复、报警节流，输出 `quiet` 或 `WAKE <说明>` |
| `bridge-watchdog.sh` | 外层脚本：跑主巡检，WAKE 时把说明交给 `WATCHDOG_WAKE_CMD` |
| `watchdog_backup.sh` | 备用巡检：主看门狗状态超过 5 分钟没更新就兜底跑一遍 |
| `watchdog_config.example.json` | 配置模板：通道开关、health 命令、unit、节流参数 |
| `systemd/` | 桥接 unit 模板 + 主/备看门狗 service/timer |

## 快速开始

```bash
cd tools/watchdog
cp watchdog_config.example.json watchdog_config.json
# 改配置：没有的渠道 enabled 改 false，health_cmd/unit/unit_file 换成自己的
python3 bridge_watchdog.py --config watchdog_config.json --dry-run   # 先干跑看判断对不对
```

health 命令约定：stdout 最后一行输出 JSON。网关类（QQ/Discord）需要
`bound`（或 `setup`，用 `ready_key` 指定）、`gateway_connected`、
`daemon_heartbeat_age_secs`；QQ 沙箱恢复还要 `api_base`。Telegram 类
需要 `bound`、`connected`、`disconnected_age_secs`、
`daemon_heartbeat_age_secs`。轮询类需要 `logged_in`、`last_poll_at`。
字段名对不上就改桥接的 health 输出，或者改脚本里的判断——判断逻辑
就几十行，照着自己的桥改。

装定时（systemd timer，二选一也可以用 cron/hook 每分钟跑
`bridge-watchdog.sh`）：

```bash
# 改 systemd/*.service 里的路径后
sudo cp systemd/bridge-watchdog*.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bridge-watchdog.timer bridge-watchdog-backup.timer
```

cron 版：

```cron
* * * * * WATCHDOG_CONFIG=/path/to/watchdog_config.json bash /path/to/tools/watchdog/bridge-watchdog.sh >> watchdog.log 2>&1
*/15 * * * * WATCHDOG_CONFIG=/path/to/watchdog_config.json bash /path/to/tools/watchdog/watchdog_backup.sh >> watchdog.log 2>&1
```

报警去向：给 `WATCHDOG_WAKE_CMD` 配一个从 stdin 读说明的命令
（发消息、喊 agent、写文件都行），不配就只打日志。

## 备用巡检

主看门狗靠 timer/cron/hook 每分钟跑，它自己也可能停摆（timer 没了、
脚本报错、机器换了）。备用巡检每 15 分钟查主看门狗状态文件
（`state_dir/state.json`）的更新时间，超过 5 分钟没更新就判定主
看门狗可能停了，直接兜底跑一遍主巡检并报警。

用智能体定时任务做备用巡检也可以，口径示例（每 15 分钟）：

> 检查各渠道是否在线（逐个跑 health 命令），同时看主看门狗状态
> 文件修改时间，超过 5 分钟未更新说明主看门狗可能停了，报告里
> 指出。渠道离线就重启对应 systemd 服务（unit 缺失先从 workspace
> 重装），复查 health，仍离线才报告。全部在线且状态新鲜就安静。
> 按需开启的公网隧道不要自动开、不要推地址。

## 适配自己的桥

- 通道类型四种：`gateway`（QQ/Discord 网关类）、`telegram`、
  `poll`（轮询类，只报警不重启）、`systemd`（纯服务，本地待命类）。
- 每个通道可单独 `enabled` 开关；`unit_file` 指向 workspace 里的
  unit 文件实现自愈，不需要就删掉。
- 按需开启的公网隧道**不要**放进 `systemd` 类型自动拉起，只放
  本地待命服务。
- 节流参数都在配置顶层：心跳超时、报警延迟、重复报警间隔、
  沙箱重试间隔，按自己情况调。

## 怎么验证恢复

1. 干跑：`--dry-run` 看 channels 判断和打算执行的重启动作对不对。
2. 真机：手动 `systemctl stop` 一个桥，等一分钟看它有没有被
   拉起来、状态文件变没变；再看日志有没有 WAKE（持续掉线满
   10 分钟才喊，短测试不该喊）。
3. 沙箱回落：QQ health 的 `api_base` 含 sandbox 时，5 分钟内
   最多重启一次，重启后 `api_base` 应切回正式环境。
