# Bilibili 关注 UP 主 → NotebookLM → IM 周报 Agent Skill 方案设计

**Status:** Released v0.4
**Owner:** ethandwo258@gmail.com
**Date:** 2026-04-30

**Changes from v0.3:**
- Cron 周期 **每周 → 每天**：默认窗口 7 天 → **24 小时**，cron expr `0 9 * * 1` → `0 9 * * *`
- 新增 **UP 主白名单**（`[whitelist] up_uids`）：daily run 只处理白名单 uid 的 UP，空则拒绝运行 + IM 告警
- 推送方式 **digest 装订 → per-video 单条卡片**：取消 weekly digest.md 装订，每条独立推送（`compile`/`push` 子命令保留作为辅助）
- 时长上限 **2h → 1h**（白名单已粗过滤，时长闸只是兜底防直播录像/超长教程）
- 新增 `bili-digest whitelist {list,add,remove,suggest}` 子命令组
- `bili-digest run` 入参 `--window N`（天）→ `--hours N`（小时），默认 24
- `bili-digest fetch_followed_videos` 内部参数 `window_days` → `window_seconds`，统一秒为基础单位
- 修了 rich console 把 `[whitelist]` 当 markup tag 解析的小 bug
- `_push_single_video` 重构成不 sys.exit（给 daily run 单条失败继续下一条留空间）
- **成功后自动清理源文件**：`_run_core_pipeline` 末尾删 `subtitle.* / audio.* / video.*`（NotebookLM 已存副本，本地冗余），保留 `meta.json` + `report.md`。`[run] cleanup_after_success = true`（默认）控制；失败时不清，便于排查。

**Changes from v0.2:**
- 新增**交互式按需处理**：除了 cron 周期跑，还能在 OpenClaw 会话里用 URL / bvid / "UP+标题" 自然语言指定视频处理并推送
- 新增 `bili-digest find` 子命令做 UP/标题模糊匹配；`ingest` 加 `--push` 直推
- §4.1 SKILL.md 同时覆盖两条触发路径
- §5 拆成「流程 A：cron 周报」与「流程 B：单视频按需」
- 明确 NotebookLM CLI 走 `notebooklm-py` PyPI 包（v0.3.4，含 `notebooklm` 命令）

**Changes from v0.1:**
- 鉴权从「手动复制 SESSDATA」改为「Playwright 扫码 + storage_state.json」，与 notebooklm-py 对称
- 补全 CLI 命令矩阵、配置加载优先级、视频类型过滤、降级矩阵

---

## 1. 目标

把"我在 Bilibili 关注的博主新发的视频"自动转成可读的文章/简报，并主动推送到我的 IM。整条管线**用 OpenClaw 的 skill + 内置 cron 调度**串起来，做到无人值守、可幂等、能复盘。

支持两种触发路径，共用同一条「下载 → NotebookLM → IM 推送」管线：

- **A. 周期自动**（cron）：每周一 09:00 处理过去 7 天关注 UP 新视频。
- **B. 按需触发**（OpenClaw 会话内交互）：给一个 B 站 URL / bvid，或自然语言描述（"影视飓风最新那期"、"Ringo 讲 RAG 的视频"），agent 解析后处理单条视频并推送。

成功判据：
- 周一早上 09:00 自动收到一条 IM 消息，里面是过去 7 天关注 UP 主新视频的"标题 + 200~600 字摘要 + 关键要点 + 原视频/报告链接"列表。
- 在 OpenClaw 会话里说"帮我把 https://b23.tv/xxx 做成简报推送"或"处理影视飓风最新那期" → 5–15 分钟后 IM 收到该视频简报。
- 同一个视频不会被重复处理（cron 与按需互不重复）。
- 任意环节失败有明确告警，不会静默丢弃。
- 鉴权过期可以 1 分钟内重新扫码恢复，不需要翻 DevTools。

非目标：
- 不替你看直播 / 不下载番剧。
- 不做精排或推荐，只做"全量关注列表的近期增量"。
- 不做评论区/弹幕分析（v2 可加）。

---

## 2. 整体架构

```
  ┌──────────────────────┐         ┌──────────────────────────┐
  │  OpenClaw cron job   │         │  OpenClaw 会话（人）       │
  │  每周一 09:00         │         │  "处理影视飓风最新那期"     │
  │  /bili-digest run    │         │  "https://b23.tv/xxx"     │
  └──────────┬───────────┘         └─────────────┬─────────────┘
             │ 流程 A                             │ 流程 B
             ▼                                    ▼
            ┌─────────────────────────────────────────────────────┐
            │  Skill: bilibili-digest                             │
            │  (~/.agents/skills/bilibili-digest/)                │
            │                                                     │
            │  鉴权: bili-digest auth check (Playwright)          │
            │                                                     │
            │  入口解析:                                            │
            │    A) fetch --window 7d  → [BiliVideo, ...]         │
            │    B) URL/bvid 直解 / find --up ... --title-contains│
            │       → 单个 BiliVideo                               │
            │                                                     │
            │  共用管线 (per video):                                │
            │    yt-dlp(字幕→音频→mp4)                             │
            │      → notebooklm create/source/report (briefing)   │
            │      → report.md                                    │
            │                                                     │
            │  汇总 & 推送:                                         │
            │    A) 多视频 compile → digest.md → 飞书卡片          │
            │    B) 单视频 → 直接推 report.md                       │
            │                                                     │
            │  状态: state.json (processed/failed/skipped)        │
            └─────────────────────────────────────────────────────┘
```

