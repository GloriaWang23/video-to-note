"""Assemble per-video reports into a single weekly digest.md."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .state import State


def compile_digest(
    state: State,
    *,
    out_path: Path,
    window_days: int,
    truncate_per_item: int = 600,
    title_date: str | None = None,
) -> Path:
    """Build a digest.md from items in state.processed[*] that haven't been pushed yet.

    The digest covers all videos processed in the last `window_days` days. Each
    section pulls the head of the per-video report.md and clips to ~truncate_per_item chars.

    Returns the output path.
    """
    cutoff = datetime.now().astimezone() - timedelta(days=window_days)
    processed = state.list_bucket("processed")

    # Filter to recent + sort by ingested_at desc
    recent = []
    for bvid, rec in processed.items():
        ts_str = rec.get("ingested_at")
        if not ts_str:
            continue
        try:
            ts = datetime.fromisoformat(ts_str)
        except ValueError:
            continue
        if ts < cutoff:
            continue
        recent.append((ts, bvid, rec))
    recent.sort(key=lambda x: x[0], reverse=True)

    failed = state.list_bucket("failed")
    skipped = state.list_bucket("skipped")

    end = datetime.now().astimezone().date()
    start = end - timedelta(days=window_days)
    header_date = title_date or f"{start.isoformat()} → {end.isoformat()}"

    lines = [
        f"# Bilibili 关注周报 · {header_date}",
        "",
        f"> 本期处理 {len(recent)} 条视频。",
        "",
    ]

    for i, (_, bvid, rec) in enumerate(recent, 1):
        title = rec.get("title", "(无标题)")
        up = rec.get("up_name", "(unknown)")
        report_path = rec.get("report_path")
        notebook_id = rec.get("notebook_id")

        body_excerpt = _excerpt(report_path, truncate_per_item)
        nb_url = (
            f"https://notebooklm.google.com/notebook/{notebook_id}"
            if notebook_id
            else ""
        )
        web_url = f"https://www.bilibili.com/video/{bvid}"

        lines.append(f"## {i}. 【{up}】{title}")
        lines.append("")
        lines.append(body_excerpt)
        lines.append("")
        link_parts = [f"[原视频]({web_url})"]
        if report_path:
            link_parts.append(f"[完整简报](file://{Path(report_path).resolve()})")
        if nb_url:
            link_parts.append(f"[NotebookLM]({nb_url})")
        lines.append("**链接**：" + " · ".join(link_parts))
        lines.append("")

    if failed or skipped:
        lines.append("---")
        lines.append("")
        lines.append("### 本期未处理")
        lines.append("")
        for bvid, rec in failed.items():
            attempts = rec.get("attempts", 0)
            err = rec.get("last_error", "")
            tag = "已放弃" if attempts >= 3 else f"待重试 (attempts={attempts})"
            lines.append(f"- **{bvid}** — {tag}：{err}")
        for bvid, rec in skipped.items():
            lines.append(f"- **{bvid}** — 跳过：{rec.get('reason')}")
        lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines))
    return out_path


def _excerpt(report_path: str | None, max_chars: int) -> str:
    if not report_path:
        return "(报告文件未生成)"
    p = Path(report_path)
    if not p.exists():
        return "(报告文件丢失)"
    text = p.read_text(errors="ignore").strip()
    # Skip the report's own H1 if present — we already have our own headers.
    lines = text.splitlines()
    while lines and (lines[0].startswith("#") or not lines[0].strip()):
        lines.pop(0)
    body = "\n".join(lines).strip()
    if len(body) <= max_chars:
        return body
    return body[:max_chars].rsplit(" ", 1)[0] + "…"
