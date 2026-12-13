# Chat Archive（微信 & QQ 统一本地聊天归档桌面应用 `v2.7.12`）

> **下载安装包**：前往 [GitHub Releases](https://github.com/cymatics9/chat-archive/releases/latest) 直接下载 `ChatArchive-Setup-2.7.12.exe`（Windows x64，双击即可安装；首次运行如遇 Windows SmartScreen 未知发布者提示，点击「更多信息 → 仍要运行」即可）。  
> **非商用许可声明**：本项目采用 **[PolyForm Noncommercial License 1.0.0](LICENSE)**，仅允许个人学习与非商业用途免费使用。**严禁任何形式的商业用途，包括但不限于倒卖安装包、付费代部署、套壳收费或集成至商业产品。**

Windows 桌面端支持微信 4.x 和 QQ（QQNT 9.9.x）只读直连、归档、检索与报告。无需单独安装或打开 WeFlow-Lite 或 QCE。

## 2.7.12 桌面操作

- 在「直连同步」勾选会话。仅选微信时点「立即归档」，包含 QQ 时点「刷新并归档」。按钮显示已选数量，点击一次即提交。QQ 会先更新列表并核对账号。刷新失败可以原地重试，账号切换或会话消失时需要重新选择。
- 外观、会话详情和热力图明细打开时，单击面板外的页面即可收起。调整图表配色时可以直接点其他图表旁的调色图标切换。
- 若 QQ 在本次刷新后又收到消息，程序会提示本次以刚刷新的数据为准，后续消息下次补入。普通的「刷新会话」只更新列表。
- 归档结果显示所选范围内本次实际读到的最后一条消息时间。点击「立即浏览已归档消息」直接打开该会话末页。归档完成时间与最后一条消息的发送时间可以不同。

- 点击左下角的调色盘，选择浅色、深色或跟随系统，再从 12 套配色中挑选。经典灰保留原有中性界面。自定义主题色、搭配色和背景色调后可从「我的配色」找回最近保存的一套。背景色调会轻微染色，让正文保持清晰。
- 点击报告右上角的调色盘打开「图表配色」，或将鼠标移到图表标题旁点击画笔。拖动取色，也可输入 6 位 HEX 色值。按「应用」保存，按 Esc 取消本次调整。浅色、深色分别记住 25 个颜色项。不同报告中的同类图表共用颜色，切换配色方案仍保留单独改过的颜色。
- 想撤销单项设置，在取色器下方点「跟随主题色」。想重置整套图表，点列表底部的「恢复本模式的图表配色」。这些偏好只影响本机桌面界面，离线 HTML 导出沿用原配色。

- 在会话右上角的「筛选消息 → 发送者」里搜索成员。按上下键移动、回车选择、Esc 返回上一级。列表中的数字为该成员在整个会话中的发言数，正文搜索、日期和消息类型可进一步缩小范围。
- 点击报告里的活跃小时可查看每天这个小时的消息。点击具体时段可查看对应的十分钟记录，包含起点、不包含终点。点击消息旁的箭头可回到原会话查看上下文。
- 点击发言排行中的人名，或在星图双击头像后选择「查看全部发言」。按月查看时只列出该月在报告范围内的发言，点击小时柱可继续筛选。
- 时段的消息总量包含通知。发言人数和成员发言数只包含有发送者的非系统消息，包含图片等非文字消息。旧版用群号代填的无发送者空记录保留在归档中，无需重新采集。

- 按 `Ctrl+K` 查找会话，按 `Ctrl+F` 搜索当前会话。列表上方的眼睛按钮可以隐藏消息摘要，重启后保留选择。
- 桌面端优先使用微信、QQ 联系资料对应的真实头像。首次加载及缓存超过一天后，会请求腾讯头像服务。QQ 请求包含用户或群号码，微信使用资料中的头像地址，不发送消息正文。可在「设置」关闭「从腾讯更新微信和 QQ 头像」，只使用本地缓存。资料缺失或地址失效时保留上次成功加载的头像，尚未缓存则显示单人或群组图标。
- 「报告 → 个人报告」默认只统计本人发出的非系统消息。点击「全部会话」可多选，切换成「全部消息」可查看这些会话的完整消息量，包含系统消息。热力图、详情、附件、排行榜和词频采用相同范围。筛选基于已归档记录。单独的「会话报告」保留双方消息。
- 打开会话报告或个人报告的「高频词」，选择前 20、50 或 100 名。展开按钮显示完整双栏排行，放大镜可查询未上榜的分词。点柱形查看发言人，点左侧头像或姓名筛选，点右侧摘录跳转到原消息。同一条消息用词两次记作 2 次、1 条。不同平台和账号分别计数。
- 榜单按正文分词统计，忽略单字、纯数字和停用词。系统提示、转发与小程序卡片、附件标签、@ 称呼和引用原文不参与词频。旧记录无结构化分段时按已保存的消息类型和可识别标记过滤。按完整分词检索，结果可能与按字串搜索不同。
- 启动时尝试用本机同一 QQ 账号的联系人资料补全仅显示号码的私聊名称。已保存的聊天正文不变。AI 页面点击「模型设置」才会展开配置。
- 悬停或右键消息可以收藏。收藏保存到当前归档库，首次打开旧库时自动创建收藏表。
- 从热词、搜索、收藏、互动或日期明细定位原文，阅读窗口会高亮原消息。向上或向下滚动可继续阅读整个会话的上下文，点「原消息」可回到起点。点左上角返回、按 Esc 或 Alt + ← 可回到刚才的筛选、页码和阅读位置。
- 在会话报告或个人报告的「日活跃趋势」上滚轮缩放，拖动下方时间轴或两端控制柄调整日期范围，点右上角放大图标居中查看。单击图内日期所在的竖列可看当天消息，年度图按月查看。聚焦图表后也可用左右键选择，按回车查看。日期之间没有已归档消息的天数显示为 0。
- 群报告的热力图可按日或时段查看消息。打开「群聊互动 → 动态星图」，悬停头像突出关联成员，单击锁定、双击查看群内个人报告。点连线查看双方互动并定位原文。拖动底部月份条或播放所选时段的最后 12 个月，点「全部」回到汇总。无发言月份保留为空。
- 星图的圆点在拖动时连续移动，松开后对齐最近月份。悬停可预览月份和发言数。聚焦时间轴后可用方向键逐月切换，Home 和 End 跳到首月和末月。
- 星图默认按双向回复与 @ 次数拉近成员距离。同一条发言同时回复和 @ 对方会记作两个动作。可切换「含相邻发言」加入两分钟内不同成员紧接的发言，这些发言未必互相回应。互动按发送月份归属，无法在报告范围内确定原文的回复不会连线。大群优先展示活跃成员和主要连线，可通过成员下拉框聚焦其他人。头像不可用时用姓名首字占位。
- 同步页面可以同时勾选两个平台的会话。进度和结果会自动滚到可见位置，进度查询中断时可点「重新查询」，无需再次提交。

### 文档与变更记录

> 详细安装、直连采集与备份恢复指南见 [`docs/windows-install-and-backup-guide.md`](docs/windows-install-and-backup-guide.md)，完整变更记录见 [`CHANGELOG.md`](CHANGELOG.md)。

## 目录结构

```text
chat-archive/
├── backend/                # Python 3.11+ FastAPI + SQLite (WAL) + jieba FTS5 核心
│   ├── pyproject.toml      # 后端包定义（FastAPI, uvicorn, jieba, pypinyin, openpyxl, wechatauto-replica）
│   ├── build_backend.py    # PyInstaller 单目录打包脚本 -> dist-backend/chat-archive-server/
│   ├── src/chat_archive/   # collectors, adapters, ingest, media, search, reports, word_variants,
│   │                       # star_map, avatars, identity, ai_engine, export_*, backup, scheduler, api, cli
│   └── tests/              # pytest 单元测试
├── frontend/               # React + TypeScript + Vite + Tailwind + ECharts + Cytoscape 桌面 UI
├── desktop/                # Electron + electron-builder Windows NSIS 桌面壳与安装包输出 (desktop/dist/)
├── scripts/                # 自动化回归与端到端验证脚本
├── docs/                   # Windows 安装与备份指南
├── data/                   # 默认工作区数据目录（已 .gitignore，不入库）
└── exports/                # 本地导出的离线归档包
```

## 桌面界面功能概览

1. **采集与连接**：内置微信 4.x 与 QQNT 9.9.x 只读直连采集器，搜索筛选私聊/群聊、勾选日期范围与媒体附件、一键立即归档或转为定时增量同步。
2. **消息浏览**：支持关键词、发送者、消息类型、日期区间、仅含媒体及热力图跳转条件筛选，内联渲染图片灯箱、视频、音频与文件下载。
3. **年度/群聊报告**：支持「当前会话报告」与「个人年度报告（微信 / QQ / 全部）」，配备可点击跳转明细的**年度日历活跃热力图**与 **7×24 周×时段热力图**、双向发言比例、发言排行与互动图谱，支持 **HTML / JSON / Markdown / Excel** 快照导出。
4. **跨平台合并**：手动合并/增删同一好友的微信与 QQ 身份，生成统一跨平台年度热力图与报告，支持随时撤销合并。
5. **AI 洞察问答**：可选开启（关闭时归档、搜索与报告完全可用）；支持用户自有云端 OpenAI 兼容 API（掩码保存 + 逐次确认门控）与本地回环兼容接口（无本地大模型下载负担）。
6. **定时归档**：配置 `wechat_direct` / `qq_direct` 直连定时同步（兼容 `weflow_dir` / `qce_api`）、周期、自动导出与启动故障自愈。
7. **归档记录**：保留手动导入历史 ChatLab / QCE 导出包入口与逐条对账批次明细。
8. **全局检索**：支持关键词全文检索及无关键词纯按平台/日期/星期×小时/消息类型联合筛选。
9. **设置与备份**：桌面数据目录切换、关闭退居托盘开关、SQLite Online Backup 一致性热备份与新目录还原。
10. **收藏**可查看收藏的消息、定位到原文或移除收藏。

## 开发环境快速上手

### 1. 环境准备

```powershell
# 后端虚拟环境 (Python 3.11.9)
python -m venv backend\.venv
backend\.venv\Scripts\python -m pip install -e "backend[dev]"

# 前端构建
cd frontend
npm install
npm run build
```

### 2. CLI 常用命令

```powershell
# 导入导出包 / 查看批次对账 / 恢复待处理媒体
backend\.venv\Scripts\python -m chat_archive import samples\wx-dm-part1 samples\wx-dm-part2
backend\.venv\Scripts\python -m chat_archive report 1
backend\.venv\Scripts\python -m chat_archive recover-media

# WeFlow 目录消费、同步健康与调度执行
backend\.venv\Scripts\python -m chat_archive consume-weflow path\to\weflow_watch
backend\.venv\Scripts\python -m chat_archive sync-health 1
backend\.venv\Scripts\python -m chat_archive scheduler-tick
backend\.venv\Scripts\python -m chat_archive run-job 1

# 搜索、单聊/跨平台统计、多格式导出与热备份恢复
backend\.venv\Scripts\python -m chat_archive search "关键词"
backend\.venv\Scripts\python -m chat_archive stats 1 --year 2025
backend\.venv\Scripts\python -m chat_archive person-report 1 --year 2025
backend\.venv\Scripts\python -m chat_archive export 1 exports\conv-1-2025 --format excel --year 2025
backend\.venv\Scripts\python -m chat_archive backup backups\snap1
backend\.venv\Scripts\python -m chat_archive verify-backup backups\snap1
backend\.venv\Scripts\python -m chat_archive restore backups\snap1 data_restored

# 启动本地 API 服务 (仅 127.0.0.1)
backend\.venv\Scripts\python -m chat_archive serve --host 127.0.0.1 --port 8765
```

### 3. 打包 Windows 桌面安装包

桌面端和后端共用 `desktop/assets/icon.ico`。仅在更换 `desktop/artwork/chat-archive.png` 原图后，需从项目根目录运行 `npm run icon --prefix desktop` 重新生成多尺寸图标。

```powershell
# 1) 构建前端生产静态文件与 PyInstaller 后端可执行文件
cd frontend; npm run build; cd ..
backend\.venv\Scripts\python backend\build_backend.py

# 2) 构建 NSIS 安装包 (desktop\dist\ChatArchive-Setup-2.7.12.exe)
cd desktop
npx electron-builder --win nsis
```

## 可复跑测试与验收命令

```powershell
# 全部后端单元测试
backend\.venv\Scripts\python -m pytest -c backend\pyproject.toml backend\tests -q

# 前端类型检查与生产构建
cd frontend; npx tsc --noEmit; npm run build

# 2.7.12 桌面端 6 阶段界面回归（在项目根目录运行，需先完成打包且 Node 可加载 playwright）
# 使用独立临时目录和合成数据，模拟账号连接与进度反馈，不触碰真实归档库。
node scripts/verify_v25_ui.cjs
```

## 开源许可、致谢与参考

本项目代码与发行版采用 **[PolyForm Noncommercial License 1.0.0](LICENSE)**（非商业软件许可）：

- **允许**：个人免费下载使用、学习研究、修改源码及非商业性质的分享（需保留原作者版权与本协议）。
- **禁止**：任何商业用途（包括但不限于倒卖安装包、网盘/平台付费售卖、商业套壳、付费代部署或作为商业产品的一部分分发）。
- 本项目所依赖的第三方开源库仍各自遵循其原开源协议，详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

### 核心开源依赖

- **[wechatauto-replica](https://github.com/fanyuantaier/wechatauto-replica)**（Apache-2.0）：微信 4.x Windows 本地只读数据库解密与媒体读取支持
- **[FastAPI](https://github.com/fastapi/fastapi)**（MIT）、**[Uvicorn](https://github.com/encode/uvicorn)**（BSD-3-Clause）、**[jieba](https://github.com/fxsjy/jieba)**（MIT）、**[pypinyin](https://github.com/mozillazg/python-pinyin)**（MIT）、**[openpyxl](https://openpyxl.readthedocs.io/)**（MIT）、**[cryptography](https://github.com/pyca/cryptography)**（Apache-2.0 / BSD-3-Clause）、**[zstandard](https://github.com/indygreg/python-zstandard)**（BSD-3-Clause）
- **[Electron](https://github.com/electron/electron)**（MIT）、**[React](https://github.com/facebook/react)**（MIT）、**[Vite](https://github.com/vitejs/vite)**（MIT）、**[Tailwind CSS](https://github.com/tailwindlabs/tailwindcss)**（MIT）、**[Apache ECharts](https://github.com/apache/echarts)**（Apache-2.0）、**[Cytoscape.js](https://github.com/cytoscape/cytoscape.js)**（MIT）、**[Radix UI](https://github.com/radix-ui/primitives)**（MIT）、**[Motion](https://github.com/motiondivision/motion)**（MIT）、**[Lucide](https://github.com/lucide-icons/lucide)**（ISC）

### 生态兼容与设计灵感

- **格式与工作流兼容**：兼容 **ChatLab JSON**、**WeFlow** 及 **QQChatExporter (QCE)** 的本地导出包格式，并参考了社区本地聊天归档工具的年度报告与筛选工作流。
- **桌面界面与交互灵感**：三栏阅读布局、日期时间线、克制的统计工具条、同窗右侧详情抽屉及动效过渡参考了 [Folo](https://github.com/RSSNext/Folo)、[LibrePhotos](https://github.com/LibrePhotos/librephotos)、[Readest](https://github.com/readest/readest)、[Dayflow](https://github.com/JerryZLiu/Dayflow) 与 [Pearcleaner](https://github.com/alienator88/Pearcleaner) 等开源项目的公开界面设计理念；全部代码均为本项目独立编写。

## 隐私与免责声明

- **仅限个人合法使用**：本工具仅用于归档、检索与分析用户本机合法拥有的微信和 QQ 聊天记录，请勿用于任何未经授权的数据抓取或侵犯他人隐私的用途。
- **本地优先**：数据库、媒体缓存、搜索索引与统计报告默认完全在本地运行；AI 洞察模块默认关闭，仅在用户主动填写 API 并对每次外发请求显式确认后才会发送所选摘要。
- **非官方项目**：本项目与腾讯公司、微信（WeChat）及 QQ 官方无任何关联。因客户端版本更新导致的读取兼容性变化，请在备份原数据后使用。