设计原则：
1. **每一步都是可单独跑的 CLI**：调试时能 `bili-digest fetch` / `... ingest <bvid>` / `... push`，不必整条跑。
2. **Skill 只是粘合层**：真正的业务逻辑在一个普通 Python 包里，skill 文件主要是给 LLM 看的"何时触发、怎么调用"说明。
3. **NotebookLM 当成黑盒**：通过 `notebooklm` CLI（已有 SKILL.md）完成上传 + 生成报告 + 下载 markdown，不直接调内部 RPC。
4. **鉴权统一走 Playwright `storage_state`**：Bilibili 与 NotebookLM 同构，扫码登录一次、长期复用、过期可重扫。

---

## 3. 工作目录与产物

```
video-to-note/
├── DESIGN.md                          # 本文件
├── README.md                          # 使用与故障排查
├── pyproject.toml                     # uv 项目
├── src/bili_digest/
│   ├── __init__.py
│   ├── cli.py                         # `bili-digest` 入口（click）
│   ├── auth.py                        # Playwright 扫码登录 + storage_state 管理
│   ├── bilibili.py                    # 动态 feed 拉取（用 APIRequestContext）
│   ├── downloader.py                  # yt-dlp 包装 + storage_state→cookies.txt 转换
│   ├── notebooklm_runner.py           # 调 notebooklm CLI 的薄壳
│   ├── notify/
│   │   ├── __init__.py                # Notifier Protocol + 工厂
│   │   ├── feishu.py
│   │   ├── serverchan.py
│   │   └── telegram.py
│   ├── compile.py                     # 拼装 digest.md
│   ├── state.py                       # 已处理视频去重 + 失败重试
│   ├── config.py                      # 加载配置（toml + env + 默认值）
│   └── logging.py                     # 结构化日志（rich + json line）
├── skills/
│   └── bilibili-digest/
│       ├── SKILL.md                   # OpenClaw / Claude Code 都识别
│       └── scripts/
│           └── run_once.sh            # 给 cron 直接调的入口（含锁 + 日志重定向）
├── data/
│   ├── state.json                     # 处理过的 bvid + 时间戳
│   ├── runs/<YYYY-MM-DD>/             # 每次跑的临时产物（视频/字幕/.md）
│   │   └── <bvid>/
│   │       ├── meta.json
│   │       ├── subtitle.srt           # 优先抽到的字幕
│   │       ├── audio.m4a              # 字幕缺失时回退
│   │       ├── report.md              # NotebookLM 生成
│   │       └── notebook_id            # 一行：notebook id
│   └── digest-<YYYY-MM-DD>.md         # 装订好的周报
├── ~/.bili-digest/
│   ├── storage_state.json             # Playwright 持久化的浏览器状态
│   └── cookies.txt                    # 派生给 yt-dlp（每次启动重新生成）
├── tests/
│   ├── test_state.py
│   ├── test_compile.py
│   └── fixtures/
│       └── dynamic_feed_sample.json
├── .env.example                       # NOTEBOOKLM_AUTH_JSON / IM_WEBHOOK_URL 等
└── bili_digest.toml.example           # 用户级配置模板
```

`~/.bili-digest/` 跟 `~/.notebooklm/` 同构，便于备份/迁移。

---

## 4. 各组件方案

### 4.1 Skill 定义

OpenClaw 的 skill 发现路径优先级：`<workspace>/skills` → `<workspace>/.agents/skills` → `~/.agents/skills` → `~/.openclaw/skills` → bundled。

我们采用 **"开发在仓库里、安装到 `~/.agents/skills/bilibili-digest/`"** 的双轨：
- 仓库里的 `skills/bilibili-digest/` 是源。
- `make install-skill` 用软链把它放到 `~/.agents/skills/` 和 `~/.claude/skills/`，OpenClaw 和 Claude Code 都能直接发现。

`SKILL.md` 关键内容（单行 frontmatter，符合 OpenClaw parser）：

````markdown
---
name: bilibili-digest
description: Process Bilibili videos into article-style summaries via NotebookLM and push to IM. Use this skill whenever the user mentions a Bilibili video URL (b23.tv / bilibili.com/video/BVxxx), a bvid, names a Bilibili UP and wants their video summarized, asks for the weekly digest of followed UPs, or says "B站周报" / "bili 周报" / "处理这个B站视频". Also handles `/bili-digest` slash command.
---

# Bilibili Digest

A skill for turning Bilibili videos into readable Markdown briefings and delivering them to your IM. It supports two entry paths that share the same downstream pipeline (yt-dlp → NotebookLM → push).

## When to activate

**Path A — weekly digest of followed UPs (cron or manual):**
- Cron 每周一 09:00 自动触发
- 用户显式调用：`/bili-digest`、"跑一下 B 站周报"、"看看这周关注 UP 主有什么新视频"

**Path B — on-demand single video (interactive):**
- 用户给出 B 站 URL（`https://www.bilibili.com/video/BVxxx`、`https://b23.tv/xxx`、`https://m.bilibili.com/video/BVxxx`）
- 用户给出 bvid（`BV1xx411c7mD`、`av170001`）
- 用户用自然语言指代：「处理影视飓风最新那期」、「Ringo 讲 RAG 的视频帮我做个简报」、「LinusTechTips 上周那个 4090 视频」、「@老师好我叫何同学 最近 5 期里挑那个讲 AI 的」

