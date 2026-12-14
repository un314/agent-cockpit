# Open Source Attributions

This project distills architectural patterns from verified OSI-licensed open-source projects while keeping 100% pure Python 3.11+ standard-library implementation and zero third-party runtime dependencies.

## 开源致谢与出处清单（Open Source Attributions）

| 上游项目 | 原作者 / 链接 | 开源协议 | 吸收的精华与我们的优化 |
| :--- | :--- | :--- | :--- |
| `paperclip` | [paperclipai/paperclip](https://github.com/paperclipai/paperclip) | `MIT` | 吸收 `WhatNeedsMe` 主动待办聚合与公司级审批/阻塞优先排序思路，零算力直接复用本地 `tasks_v03.json` 账本 |
| `vibe-kanban` | [BloopAI/vibe-kanban](https://github.com/BloopAI/vibe-kanban) | `Apache-2.0` | 吸收看板驱动的任务流转与 `history + live` 事件流增量推送模型，用纯标准库 SQLite WAL + SSE 实现轻量闭环 |
| `openclaw` | [openclaw/openclaw](https://github.com/openclaw/openclaw) | `MIT` | 吸收统一主伙伴入口、多通道信号归一化与结构化事件流设计，剥离重型外部依赖并与本地三池配置打通 |
| `agent-autoloop` | [KKKKhazix/agent-autoloop](https://github.com/KKKKhazix/agent-autoloop) | `MIT` | 吸收 `limitedUntil` 熔断冷却表、防死循环跳数上限（`MAX_HOPS = 8`）与主动询问挂起（suspend-on-ask）卡片去重机制 |
| `awesome-design-md` | [VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md) | `MIT` | 吸收 Linear 深色画布与单主色焦点规范、Cursor 暖白浅色系统及五阶段时间线色板（`#dfa88f`/`#9fbbe0`/`#c0a8dd`/`#9fc9a2`/`#1f8a65`/`#cf2d56`） |
| `impeccable` | [pbakaus/impeccable](https://github.com/pbakaus/impeccable) | `Apache-2.0` | 吸收 `craft-floor` 反塑料设计约束：单一主操作层级、1px 发丝线分组列表、禁止堆砌阴影与卡片套娃、浏览器表面（滚动条/选区/光标）系统化定制 |

## License Screening Note

During upstream research and distillation, repositories reporting `Other` / `NOASSERTION` / unclear license terms were explicitly filtered out in accordance with the `oss-distill-synthesize` license compliance policy. Only verified `MIT` and `Apache-2.0` patterns were studied and adapted.
