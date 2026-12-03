import pytest

from trpg_server.scenario_documents import chunk_parsed_document, parse_scenario_document


def test_pdf_document_is_parsed_when_pymupdf_is_installed():
    fitz = pytest.importorskip("pymupdf")
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "PDF scenario rules")
    raw = document.tobytes()
    document.close()

    parsed = parse_scenario_document(raw, "scenario.pdf")

    assert "PDF scenario rules" in parsed.markdown
    assert parsed.page_count == 1


def test_chunk_parsed_document_tags_chapter_path_for_split_sections():
    # 同一章节被 target_max 拆成多个子块时，它们应共享同一个 chapter_path，
    # 以便检索命中后按章节回填上下文。
    markdown = (
        "# 第一章 图书馆\n\n"
        + ("图书馆里藏着线索。\n\n" * 30)
        + "# 第二章 花园\n\n"
        + ("花园里也藏着线索。\n\n" * 30)
    )
    parsed = parse_scenario_document(markdown.encode("utf-8"), "scenario.md")

    chunks = chunk_parsed_document(parsed, target_max=200)

    assert len(chunks) >= 3
    first_chapter = [chunk for chunk in chunks if chunk.chapter_path == ["第一章 图书馆"]]
    second_chapter = [chunk for chunk in chunks if chunk.chapter_path == ["第二章 花园"]]
    assert len(first_chapter) >= 2
    assert len(second_chapter) >= 1
    # 续块保留章节归属，并补上「【章节】」前缀作为语境。
    assert first_chapter[1].text.startswith("【第一章 图书馆】")


def test_normalize_pdf_page_text_reflows_cjk_wraps_and_cleans_pua_bullets_losslessly():
    from trpg_server.scenario_documents import _join_pdf_pages, _normalize_pdf_page_text

    page8 = "\n".join(
        [
            "8",
            "导入",
            "向玩家朗读或复述：",
            "",
            "现在是1926 年四月十二日，晚上八点十五分左右。",
            "航标岛上，临近马萨诸塞州愚角，那照亮这片危险而多岩",
            "水域的灯塔，在大约十五分钟前熄灭了。",
            "",
            "\uf06c",
            "成功的知识检定会表明，这些废铁可能是一部分船",
            "体，虽然调查员最近没听到过这附近有什么沉船消",
            "息。",
            "如果游泳技能检定成功，可以使调查员更快上岸，失败则",
        ]
    )
    page9 = "\n".join(
        [
            "9",
            "意味着水流肆意玩弄了他们，才冲他们上岸。",
        ]
    )

    cleaned8 = _normalize_pdf_page_text(page8, 8, 20)
    cleaned9 = _normalize_pdf_page_text(page9, 9, 20)
    joined = _join_pdf_pages([cleaned8, cleaned9])

    assert "\uf06c" not in joined
    assert "\n8\n" not in f"\n{joined}\n"
    assert "\n9\n" not in f"\n{joined}\n"
    assert "那照亮这片危险而多岩水域的灯塔，在大约十五分钟前熄灭了。" in joined
    assert "- 成功的知识检定会表明，这些废铁可能是一部分船体，虽然调查员最近没听到过这附近有什么沉船消息。" in joined
    assert "如果游泳技能检定成功，可以使调查员更快上岸，失败则意味着水流肆意玩弄了他们，才冲他们上岸。" in joined


def test_pdf_reflow_does_not_fuse_footnotes_or_short_headings():
    from trpg_server.scenario_documents import _normalize_pdf_page_text

    page = "\n".join(
        [
            "1 见压缩包中“预设调查员”文件夹",
            "模组概述",
            "在这个模组里，调查员作为倒霉乘客前往罗克波",
            "特市。",
        ]
    )
    cleaned = _normalize_pdf_page_text(page, 5, 20)
    lines = cleaned.splitlines()
    assert lines[0] == "1 见压缩包中“预设调查员”文件夹"
    assert lines[1] == "模组概述"
    assert lines[2] == "在这个模组里，调查员作为倒霉乘客前往罗克波特市。"
