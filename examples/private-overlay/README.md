# examples/private-overlay：私有配置覆盖层模板

公开 core 默认配置 + 私有目录覆盖的目录模板与加载器示例。
完整说明见 [docs/private-overlay.md](../../docs/private-overlay.md)。

```
private-overlay/
├── README.md                  本文件
├── overlay.py                 加载器示例（深合并/缺失回退/报告不带值）
├── defaults.example.json      默认配置形状示例（公开仓自带的那份长这样）
└── private.example/           复制成你的私有目录/私有仓再改占位符
    ├── gitignore.example      改名为 .gitignore，挡凭证与状态
    ├── config/
    │   ├── groups.example.json       群路由：批准群、推码口径
    │   ├── trust.example.json        信任名单（只存哈希）
    │   ├── diss.example.json         怼人目标（格式详见 examples/diss_config.example.json）
    │   ├── generation.example.json   生成设置（谁能用/冷却/每日上限）
    │   ├── providers.example.json    provider 选择（key/cookie 只填部署机器本地）
    │   └── schedule.example.json     定时任务口径
    └── state/
        └── README.md          状态文件（账本等）备份说明
```

用法：把 `private.example/` 复制到仓外或仓内 `private/`，
逐项改占位符，`RUINYAN_PRIVATE_DIR` 指向它；
凭证真值只填部署机器本地文件（0600），不进任何仓。

自测：`python3 examples/private-overlay/overlay.py --selftest`