## Required env / files
- `~/.bili-digest/storage_state.json`：B 站扫码登录态（首次跑 `bili-digest auth login` 生成）
- `~/.notebooklm/storage_state.json` 或 `NOTEBOOKLM_AUTH_JSON`
- `IM_WEBHOOK_URL`（飞书自定义机器人，默认）；或 `SERVERCHAN_SENDKEY`（兜底）

## Decision flow

1. **鉴权预检**：先跑 `bili-digest auth check`。失败 → 在主对话告知用户需在本机执行 `bili-digest auth login`，**不要尝试自动登录**（会弹浏览器，cron 模式下也无法完成）。
2. **判断路径**：
   - 用户消息含 `bilibili.com/video/`、`b23.tv/`、`BV[A-Za-z0-9]{10}`、`av\d+` 之一 → **Path B**，直接 `bili-digest ingest <url-or-bvid> --push`。
   - 用户提到具体 UP 名 + 模糊描述（标题关键词 / "最新" / "上周") → **Path B**，先 `bili-digest find --up "<name>" [--title-contains "<kw>"] [--recent N]` 拿候选，列给用户确认后再 `ingest --push`。**不要自己猜哪个是用户想要的**，UP 名同名/视频太多时务必让用户选。
   - 用户说"周报"/"这周新视频"/"关注更新" → **Path A**，`bili-digest run --window 7d`（或读用户指定窗口）。
3. **推送前确认**：交互模式下默认在主对话先展示要发的 Markdown 让用户过目；cron 模式跳过确认（`--no-confirm`）。

## Standard commands

| 触发情景 | 命令 |
|---|---|
| 周报全量跑 | `bili-digest run --window 7d --max 20` |
| 单视频按 URL/bvid | `bili-digest ingest <url-or-bvid> --push` |
| 模糊查找 UP 视频 | `bili-digest find --up "<UP 名>" [--title-contains "<关键词>"] [--recent N] [--window <days>d] --json` |
| 看视频元信息（不下载） | `bili-digest show <url-or-bvid>` |

## Sub-commands (debug)

| 步骤 | 命令 |
|------|------|
| 扫码登录 B 站 | `bili-digest auth login` |
| 检查登录态 | `bili-digest auth check` |
| 仅拉关注新增 | `bili-digest fetch --window 7d --json` |
| 仅装订周报 | `bili-digest compile --date 2026-04-29` |
| 仅推送已生成的 md | `bili-digest push ./data/digest-2026-04-29.md` |
| 强制重处理 | `bili-digest ingest <bvid> --force --push` |
| 状态/历史 | `bili-digest state list [--processed/--failed/--skipped]` |

## Autonomy
- `auth check` / `fetch` / `find` / `show` / `ingest` / `compile` 可以自动跑（只读 + 写本地）。
- `auth login` 必须人工扫码，**不能在 cron 里跑**；过期会通过 IM + 主对话告警。
- `push` 在交互模式下默认要 agent 在主对话展示 markdown 让用户确认；cron 模式下默认自动发（由 `--no-confirm` 控制）。
- 单条视频处理 5–15 分钟，**告诉用户耗时预期**，不要让用户在静默中等待；可以中途用 `bili-digest state list --processing` 报进度。
````

### 4.2 Bilibili 鉴权（Playwright）

**核心改变 vs v0.1**：不再手动从 DevTools 拷 SESSDATA，整套登录态由 Playwright 管理。

#### 4.2.1 首次登录（人工，一次）

```bash
bili-digest auth login
```

行为：
1. `playwright.chromium.launch(headless=False)` 打开窗口。
2. 跳转 `https://passport.bilibili.com/login`。
3. 用户用手机 B 站 App 扫码。
4. 登录成功后，脚本检测 URL 跳转回 `https://www.bilibili.com/` 或 cookie 中出现 `DedeUserID` 即视为完成。
5. `context.storage_state(path="~/.bili-digest/storage_state.json")` 保存全部 cookies + localStorage。
6. 立刻调一次 `/x/web-interface/nav` 验证，把昵称/uid 打印出来。

> 与 notebooklm-py 同模式：用户对这个流程已有肌肉记忆。

#### 4.2.2 日常运行（自动）

不再启 UI，只起一个 `BrowserContext` 加载已有 storage_state，然后用 `context.request`（Playwright 的 `APIRequestContext`）调 JSON API：

```python
async with async_playwright() as p:
    browser = await p.chromium.launch()
    ctx = await browser.new_context(
        storage_state=str(STORAGE_STATE_PATH),
        user_agent=REAL_CHROME_UA,
    )
    resp = await ctx.request.get(
        "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/all",
        params={"type": "video", "page": 1},
        headers={"Referer": "https://t.bilibili.com/"},
    )
```

好处：
- 真实浏览器 TLS 指纹 + 完整 cookie jar，反爬命中率最低。
- 不用自己折腾 wbi 签名（动态 feed 端点本就不要求 wbi，但 `Referer` + `Origin` 由浏览器自动加）。
- storage_state 会随 context 自动续期 cookie 有效期；定期持久化覆写一次（`bili-digest run` 跑完落盘）。

#### 4.2.3 健康检查与过期处理

```bash
bili-digest auth check
```
- 调 `/x/web-interface/nav`，`data.isLogin == true` → 通过。
- 失败 → 退出码 2，stderr 打印 `AUTH_EXPIRED`。

