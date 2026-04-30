"""bili-digest — main CLI.

Phase 1 commands: auth login/check, show, ingest, state list/reset.
Phase 2 (later): fetch, run, compile, push (standalone).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from . import __version__, auth, bilibili
from .compile import compile_digest
from .config import edit_user_toml, load_config
from .downloader import Downloader, DownloadError, SourceKind, export_cookies_txt
from .notebooklm_runner import NotebookLMError, NotebookLMRunner
from .notify import NotifyError, get_notifier
from .state import State

console = Console()
err = Console(stderr=True, style="bold red")


# Exit codes (also see DESIGN.md §8)
EXIT_OK = 0
EXIT_USER_CANCEL = 1
EXIT_AUTH_EXPIRED = 2
EXIT_NETWORK = 3
EXIT_DOWNLOAD = 4
EXIT_NLM = 5
EXIT_IM = 6
EXIT_DOCTOR = 7


@click.group()
@click.version_option(__version__, prog_name="bili-digest")
def main() -> None:
    """Bilibili followed-UPs → NotebookLM → IM digest."""


# ─── auth ──────────────────────────────────────────────────────────────────


@main.group("auth")
def auth_group() -> None:
    """B 站扫码登录 / 健康检查（用 Playwright 管理 storage_state）。"""


@auth_group.command("login")
def auth_login() -> None:
    """打开浏览器扫码登录 B 站，把登录态存到 ~/.bili-digest/storage_state.json。"""
    cfg = load_config()
    try:
        status = asyncio.run(auth.login(cfg.paths.storage_state))
    except (KeyboardInterrupt, TimeoutError) as e:
        err.print(f"登录取消/超时：{e}")
        sys.exit(EXIT_USER_CANCEL)
    except Exception as e:  # noqa: BLE001
        err.print(f"登录失败：{e}")
        sys.exit(EXIT_AUTH_EXPIRED)
    console.print(f"[green]✓[/] 登录成功：{status.uname} (uid={status.mid})")


@auth_group.command("check")
@click.option("--json", "as_json", is_flag=True, help="JSON 输出（脚本用）。")
def auth_check(as_json: bool) -> None:
    """检查 B 站登录态。失败退出码 2。"""
    cfg = load_config()
    status = asyncio.run(auth.check(cfg.paths.storage_state))
    if as_json:
        click.echo(
            json.dumps(
                {
                    "is_login": status.is_login,
                    "uname": status.uname,
                    "mid": status.mid,
                    "error": status.error,
                },
                ensure_ascii=False,
            )
        )
    else:
        if status.is_login:
            console.print(f"[green]✓[/] 已登录：{status.uname} (uid={status.mid})")
        else:
            err.print(f"未登录或登录态失效：{status.error}")
    sys.exit(EXIT_OK if status.is_login else EXIT_AUTH_EXPIRED)


# ─── show ──────────────────────────────────────────────────────────────────


@main.command("show")
@click.argument("ref")
@click.option("--json", "as_json", is_flag=True)
def show_cmd(ref: str, as_json: bool) -> None:
    """查看视频元信息（不下载）。REF 可以是 URL / bvid / avid。"""
    cfg = load_config()

    async def _go():
        async with bilibili.bilibili_context(cfg.paths.storage_state) as bili:
            return await bili.by_url(ref) if ("/" in ref or ref.startswith("http")) else await bili.by_bvid(_normalize_bvid(ref))

    try:
        v = asyncio.run(_go())
    except bilibili.BilibiliError as e:
        err.print(str(e))
        sys.exit(EXIT_NETWORK)

    if as_json:
        click.echo(_video_to_json(v))
        return
    _print_video_card(v)


# ─── ingest ────────────────────────────────────────────────────────────────


@main.command("ingest")
@click.argument("ref")
@click.option("--force", is_flag=True, help="即使已 processed 也重新跑。")
@click.option("--push/--no-push", default=False, help="跑完直接推 IM。")
@click.option("--no-confirm", is_flag=True, help="跳过确认（cron 模式用）。")
def ingest_cmd(ref: str, force: bool, push: bool, no_confirm: bool) -> None:
    """处理单个视频：下载 → NotebookLM 简报 → (可选) 推送 IM。"""
    cfg = load_config()
    state = State(cfg.paths.state_file)

    # 1. 解析视频元信息
    async def _resolve():
        async with bilibili.bilibili_context(cfg.paths.storage_state) as bili:
            return await bili.by_url(ref) if ("/" in ref or ref.startswith("http")) else await bili.by_bvid(_normalize_bvid(ref))

    try:
        video = asyncio.run(_resolve())
    except bilibili.BilibiliError as e:
        err.print(f"解析视频失败：{e}")
        sys.exit(EXIT_NETWORK)

    _print_video_card(video)

    # 2. 跳过条件
    if state.is_processed(video.bvid) and not force:
        rec = state.get_processed(video.bvid)
        console.print(f"[yellow]·[/] 已处理过 ({rec.get('ingested_at')})。加 --force 可重跑。")
        if push and rec and rec.get("report_path"):
            rp = Path(rec["report_path"])
            if rp.exists():
                console.print("[cyan]→[/] 直接推送已存在的报告。")
                try:
                    notifier = get_notifier(cfg)
                    _push_single_video(notifier, cfg, video, rp)
                    state.mark_pushed(video.bvid)
                    state.save()
                except NotifyError as e:
                    err.print(f"IM 推送失败：{e}")
                    sys.exit(EXIT_IM)
        sys.exit(EXIT_OK)

    if video.is_charge_only:
        state.mark_skipped(video.bvid, "is_charge_only")
        state.save()
        err.print("视频为充电专属，已跳过。")
        sys.exit(EXIT_OK)
    if video.duration > cfg.run.skip_duration_above:
        state.mark_skipped(video.bvid, f"duration>{cfg.run.skip_duration_above}")
        state.save()
        err.print(f"视频时长 {video.duration}s 超过阈值，已跳过。")
        sys.exit(EXIT_OK)
    if video.duration < cfg.run.skip_duration_below:
        state.mark_skipped(video.bvid, f"duration<{cfg.run.skip_duration_below}")
        state.save()
        err.print(f"视频时长 {video.duration}s 太短，已跳过。")
        sys.exit(EXIT_OK)

    # 3. 确认
    if not no_confirm and push:
        if not click.confirm(
            f"将处理并推送，预计 5–15 分钟。继续？", default=True
        ):
            sys.exit(EXIT_USER_CANCEL)

    # 4. 跑核心管线
    try:
        out = _run_core_pipeline(cfg, video)
    except DownloadError as e:
        state.mark_failed(video.bvid, f"download: {e}")
        state.save()
        err.print(f"下载失败：{e}")
        sys.exit(EXIT_DOWNLOAD)
    except NotebookLMError as e:
        state.mark_failed(video.bvid, f"notebooklm: {e}")
        state.save()
        err.print(f"NotebookLM 失败：{e}")
        sys.exit(EXIT_NLM)

    # 5. 写状态：mark_processed + 立即落盘（在 push 之前，所以推送失败也不会丢 ingest 结果）
    state.mark_processed(
        video.bvid,
        notebook_id=out.notebook_id,
        report_path=str(out.report_path),
        title=video.title,
        up_name=video.up_name,
    )
    state.save()
    console.print(f"[green]✓[/] 简报生成完成：{out.report_path}")

    # 6. push
    if push:
        try:
            notifier = get_notifier(cfg)
            _push_single_video(notifier, cfg, video, out.report_path)
            state.mark_pushed(video.bvid)
            state.save()
        except NotifyError as e:
            err.print(f"IM 推送失败（报告已生成 + state.processed 已写）：{e}")
            sys.exit(EXIT_IM)


# ─── fetch ─────────────────────────────────────────────────────────────────


@main.command("fetch")
@click.option("--window", "window_days", default=7, type=int, help="回看天数。")
@click.option("--max", "max_videos", default=50, type=int, help="最多返回多少视频。")
@click.option("--json", "as_json", is_flag=True)
def fetch_cmd(window_days: int, max_videos: int, as_json: bool) -> None:
    """拉关注 UP 主在过去 N 天内的新视频（不下载、不生成）。"""
    cfg = load_config()

    async def _go():
        async with bilibili.bilibili_context(cfg.paths.storage_state) as bili:
            return await bili.fetch_followed_videos(
                window_seconds=window_days * 86400, max_videos=max_videos
            )

    try:
        videos = asyncio.run(_go())
    except bilibili.BilibiliError as e:
        err.print(str(e))
        sys.exit(EXIT_NETWORK)

    if as_json:
        click.echo(json.dumps([_video_dict(v) for v in videos], ensure_ascii=False, indent=2))
        return

    if not videos:
        console.print(f"[dim]过去 {window_days} 天没有新视频。[/]")
        return

    table = Table(title=f"关注 UP · 过去 {window_days} 天 · {len(videos)} 条")
    table.add_column("bvid")
    table.add_column("up")
    table.add_column("dur")
    table.add_column("pub")
    table.add_column("title")
    for v in videos:
        pub = datetime.fromtimestamp(v.pub_ts).strftime("%m-%d %H:%M")
        dur_h, dur_m = divmod(v.duration, 60)
        table.add_row(
            v.bvid,
            v.up_name[:15],
            f"{dur_h}:{dur_m:02d}",
            pub,
            v.title[:50],
        )
    console.print(table)


# ─── find (按 UP / 标题模糊匹配) ──────────────────────────────────────────


@main.command("find")
@click.option("--up", "up_name", required=True, help="UP 主名（子串匹配，大小写不敏感）。")
@click.option("--title-contains", "title_kw", default=None, help="标题关键词（子串匹配）。")
@click.option("--recent", default=None, type=int, help="只看每个 UP 最新 N 条命中。")
@click.option("--window", "window_days", default=30, type=int, help="向前看多少天（默认 30）。")
@click.option("--max-scan", default=200, type=int, help="动态 feed 最多扫描多少条。")
@click.option("--json", "as_json", is_flag=True)
def find_cmd(
    up_name: str,
    title_kw: str | None,
    recent: int | None,
    window_days: int,
    max_scan: int,
    as_json: bool,
) -> None:
    """在「关注 UP 主的近期视频」里按 UP 名 + 标题关键词模糊查找。

    只能找你已关注的 UP 主（用动态 feed，不需要 wbi 签名）。命中后用 `ingest` 处理。
    """
    cfg = load_config()

    async def _go():
        async with bilibili.bilibili_context(cfg.paths.storage_state) as bili:
            return await bili.fetch_followed_videos(
                window_seconds=window_days * 86400, max_videos=max_scan
            )

    try:
        videos = asyncio.run(_go())
    except bilibili.BilibiliError as e:
        err.print(str(e))
        sys.exit(EXIT_NETWORK)

    needle_up = up_name.casefold()
    needle_title = (title_kw or "").casefold()

    matched: list[bilibili.BiliVideo] = []
    for v in videos:
        if needle_up not in v.up_name.casefold():
            continue
        if needle_title and needle_title not in v.title.casefold():
            continue
        matched.append(v)

    if recent is not None:
        # Keep top-N per UP (videos are roughly newest-first from the feed).
        per_up: dict[str, list[bilibili.BiliVideo]] = {}
        order: list[str] = []
        for v in matched:
            if v.up_name not in per_up:
                per_up[v.up_name] = []
                order.append(v.up_name)
            if len(per_up[v.up_name]) < recent:
                per_up[v.up_name].append(v)
        matched = [v for up in order for v in per_up[up]]

    if as_json:
        click.echo(json.dumps([_video_dict(v) for v in matched], ensure_ascii=False, indent=2))
        return

    if not matched:
        console.print(
            f"[yellow]·[/] 没在近 {window_days} 天关注 UP 主的视频里找到匹配。"
            "（找的是已关注的 UP；未关注的 UP 暂不支持。）"
        )
        sys.exit(EXIT_OK)

    table = Table(title=f"匹配 {len(matched)} 条 · UP~'{up_name}'" + (f" · title~'{title_kw}'" if title_kw else ""))
    table.add_column("bvid")
    table.add_column("up")
    table.add_column("dur")
    table.add_column("pub")
    table.add_column("title")
    for v in matched:
        pub = datetime.fromtimestamp(v.pub_ts).strftime("%m-%d %H:%M")
        dur_h, dur_m = divmod(v.duration, 60)
        table.add_row(v.bvid, v.up_name[:15], f"{dur_h}:{dur_m:02d}", pub, v.title[:50])
    console.print(table)


# ─── run (daily — 白名单 UP 主，过去 N 小时新视频，per-video 推送) ───────────


@main.command("run")
@click.option("--hours", "window_hours", default=None, type=int, help="回看小时数（默认 24）。")
@click.option("--max", "max_videos", default=None, type=int)
@click.option("--dry-run", is_flag=True, help="只 fetch + 过滤，不下载、不推送。")
@click.option("--no-confirm", is_flag=True, help="cron 模式必备。")
def run_cmd(window_hours: int | None, max_videos: int | None, dry_run: bool, no_confirm: bool) -> None:
    """每日处理白名单 UP 主在过去 N 小时（默认 24h）发布的新视频。

    每条视频独立推送（无装订汇总）。流程：
      0. auth check（B 站登录态）
      0.5. whitelist check（空 → IM 告警 + exit）
      1. fetch 关注 feed × 过滤白名单 × 过滤时长 × 去重已处理
      2. 串行：下载 → NotebookLM → IM 推送 → mark_processed
    """
    cfg = load_config()
    hours = window_hours or cfg.run.window_hours
    cap = max_videos or cfg.run.max_videos

    # Step 0: auth check
    auth_status = asyncio.run(auth.check(cfg.paths.storage_state))
    if not auth_status.is_login:
        msg = f"B 站登录态过期或缺失：{auth_status.error}。请在本机执行 `bili-digest auth login`。"
        err.print(msg)
        try:
            notifier = get_notifier(cfg)
            notifier.push(title="⚠ bili-digest 登录态过期", markdown=msg)
        except Exception as e:  # noqa: BLE001
            err.print(f"(同时 IM 告警也失败：{e})")
        sys.exit(EXIT_AUTH_EXPIRED)

    # Step 0.5: whitelist must be configured
    if cfg.whitelist.is_empty:
        msg = (
            "⚠ 白名单为空，bili-digest 不会处理任何视频。\n\n"
            "在 `~/.bili-digest/config.toml` 加：\n\n"
            "```toml\n[whitelist]\nup_uids = [12345, 67890]\n```\n\n"
            "或：`bili-digest whitelist suggest --window 30`（探索关注 UP）+ "
            "`bili-digest whitelist add <uid>`。"
        )
        # markup=False — message contains "[whitelist]" / "[12345, 67890]" which
        # would otherwise be parsed as rich markup tags.
        err.print(msg, markup=False)
        try:
            notifier = get_notifier(cfg)
            notifier.push(title="⚠ bili-digest 白名单未配置", markdown=msg)
        except Exception as e:  # noqa: BLE001
            err.print(f"(同时 IM 告警也失败：{e})")
        sys.exit(EXIT_DOCTOR)

    state = State(cfg.paths.state_file)

    # Step 1: fetch
    async def _fetch():
        async with bilibili.bilibili_context(cfg.paths.storage_state) as bili:
            return await bili.fetch_followed_videos(
                window_seconds=hours * 3600, max_videos=cap * 5
            )

    try:
        candidates = asyncio.run(_fetch())
    except bilibili.BilibiliError as e:
        err.print(f"fetch 失败：{e}")
        sys.exit(EXIT_NETWORK)

    # Step 2: filter
    new_videos: list[bilibili.BiliVideo] = []
    skip_whitelist: list[bilibili.BiliVideo] = []
    skip_duration_long: list[bilibili.BiliVideo] = []
    for v in candidates:
        if state.is_processed(v.bvid):
            continue
        if state.is_skipped(v.bvid):
            continue
        if state.is_giving_up(v.bvid):
            continue
        if not state.should_retry(v.bvid):
            continue
        if not cfg.whitelist.contains(v.up_uid):
            # 白名单是动态的（用户可能后续 add），所以不进 state.skipped 永久标记。
            skip_whitelist.append(v)
            continue
        if v.duration and v.duration > cfg.run.skip_duration_above:
            state.mark_skipped(v.bvid, f"duration>{cfg.run.skip_duration_above}")
            skip_duration_long.append(v)
            continue
        if v.duration and v.duration < cfg.run.skip_duration_below:
            state.mark_skipped(v.bvid, f"duration<{cfg.run.skip_duration_below}")
            continue
        if v.is_charge_only:
            state.mark_skipped(v.bvid, "is_charge_only")
            continue
        new_videos.append(v)
        if len(new_videos) >= cap:
            break
    state.save()

    console.print(
        f"[cyan]·[/] 候选 {len(candidates)} → "
        f"待处理 {len(new_videos)} · "
        f"白名单外 {len(skip_whitelist)} · "
        f"超时长 {len(skip_duration_long)} "
        f"(窗口 {hours}h, 上限 {cap})"
    )
    if skip_whitelist:
        console.print("[dim]白名单外（前 5 个示例）：[/]")
        for v in skip_whitelist[:5]:
            console.print(f"  [dim]· {v.up_name} (uid={v.up_uid}) — {v.title[:40]}[/]")

    if dry_run:
        console.print("[yellow]·[/] dry-run 模式：跳过 ingest / push。")
        for v in new_videos:
            console.print(f"  - {v.bvid} [{v.up_name}] {v.title[:60]}")
        sys.exit(EXIT_OK)

    if not new_videos:
        console.print("[dim]没有可处理的新视频。[/]")
        sys.exit(EXIT_OK)

    # Step 3: ingest + per-video push (serial)
    notifier = None
    try:
        notifier = get_notifier(cfg)
    except NotifyError as e:
        err.print(f"IM 配置错误（视频会处理但不会推送）：{e}")

    for i, v in enumerate(new_videos, 1):
        console.print(f"\n[bold cyan]── [{i}/{len(new_videos)}] {v.bvid} ──[/]")
        _print_video_card(v)
        st = State(cfg.paths.state_file)
        try:
            out = _run_core_pipeline(cfg, v)
        except DownloadError as e:
            st.mark_failed(v.bvid, f"download: {e}")
            st.save()
            err.print(f"  下载失败（继续下一个）：{e}")
            continue
        except NotebookLMError as e:
            st.mark_failed(v.bvid, f"notebooklm: {e}")
            st.save()
            err.print(f"  NotebookLM 失败（继续下一个）：{e}")
            continue

        st.mark_processed(
            v.bvid,
            notebook_id=out.notebook_id,
            report_path=str(out.report_path),
            title=v.title,
            up_name=v.up_name,
        )
        st.save()

        # Per-video push (continue on failure — Q5=A, no batch summary IM message)
        if notifier is not None:
            try:
                _push_single_video(notifier, cfg, v, out.report_path)
                st.mark_pushed(v.bvid)
                st.save()
            except NotifyError as e:
                err.print(f"  推送失败（继续下一个，state.processed 已保留）：{e}")

    state = State(cfg.paths.state_file)
    state.set_last_run()
    state.save()
    console.print(
        f"\n[green]✓[/] 完成：尝试处理 {len(new_videos)} 条；"
        f"详情见日志或 `bili-digest state list`。"
    )


# ─── compile (单独装订) ────────────────────────────────────────────────────


@main.command("compile")
@click.option("--window", "window_days", default=7, type=int)
@click.option("--out", "out_path", type=click.Path(path_type=Path), default=None)
def compile_cmd(window_days: int, out_path: Path | None) -> None:
    """从 state.processed 装订一份 digest.md（不重新跑 NotebookLM）。"""
    cfg = load_config()
    state = State(cfg.paths.state_file)
    out = out_path or cfg.paths.data_dir / f"digest-{date.today().isoformat()}.md"
    compile_digest(
        state,
        out_path=out,
        window_days=window_days,
        truncate_per_item=cfg.notify.truncate_per_item,
    )
    console.print(f"[green]✓[/] {out}")


# ─── push (单独推送) ──────────────────────────────────────────────────────


@main.command("push")
@click.argument("md_path", type=click.Path(exists=True, path_type=Path))
@click.option("--title", default=None, help="消息标题，默认从文件名生成。")
def push_cmd(md_path: Path, title: str | None) -> None:
    """推送一份已生成的 markdown 到 IM。"""
    cfg = load_config()
    try:
        notifier = get_notifier(cfg)
    except NotifyError as e:
        err.print(str(e))
        sys.exit(EXIT_IM)
    body = md_path.read_text()
    msg_title = title or f"📬 {md_path.stem}"
    try:
        notifier.push(title=msg_title, markdown=body)
    except NotifyError as e:
        err.print(str(e))
        sys.exit(EXIT_IM)
    console.print(f"[green]✓[/] 已推送到 {cfg.notify.channel}。")


# ─── whitelist ────────────────────────────────────────────────────────────


@main.group("whitelist")
def whitelist_group() -> None:
    """白名单 UP 主管理（uid 列表，daily run 只处理这些 UP）。"""


@whitelist_group.command("list")
def whitelist_list_cmd() -> None:
    """显示当前白名单。"""
    cfg = load_config()
    if cfg.whitelist.is_empty:
        console.print("[dim](空 — bili-digest run 不会处理任何视频)[/]")
        return
    table = Table(title=f"白名单 · {len(cfg.whitelist.up_uids)} 位 UP")
    table.add_column("uid")
    for uid in cfg.whitelist.up_uids:
        table.add_row(str(uid))
    console.print(table)
    console.print("[dim]提示：`whitelist suggest` 可看 uid 对应的名字与视频统计。[/]")


@whitelist_group.command("add")
@click.argument("uid", type=int)
def whitelist_add_cmd(uid: int) -> None:
    """加一个 uid 到白名单（写入 ~/.bili-digest/config.toml）。"""

    def mutate(data: dict) -> None:
        wl = data.setdefault("whitelist", {})
        ids = wl.setdefault("up_uids", [])
        if uid in ids:
            return
        ids.append(uid)

    cfg_before = load_config()
    if cfg_before.whitelist.contains(uid):
        console.print(f"[yellow]·[/] {uid} 已在白名单，无需添加。")
        sys.exit(EXIT_OK)
    path = edit_user_toml(mutate)
    console.print(f"[green]✓[/] 已加入白名单：{uid} → {path}")


@whitelist_group.command("remove")
@click.argument("uid", type=int)
def whitelist_remove_cmd(uid: int) -> None:
    """从白名单移除一个 uid。"""

    def mutate(data: dict) -> None:
        wl = data.get("whitelist", {})
        ids = wl.get("up_uids", [])
        if uid in ids:
            ids.remove(uid)

    cfg_before = load_config()
    if not cfg_before.whitelist.contains(uid):
        console.print(f"[yellow]·[/] {uid} 不在白名单。")
        sys.exit(EXIT_OK)
    path = edit_user_toml(mutate)
    console.print(f"[green]✓[/] 已移除：{uid} → {path}")


@whitelist_group.command("suggest")
@click.option("--window", "window_days", default=30, type=int, help="回看天数。")
@click.option("--max-scan", default=200, type=int, help="动态 feed 最多扫描多少条。")
@click.option("--json", "as_json", is_flag=True)
def whitelist_suggest_cmd(window_days: int, max_scan: int, as_json: bool) -> None:
    """统计关注 feed 中的 UP 主，按视频数排序，方便挑选加入白名单。"""
    cfg = load_config()

    async def _go():
        async with bilibili.bilibili_context(cfg.paths.storage_state) as bili:
            return await bili.fetch_followed_videos(
                window_seconds=window_days * 86400, max_videos=max_scan
            )

    try:
        videos = asyncio.run(_go())
    except bilibili.BilibiliError as e:
        err.print(str(e))
        sys.exit(EXIT_NETWORK)

    # Aggregate by uid
    stats: dict[int, dict] = {}
    for v in videos:
        s = stats.setdefault(
            v.up_uid,
            {"name": v.up_name, "count": 0, "total_duration": 0, "max_duration": 0},
        )
        s["count"] += 1
        s["total_duration"] += v.duration or 0
        if (v.duration or 0) > s["max_duration"]:
            s["max_duration"] = v.duration

    if as_json:
        out = []
        for uid, s in stats.items():
            avg = s["total_duration"] // s["count"] if s["count"] else 0
            out.append(
                {
                    "uid": uid,
                    "up_name": s["name"],
                    "video_count": s["count"],
                    "avg_duration_seconds": avg,
                    "max_duration_seconds": s["max_duration"],
                    "in_whitelist": cfg.whitelist.contains(uid),
                }
            )
        out.sort(key=lambda d: -d["video_count"])
        click.echo(json.dumps(out, ensure_ascii=False, indent=2))
        return

    if not stats:
        console.print(f"[dim]过去 {window_days} 天关注 feed 没有视频。[/]")
        return

    sorted_ups = sorted(stats.items(), key=lambda kv: -kv[1]["count"])
    table = Table(title=f"过去 {window_days} 天关注 UP 统计 · {len(sorted_ups)} 位")
    table.add_column("uid")
    table.add_column("UP 名")
    table.add_column("视频数")
    table.add_column("平均时长")
    table.add_column("最长")
    table.add_column("白名单")
    for uid, s in sorted_ups:
        avg = s["total_duration"] // s["count"] if s["count"] else 0
        avg_str = f"{avg // 60}:{avg % 60:02d}"
        max_str = f"{s['max_duration'] // 60}:{s['max_duration'] % 60:02d}"
        flag = "[green]✓[/]" if cfg.whitelist.contains(uid) else "[dim]·[/]"
        table.add_row(str(uid), s["name"][:20], str(s["count"]), avg_str, max_str, flag)
    console.print(table)
    console.print(
        "[dim]复制要的 uid，跑：`bili-digest whitelist add <uid>`[/]"
    )


# ─── doctor ────────────────────────────────────────────────────────────────


@main.command("doctor")
@click.option("--json", "as_json", is_flag=True)
def doctor_cmd(as_json: bool) -> None:
    """一键体检：B 站登录态、NotebookLM 登录、yt-dlp 版本、IM webhook 配置。"""
    cfg = load_config()
    checks: list[dict] = []

    # 1. yt-dlp present
    yt_dlp_path = shutil.which("yt-dlp")
    if yt_dlp_path:
        try:
            import subprocess

            ver = subprocess.run(
                ["yt-dlp", "--version"], capture_output=True, text=True, timeout=5
            ).stdout.strip()
        except Exception:  # noqa: BLE001
            ver = "?"
        checks.append({"name": "yt-dlp", "ok": True, "detail": f"{yt_dlp_path} ({ver})"})
    else:
        checks.append({"name": "yt-dlp", "ok": False, "detail": "not found on PATH"})

    # 2. notebooklm CLI present
    nlm_path = shutil.which("notebooklm")
    checks.append(
        {
            "name": "notebooklm CLI",
            "ok": bool(nlm_path),
            "detail": nlm_path or "not found — run `uv sync`",
        }
    )

    # 3. NotebookLM auth (best-effort)
    if nlm_path:
        try:
            runner = NotebookLMRunner(profile=cfg.notebooklm.profile)
            ok, detail = runner.auth_check()
            checks.append({"name": "NotebookLM auth", "ok": ok, "detail": detail[:120]})
        except NotebookLMError as e:
            checks.append({"name": "NotebookLM auth", "ok": False, "detail": str(e)[:200]})

    # 4. B 站 storage_state present + valid
    if cfg.paths.storage_state.exists():
        try:
            status = asyncio.run(auth.check(cfg.paths.storage_state))
            if status.is_login:
                checks.append(
                    {
                        "name": "Bilibili auth",
                        "ok": True,
                        "detail": f"{status.uname} (uid={status.mid})",
                    }
                )
            else:
                checks.append(
                    {"name": "Bilibili auth", "ok": False, "detail": status.error or "expired"}
                )
        except Exception as e:  # noqa: BLE001
            checks.append(
                {"name": "Bilibili auth", "ok": False, "detail": f"check raised: {e!r}"}
            )
    else:
        checks.append(
            {
                "name": "Bilibili auth",
                "ok": False,
                "detail": f"no storage_state at {cfg.paths.storage_state} — run `bili-digest auth login`",
            }
        )

    # 5. IM channel config
    import os as _os

    ch = cfg.notify.channel
    if ch == "feishu":
        ok = bool(cfg.im_webhook_url)
        checks.append(
            {
                "name": "IM (feishu webhook)",
                "ok": ok,
                "detail": "set" if ok else "IM_WEBHOOK_URL missing in .env",
            }
        )
    elif ch == "feishu_app":
        app_id = _os.environ.get("FEISHU_APP_ID")
        app_secret = _os.environ.get("FEISHU_APP_SECRET")
        receive_id = _os.environ.get("FEISHU_RECEIVE_ID")
        missing = [k for k, v in [("FEISHU_APP_ID", app_id), ("FEISHU_APP_SECRET", app_secret), ("FEISHU_RECEIVE_ID", receive_id)] if not v]
        if missing:
            checks.append(
                {"name": "IM (feishu app)", "ok": False, "detail": "missing: " + ", ".join(missing)}
            )
        else:
            checks.append(
                {
                    "name": "IM (feishu app)",
                    "ok": True,
                    "detail": f"app={app_id} → {receive_id}",
                }
            )
    elif ch == "serverchan":
        ok = bool(cfg.serverchan_sendkey)
        checks.append(
            {
                "name": "IM (serverchan)",
                "ok": ok,
                "detail": "set" if ok else "SERVERCHAN_SENDKEY missing",
            }
        )
    else:
        checks.append({"name": "IM channel", "ok": False, "detail": f"unknown channel: {ch}"})

    # 6. data dir writable
    try:
        cfg.paths.runs_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg.paths.runs_dir / ".write_probe"
        probe.write_text("x")
        probe.unlink()
        checks.append(
            {"name": "data dir writable", "ok": True, "detail": str(cfg.paths.runs_dir)}
        )
    except Exception as e:  # noqa: BLE001
        checks.append({"name": "data dir writable", "ok": False, "detail": str(e)})

    if as_json:
        click.echo(json.dumps(checks, ensure_ascii=False, indent=2))
    else:
        for c in checks:
            mark = "[green]✓[/]" if c["ok"] else "[red]✗[/]"
            console.print(f"{mark} {c['name']:24s} {c['detail']}")

    all_ok = all(c["ok"] for c in checks)
    sys.exit(EXIT_OK if all_ok else EXIT_DOCTOR)


# ─── state ─────────────────────────────────────────────────────────────────


@main.group("state")
def state_group() -> None:
    """state.json 查询/重置。"""


@state_group.command("list")
@click.option(
    "--bucket",
    type=click.Choice(["processed", "failed", "skipped"]),
    default="processed",
)
def state_list(bucket: str) -> None:
    cfg = load_config()
    s = State(cfg.paths.state_file)
    items = s.list_bucket(bucket)
    if not items:
        console.print(f"[dim]{bucket} 为空。[/]")
        return

    table = Table(title=f"state.{bucket} ({len(items)} 项)")
    table.add_column("bvid")
    if bucket == "processed":
        table.add_column("ingested_at")
        table.add_column("up_name")
        table.add_column("title")
        table.add_column("pushed")
        for bvid, rec in items.items():
            table.add_row(
                bvid,
                str(rec.get("ingested_at", ""))[:19],
                str(rec.get("up_name", ""))[:20],
                str(rec.get("title", ""))[:40],
                "✓" if rec.get("pushed_at") else "",
            )
    elif bucket == "failed":
        table.add_column("attempts")
        table.add_column("last_error")
        table.add_column("next_retry_after")
        for bvid, rec in items.items():
            table.add_row(
                bvid,
                str(rec.get("attempts", "")),
                str(rec.get("last_error", ""))[:50],
                str(rec.get("next_retry_after", ""))[:19],
            )
    else:  # skipped
        table.add_column("reason")
        table.add_column("seen_at")
        for bvid, rec in items.items():
            table.add_row(bvid, str(rec.get("reason", "")), str(rec.get("seen_at", ""))[:19])
    console.print(table)


@state_group.command("reset")
@click.argument("bvid")
def state_reset(bvid: str) -> None:
    """从所有 bucket 中移除该 bvid，使其下次可被重新处理。"""
    cfg = load_config()
    s = State(cfg.paths.state_file)
    if s.reset(bvid):
        s.save()
        console.print(f"[green]✓[/] 已重置 {bvid}。")
    else:
        console.print(f"[yellow]·[/] {bvid} 未在 state 中，无需重置。")


# ─── helpers ───────────────────────────────────────────────────────────────


def _normalize_bvid(s: str) -> str:
    """Trim whitespace and reject obvious garbage early."""
    s = s.strip()
    if not s.startswith(("BV", "bv", "av", "AV")):
        raise click.BadParameter(f"Not a bvid/avid: {s!r}")
    return s


def _video_dict(v: bilibili.BiliVideo) -> dict:
    return {
        "bvid": v.bvid,
        "aid": v.aid,
        "title": v.title,
        "up_name": v.up_name,
        "up_uid": v.up_uid,
        "pub_ts": v.pub_ts,
        "duration": v.duration,
        "is_charge_only": v.is_charge_only,
        "web_url": v.web_url,
    }


def _video_to_json(v: bilibili.BiliVideo) -> str:
    return json.dumps(_video_dict(v), ensure_ascii=False)


def _print_video_card(v: bilibili.BiliVideo) -> None:
    pub = datetime.fromtimestamp(v.pub_ts).strftime("%Y-%m-%d %H:%M")
    dur_h, dur_m = divmod(v.duration, 60)
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="dim", width=8)
    table.add_column()
    table.add_row("title", v.title)
    table.add_row("up", f"{v.up_name} (uid={v.up_uid})")
    table.add_row("dur", f"{dur_h}:{dur_m:02d}")
    table.add_row("pub", pub)
    table.add_row("url", v.web_url)
    if v.is_charge_only:
        table.add_row("flag", "[red]charge-only[/]")
    console.print(table)


@dataclass
class PipelineOutput:
    notebook_id: str
    artifact_id: str
    report_path: Path
    source_kind: SourceKind


def _run_core_pipeline(cfg, video: bilibili.BiliVideo) -> PipelineOutput:
    """Download → NotebookLM. Pure: no state mutation, raises on failure.

    Caller is responsible for marking state.processed / state.failed and saving.

    On full success (report.md downloaded), local source files (subtitle/audio/
    video) are deleted by default — NotebookLM has its own copy and locally
    they're redundant. Controlled by `[run] cleanup_after_success` in config.
    """
    today = date.today().isoformat()
    out_dir = cfg.paths.runs_dir / today / video.bvid
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "meta.json").write_text(_video_to_json(video))

    # 1. cookies.txt for yt-dlp
    cookies = export_cookies_txt(cfg.paths.storage_state, cfg.paths.cookies_txt)
    console.print(f"[cyan]·[/] cookies.txt → {cookies}")

    # 2. download (subtitle → audio → video)
    dl = Downloader(cookies)
    console.print("[cyan]→[/] yt-dlp 下载（字幕优先）…")
    src = dl.fetch_source(video.web_url, out_dir)
    console.print(f"[green]✓[/] {src.kind.value}: {src.path}")

    # 3. NotebookLM briefing
    runner = NotebookLMRunner(profile=cfg.notebooklm.profile)
    nb_title = f"Bili-{date.today().isoformat()}-{video.up_name[:15]}-{video.short_title}"
    report_path = out_dir / "report.md"
    console.print(f"[cyan]→[/] NotebookLM 处理中（5–15 分钟），notebook 标题：{nb_title}")
    result = runner.generate_briefing(
        title=nb_title,
        source_path=src.path,
        out_report=report_path,
        report_prompt=cfg.notebooklm.report_prompt,
        report_format=cfg.notebooklm.report_format,
    )

    # 4. 成功后清理本地源文件（NotebookLM 已存了一份）
    if cfg.run.cleanup_after_success:
        freed = _cleanup_source_files(out_dir)
        if freed > 0:
            console.print(f"[dim]·[/] 清理本地源文件，释放 {_format_bytes(freed)}")

    return PipelineOutput(
        notebook_id=result.notebook_id,
        artifact_id=result.artifact_id,
        report_path=report_path,
        source_kind=src.kind,
    )


def _cleanup_source_files(out_dir: Path) -> int:
    """Delete subtitle.* / audio.* / video.* in `out_dir`. Keeps meta.json + report.md.

    Returns total bytes freed. Failures (file vanished, permissions) are silently
    ignored — this is a best-effort cleanup, not load-bearing.
    """
    freed = 0
    for pattern in ("subtitle.*", "audio.*", "video.*"):
        for p in out_dir.glob(pattern):
            try:
                size = p.stat().st_size
                p.unlink()
                freed += size
            except OSError:
                pass
    return freed


def _format_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} {unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f} GB"


def _push_single_video(notifier, cfg, video: bilibili.BiliVideo, report_path: Path) -> None:
    """Compose a single-video push and send via configured IM channel.

    Pure: no state mutation, no sys.exit. Raises NotifyError on failure so the
    caller decides whether to abort (single-video ingest) or continue to the
    next video (daily run).
    """
    body = report_path.read_text() if report_path.exists() else "(报告文件丢失)"
    pub = datetime.fromtimestamp(video.pub_ts).strftime("%Y-%m-%d %H:%M")
    dur_h, dur_m = divmod(video.duration, 60)
    md = (
        f"**UP**: {video.up_name}\n"
        f"**时长**: {dur_h}:{dur_m:02d} · **发布**: {pub}\n"
        f"**链接**: [{video.bvid}]({video.web_url})\n\n"
        f"---\n\n"
        f"{body}"
    )
    title = f"📺 {video.up_name} · {video.short_title}"

    notifier.push(title=title, markdown=md)
    console.print(f"[green]✓[/] 已推送到 {cfg.notify.channel}。")


if __name__ == "__main__":
    main()
