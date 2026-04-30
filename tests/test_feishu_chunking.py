"""Feishu notifier chunking — pure logic, no network."""

from __future__ import annotations

from bili_digest.notify.feishu import CHUNK_SIZE, FeishuNotifier


def test_chunk_short_text_returns_one_chunk() -> None:
    chunks = FeishuNotifier._chunk("hello world")
    assert chunks == ["hello world"]


def test_chunk_splits_on_blank_lines() -> None:
    paras = ["para %d" % i + " " * 100 for i in range(500)]
    big = "\n\n".join(paras)
    assert len(big) > CHUNK_SIZE
    chunks = FeishuNotifier._chunk(big)
    assert len(chunks) >= 2
    assert all(len(c) <= CHUNK_SIZE for c in chunks)
    # Reconstructing from chunks should preserve all paragraphs (modulo whitespace).
    rejoined = "\n\n".join(chunks)
    for i in range(500):
        assert ("para %d" % i) in rejoined
