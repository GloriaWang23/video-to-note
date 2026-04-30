"""Compile module — exercises digest assembly with synthetic state."""

from __future__ import annotations

from pathlib import Path

from bili_digest.compile import compile_digest, _excerpt
from bili_digest.state import State


def _seed_processed(state: State, bvid: str, *, report: Path) -> None:
    state.mark_processed(
        bvid,
        notebook_id=f"nb_{bvid}",
        report_path=str(report),
        title=f"Title for {bvid}",
        up_name=f"UP-{bvid[-3:]}",
    )


def test_compile_includes_recent_processed_videos(tmp_path: Path) -> None:
    state = State(tmp_path / "state.json")

    r1 = tmp_path / "report1.md"
    r1.write_text("# header\n\nThis is the body of the first report.")
    _seed_processed(state, "BV1aaa", report=r1)

    r2 = tmp_path / "report2.md"
    r2.write_text("Second body, no header.")
    _seed_processed(state, "BV2bbb", report=r2)

    out = tmp_path / "digest.md"
    compile_digest(state, out_path=out, window_days=7, truncate_per_item=400)

    text = out.read_text()
    assert "BV1aaa" in text or "Title for BV1aaa" in text
    assert "BV2bbb" in text or "Title for BV2bbb" in text
    assert "本期处理 2 条视频" in text


def test_compile_includes_failed_section(tmp_path: Path) -> None:
    state = State(tmp_path / "state.json")
    state.mark_failed("BV_bad", "rate limit")
    state.mark_skipped("BV_long", "duration>7200")

    out = tmp_path / "digest.md"
    compile_digest(state, out_path=out, window_days=7)
    text = out.read_text()

    assert "本期未处理" in text
    assert "BV_bad" in text
    assert "BV_long" in text


def test_excerpt_strips_leading_h1(tmp_path: Path) -> None:
    f = tmp_path / "r.md"
    f.write_text("# Title\n\nThis is the body content that should appear.")
    body = _excerpt(str(f), max_chars=200)
    assert body.startswith("This is the body")


def test_excerpt_truncates(tmp_path: Path) -> None:
    f = tmp_path / "r.md"
    f.write_text("a b c d e f g h i j " * 100)  # ~2000 chars
    body = _excerpt(str(f), max_chars=50)
    assert len(body) <= 51  # 50 + ellipsis
    assert body.endswith("…")


def test_excerpt_handles_missing_file() -> None:
    assert _excerpt("/nonexistent/path.md", max_chars=100) == "(报告文件丢失)"


def test_excerpt_handles_none() -> None:
    assert _excerpt(None, max_chars=100) == "(报告文件未生成)"
