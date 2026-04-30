"""Markdown → Feishu-card-compatible markdown.

Feishu's `markdown` interactive card element supports CommonMark *minus*:
  - ATX headers (`#`, `##`, `###` …): rendered as plain text including the `#`.
  - Tables (`| … |`): rendered as plain text, columns collapse.

Everything else (bold, italic, links, lists, blockquote, fenced code, inline
code) renders fine. We rewrite headers to bold paragraphs and tables to
indented bullet lists so NotebookLM's briefing-doc output reads correctly.
"""

from __future__ import annotations

import re

_ATX_HEADER_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-+:?(\s*\|\s*:?-+:?)+\s*\|?\s*$")


def markdownify_for_feishu(md: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]

        # ── ATX headers ──────────────────────────────────────────────────
        m = _ATX_HEADER_RE.match(line)
        if m:
            level = len(m.group(1))
            title = _strip_md_marks(m.group(2).strip())
            # Add a blank line before headers (other than the first), and use
            # bold to give visual hierarchy. Higher-level headers (#, ##) get
            # a leading "▎" gutter to stand out.
            if out and out[-1] != "":
                out.append("")
            if level <= 2:
                out.append(f"**▎{title}**")
            else:
                out.append(f"**{title}**")
            i += 1
            continue

        # ── tables ───────────────────────────────────────────────────────
        # A table is a line starting with `|` followed by a separator row
        # (|---|---| or | :---: | …). Detect by lookahead.
        if _looks_like_table_header(line, lines, i):
            consumed, table_md = _convert_table(lines, i)
            if out and out[-1] != "":
                out.append("")
            out.extend(table_md)
            i += consumed
            continue

        out.append(line)
        i += 1

    return "\n".join(out)


# ─── helpers ─────────────────────────────────────────────────────────────


def _looks_like_table_header(line: str, lines: list[str], i: int) -> bool:
    if "|" not in line:
        return False
    if i + 1 >= len(lines):
        return False
    return bool(_TABLE_SEPARATOR_RE.match(lines[i + 1]))


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _convert_table(lines: list[str], start: int) -> tuple[int, list[str]]:
    """Convert a contiguous table block starting at `start` into bullet lines.

    Returns (consumed_line_count, output_lines).
    """
    headers = _split_row(lines[start])
    i = start + 2  # skip header + separator
    out: list[str] = []
    while i < len(lines) and lines[i].lstrip().startswith("|"):
        cells = _split_row(lines[i])
        if not cells:
            i += 1
            continue
        # First cell becomes the bullet header, others become indented "<header>: <value>" sub-bullets
        first = _strip_md_marks(cells[0]) or "(空)"
        out.append(f"- **{first}**")
        for h, c in zip(headers[1:], cells[1:]):
            c = c.strip()
            if not c or c == "-":
                continue
            label = _strip_md_marks(h.strip()) if h else ""
            if label:
                out.append(f"  - {label}：{c}")
            else:
                out.append(f"  - {c}")
        i += 1
    return i - start, out


_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _strip_md_marks(s: str) -> str:
    """Strip surrounding ** so we don't end up with `****x****` after wrapping."""
    return _MD_BOLD_RE.sub(r"\1", s)
