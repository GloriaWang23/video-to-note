"""Pure-function tests for downloader (cookies.txt conversion)."""

from __future__ import annotations

import json
from pathlib import Path

from bili_digest.downloader import export_cookies_txt, srt_to_plaintext


def test_export_cookies_only_keeps_bilibili_cookies(tmp_path: Path) -> None:
    state = {
        "cookies": [
            {
                "name": "SESSDATA",
                "value": "abc",
                "domain": ".bilibili.com",
                "path": "/",
                "expires": 1900000000,
                "secure": True,
            },
            {
                "name": "DedeUserID",
                "value": "12345",
                "domain": "www.bilibili.com",
                "path": "/",
                "expires": -1,
                "secure": False,
            },
            {
                "name": "GoogleSession",
                "value": "xyz",
                "domain": ".google.com",
                "path": "/",
                "expires": 1900000000,
                "secure": True,
            },
        ]
    }
    state_path = tmp_path / "storage_state.json"
    state_path.write_text(json.dumps(state))
    out = tmp_path / "cookies.txt"

    export_cookies_txt(state_path, out)
    text = out.read_text()

    # Header
    assert text.startswith("# Netscape HTTP Cookie File")

    # Two bilibili cookies kept; google one dropped.
    body_lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    assert len(body_lines) == 2

    # Subdomain prefix '.bilibili.com' → flag TRUE; 'www.bilibili.com' (no leading dot) → FALSE
    sessdata_line = next(l for l in body_lines if "SESSDATA" in l)
    assert "\tTRUE\t" in sessdata_line  # subdomain flag
    assert sessdata_line.split("\t")[0] == ".bilibili.com"

    dede_line = next(l for l in body_lines if "DedeUserID" in l)
    assert dede_line.split("\t")[0] == "www.bilibili.com"
    assert "\tFALSE\t" in dede_line


def test_srt_to_plaintext_strips_indices_and_timing(tmp_path: Path) -> None:
    srt = tmp_path / "x.srt"
    srt.write_text(
        "1\n"
        "00:00:00,060 --> 00:00:02,180\n"
        "同样是同时指挥五个agent\n"
        "\n"
        "2\n"
        "00:00:02,180 --> 00:00:04,480\n"
        "为什么有的人只是把五个小任务跑快了\n"
        "\n"
    )
    txt = tmp_path / "x.txt"
    srt_to_plaintext(srt, txt)
    body = txt.read_text()
    assert "同样是同时指挥五个agent" in body
    assert "为什么有的人只是把五个小任务跑快了" in body
    # Indices and timings are stripped.
    assert "1\n" not in body
    assert "00:00:00,060" not in body
    assert "-->" not in body


def test_srt_to_plaintext_handles_dot_timestamps(tmp_path: Path) -> None:
    """Some SRT variants use '.' instead of ',' as ms separator."""
    srt = tmp_path / "x.srt"
    srt.write_text("1\n00:00:00.000 --> 00:00:02.000\nhello\n")
    txt = tmp_path / "x.txt"
    srt_to_plaintext(srt, txt)
    assert txt.read_text().strip() == "hello"


def test_export_cookies_handles_empty(tmp_path: Path) -> None:
    state_path = tmp_path / "storage_state.json"
    state_path.write_text(json.dumps({"cookies": []}))
    out = tmp_path / "cookies.txt"
    export_cookies_txt(state_path, out)
    # Should still produce a header, no body lines.
    text = out.read_text()
    assert "# Netscape HTTP Cookie File" in text
    body_lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    assert body_lines == []
