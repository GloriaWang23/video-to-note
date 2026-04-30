---
name: bilibili-digest
description: Process Bilibili videos into article-style summaries via NotebookLM and push to IM. Use this skill whenever the user mentions a Bilibili video URL (b23.tv / bilibili.com/video/BVxxx), a bvid (BV1xx... / av1234...), names a Bilibili UP and wants their video summarized, asks for the weekly digest of followed UPs, or says "B站周报" / "bili 周报" / "处理这个B站视频" / "把那个视频做成简报". Also handles the `/bili-digest` slash command.
---

# Bilibili Digest

Turn Bilibili videos into Markdown briefings and deliver them to the user's IM (default: 飞书 webhook). The pipeline is: yt-dlp → NotebookLM `briefing-doc` → IM. There are two entry paths that share the same downstream pipeline.

## When to activate

**Path A — daily digest of whitelisted UPs (cron or manual):**
- Cron 每天 09:00 自动触发（OpenClaw cron / launchd）
- 用户显式调用：`/bili-digest`、"跑一下今天的 B 站日报"、"看看白名单里 UP 主今天有什么新视频"
- 流程：fetch 过去 24h 关注 feed → 只保留**白名单 uid**的 UP → 时长 1h 内 → 每条独立推送（无装订）

**Path B — on-demand single video (interactive):**
- B 站 URL：`https://www.bilibili.com/video/BVxxx`、`https://b23.tv/xxx`、`https://m.bilibili.com/video/BVxxx`
- 裸 bvid / avid：`BV1xx411c7mD`、`av170001`
- UP + 模糊描述：「处理影视飓风最新那期」、「Ringo 讲 RAG 的视频帮我做个简报」、「LinusTechTips 上周那个 4090 视频」
- 注意：path B **不受白名单约束**（用户显式指定即处理）

## Required env / files

- `~/.bili-digest/storage_state.json` — B 站登录态（首次跑 `bili-digest auth login` 生成）
- `~/.bili-digest/config.toml` — 含 `[whitelist] up_uids = [...]`，**path A 必须配置**（空 → 拒绝运行 + IM 告警）
- `~/.notebooklm/storage_state.json` — NotebookLM 登录态（`notebooklm login` 生成）
- `IM_WEBHOOK_URL` 或 `FEISHU_APP_ID/SECRET/RECEIVE_ID` — IM 推送凭据

## Decision flow

1. **鉴权预检**：先跑 `bili-digest auth check`。失败时**绝不**尝试自动登录（会弹浏览器 + 长等待，cron 模式下会卡死）。直接告诉用户在本机跑 `bili-digest auth login`。

2. **判断路径**：
   - 用户消息含 `bilibili.com/video/`、`b23.tv/`、`BV[A-Za-z0-9]{10}`、`av\d+` 之一 → **Path B**：直接 `bili-digest ingest <url-or-bvid> --push`。
   - 用户提到具体 UP 名 + 模糊描述（标题关键词 / "最新" / "上周"） → **Path B**：
     - 跑 `bili-digest find --up "<UP 名>" [--title-contains "<关键词>"] [--recent N] [--window 30] --json`
     - 候选 0 条 → 告知用户：可能没关注、扩窗口、或 UP 名拼写问题（`find` 只搜你已关注的 UP）
     - 候选 1 条 → 在主对话展示「准备处理 BV1xx《标题》(UP) — 时长 X，确认?」让用户拍板
     - 候选多条 → 把列表（bvid + 标题 + 时长）打回主对话，让**用户挑选**，**不要自己猜**
     - 用户确认后 `bili-digest ingest <bvid> --push`
   - 用户说"日报"/"今天新视频"/"关注更新"/"/bili-digest" → **Path A**：`bili-digest run --hours 24`。
   - 用户想配置白名单 → 用 `bili-digest whitelist suggest/list/add/remove` 子命令。
     - `whitelist suggest --window 30` 显示关注 UP 的视频统计（uid + 名字 + 视频数 + 平均时长）
     - 让用户挑 uid，再 `whitelist add <uid>`

3. **告知耗时**：单视频 5–15 分钟（NotebookLM 是瓶颈）；周报 N×10 分钟。**始终告诉用户预估时间**，不要让用户在静默中等待。

## Standard commands

| 触发情景 | 命令 |
|---|---|
| 日报全量跑（手动） | `bili-digest run --hours 24 --max 20` |
| cron 日报 | `bili-digest run --hours 24 --max 20 --no-confirm` |
| 单视频按 URL/bvid | `bili-digest ingest <url-or-bvid> --push` |
| 看视频元信息（不下载） | `bili-digest show <url-or-bvid>` |
| 模糊查找已关注 UP 的视频 | `bili-digest find --up "<name>" [--title-contains "<kw>"] [--recent N] --json` |
| 拉近期关注新视频列表 | `bili-digest fetch --window 14 --json` |
| 白名单管理 | `bili-digest whitelist {list,add <uid>,remove <uid>,suggest --window 30}` |
| 体检（auth/工具/配置） | `bili-digest doctor` |

## Sub-commands (debug / 排障)

| 步骤 | 命令 |
|------|------|
| 扫码登录 B 站 | `bili-digest auth login` |
| 检查登录态 | `bili-digest auth check` |
| 仅装订周报 | `bili-digest compile --window 7d` |
| 仅推送已生成的 md | `bili-digest push <path-to-md>` |
| 强制重处理 | `bili-digest ingest <bvid> --force --push` |
| 查处理过的 | `bili-digest state list --bucket processed` |
| 查失败的 | `bili-digest state list --bucket failed` |
| 重置一条 | `bili-digest state reset <bvid>` |

## Autonomy

- `auth check` / `fetch` / `show` / `state list` 安全只读，自动跑。
- `ingest` / `run` / `compile` / `push` 写 `data/`，副作用本地化，自动跑。
- `auth login` 必须人工扫码，**不能在 cron 里跑**；过期会自动 IM 告警。
- `run --no-confirm` 是 cron 专用；交互模式下默认在主对话先展示要发的 markdown 让用户过目再推。

## 失败处理

| 现象 | 对策 |
|---|---|
| `auth check` 退出码 2 | 主对话告诉用户跑 `bili-digest auth login`；不要自己尝试登录 |
| `run` 退出码 7（白名单空） | 主对话提示用户跑 `whitelist suggest` + `whitelist add <uid>` 配置 |
| `ingest` 退出码 4（下载） | 视频可能下架 / 充电专属 / 字幕音频都没；已自动写入 `state.failed`，告诉用户 |
| `ingest` 退出码 5（NotebookLM） | 限流或 source 索引超时；自动写入 `state.failed`；下次 `run` 会重试 |
| `ingest` 退出码 6（IM） | 报告生成成功但推送失败；用户可以 `bili-digest push <report-path>` 手动重发 |

## 给 agent 的提示

- **不要替用户决定**：UP 名歧义、视频候选多个、超长视频要不要处理 — 都打回主对话。
- **不要自己装东西**：依赖（playwright、yt-dlp、notebooklm）已通过 `uv sync` 装好；缺东西就告诉用户跑 `uv sync`。
- **保留产物**：`data/runs/<date>/<bvid>/` 下的 `report.md` 和 `meta.json` 是关键产物；不要清理。`bili-digest gc` 在 v2 才会有。
