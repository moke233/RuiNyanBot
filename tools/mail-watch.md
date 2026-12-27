# mail_watch_daemon.py —— 通用邮箱巡检本地守护（零 token 空转）

等某个重要回复（工单、申诉、审核结果之类）时，不用让智能体
定时醒来空查邮箱：本地守护进程按间隔调用你自备的查信命令，
没新信只写日志、更新状态文件；有新信才往唤醒队列写一条，
智能体被唤醒后再读信处理。平时零 token 消耗。

## 原理

1. 按配置的关键词列表（发件人域名、主题词、工单号等）逐个
   调用查信命令模板，合并去重。
2. 已见邮件 ID 存在状态文件 `mail_watch_status.json` 里；
   首次运行只把现有匹配邮件记为基线、不唤醒，避免旧信误报。
3. 之后出现的新邮件 ID 才算新信：往唤醒队列
   `mail_wake_queue.jsonl` 写一条，只含主题、发件人、时间、
   命中的关键词和一句摘要——**正文绝不进队列**，也不进状态
   文件。智能体醒来后按邮件 ID 自行读正文。
4. 查信失败只记日志和状态里的 `last_error`，常驻模式按
   `retry_delay_seconds` 退避重试，不刷屏、不误唤醒。

## 凭证口径（重要）

框架**不存邮箱账号密码、不直连 IMAP**。查信靠使用者自备的
命令：你自己的 IMAP 脚本、邮箱服务商 CLI 等都可以，只要它
能按关键词搜索并输出 JSON。凭证只放在你那个查信工具自己的
私有配置里（建议 0600 权限、不进任何仓库），本框架的配置
里只有命令模板和关键词；即便如此，真实配置（含个人工单号
等关键词）也不要提交进公开仓，只提交
`mail_watch_config.example.json` 这样的模板。

查信命令的输出约定（stdout）：JSON 列表，每项至少含
`uid`（或 `id` / `message_id`）、`from`、`subject`、`date`；
也接受 `{"messages": [...]}` 包装、JSONL，或纯文本逐行兜底
（每行当一封、整行作主题）。输出里带正文字段也会被丢弃。

一个最小的自备查信脚本长这样（IMAP 只读搜索，账号与授权码
从它自己的私有配置读，这里只示意接口形状）：

```bash
python3 /path/to/your_mail.py --json search "example.com" --limit 20
# -> [{"uid": "123", "from": "Support <noreply@example.com>",
#      "subject": "Your ticket reply", "date": "2026-01-01 09:00"}]
```

## 配置

复制模板改成自己的：

```bash
cp tools/mail_watch_config.example.json tools/mail_watch_config.json
```

| 字段 | 说明 |
|---|---|
| `check_command_template` | 查信命令模板，参数列表（推荐）或字符串；`{keyword}` 替换为当前关键词，`{python}` 替换为当前解释器 |
| `keywords` | 关键词列表：字符串直接交给查信命令匹配（发件人/主题/正文由命令决定）；也可写对象 `{"query": "...", "from_contains": [...], "subject_contains": [...]}` 在结果上再按发件人/主题过滤 |
| `schedule.mode` | `daily`（默认，每天 `daily_time` 查一次）或 `interval`（每 `interval_hours` 小时查一次） |
| `schedule.daily_time` | 每日查信时刻，默认 `10:05` |
| `schedule.timezone` | 排程时区，如 `Asia/Shanghai`；不配用机器本地时区（机器常是 UTC，「每日上午」记得配用户时区） |
| `schedule.interval_hours` | interval 模式间隔小时数，如 `2` |
| `schedule.active_hours` | interval 模式可选，只在白天查，如 `[8, 22]` |
| `schedule.retry_delay_seconds` | 查信失败后重试间隔，默认 1800 |
| `command_timeout_seconds` | 单次查信命令超时，默认 120（走代理隧道时给足） |
| `state_file` | 状态文件路径（已见 ID + 上次查信结果），默认 `mail_watch_status.json` |
| `wake_queue` | 唤醒队列 jsonl 路径，默认 `mail_wake_queue.jsonl` |
| `log_file` | 可选日志文件（同时打到 stdout） |

相对路径按配置文件所在目录解析。间隔怎么选：申诉/工单回复
一般不差几个小时，每日上午查一次最省（也少打扰邮箱服务商
限频）；真急的改 `interval` + `interval_hours: 2` +
`active_hours: [8, 22]` 白天两小时一查。

## 运行

```bash
# 离线自测（mock，不联网、不读真实配置）
python3 tools/mail_watch_daemon.py --selftest

# 真查一轮就退出（首次运行建基线）
python3 tools/mail_watch_daemon.py --config tools/mail_watch_config.json --once

# 干跑：真查但不写唤醒队列、不更新已见
python3 tools/mail_watch_daemon.py --config tools/mail_watch_config.json --once --dry-run

# 常驻（看门狗/systemd 拉起这个）
python3 tools/mail_watch_daemon.py --config tools/mail_watch_config.json --live
```

常驻启动时若上次查信已超期（daily 模式超过 26 小时、或
错过了今天的时点）会立即补查一轮；刚查过则等到下一个
时点，重启不会重复查、更不会重复唤醒。

看门狗拉起示例（进程不在就 nohup 拉起，日志追加；配置里
配了 `log_file` 就把重定向改成 `>/dev/null 2>&1`，二选一，
别两边写同一文件免得日志重复）：

```bash
pgrep -f "mail_watch_daemon.py.*--live" >/dev/null || \
  nohup python3 tools/mail_watch_daemon.py \
    --config tools/mail_watch_config.json --live \
    >> data/mail_watch_daemon.log 2>&1 &
```

智能体侧只需盯唤醒队列：有新行就读主题/发件人，按邮件 ID
用自己的查信工具读正文，再决定怎么回复用户；处理完把队列
文件截断或改名归档即可（已见 ID 在状态文件里，不会重报）。