`bili-digest run` 启动第 0 步就跑 `auth check`：失败 → 不进入 fetch，直接调 IM 推一条 `B 站登录态过期，请在本机执行 bili-digest auth login`，然后 exit 2。**绝不在 cron 里弹浏览器**。

#### 4.2.4 关注源 API

继续用 Web 动态接口：

```
GET https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/all?type=video&page=N
```

理由（同 v0.1）：动态接口本就是聚合视图，避免 `/x/relation/followings` + 逐 UP `/x/space/wbi/arc/search` 几百次请求。

**翻页停止条件：** `pub_ts < now - window` 或 `has_more == false`。

**输出结构：**
```python
@dataclass
class BiliVideo:
    bvid: str
    aid: int
    title: str
    up_name: str
    up_uid: int
    pub_ts: int
    duration: int          # 秒
    cover: str
    desc: str
    web_url: str           # https://www.bilibili.com/video/{bvid}
    is_charge_only: bool   # 充电专属，跳过
    is_ugc: bool           # 仅处理 UGC，番剧/直播录像/纪录片直接过滤
```

**类型过滤：** dynamic feed 里 `type` 字段会出现 `DYNAMIC_TYPE_AV`（投稿）、`DYNAMIC_TYPE_PGC`（番剧）、`DYNAMIC_TYPE_LIVE_RCMD`（直播）、`DYNAMIC_TYPE_FORWARD`（转发）等，只保留 `DYNAMIC_TYPE_AV`。

#### 4.2.5 单点查询（按需路径）

`bilibili.py` 同时暴露这些 API（都用同一个 Playwright context）：

```python
async def by_url(url: str) -> BiliVideo:
    """从 b23.tv / bilibili.com/video/BVxxx / m.bilibili.com 解析 bvid 后查 view 接口。"""

async def by_bvid(bvid: str) -> BiliVideo:
    """GET /x/web-interface/view?bvid=..."""

async def search_up_by_name(name: str) -> list[UpProfile]:
    """GET /x/web-interface/search/type?search_type=bili_user&keyword=...
    返回前 5 个候选（uid + nickname + sign + face）让 agent / 用户选。"""

async def list_up_videos(up_uid: int, *, n: int = 10, window_days: int | None = None) -> list[BiliVideo]:
    """GET /x/space/wbi/arc/search?mid=...&pn=1&ps=N
    需要 wbi 签名（B站 2023 后强制）；用 Playwright context 调，让浏览器侧自动签名 —
    具体做法：在 page 里跑 `__BiliWbiSign` 函数（从 nav 接口拿 img_key/sub_key 后本地拼）。
    退化方案：失败时改用空间动态 RSS（RSSHub `bilibili/user/video/<uid>`）。"""

async def fuzzy_find(up_name: str, title_keyword: str | None,
                     recent: int = 10, window_days: int | None = None) -> list[BiliVideo]:
    """组合 search_up_by_name + list_up_videos + 标题关键词过滤。
    UP 名歧义时返回多个 UP 的候选，让 agent 把候选打回主对话让用户挑。"""
```

`bili-digest find` / `show` / `ingest <url|bvid>` 都建在这上面。`fuzzy_find` 永远返回 list，单条命中也是 list（让 agent 决定是否要用户确认）。

**关于 wbi 签名：** v0.2 我说"动态 feed 不需要 wbi"是对的，但**空间投稿列表需要**。能不写就不写——优先用浏览器内 `page.evaluate()` 跑 B 站自带的签名 JS，避免在 Python 侧重实现并维护其参数顺序表。

**合规自约束：**
- UA 用 Playwright 默认（真实 Chromium）。
- 翻页之间 `await asyncio.sleep(1.0)`。
- 仓库不发布到 PyPI、不公开宣传"Bilibili API 封装"，自用工具。

### 4.3 视频下载（yt-dlp）

#### 4.3.1 cookies.txt 派生

yt-dlp 不能直接吃 Playwright `storage_state.json`，启动前由 `downloader.py` 转换：

```python
def export_cookies_txt(state_path: Path, out: Path) -> None:
    state = json.loads(state_path.read_text())
    lines = ["# Netscape HTTP Cookie File"]
    for c in state["cookies"]:
        if "bilibili.com" not in c["domain"]:
            continue
        lines.append("\t".join([
            c["domain"],
            "TRUE" if c["domain"].startswith(".") else "FALSE",
            c.get("path", "/"),
            "TRUE" if c.get("secure") else "FALSE",
            str(int(c.get("expires", -1))),
            c["name"],
            c["value"],
        ]))
    out.write_text("\n".join(lines) + "\n")
```

每次 `bili-digest run` 启动写到 `~/.bili-digest/cookies.txt`，用完不删（下次覆盖）。

#### 4.3.2 三段降级

1. **字幕优先**：`yt-dlp --write-subs --write-auto-subs --sub-langs "zh-Hans,zh-CN,ai-zh" --skip-download --convert-subs srt`。拿到 srt → 当作 source。
2. **音频回退**：字幕为空或太短（< 200 字） → `yt-dlp -f "ba[ext=m4a]/ba"`，下到 `audio.m4a`，让 NotebookLM 自带 ASR 转录。
3. **视频回退**（极少）：音频也失败 → `yt-dlp -f "bv*[height<=720]+ba/b[height<=720]"`，封到 mkv。降到 720p 是为了上传体积。

