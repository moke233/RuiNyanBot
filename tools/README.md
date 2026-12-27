# tools：安装自检、数据同步、守护进程与看门狗

## sync_data.py —— 角色数据同步

原神/星铁/绝区零/崩坏三角色材料、攻略、别名表是本地数据集（`data/plugin/`），
秒回直接填，不临时抓网页；数据靠定期同步更新：

```bash
python3 tools/sync_data.py           # 从哔哩哔哩游戏 Wiki 同步全部
python3 tools/sync_data.py genshin   # 只同步原神（starrail/zzz/bh3 同理）
python3 tools/sync_data.py --check   # 只看本地规模/更新时间，不联网
```

- 同步保留 `aliases.json` 里运行时学到的别名（learned 段）。
- 角色数异常跌幅会拒绝覆盖，防止源站抽风冲掉本地数据。
- 本地查不到的角色，查询时会自动查 Wiki 补齐并存回本地，下次秒回。
- 建议每周同步一次，cron 示例（每周一凌晨 4 点）：

```cron
0 4 * * 1 cd /path/to/RuiNyanBot && python3 tools/sync_data.py >> sync.log 2>&1
```

寒霜/无尽的活动与熔炉数据（`data/wos_events.json`、`data/wos_furnace.json`）
是手工核实后落盘的静态数据，来源写在文件内，更新时改文件即可；
熊坑锚点等联盟自有参数在 `wos_events.json` 的 `bear_anchor_utc` 里填。

## scan_secrets.py —— 脱敏扫描

提交或打包前扫一遍，找疑似密钥、邮箱、手机号、长 ID、本机路径：

```bash
python3 tools/scan_secrets.py
```

有命中逐行列出，人工核查是误报还是真泄漏；退出码非 0 表示有命中。

## watchdog/ —— 桥接看门狗

每分钟巡检各桥接连接状态、掉线自动重启、QQ 沙箱回落恢复、
systemd unit 自愈，主+备双层防停摆。见
[`watchdog/README.md`](watchdog/README.md)。

## codes_daemon.py —— 兑换码巡检本地守护（零 token 空转）

本地守护进程跑 `core/codes_watch.py` 抓取去重比对：平时每
5 分钟一轮、前瞻直播时段每 1 分钟蹲守，各源错开带缓存失败
退避防限频；没新码只写日志不唤醒智能体，有新码才写唤醒队列
`data/codes_wake_queue.jsonl`（智能体润色推送，或脚本模板直发
兜底）。看门狗盯进程挂了自动拉起，systemd 单元模板见
`tools/systemd/codes-daemon.service.example`。推送失败自动
暂停、旧码复活、按群路由等规则都在 codes_watch 里不变。

```bash
python3 tools/codes_daemon.py --once --dry-run  # 单轮干跑验证
python3 tools/codes_daemon.py --live            # 常驻真发
```

这也是纯本地模式定期抓取三类的样板：数据同步（低频）、时效
巡检（中频、前瞻加密）、实时查询（指令触发现查，不预抓）；
频率开关可配，全关（`--enabled 0`）只剩本地数据秒回。


## install.py / selfcheck.py —— 纯本地安装与自检

```bash
python3 tools/install.py --dry-run   # 只看将装什么与手动清单
python3 tools/install.py             # 自动装能自动的（pip 包进 vendor/、素材 .b64 解码）
python3 tools/selfcheck.py           # 装完自检，缺什么如实列明
```

授权受限或体积大的（音源/音色库）不硬塞：安装脚本给获取链接、
目标目录与授权标注，手动放好即可；自检认文件不认来源，链接
过期手动补齐不用改代码。
