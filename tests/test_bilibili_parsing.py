"""Pure-function tests for bilibili.py — parsing helpers (no network)."""

from __future__ import annotations

from bili_digest.bilibili import _parse_dynamic_item, _parse_duration, parse_video_id


# ─── parse_video_id ───────────────────────────────────────────────────────


def test_parse_video_id_long_url() -> None:
    bvid, aid = parse_video_id("https://www.bilibili.com/video/BV1xx411c7mD/?spm=...")
    assert bvid == "BV1xx411c7mD"
    assert aid is None


def test_parse_video_id_mobile_url() -> None:
    bvid, _ = parse_video_id("https://m.bilibili.com/video/BV1xx411c7mD")
    assert bvid == "BV1xx411c7mD"


def test_parse_video_id_bare_bvid() -> None:
    assert parse_video_id("BV1xx411c7mD") == ("BV1xx411c7mD", None)


def test_parse_video_id_avid() -> None:
    bvid, aid = parse_video_id("av170001")
    assert bvid is None
    assert aid == 170001


def test_parse_video_id_garbage() -> None:
    assert parse_video_id("hello world") == (None, None)


# ─── _parse_duration ──────────────────────────────────────────────────────


def test_parse_duration_hms() -> None:
    assert _parse_duration("1:02:33") == 3753


def test_parse_duration_ms() -> None:
    assert _parse_duration("12:34") == 754


def test_parse_duration_seconds_only() -> None:
    assert _parse_duration("45") == 45


def test_parse_duration_empty() -> None:
    assert _parse_duration("") == 0


def test_parse_duration_garbage() -> None:
    assert _parse_duration("12:ab") == 0


# ─── _parse_dynamic_item ──────────────────────────────────────────────────


def _av_item(*, bvid="BV1xx", title="t", up="UP", up_uid=42, pub_ts=1700000000, dur="12:34", badge=""):
    return {
        "type": "DYNAMIC_TYPE_AV",
        "modules": {
            "module_author": {"name": up, "mid": up_uid, "pub_ts": pub_ts},
            "module_dynamic": {
                "major": {
                    "archive": {
                        "bvid": bvid,
                        "aid": 100,
                        "title": title,
                        "duration_text": dur,
                        "cover": "https://...",
                        "desc": "",
                        "badge": {"text": badge},
                    }
                }
            },
        },
    }


def test_parse_dynamic_item_ugc_video() -> None:
    v = _parse_dynamic_item(_av_item())
    assert v is not None
    assert v.bvid == "BV1xx"
    assert v.up_name == "UP"
    assert v.up_uid == 42
    assert v.duration == 754  # 12:34
    assert v.is_charge_only is False
    assert v.web_url == "https://www.bilibili.com/video/BV1xx"


def test_parse_dynamic_item_charge_only_flagged() -> None:
    v = _parse_dynamic_item(_av_item(badge="充电专享"))
    assert v is not None
    assert v.is_charge_only is True


def test_parse_dynamic_item_skips_pgc() -> None:
    item = {"type": "DYNAMIC_TYPE_PGC", "modules": {}}
    assert _parse_dynamic_item(item) is None


def test_parse_dynamic_item_skips_forward() -> None:
    item = {"type": "DYNAMIC_TYPE_FORWARD", "modules": {}}
    assert _parse_dynamic_item(item) is None


def test_parse_dynamic_item_skips_live() -> None:
    item = {"type": "DYNAMIC_TYPE_LIVE_RCMD", "modules": {}}
    assert _parse_dynamic_item(item) is None


def test_parse_dynamic_item_missing_archive() -> None:
    item = {"type": "DYNAMIC_TYPE_AV", "modules": {"module_dynamic": {"major": {}}}}
    assert _parse_dynamic_item(item) is None