每段都加 `--cookies ~/.bili-digest/cookies.txt --retries 3 --fragment-retries 3 --concurrent-fragments 4`。

#### 4.3.3 跳过条件

- `duration > 7200`（2 小时以上）：跳过，digest.md 里标注「过长，未生成简报，原视频链接：…」。
- `is_charge_only == true`：跳过 + 标注。
- `duration < 60`：跳过（垃圾片头/转场）。

### 4.4 NotebookLM 报告生成

完全走 `notebooklm` CLI（不直接 import 库），保持解耦。每个视频独立 notebook，名字 `Bili-{date}-{up_name}-{title前30字}`。

```bash
NB_ID=$(notebooklm create "Bili-$DATE-$UP-$TITLE" --json | jq -r .id)
SRC_ID=$(notebooklm source add "$SUBTITLE_OR_AUDIO" --notebook $NB_ID --json | jq -r .id)
notebooklm source wait $SRC_ID -n $NB_ID --timeout 600
ART_ID=$(notebooklm generate report \
  --format briefing-doc \
  --append "受众：技术读者；输出中文；段落式 + 关键要点 bullet；不超过 800 字" \
  --notebook $NB_ID --json | jq -r .id)
notebooklm artifact wait $ART_ID -n $NB_ID --timeout 900
notebooklm download report ./data/runs/$DATE/$BVID/report.md -a $ART_ID -n $NB_ID
```

**为什么用 `report --format briefing-doc`：**
- briefing-doc 直接产出 Markdown，最契合"文章简报"需求。
- 已有的 SKILL.md 把 mind-map / report 标为"可靠"操作，不会触发 audio/video 那种频繁 rate limit。
- 速度可控（5–15 分钟）。

**全局语言：** 跑前 `notebooklm language set zh_Hans`（一次性）。

**并发控制：** 同一时刻只对一个视频跑生成（避免触发 Google 的并发限流）。N 个视频串行处理；用 `--retry 3`。

**Profile 隔离：** cron 跑用专属 profile（`NOTEBOOKLM_PROFILE=bili-cron`），避免跟你日常手动用的 default profile 抢 `context.json`。

**清理策略：** 默认保留 notebook（方便事后人工追问）。`bili-digest gc --older-than 30d` 批量删旧的。

### 4.5 配置加载

优先级（高 → 低）：

1. CLI flag（`--max 20`）
2. 环境变量（`BILI_DIGEST_MAX=20`）
3. 项目级 `./bili_digest.toml`
4. 用户级 `~/.bili-digest/config.toml`
5. 内置默认值

`~/.bili-digest/config.toml` 示例：

```toml
[run]
window_days = 7
max_videos = 20
skip_duration_above = 7200      # 秒
skip_duration_below = 60

[notebooklm]
profile = "bili-cron"
report_format = "briefing-doc"
report_prompt = "受众：技术读者；输出中文；段落式 + 关键要点 bullet；不超过 800 字"

[notify]
channel = "feishu"              # feishu | serverchan | telegram
confirm_before_push = false     # cron 模式自动 false
truncate_per_item = 600         # 单条目摘要截断字符数

[paths]
storage_state = "~/.bili-digest/storage_state.json"
data_dir = "./data"
```

敏感凭据（webhook URL、tokens）只走 `.env` / 系统 keychain，不进 toml。

### 4.6 周报装订

跑完所有视频后，把每个 `report.md` 抽前 N 字 + 视频元信息，拼成一份 `digest-<date>.md`：

```markdown
# Bilibili 关注周报 · 2026-04-22 → 2026-04-29

> 共 7 位 UP 更新 12 条，已生成 10 份简报，跳过 2 条（详见末尾）。

## 1. 【UP 名】视频标题
- 时长 18:32 · 发布 04-27 19:30
- 一句话：……（report.md 的开头一段，截断到 ~120 字）
- 要点：
  - …
  - …
- 链接：[原视频](https://b23.tv/xxx) · [完整简报](file://…/report.md) · [NotebookLM](https://notebooklm.google.com/notebook/<id>)

## 2. ……

---

### 本期未处理
- 【UP】《...》—— 时长 2h45m，超阈值跳过。原视频：…
- 【UP】《...》—— 字幕/音频均下载失败，已记入 failed 队列下次重试。
```

LLM 介入点（可选）：装订阶段让 agent 对每条做一句话浓缩，比纯字符截断质量高。`bili-digest compile --use-llm` 控制。

### 4.7 IM 推送

**默认推荐：飞书自定义机器人 webhook**。理由：单条消息支持富文本卡片 + Markdown，不像企微对个人号不友好；不像 Server酱 限频。

**消息策略：**
- 主消息发"目录"卡片（每个视频一行，带链接）。
- 每条视频的完整简报：
  - **方案 A**（默认）：直接把 `report.md` 内容发为单独的卡片消息，分多条。
  - **方案 B**（fallback）：超长（> 30 KB 单条）时上传到 GitHub Gist（用 `GH_TOKEN`），消息里只放链接。

**Notifier Protocol：**

```python
class Notifier(Protocol):
    def push(self, title: str, markdown: str, *, attachments: list[Path] = ()) -> None: ...
```

实现：`feishu.FeishuNotifier`、`serverchan.ServerChanNotifier`、`telegram.TelegramNotifier`，由配置 `notify.channel` 选择。

**送达确认：** 每条消息记录 `pushed: true | timestamp` 写回 state.json，重发时跳过。

### 4.8 状态与去重

