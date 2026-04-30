"""Markdown conversion for Feishu cards — pure function, no network."""

from __future__ import annotations

from bili_digest.notify._markdown import markdownify_for_feishu


def test_h1_h2_become_bold_with_gutter() -> None:
    src = "# Title\n\n## Section\n\nbody"
    out = markdownify_for_feishu(src)
    assert "**▎Title**" in out
    assert "**▎Section**" in out
    assert "# Title" not in out
    assert "## Section" not in out


def test_h3_becomes_plain_bold() -> None:
    src = "### Subsection\n\nbody"
    out = markdownify_for_feishu(src)
    assert "**Subsection**" in out
    assert "▎" not in out  # only h1/h2 get the gutter


def test_existing_bold_inside_header_is_not_doubled() -> None:
    """If header text already contains **bold**, we shouldn't end up with ****x****."""
    src = "## **核心**主题"
    out = markdownify_for_feishu(src)
    assert "****" not in out
    assert "**▎核心主题**" in out


def test_table_becomes_indented_bullets() -> None:
    src = (
        "| 层级 | 核心定义 | 特点 |\n"
        "| :--- | :--- | :--- |\n"
        "| **原子** | 底层动作 | 窄而稳 |\n"
        "| **分子** | 小流程 | 组合原子 |\n"
    )
    out = markdownify_for_feishu(src)
    # No raw markdown table left behind.
    assert "| :---" not in out
    # First column becomes the bullet header.
    assert "- **原子**" in out
    assert "- **分子**" in out
    # Other columns become "<header>：<value>" sub-bullets.
    assert "  - 核心定义：底层动作" in out
    assert "  - 特点：窄而稳" in out
    assert "  - 核心定义：小流程" in out


def test_table_with_empty_cells_skipped() -> None:
    src = (
        "| A | B | C |\n"
        "| - | - | - |\n"
        "| x |   |   |\n"
    )
    out = markdownify_for_feishu(src)
    assert "- **x**" in out
    # Empty B and C should not produce sub-bullets.
    assert "  - B：" not in out
    assert "  - C：" not in out


def test_unrelated_pipes_are_not_treated_as_table() -> None:
    """Lines like '| not a table' or 'foo | bar' without a separator must be left alone."""
    src = "this is | piped | text\nbut no separator below\nso keep as-is"
    out = markdownify_for_feishu(src)
    assert "this is | piped | text" in out
    assert "but no separator below" in out


def test_lists_bold_links_unchanged() -> None:
    src = (
        "- item one\n"
        "- **bold item**\n"
        "- [link](https://example.com)\n"
        "\n"
        "Some `inline code` and **bold** text.\n"
    )
    out = markdownify_for_feishu(src)
    assert "- item one" in out
    assert "- **bold item**" in out
    assert "[link](https://example.com)" in out
    assert "`inline code`" in out
    assert "**bold**" in out


def test_briefing_doc_shape_smoke() -> None:
    """End-to-end shape: NotebookLM-style briefing doc converts cleanly."""
    src = (
        "# Title\n\n"
        "intro paragraph.\n\n"
        "### 执行摘要\n\n"
        "summary paragraph.\n\n"
        "### Key Themes\n\n"
        "#### 1. Theme one\n\n"
        "stuff.\n\n"
        "| 层级 | 定义 |\n"
        "| --- | --- |\n"
        "| **原子** | 底层 |\n"
    )
    out = markdownify_for_feishu(src)
    assert "**▎Title**" in out
    assert "**执行摘要**" in out
    assert "**Key Themes**" in out
    assert "**1. Theme one**" in out
    assert "- **原子**" in out
    assert "  - 定义：底层" in out
    # No markdown # / | residue.
    assert "###" not in out
    assert "| ---" not in out
