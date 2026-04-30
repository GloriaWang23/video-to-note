# bili-digest

把 Bilibili 关注 UP 主的视频自动转成简报、推到 IM。两种触发路径共用同一条管线：

- **A. 日报**（cron 自动）：每天 09:00 处理过去 24 小时**白名单 UP** 发布的新视频，每条独立推送。
- **B. 按需**（OpenClaw 会话 / 命令行）：给一个 URL / bvid，5–15 分钟后简报推到 IM。**不受白名单约束**。

详见 [DESIGN.md](DESIGN.md) 与 [DEPLOY.md](DEPLOY.md)。

---

## 一次性安装

```bash
# 1. 装依赖
uv sync
uv run playwright install chromium       # 已装过可跳过

# 2. B 站扫码登录（弹浏览器，扫一次）
uv run bili-digest auth login

# 3. NotebookLM 登录（如未登）
uv run notebooklm login

# 4. 配置 IM 渠道
cp .env.example .env
# 编辑 .env，填入飞书自定义机器人 webhook URL 或自定义应用 App ID/Secret

# 5. 配置白名单（必填，否则 run 会拒绝处理）
uv run bili-digest whitelist suggest --window 30   # 看关注 UP 列表
uv run bili-digest whitelist add 28321599          # 加你想处理的 uid

# 6. 体检
uv run bili-digest doctor

# 7. 装 skill（软链到 ~/.agents/skills + ~/.claude/skills）
make install-skill
```

## 试跑

```bash
# 看个视频元信息（验证登录态）
uv run bili-digest show https://www.bilibili.com/video/BV1xx411c7mD

# 拉关注 UP 主过去 14 天的视频
uv run bili-digest fetch --window 14

# dry-run 日报：只 fetch + 过滤，不下载、不推送
uv run bili-digest run --hours 24 --dry-run

# 处理一个视频并推送到 IM（5–15 分钟）
uv run bili-digest ingest BV1xx411c7mD --push
```

## 注册 cron（每天 09:00 自动跑）

### 方案 A：OpenClaw（推荐，如果你装了 OpenClaw）

```bash
openclaw cron add \
  --kind cron \
  --expr "0 9 * * *" \
  --tz Asia/Shanghai \
  --isolated \
  --name bili-daily \
  --shell "$PWD/skills/bilibili-digest/scripts/run_once.sh"
```

### 方案 B：macOS launchd

```bash
SRC=skills/bilibili-digest/scripts/com.user.bili-digest.plist.example
DST=~/Library/LaunchAgents/com.user.bili-digest.plist

# 替换 USER 占位符
sed "s/USER/$USER/g" "$SRC" > "$DST"

# 注册
launchctl bootstrap gui/$UID "$DST"

# 立刻跑一次测试
launchctl kickstart gui/$UID/com.user.bili-digest

# 看日志
tail -f ~/.bili-digest/logs/$(date +%F).log
```

### 方案 C：系统 cron

```bash
crontab -e
# 加一行：
# 0 9 * * * /Users/YOU/Documents/workspace/video-to-note/skills/bilibili-digest/scripts/run_once.sh
```

## 在 OpenClaw 会话里用（按需触发）

skill 已通过 `make install-skill` 软链到 `~/.agents/skills`，OpenClaw 会自动发现。直接说：

```
你: https://b23.tv/abcdef 帮我做个简报推到飞书
你: 处理一下 BV1xx411c7mD --push
你: 影视飓风最新那期我没空看，做个简报
你: /bili-digest                  # 手动跑一次周报
```

## 命令一览

| 命令 | 用途 |
|---|---|
| `bili-digest auth login` | 扫码登录 B 站 |
| `bili-digest auth check` | 检查登录态 |
| `bili-digest doctor` | 一键体检 |
| `bili-digest show <ref>` | 查看视频元信息（不下载） |
| `bili-digest fetch --window 7` | 拉关注新视频列表 |
| `bili-digest find --up <name>` | 在已关注 UP 中模糊查找 |
| `bili-digest ingest <ref> --push` | 处理单视频 + 推送（不受白名单约束） |
| `bili-digest run --hours 24` | 日报全流程（白名单 + 时长过滤 + per-video 推送） |
| `bili-digest whitelist suggest --window 30` | 列出关注 UP 视频统计，方便挑 uid |
| `bili-digest whitelist {list,add <uid>,remove <uid>}` | 白名单管理 |
| `bili-digest push <md>` | 仅推送已生成的 md |
| `bili-digest state list --bucket processed/failed/skipped` | 查状态 |
| `bili-digest state reset <bvid>` | 重置一条以重跑 |

`<ref>` 接受 URL（`https://www.bilibili.com/video/BVxxx`、`https://b23.tv/xxx`）/ bvid（`BV1xx...`）/ avid（`av12345`）。

## 退出码

| 码 | 含义 |
|---|---|
| 0 | OK |
| 1 | 用户取消 |
| 2 | 鉴权过期（跑 `bili-digest auth login`） |
| 3 | 网络/B 站接口 |
| 4 | yt-dlp 下载失败 |
| 5 | NotebookLM 失败 |
| 6 | IM 推送失败 |
| 7 | doctor 检测异常 |

## 排障

**周一没收到周报：**
```bash
tail -100 ~/.bili-digest/logs/$(date +%F).log
uv run bili-digest state list --bucket failed
```

**某个视频跑失败：**
失败自动进 `state.failed`，下次 `run` 会按退避重试（默认 7 天）。看 `state list --bucket failed` 拿 bvid，`state reset <bvid>` 强制重试。

**想重发某条：**
```bash
uv run bili-digest push ./data/runs/2026-04-29/BV1xx.../report.md
```

**改默认值：** 写到 `~/.bili-digest/config.toml` 或项目根 `bili_digest.toml`：
```toml
[run]
window_hours = 24
max_videos = 20
skip_duration_above = 3600    # 1h，白名单已过滤 UP，时长闸只是兜底防直播录像
skip_duration_below = 60
cleanup_after_success = true  # 成功后删本地字幕/音频/视频源文件，只留 meta + report.md（NLM 已存）

[whitelist]
# 必填，daily run 只处理这些 UP 主的视频。空时拒绝运行。
up_uids = [
    28321599,    # 慢学AI
    380747130,   # 赋范课堂
]

[notify]
channel = "feishu_app"  # feishu / feishu_app / serverchan

[notebooklm]
profile = "bili-cron"
report_prompt = "受众：技术读者；中文；800 字内；段落式 + bullet 要点。"
```

## 本地数据布局

```
~/.bili-digest/
  storage_state.json    # B 站 Playwright 登录态
  cookies.txt           # 派生给 yt-dlp 的 Netscape cookies
  config.toml           # 用户配置（含白名单 up_uids）
  logs/<date>.log       # cron 日志

<repo>/data/
  state.json            # 处理过的 bvid + 失败 + 跳过
  runs/<date>/<bvid>/
    meta.json           # 视频元信息（保留）
    report.md           # NotebookLM 生成的简报（保留）
    subtitle.* / audio.* / video.*  # 源文件，成功后默认自动删除
```

**为什么自动删源文件？** NotebookLM 拿到 source 后会自己存一份；本地的字幕/音频/视频是上传管道的中间产物，跑成功后就是冗余。Daily cron 30 天 × 30 MB 音频 = 几十 GB，留着没意义。失败时不删，方便排查。设 `cleanup_after_success = false` 可保留。
