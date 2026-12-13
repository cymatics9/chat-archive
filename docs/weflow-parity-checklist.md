# WeFlow-Lite 对标验收表（微信 & QQ 双平台对等能力）

> 版本：`v2.0.0`  
> 验收基准：在无独立 WeFlow / QCE 安装、全新空数据库环境下，仅通过 **Chat Archive** 单一桌面客户端验证微信与 QQ 双平台核心能力对等。

| 对标能力项 | 微信 (`Weixin.exe 4.2.x`) 实现方式 | QQ (`QQNT 9.9.38`) 实现方式 | 双平台对等说明与代码位置 | 状态 |
| --- | --- | --- | --- | --- |
| 免外部工具一键连接账号 | 内置只读 `wechatauto-replica` (Apache-2.0) 自动检测运行中的微信、提取密钥并解密分片库 | 内置只读 QQNT SQLCipher 内存密钥读取 + WAL 事务合并 + `40800` Protobuf 解码 | 均不依赖第三方导出软件，不修改客户端二进制或用户原目录 (`collectors/wechat_collector.py`, `collectors/qq_collector.py`) | PASS |
| 可搜索私聊 / 群聊列表 | 展示全部微信私聊与群聊，支持关键词实时搜索、类型筛选、全选/清空 | 展示全部 QQ 私聊与群聊，支持按昵称/备注/群名/QQ号搜索及类型筛选 | 同一「采集与连接」工作区卡片统一选聊 (`CollectorPanel.tsx`) | PASS |
| 日期范围与媒体选择立即归档 | 支持全时段 / 年份 / 自定义日期与图片、视频、语音(`silk->wav`)、文件勾选，实时进度条 | 支持全时段 / 年份 / 自定义日期与图片、视频、语音、文件勾选，实时进度条 | 统一 `POST /api/collectors/archive-now` 与 `GET /api/collectors/tasks/{task_id}` | PASS |
| 定时自动增量同步 | 支持一键转为 `wechat_direct` 定时任务，支持暂停/恢复/立即执行/自动导出 | 支持一键转为 `qq_direct` 定时任务，支持暂停/恢复/立即执行/自动导出 | 兼容保留 `weflow_dir` 与 `qce_api` 高级模式 (`scheduler.py`, `SchedulerPanel.tsx`) | PASS |
| 跨包/增量去重与外部 ID 对齐 | 复用 `server_id` 对齐 ChatLab `platformMessageId` | 复用 `40001` 与 `40021` 对齐 QCE `id` / `peerUid` | 支持同包复导与直连/文件混合补全不重复 (`ingest.py`, `prove_qq_collector.py`) | PASS |
| 消息筛选与全文检索 | 支持会话内关键词、发送者、消息类型、日期区间、精确日、周×时、仅含媒体筛选，支持跨平台 FTS5 检索 | 支持同等全套发送者、类型、日期区间、精确日、周×时、仅含媒体筛选与跨平台 FTS5 检索 | 统一 `/api/conversations/{id}/messages`、`/senders` 与 `/api/search` (`search.py`) | PASS |
| 本地媒体查看与下载 | 支持图片点击放大灯箱、`<video>` 播放、`<audio>` 播放微信 WAV 语音、文件下载 | 支持图片点击放大灯箱、`<video>` 播放、`<audio>` 播放语音、文件下载 | 统一内容安全鉴权 `/api/media/*` 与 `MediaThumb.tsx` | PASS |
| 年度日历活跃热力图（可点击联动） | 按年渲染日历热力图，切换年份同步重绘；点击任意日期方块立即跳转该日消息 | 按年渲染日历热力图，切换年份同步重绘；点击任意日期方块立即跳转该日消息 | ECharts `calendar` 热力图，后端 `daily_heatmap` 与点击查询严格一致 (`ActivityHeatmaps.tsx`) | PASS |
| 7×24 周×时段热力图（可点击联动） | 周一至周日 × 0–23h 矩阵热力图，点击任意格立即过滤该星期与小时消息 | 周一至周日 × 0–23h 矩阵热力图，点击任意格立即过滤该星期与小时消息 | ECharts `heatmap`，后端 `weekday_hour_matrix` 与点击查询严格一致 (`ActivityHeatmaps.tsx`) | PASS |
| 个人年度报告 | 支持仅看微信或合并全部平台：总量、本方发言占比、趋势、类型分布、高频词、Top 好/群 | 支持仅看 QQ 或合并全部平台：总量、本方发言占比、趋势、类型分布、高频词、Top 好/群 | `GET /api/reports/personal` + `PersonalReportPanel.tsx` | PASS |
| 私聊双向 / 群聊报告 | 私聊本方 vs 对端发言字数对比条；群聊龙王榜、互动关系图与爆发时刻 | 私聊本方 vs 对端发言字数对比条；群聊龙王榜、互动关系图与爆发时刻 | `GET /api/reports/{id}` + `raw_payload_json.is_self` 精确双向统计 | PASS |
| 跨平台合并好友报告 | 支持将同一好友的微信与 QQ 私聊合并生成年度热力图与双平台占比，可随时撤销 | 同左 | `identity.py` + `CrossPlatformPanel.tsx` | PASS |
| 多格式离线快照与 WAL 备份恢复 | 同一 WAL 快照生成带媒体离线 HTML、JSON、Markdown、Excel；支持热备份与迁目录恢复 | 同左 | `export_formats.py`, `export_html.py`, `backup.py` | PASS |
| 可选 AI 洞察问答 | 默认关闭；配置云端 API Key 后按证据 `[M<id>]` 回答，每次外发前需用户确认 | 同左 | `ai_engine.py`, `AiAssistantPanel.tsx`（无本地大模型下载负担） | PASS |
