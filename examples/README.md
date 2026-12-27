# examples：配置示例

- `codes_state.example.json`：兑换码状态文件格式，复制为
  `data/codes_state.json` 使用。核心只读这个文件展示 `/兑换码`；
  码从哪来（手工填、自己写巡检脚本抓）由部署方决定，
  巡检与主动推送见 `core/codes_watch.py`（推送被拒自动暂停该群，`--resume-push` 恢复）。
- `codes_routing.example.json`：按群路由，复制为
  `data/codes_routing.json`，指定每个群 `/兑换码` 默认回哪几款游戏。
- `diss_config.example.json`：怼人（专属功能）配置模板，复制为
  `core/data/diss_config.json` 改占位符（真实配置含目标账号哈希，
  不要提交）；触发判断属上层逻辑，口径见 `core/diss.md`。

各平台适配器的配置示例在各自目录的 `config.example.json`，
复制为同目录 `config.json` 改占位符即可；`config.json` 已被
.gitignore 挡住，不要把真凭证提交进仓库。
- `generation_settings.example.json`：生成设置（唱歌/生视频/生图
  限谁/冷却/每日上限），复制为 `data/generation_settings.json`。
- `group_admin.example.json`：群管开关结构（默认全关、按群开）。
- `allow.example.json`：批准群与主人/信任名单结构（真实标识
  0600 存 `data/allow.json`，不要提交）。
- `private-overlay/`：私有配置覆盖层目录模板，见
  `docs/private-overlay.md`。
