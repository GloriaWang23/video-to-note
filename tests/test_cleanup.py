"""Cleanup helper for run dirs — pure logic, no network."""

from __future__ import annotations

from pathlib import Path

from bili_digest.cli import _cleanup_source_files, _format_bytes


def test_cleanup_removes_source_files_keeps_deliverables(tmp_path: Path) -> None:
    """subtitle/audio/video should go; meta.json + report.md should stay."""
    files = {
        "meta.json": b'{"bvid":"BV1xx"}',
        "report.md": b"# Report\n\nbody",
        "subtitle.ai-zh.srt": b"1\n00:00 --> 00:05\nhi\n",
        "subtitle.ai-zh.txt": b"hi\n",
        "audio.m4a": b"\x00" * 1024,  # 1 KB stub
        "video.mkv": b"\x00" * 2048,  # 2 KB stub
    }
    expected_freed = sum(
        len(content)
        for name, content in files.items()
        if name not in ("meta.json", "report.md")
    )
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)

    freed = _cleanup_source_files(tmp_path)
    assert freed == expected_freed

    # Deliverables remain
    assert (tmp_path / "meta.json").exists()
    assert (tmp_path / "report.md").exists()

    # Sources gone
    assert not (tmp_path / "subtitle.ai-zh.srt").exists()
    assert not (tmp_path / "subtitle.ai-zh.txt").exists()
    assert not (tmp_path / "audio.m4a").exists()
    assert not (tmp_path / "video.mkv").exists()


def test_cleanup_empty_dir_returns_zero(tmp_path: Path) -> None:
    assert _cleanup_source_files(tmp_path) == 0


def test_cleanup_only_deliverables_returns_zero(tmp_path: Path) -> None:
    (tmp_path / "meta.json").write_text("{}")
    (tmp_path / "report.md").write_text("# x")
    assert _cleanup_source_files(tmp_path) == 0
    assert (tmp_path / "meta.json").exists()
    assert (tmp_path / "report.md").exists()


def test_cleanup_handles_missing_dir_gracefully(tmp_path: Path) -> None:
    # Glob over a non-existent dir returns empty — no exception.
    nonexistent = tmp_path / "does_not_exist"
    assert _cleanup_source_files(nonexistent) == 0


def test_format_bytes_units() -> None:
    assert _format_bytes(0) == "0 B"
    assert _format_bytes(512) == "512 B"
    assert _format_bytes(1024) == "1.0 KB"
    assert _format_bytes(1024 * 1024) == "1.0 MB"
    assert _format_bytes(1024 * 1024 * 5) == "5.0 MB"
    assert _format_bytes(1024 * 1024 * 1024 * 2) == "2.0 GB"