`data/state.json`：

```json
{
  "last_run": "2026-04-29T09:00:00+08:00",
  "processed": {
    "BV1xx411c7mD": {
      "ingested_at": "2026-04-29T09:12:33+08:00",
      "notebook_id": "abc123…",
      "report_path": "data/runs/2026-04-29/BV1xx.../report.md",
      "pushed_at": "2026-04-29T09:45:01+08:00"
    }
  },
  "failed": {
    "BV1yy...": {
      "first_seen": "2026-04-22T09:00:00+08:00",
      "last_error": "rate-limit",
      "attempts": 2,
      "next_retry_after": "2026-05-06T09:00:00+08:00"
    }
  },
  "skipped": {
    "BV1zz...": {"reason": "duration>7200", "seen_at": "..."}
  }
}
```

去重逻辑：
- bvid ∈ `processed` → 跳过。
- bvid ∈ `failed` 且 `attempts < 3` 且 `now > next_retry_after` → 重试。
- bvid ∈ `failed` 且 `attempts >= 3` → 跳过 + 周报末尾标注「放弃」。
- bvid ∈ `skipped` → 永不重试（除非用户手动 `bili-digest state reset BV1zz...`）。

**并发锁：** `data/.lock` 文件（fcntl）+ OpenClaw isolated job 自带运行锁，双保险。

### 4.9 调度（OpenClaw cron）

**首选：用 OpenClaw 的内置 cron**（`openclaw cron status / run / runs / edit / rm`，支持 `at | every | cron`，可选 isolated 会话）。

**配置示例（按 OpenClaw 实际语法填）：**

```bash
openclaw cron add \
  --kind cron \
  --expr "0 9 * * 1" \
  --tz Asia/Shanghai \
  --isolated \
  --name "bili-weekly-digest" \
  --invoke "/bili-digest"          # 让 OpenClaw 进入 skill 主流程
```

skill 内会调 `bili-digest run --window 7d --max 20 --no-confirm`。

**兜底（OpenClaw 不可用）：** macOS launchd plist 模板放在 `skills/bilibili-digest/scripts/com.user.bili-digest.plist.example`，调 `run_once.sh`。

```bash
# run_once.sh 关键内容
set -euo pipefail
exec >> "$HOME/.bili-digest/logs/$(date +%F).log" 2>&1
flock -n /tmp/bili-digest.lock -c "bili-digest run --window 7d --max 20 --no-confirm"
```

---

## 5. 关键流程

两条路径共用 §5.3 的「单视频核心管线」。Step 0（auth check）两条都跑。

### 5.1 流程 A：cron 周报

0. **auth check**：`bili-digest auth check` 失败 → 推一条 IM 告警 → exit 2，**不进入下面任何步骤**。
1. cron 触发 → OpenClaw 启动 isolated 会话 → 加载 `bilibili-digest` skill → 调 `bili-digest run --window 7d`。
2. **fetch**：
   - 加载 `~/.bili-digest/storage_state.json` 进 Playwright context。
   - 分页拉动态 feed，按 `pub_ts` 过滤 7 天内、type=`DYNAMIC_TYPE_AV`、非充电专属。
   - diff `state.processed` ∪ `state.skipped` ∪ `state.failed(attempts>=3)`，得到 `new = [BiliVideo, ...]`。
   - 用 storage_state 覆写持久化（cookie 续期）。
3. **ingest**（串行，每个跑 §5.3 核心管线，每个最多 ~15 分钟）。
4. **compile**：拼 `data/digest-<date>.md`。LLM 可对每条做一句话浓缩（可选）。
5. **push**：飞书 webhook 发卡片；失败回退 Server酱；都失败则把 digest.md 留在本地，IM 推一条「装订完成但推送失败」短消息。
6. 写 `state.last_run`，归档 `data/runs/<date>/`（保留 7 天）。
7. cron isolated 会话退出，OpenClaw 把执行摘要回灌主会话。

**预估耗时：** 12 个视频 × ~10 分钟 ≈ 2 小时（NotebookLM 是瓶颈）。可接受（异步周报）。优化路径："先 push 已完成的，未完成的下次再发"。

### 5.2 流程 B：会话内按需处理单视频

0. **auth check**：失败 → 主对话告知用户在本机跑 `bili-digest auth login`，终止。
1. **入口归一化**（agent 在 skill 引导下做）：
   - 用户给 URL → 提 bvid → `bili-digest ingest <bvid> --push`。
   - 用户给 bvid / avid → 同上。
   - 用户给 "UP 名 + 模糊描述"：
     - `bili-digest find --up "<name>" [--title-contains "<kw>"] [--recent N] --json` 拿候选。
     - 候选 0 条 → 告知用户可能未关注/扩窗口/拼写问题。
     - 候选 1 条且高置信（标题关键词命中或用户说"最新") → agent 在主对话展示「准备处理 BV1xx《标题》(UP) — 时长 X，确认?」，用户确认后 ingest。
     - 候选多条 → agent 把列表打回主对话，用户挑序号或 bvid，再 ingest。
2. **ingest**（§5.3 核心管线）。
3. **直推**：`--push` 让 ingest 末尾直接调 IM，不走 compile（单视频不需要装订）。模板：标题 + UP + 时长 + 简报正文 + 链接。
4. 写 `state.processed[bvid]`，归档 `data/runs/<date>/`。

**预估耗时：** 单视频 5–15 分钟。Skill 必须在开始时告诉用户预估时间。

