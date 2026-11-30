"""目录（TOC）切分：没有 Markdown 标题的真实模组 PDF 也能切出章节。

真实 CoC 模组 PDF 常常只有一页「目录」而没有标题标记，按标题切块会把整本切成
一个巨型块。这里锁住「先试目录、失败回退」的行为。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from trpg_server.scenario_documents import (
    chunk_parsed_document,
    detect_toc,
    parse_scenario_document,
    split_by_toc,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_NAME = "无光的灯塔.pdf"
# 真实的 9 个章节（目录页顺序），用来锁住识别结果。
SAMPLE_TOC = [
    "简介",
    "模组概述",
    "背景",
    "导入",
    "起点：波浪起伏的水面",
    "熄灭的灯塔",
    "两栖类攻击",
    "结局",
    "怪物档案",
]


def _sample_pdf() -> Path:
    """样例 PDF 的落盘位置；仓库里只带 7z 压缩包时跳过真实文件断言。"""
    candidates = []
    env_dir = os.environ.get("VEIL_SCENARIO_SAMPLE_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir) / SAMPLE_NAME)
    candidates.extend(
        [
            REPO_ROOT / "docs" / "样本" / SAMPLE_NAME,
            REPO_ROOT / "tests" / "fixtures" / SAMPLE_NAME,
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    pytest.skip(f"缺少样例文件 {SAMPLE_NAME}（可解压 docs/样本/无光的灯塔.7z 后放到 tests/fixtures/）")


def _parsed_lines(text: str) -> list[str]:
    return parse_scenario_document(text.encode("utf-8"), "scenario.txt").markdown.splitlines()


# ---------------------------------------------------------------------------
# 真实 PDF
# ---------------------------------------------------------------------------


def test_real_pdf_toc_is_detected_and_split():
    parsed = parse_scenario_document(_sample_pdf().read_bytes(), SAMPLE_NAME)
    lines = parsed.markdown.splitlines()

    # 前提：这本模组确实没有 Markdown 标题，否则这个用例就失去意义。
    assert not [line for line in lines if line.lstrip().startswith("#")]

    toc = detect_toc(lines)
    assert toc == SAMPLE_TOC

    sections = split_by_toc(lines, toc)
    assert len(sections) == len(SAMPLE_TOC)
    assert sections[0][0] == "简介"
    assert [title for title, _ in sections] == SAMPLE_TOC
    assert all(body.strip() for _, body in sections)
    # 每节体量合理：不再是「整本一个块」，也没有空节。
    assert all(len(body) >= 100 for _, body in sections)


def test_real_pdf_chunks_use_toc_strategy():
    parsed = parse_scenario_document(_sample_pdf().read_bytes(), SAMPLE_NAME)

    # 上限放宽到一个章节的量级：目录切出 9 章 = 9 个块。
    chunks = chunk_parsed_document(parsed, target_max=8000)

    assert [chunk.chapter_path[0] for chunk in chunks] == SAMPLE_TOC
    assert all(chunk.split_strategy == "toc" for chunk in chunks)
    assert all(chunk.text.strip() for chunk in chunks)
    # 默认上限下超大章节会继续拆子块，但绝不退回「整本一个块」。
    pieces = chunk_parsed_document(parsed)
    assert len(pieces) >= len(SAMPLE_TOC)
    assert {chunk.chapter_path[0] for chunk in pieces} == set(SAMPLE_TOC)


# ---------------------------------------------------------------------------
# 构造文本
# ---------------------------------------------------------------------------

DOTTED_TOC_TEXT = """无光的灯塔

目录
简介 ................................................. 3
模组概述 ............................................. 4
背景 ................................................. 5

3

简介
欢迎你来到航标岛。
这里是被黑暗笼罩的海岸。

模组概述
这是一段模组概述的正文。
还有第二行。

背景
背景正文，讲述灯塔的往事。
"""

PLAIN_TOC_TEXT = """模组书名

目录页
起幕
发展
结局

起幕
调查员在码头集合。

发展
夜里灯塔熄灭了。

结局
真相浮出水面。
"""

NUMBERED_BODY_TEXT = """目录
简介 .....................
导入 .....................
结局 .....................

1. 简介
这里是简介正文。

第二章 导入
这里是导入正文。

（三）结局
这里是结局正文。
"""

NO_TOC_TEXT = """正文一开始就是故事，没有任何目录页。

调查员们站在码头上，海风很冷。
远处灯塔的灯亮了一下，又灭了。
"""


def test_dotted_toc_text_is_split():
    lines = _parsed_lines(DOTTED_TOC_TEXT)

    toc = detect_toc(lines)
    assert toc == ["简介", "模组概述", "背景"]

    sections = split_by_toc(lines, toc)
    assert [title for title, _ in sections] == toc
    assert "欢迎你来到航标岛" in sections[0][1]
    # 目录页自身的点线与页码不能漏进正文。
    assert "....." not in sections[0][1]
    assert "背景" in sections[2][1]


def test_plain_toc_without_leader_dots_is_detected():
    lines = _parsed_lines(PLAIN_TOC_TEXT)

    toc = detect_toc(lines)
    assert toc == ["起幕", "发展", "结局"]
    sections = split_by_toc(lines, toc)
    assert [title for title, _ in sections] == toc
    assert "码头" in sections[0][1]


def test_toc_split_allows_numbered_body_headings():
    lines = _parsed_lines(NUMBERED_BODY_TEXT)

    sections = split_by_toc(lines, detect_toc(lines))

    assert [title for title, _ in sections] == ["简介", "导入", "结局"]
    assert "简介正文" in sections[0][1]


def test_text_without_toc_falls_back_to_original_logic():
    parsed = parse_scenario_document(NO_TOC_TEXT.encode("utf-8"), "scenario.txt")
    lines = parsed.markdown.splitlines()

    assert detect_toc(lines) == []
    assert split_by_toc(lines, detect_toc(lines)) == []

    chunks = chunk_parsed_document(parsed)
    assert chunks
    assert all(chunk.split_strategy == "fallback" for chunk in chunks)
    assert "码头上" in chunks[0].text


def test_toc_entries_missing_from_body_fall_back_without_error():
    text = """目录
甲章 ..................
乙章 ..................
丙章 ..................

正文从头到尾没有任何章节标题，只有一大段连续叙述，用来确认切分失败时
不会抛错，而是安静地退回按长度兜底的切块逻辑。
"""
    parsed = parse_scenario_document(text.encode("utf-8"), "scenario.txt")
    lines = parsed.markdown.splitlines()

    assert detect_toc(lines) == ["甲章", "乙章", "丙章"]
    assert split_by_toc(lines, detect_toc(lines)) == []

    chunks = chunk_parsed_document(parsed)
    assert chunks
    assert all(chunk.split_strategy == "fallback" for chunk in chunks)
    assert all(chunk.chapter_path == [] for chunk in chunks)


def test_heading_documents_keep_heading_strategy():
    """有标题的文档不受影响：仍然按标题切，策略标 heading。"""
    text = "# 第一章 图书馆\n\n" + "图书馆里藏着线索。\n\n" * 30 + "# 第二章 花园\n\n" + "花园里也藏着线索。\n\n" * 30
    parsed = parse_scenario_document(text.encode("utf-8"), "scenario.md")

    chunks = chunk_parsed_document(parsed, target_max=200)

    assert chunks
    assert all(chunk.split_strategy == "heading" for chunk in chunks)
    assert chunks[0].chapter_path == ["第一章 图书馆"]
