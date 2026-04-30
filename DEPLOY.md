# 部署到服务器 + OpenClaw 接入

本文档覆盖**两种典型部署形态**：

- **A. 有桌面环境的机器**（你自己的 Mac、Linux 桌面、远程桌面 VPS）—— 流程跟本地开发一样。
- **B. 无桌面的 headless 服务器**（VPS / 云主机 / Docker 容器）—— 关键 trick：**鉴权在本地完成，把 storage_state 拷贝到服务器**。

读完一遍再开始操作。

---

## 0. 前置条件

不论哪种形态，服务器都需要：

| 依赖 | 版本 | 备注 |
|---|---|---|
| Python | ≥ 3.11 | 推荐用 uv 自带的 |
| [uv](https://github.com/astral-sh/uv) | ≥ 0.5 | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Playwright Chromium | 自动装 | `uv run playwright install chromium`（约 150MB） |
| yt-dlp | ≥ 2024.x | macOS: `brew install yt-dlp`；Linux: `pip install yt-dlp` 或 `apt install yt-dlp` |
| `flock` | 系统自带 | Linux 自带；macOS 没有，cron 脚本会用替代方案 |
| Node.js | ≥ 18 | 仅当要装 OpenClaw 时需要 |

**Linux 服务器额外需要**（Chromium 运行所需的系统库）：
```bash
sudo apt update
sudo apt install -y \
  libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 \
  libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 \
  libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libasound2
# 或一把梭：
uv run playwright install-deps chromium
```

**网络访问要求**（如果服务器在内网/防火墙后）：
- `api.bilibili.com`、`www.bilibili.com`、`*.bilivideo.com`（视频分片）
- `accounts.google.com`、`notebooklm.google.com`、`*.googleusercontent.com`
- `open.feishu.cn`
- `astral.sh`、`pypi.org`、`github.com`（首次安装）

---

## 1. 形态 A：有桌面的服务器

跟本地开发流程一样，按 `README.md` 走即可。简版流程：

```bash
# 1. 拉代码
git clone <repo-url> ~/video-to-note
cd ~/video-to-note

# 2. 装依赖
uv sync
uv run playwright install chromium
uv run playwright install-deps chromium  # Linux only

# 3. 鉴权（在 GUI 桌面上完成）
uv run bili-digest auth login              # 弹 Chromium → 扫码
uv run notebooklm login                    # 弹 Chromium → Google 登录 → 回终端按 Enter

# 4. 配置
cp .env.example .env
$EDITOR .env                               # 填飞书 App ID/Secret/chat_id 或 webhook URL
mkdir -p ~/.bili-digest
cat > ~/.bili-digest/config.toml <<'EOF'
[notify]
channel = "feishu_app"
EOF

# 5. 体检 + skill 安装
uv run bili-digest doctor
make install-skill

# 6. 烟雾测试
uv run bili-digest ingest BV1do9BBKEeq --push --no-confirm
```

跳到 §3 装 OpenClaw cron。

---

## 2. 形态 B：headless 服务器（无桌面）

**核心问题**：B 站和 NotebookLM 的登录都需要扫二维码 / 手动 Google 登录，必须有桌面浏览器。在 headless 服务器上：

- ❌ `bili-digest auth login` 会启失败（Chromium 找不到 display）
- ❌ 远程 SSH X11 转发理论上能做但又慢又脆，不推荐

✅ **正确做法**：在你的本地 Mac（或任何有桌面的机器）完成鉴权，然后把生成的 `storage_state.json` 文件 scp 到服务器。这两个文件就是登录态，只要不过期就能继续用。

### 2.1 服务器侧：装依赖（不做鉴权）

```bash
# SSH 到服务器
ssh user@server

# 装 uv
curl -LsSf https://astral.sh/uv/install.sh | sh
source $HOME/.cargo/env  # or $HOME/.local/bin/env

# 拉代码
git clone <repo-url> ~/video-to-note
cd ~/video-to-note

# 装依赖（注意 Linux 需要 system libs）
uv sync
uv run playwright install chromium
uv run playwright install-deps chromium

# 装 yt-dlp
sudo apt install -y yt-dlp || pip install --user yt-dlp

# 创建配置目录
mkdir -p ~/.bili-digest ~/.notebooklm
```

### 2.2 本地侧：完成鉴权 + 打包

在你**已经跑通本地版本的机器**上：

```bash
cd ~/Documents/workspace/video-to-note

# 这两个文件应该已经存在
ls -la ~/.bili-digest/storage_state.json    # B 站登录态
ls -la ~/.notebooklm/storage_state.json     # NotebookLM 登录态
```

打包鉴权状态（**含敏感凭据，全程加密传输**）：

```bash
tar czf /tmp/auth-bundle.tar.gz \
    -C ~ \
    .bili-digest/storage_state.json \
    .notebooklm/storage_state.json \
    .notebooklm/browser_profile           # NotebookLM 需要整个 browser profile（cookie + localStorage）

# 检查包大小（一般几十 MB）
du -h /tmp/auth-bundle.tar.gz
```

### 2.3 把 auth bundle 拷到服务器

```bash
scp /tmp/auth-bundle.tar.gz user@server:/tmp/

# 服务器侧解包
ssh user@server "tar xzf /tmp/auth-bundle.tar.gz -C ~ && rm /tmp/auth-bundle.tar.gz"

# 立刻删本地副本（防泄露）
rm /tmp/auth-bundle.tar.gz
```

### 2.4 服务器侧：剩下的配置

```bash
ssh user@server
cd ~/video-to-note

# .env
cat > .env <<EOF
FEISHU_APP_ID=cli_xxxxxxxxxxxx
FEISHU_APP_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxxxxx
FEISHU_RECEIVE_ID=oc_xxxxxxxxxxxxxxxxxxxxxxxxxxxxx
FEISHU_RECEIVE_ID_TYPE=chat_id
EOF

# 选渠道 + 配白名单（必填，否则 daily run 会拒绝处理）
cat > ~/.bili-digest/config.toml <<EOF
[notify]
channel = "feishu_app"

[whitelist]
# 把你想自动处理的 UP 主 uid 加在这里。空 → bili-digest run 会拒绝执行 + IM 告警。
# 用 \`bili-digest whitelist suggest --window 30\` 可以列出你关注 UP 的视频统计。
up_uids = [
    28321599,    # 慢学AI（举例）
]
EOF

# 验证
uv run bili-digest doctor
# 应当全绿（auth 状态由拷过来的 storage_state 提供）

# 看看白名单 + 试跑（不下载）
uv run bili-digest whitelist list
uv run bili-digest run --hours 24 --dry-run
```

### 2.5 服务器侧：端到端冒烟

```bash
uv run bili-digest ingest BV1do9BBKEeq --push --no-confirm
```

如果飞书收到消息 → 服务器部署成功。

---

## 3. 接入 OpenClaw

### 3.1 装 OpenClaw（如果未装）

```bash
# 服务器侧
npm install -g openclaw    # 需要 Node.js 18+
openclaw --version

# 验证 cron 子命令存在
openclaw cron --help
```

> 如果你这台 Mac 上的 OpenClaw 是从 npm 装的（在 `/Users/shareit/bin/openclaw`）但底下的 `cli.js` 丢了（之前看到的报错 `Cannot find module .../openclaw/cli.js`），重装一遍：`npm install -g openclaw --force`。

### 3.2 安装 skill 软链

```bash
cd ~/video-to-note
make install-skill
make skill-status

# 应该看到：
# ✓ ~/.agents/skills/bilibili-digest -> ~/video-to-note/skills/bilibili-digest
# ✓ ~/.claude/skills/bilibili-digest  -> ~/video-to-note/skills/bilibili-digest
```

### 3.3 注册 cron（每天 09:00）

**用 OpenClaw（推荐）：**

```bash
openclaw cron add \
  --kind cron \
  --expr "0 9 * * *" \
  --tz Asia/Shanghai \
  --isolated \
  --name bili-daily \
  --shell "$HOME/video-to-note/skills/bilibili-digest/scripts/run_once.sh"

# 看一下注册结果
openclaw cron status
openclaw cron runs --name bili-daily
```

**手动触发一次验证：**

```bash
openclaw cron run bili-daily
tail -100 ~/.bili-digest/logs/$(date +%F).log
```

### 3.4 备选：systemd timer（Linux 原生兜底）

如果不想依赖 OpenClaw 的 cron，用 systemd timer：

```bash
# /etc/systemd/system/bili-digest.service
sudo tee /etc/systemd/system/bili-digest.service > /dev/null <<EOF
[Unit]
Description=bili-digest daily run
After=network-online.target

[Service]
Type=oneshot
User=$USER
WorkingDirectory=$HOME/video-to-note
ExecStart=$HOME/video-to-note/skills/bilibili-digest/scripts/run_once.sh
EOF

# /etc/systemd/system/bili-digest.timer
sudo tee /etc/systemd/system/bili-digest.timer > /dev/null <<EOF
[Unit]
Description=Run bili-digest every day at 09:00
[Timer]
OnCalendar=*-*-* 09:00:00
Persistent=true
[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now bili-digest.timer
systemctl list-timers | grep bili-digest
```

### 3.5 在 OpenClaw 会话里用 skill（按需触发）

skill 已通过 `make install-skill` 装好。在 OpenClaw 会话里直接说：

```
你: https://b23.tv/abcdef 帮我做个简报推到飞书
你: 处理一下 BV1xx411c7mD --push
你: 影视飓风最新那期我没空看，做个简报
你: /bili-digest                    # 手动触发一次日报
```

OpenClaw 会通过 skill 文件里的描述识别意图 → 调用 `bili-digest find` / `bili-digest ingest --push` / `bili-digest run` 等命令。

---

## 4. 验证清单

部署完跑一遍：

```bash
# 1. 体检
uv run bili-digest doctor
# 期望：6 项全绿

# 2. fetch（只读，验证 B 站连通）
uv run bili-digest fetch --window 7 --max 5

# 3. 单视频端到端（5–15 分钟）
uv run bili-digest ingest BV1do9BBKEeq --push --no-confirm

# 4. 日报 dry-run（不下载、不推送）
uv run bili-digest run --hours 24 --max 3 --dry-run

# 5. cron 手动触发
openclaw cron run bili-daily        # 或 systemctl start bili-digest.service

# 6. 看日志
tail -f ~/.bili-digest/logs/$(date +%F).log
```

---

## 5. 鉴权续期

- **B 站**：`storage_state.json` 里的 `SESSDATA` cookie 一般 30 天有效，每次成功调用会被自动续期。`bili-digest run` 在 cron 跑通时会重写 storage_state，所以**daily cron 每天跑一次就一直续命**（单跑也是续期足够）。
- **NotebookLM**：Google 账号 cookie 长期有效（除非主动登出 / Google 触发风控），一般几个月不用管。
- **过期检测**：`bili-digest run` 第 0 步跑 `auth check`，失败时**自动通过 IM 推一条告警**：「B 站登录态过期，请在本机执行 bili-digest auth login」。
- **续期**：在你**本地**重新 `bili-digest auth login`（或 `notebooklm login`），然后重新 §2.2-2.3 拷 storage_state 到服务器即可。

---

## 6. 常见坑

| 现象 | 原因 / 解决 |
|---|---|
| `playwright._impl._errors.Error: Executable doesn't exist` | 没跑 `playwright install chromium` |
| `playwright._impl._errors.Error: BrowserType.launch: Host system is missing dependencies` | Linux 缺系统库 → `uv run playwright install-deps chromium` |
| Chromium 启动后立刻死 | 容器里要加 `--no-sandbox`（Playwright 默认开了，但有些受限环境还需 `--disable-dev-shm-usage`，已在代码里） |
| `notebooklm` 命令找不到 | 装在 venv 里，要 `uv run notebooklm ...`，不要直接 `notebooklm ...` |
| 飞书 webhook/app 报 230002 | 自定义应用没被加到目标 chat_id 对应的群，去飞书 → 该群 → 群机器人 → 添加 → 选你这个应用 |
| OpenClaw cron 不触发 | `openclaw cron status` 看是否登记成功；时区是否对（`--tz Asia/Shanghai`） |
| 服务器拉视频很慢 | B 站 CDN 走的国内节点，海外服务器会慢；考虑用国内 VPS，或限制单次 `--max` |
| storage_state 文件不小心 git 了 | `git rm --cached` + 加到 `.gitignore`，**且立刻在本地登出 + relogin**（cookie 已泄露视为失效） |

---

## 7. 安全提醒

`~/.bili-digest/storage_state.json` 和 `~/.notebooklm/storage_state.json` **等价于你的 B 站和 Google 账号登录令牌**，泄露后他人可以以你的身份操作。务必：

- `chmod 600 ~/.bili-digest/storage_state.json ~/.notebooklm/storage_state.json`
- 不要 commit 进 git（`.gitignore` 已经覆盖 `data/`、`.env` 等，但这两个文件在 `~/` 不在仓库里）
- scp 用 SSH 通道（默认就是加密的），传完立刻删本地 `auth-bundle.tar.gz`
- 服务器只给信得过的人 SSH 访问

`.env` 里的飞书 App Secret 同理重要——它能以你的应用身份发任何消息。