### 5.3 单视频核心管线（A/B 共用）

输入：`BiliVideo`，输出：`report.md` + `meta.json`，幂等。

1. 跳过条件：`bvid ∈ state.processed`（除非 `--force`）/ `duration > 7200` / `duration < 60` / `is_charge_only`。
2. yt-dlp 抽字幕（zh-Hans/zh-CN/ai-zh，srt）；
3. 字幕为空或 < 200 字 → yt-dlp 下音频 m4a；
4. 音频失败 → yt-dlp 下 720p mkv。
5. notebooklm: `create` → `source add` → `source wait` → `generate report --format briefing-doc` → `artifact wait` → `download report`。
6. 写 `state.processed[bvid]`；任何步骤失败 → 写 `state.failed[bvid]`（attempts++、next_retry_after = now + 7d）。

---

## 6. 风险与缓解

| 风险 | 缓解 |
|---|---|
| Bilibili 反爬 / 接口变更 | Playwright 真实浏览器 + 限速；接口失效切到 RSSHub `bilibili/user/dynamic/<uid>` 备份方案 |
| Bilibili 法律风险 | 自用、限速、不公开 API 封装；仓库不发布到 PyPI |
| NotebookLM 内部 RPC 变更（`notebooklm-py` 自承认 unstable） | 钉版本、CI 跑 smoke；只用 report 类生成（"可靠"操作） |
| Google 限流（audio/video 不稳定） | 只用 report 类生成（briefing-doc/study-guide），不碰 audio/video |
| Bilibili storage_state 过期 | `auth check` 在第 0 步拦截 → IM 告警 → 人工 `auth login` 扫码（< 1 分钟） |
| NotebookLM cookie 过期 | 同上，调 `notebooklm auth check` |
| 长视频字幕缺失 | 三段降级：字幕 → 音频 → 720p mp4 |
| 视频体积过大上传超时 | 优先字幕（KB 级），最后才走 mp4 且降到 720p |
| IM 单条消息超长 | 切片 + Gist fallback |
| 同一 cron 重叠跑（上周没跑完，本周又触发） | OpenClaw isolated 自带运行锁；额外 `data/.lock` 文件防御 |
| 周报推送失败但视频已 ingest | state 拆分 `pushed_at`，下次 `--retry-push` 只重发未送达的 |
| 隐私 | storage_state、webhook URL、GH_TOKEN 都只读 `~/.bili-digest/` 与 `.env`，不入仓；`.gitignore` 兜底 |

---

## 7. 实施分阶段

**Phase 0：脚手架 + 鉴权（半天）**
- `pyproject.toml`、`bili-digest` CLI 骨架（click + 子命令占位）。
- `bili-digest auth login` / `auth check` 跑通，能扫码、能验证 nav 接口返回 isLogin=true。
- `bili-digest fetch --window 7d --json` 列出过去 7 天的关注新视频（不下载、不上传）。

**Phase 1：单视频端到端（1 天）— 流程 B 优先**
- `downloader.py`：cookies.txt 转换 + 三段降级。
- `notebooklm_runner.py`：subprocess 调 `notebooklm` CLI，处理超时与重试。
- `bili-digest ingest <bvid|url> --push` 跑通 1 个视频 → 飞书收到简报。
- 这一步先做按需路径，因为它最小可用、调试反馈快。

**Phase 2：流程 A 打通（半天）**
- 在 Phase 1 共用管线之上加 `fetch` + `compile`。
- `bili-digest run --max 1` → `--max 20` 跑通周报装订 + 推送。

**Phase 3：Skill + cron + 按需查找（1 天）**
- 写 `skills/bilibili-digest/SKILL.md`（包含 §4.1 的双路径触发说明）+ `run_once.sh`。
- `bili-digest find` / `show` 完成（需要 wbi 签名 via `page.evaluate`）。
- `make install-skill` 软链到 `~/.agents/skills/` 和 `~/.claude/skills/`。
- `openclaw cron add` 周一 09:00（或 launchd 兜底）。
- 在 OpenClaw 会话里测三句话各一次：URL / bvid / "UP+模糊描述"。
- 跑一次 dry-run（`--dry-run` 只 fetch + compile 不 push）+ 一次真实 cron 触发。

**Phase 4：稳健性（1 天）**
- 失败重试矩阵、降级路径、Gist fallback、长消息切片、`.lock` 并发锁。
- 结构化日志 + `bili-digest doctor`（一键体检：auth / disk / notebooklm / yt-dlp 版本）。
- README + 故障排查清单 + launchd plist 模板。

**Phase 5（可选 v2）：**
- 同一 UP 多条视频合并简报。
- 关键词过滤（标题/标签命中才处理，避免娱乐内容）。
- 推送时附"上一周对比变化"。
- 评论区 / 弹幕 source（前提：NotebookLM 能稳定吃文本流）。
- Skill 触发评测：用 skill-creator 的 `run_loop` 跑 trigger eval，优化 description 让"影视飓风最新那期"这类自然语言更可靠地命中 path B。

---

## 8. CLI 命令矩阵

