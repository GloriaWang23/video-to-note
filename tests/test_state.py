"""State store invariants — these run without network/Playwright/yt-dlp."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bili_digest.state import MAX_ATTEMPTS, State


def test_empty_load_creates_buckets(tmp_path: Path) -> None:
    s = State(tmp_path / "state.json")
    assert not s.is_processed("BV1")
    assert not s.is_skipped("BV1")
    assert s.list_bucket("processed") == {}


def test_mark_processed_clears_failed(tmp_path: Path) -> None:
    s = State(tmp_path / "state.json")
    s.mark_failed("BV1", "boom")
    assert "BV1" in s.list_bucket("failed")
    s.mark_processed(
        "BV1", notebook_id="nb_x", report_path="r.md", title="t", up_name="u"
    )
    assert "BV1" in s.list_bucket("processed")
    assert "BV1" not in s.list_bucket("failed")


def test_mark_pushed_records_timestamp(tmp_path: Path) -> None:
    s = State(tmp_path / "state.json")
    s.mark_processed("BV1", notebook_id="nb", report_path="r.md", title="t", up_name="u")
    assert s.get_processed("BV1")["pushed_at"] is None
    s.mark_pushed("BV1")
    assert s.get_processed("BV1")["pushed_at"] is not None


def test_should_retry_rules(tmp_path: Path) -> None:
    s = State(tmp_path / "state.json")

    # Never tried — should retry.
    assert s.should_retry("BV_new") is True

    # 1 attempt, default backoff is 7 days → not yet retryable.
    s.mark_failed("BV1", "rate-limit")
    assert s.should_retry("BV1") is False

    # Same record, 3rd attempt → giving up.
    s.mark_failed("BV1", "rate-limit")
    s.mark_failed("BV1", "rate-limit")
    assert s.is_giving_up("BV1") is True
    assert s.should_retry("BV1") is False
    assert s.list_bucket("failed")["BV1"]["attempts"] == MAX_ATTEMPTS


def test_reset_removes_from_all_buckets(tmp_path: Path) -> None:
    s = State(tmp_path / "state.json")
    s.mark_processed("BV1", notebook_id="nb", report_path="r", title="t", up_name="u")
    s.mark_skipped("BV1", "duration<60")  # contrived: same id in two buckets
    assert s.reset("BV1") is True
    assert s.is_processed("BV1") is False
    assert s.is_skipped("BV1") is False
    assert s.reset("BV_unknown") is False


def test_save_and_reload_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    s = State(path)
    s.mark_processed("BV1", notebook_id="nb_x", report_path="r.md", title="标题", up_name="UP 名")
    s.set_last_run()
    s.save()

    raw = json.loads(path.read_text())
    assert raw["processed"]["BV1"]["title"] == "标题"
    assert raw["processed"]["BV1"]["up_name"] == "UP 名"
    assert raw["last_run"] is not None

    s2 = State(path)
    assert s2.is_processed("BV1")


def test_corrupt_state_is_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("not json {")
    s = State(path)
    # Original moved to .corrupt.json, fresh state in memory.
    assert (tmp_path / "state.corrupt.json").exists()
    assert s.list_bucket("processed") == {}