| 命令 | 退出码 | 副作用 | 用途 |
|---|---|---|---|
| `bili-digest auth login` | 0 / 1(取消) | 写 storage_state.json | 首次 / relogin |
| `bili-digest auth check` | 0 / 2(过期) | 只读 | cron 第 0 步、CI |
| `bili-digest fetch --window 7d [--json]` | 0 / 3(网络) | 只读 | 调试关注源 |
| `bili-digest find --up <name> [--title-contains <kw>] [--recent N] [--window <days>d] [--json]` | 0 / 3(网络) | 只读 | 流程 B 入口归一化 |
| `bili-digest show <bvid|url> [--json]` | 0 / 3(网络) | 只读 | 看元数据再决定 |
| `bili-digest ingest <bvid|url> [--force] [--push] [--no-confirm]` | 0 / 4(下载) / 5(NLM) / 6(IM) | 写 data/runs + state，可选 push | 单视频处理（流程 B 主用） |
| `bili-digest compile --date YYYY-MM-DD [--use-llm]` | 0 | 写 digest.md | 调试装订 |
| `bili-digest push <md-path> [--channel feishu]` | 0 / 6(IM) | 调 webhook + 写 state.pushed_at | 重发已生成 md |
| `bili-digest run [--window 7d --max 20 --dry-run --no-confirm]` | 0 / 上述任一 | 全流程 | cron 入口（流程 A） |
| `bili-digest state list [--processed/--failed/--skipped]` | 0 | 只读 | 排障 |
| `bili-digest state reset <bvid>` | 0 | 写 state | 强制重跑 |
| `bili-digest doctor` | 0 / 7(异常) | 只读 | 体检 |
| `bili-digest gc --older-than 30d` | 0 | 删 NotebookLM + 本地 runs | 清理 |

---

## 9. 默认值与可覆盖项

| 项 | 默认 | 覆盖方式 | 当前判断依据 |
|---|---|---|---|
| 调度频率 | 周报，周一 09:00 Asia/Shanghai | cron expr | 日报 NLM 成本高 + 信息密度低 |
| 时间窗口 | 7d | `--window` | 与频率匹配 |
| 单次最多视频数 | 20 | `--max` / `run.max_videos` | 12 视频 ≈ 2h，20 是上限 |
| 视频时长上限 | 7200s (2h) | `run.skip_duration_above` | 超过基本是直播录像 |
| 视频时长下限 | 60s | `run.skip_duration_below` | 过滤片头/转场垃圾 |
| 简报受众 prompt | "技术读者；中文；800 字内" | `notebooklm.report_prompt` | 假设关注 UP 偏技术 |
| IM 渠道 | 飞书自定义机器人 | `notify.channel` | 富文本最强；个人也能用 |
| NotebookLM profile | `bili-cron` | `notebooklm.profile` | 与日常 default 隔离 |
| storage_state 路径 | `~/.bili-digest/storage_state.json` | `paths.storage_state` | 与 NotebookLM 同构 |

---

## 10. 待你确认（可在 Phase 0 完成前回复）

1. **OpenClaw 是否已安装**（`which openclaw`）？没装的话 Phase 2 走 launchd plist 兜底，skill 文件本身不变。
2. **关注数量级**：大致多少 UP？过去 7 天平均几条新视频？>30 时要把 `--max` 调小或改双周报。
3. **IM 渠道**：默认飞书 webhook 是否 OK？你已经有飞书自定义机器人 webhook URL 吗？没有就先用 Server酱 Turbo 把第一版跑起来。
4. **关注内容画像**：偏技术 / 财经 / 娱乐 / 混合？影响 §4.4 的 report prompt 默认。
5. **NotebookLM profile**：直接复用你现有的 `~/.notebooklm/storage_state.json`，还是创建专属 `bili-cron` profile？后者更稳但要重扫一次码。

未回复前，按 §9 默认值实施，不阻塞 Phase 0–1。

---

## 11. 参考与依赖清单

- `notebooklm-py` PyPI 包（v0.3.4，`uv add 'notebooklm-py[browser]'`）：提供 `notebooklm` CLI 命令；本地 `notebooklm-py/` 仓库作为参考（`SKILL.md`、`docs/cli-reference.md`、`AGENTS.md`），不直接依赖源码。
- `playwright` Python（`playwright>=1.45`，`playwright install chromium`）。
- `yt-dlp`（最新发行版，2026-04 起 Bilibili 模块持续维护）。
- Bilibili Web Dynamic Feed：`/x/polymer/web-dynamic/v1/feed/all`（自用、不发布封装）。
- OpenClaw：skill 发现路径、`openclaw cron` 调度、`clawhub` 同步。
- 飞书自定义机器人 webhook（富文本卡片）/ Server酱 Turbo（个人号兜底）/ Telegram bot（科学上网时备选）。

---

## Sources（外部材料）

- [OpenClaw Skills 文档](https://github.com/openclaw/openclaw/blob/main/docs/tools/skills.md)
- [OpenClaw Cron Jobs](https://docs.openclaw.ai/automation/cron-jobs)
- [Playwright Python — Authentication / Storage State](https://playwright.dev/python/docs/auth)
- [Playwright Python — APIRequestContext](https://playwright.dev/python/docs/api/class-apirequestcontext)
- [yt-dlp 官方仓库](https://github.com/yt-dlp/yt-dlp)
- [bilibili-api (Nemo2011)](https://github.com/Nemo2011/bilibili-api)
- [飞书自定义机器人](https://www.feishu.cn/content/7271149634339422210)
- [Server 酱 Turbo](https://sct.ftqq.com/)
- 本仓库已有：`notebooklm-py/SKILL.md`、`notebooklm-py/docs/cli-reference.md`、`notebooklm-py/AGENTS.md`
