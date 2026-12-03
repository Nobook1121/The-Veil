"""Structured scenario document parsing and deterministic chunking."""
from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

try:
    # PyMuPDF 1.24+ exposes the supported module name ``pymupdf``.  Importing
    # the historical ``fitz`` alias emits a deprecation warning at server
    # startup, so keep it only as a compatibility fallback for older installs.
    import pymupdf as fitz  # type: ignore
except ImportError:  # pragma: no cover
    try:
        import fitz  # type: ignore
    except ImportError:
        fitz = None


SUPPORTED_SCENARIO_EXTENSIONS = {".doc", ".docx", ".pdf", ".txt", ".md", ".markdown", ".text"}

logger = logging.getLogger(__name__)

# 「目录」段落识别：整行只有目录标题（PDF 抽取常带全角空格与【】包裹）。
_TOC_HEADING_RE = re.compile(
    r"^[【\[（(]?\s*(?:目\s*录(?:页)?|contents?(?:\s*table)?|table\s+of\s+contents)\s*[】\]）)]?[:：]?$",
    re.IGNORECASE,
)
# 点线：连续 3 个以上 `.`/`．`/`·`，或任意长度的 `…`（一个 `…` 本身就是省略号）。
_TOC_LEADER_RE = re.compile(r"(?:\.{3,}|．{3,}|·{3,}|…+)")
# 「目录」里允许出现的页码行（`3`、`- 3 -`、`第 3 页`）。
_TOC_PAGE_NUMBER_RE = re.compile(r"^[-—\s]*(?:第\s*)?\d{1,4}\s*(?:页)?[-—\s]*$")
_TOC_PLAIN_MAX_CHARS = 30
_TOC_PLAIN_MIN_ENTRIES = 3
# 短语行里出现这些标点就不再像章节名（`。，；！？`），`：` 例外——
# 「起点：波浪起伏的水面」这类目录条目本身带冒号。
_TOC_PLAIN_FORBIDDEN = "。，；！？,;!?\"“”"


class ScenarioDocumentError(ValueError):
    pass


@dataclass(frozen=True)
class DocumentBlock:
    text: str
    page: int | None = None
    heading_level: int | None = None
    chapter_path: list[str] | None = None


@dataclass(frozen=True)
class ParsedDocument:
    filename: str
    markdown: str
    blocks: list[DocumentBlock]
    page_count: int | None = None


@dataclass(frozen=True)
class DocumentChunk:
    chunk_id: str
    text: str
    page: int | None = None
    page_end: int | None = None
    chapter_path: list[str] | None = None
    # 「这一块是怎么切出来的」：toc（目录）/ heading（标题）/ fallback（整篇兜底）。
    # 直接导入把它写进导入报告，好排查「为什么只切出一个块」。
    split_strategy: str | None = None


def validate_scenario_upload(filename: str, size: int, max_bytes: int) -> str:
    suffix = Path(filename or "").suffix.casefold()
    if suffix not in SUPPORTED_SCENARIO_EXTENSIONS:
        raise ScenarioDocumentError("仅支持 DOC、DOCX、PDF、TXT 和 Markdown 文档")
    if size <= 0:
        raise ScenarioDocumentError("文件为空")
    if size > max_bytes:
        raise ScenarioDocumentError(f"文件超过 {max_bytes // 1024 // 1024} MiB 上限")
    return suffix


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _heading(line: str) -> tuple[int, str] | None:
    match = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", line)
    if match:
        return len(match.group(1)), match.group(2).strip()
    match = re.match(r"^\s*第\s*[一二三四五六七八九十百0-9]+\s*[章节幕场景、:.：]\s*(.+?)\s*$", line)
    return (1, match.group(1).strip()) if match else None


def _text_document(raw: bytes, filename: str) -> ParsedDocument:
    text = _clean(raw.decode("utf-8-sig", errors="replace"))
    if not text:
        raise ScenarioDocumentError("文件为空")
    blocks: list[DocumentBlock] = []
    path: list[str] = []
    for line in text.splitlines():
        heading = _heading(line)
        if heading:
            level, title = heading
            path = path[: level - 1] + [title]
            blocks.append(DocumentBlock(line.strip(), None, level, list(path)))
        elif line.strip():
            blocks.append(DocumentBlock(line.strip(), None, None, list(path)))
    return ParsedDocument(filename, text, blocks, None)


def _docx_document(raw: bytes, filename: str) -> ParsedDocument:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
    except (KeyError, OSError, ValueError, ElementTree.ParseError) as exc:
        raise ScenarioDocumentError("Unable to read docx document") from exc
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    lines: list[str] = []
    for paragraph in root.findall(".//w:body/w:p", ns):
        value = "".join(node.text or "" for node in paragraph.findall(".//w:t", ns)).strip()
        if not value:
            continue
        style = paragraph.find("./w:pPr/w:pStyle", ns)
        style_name = style.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "") if style is not None else ""
        if style_name.casefold().startswith("heading"):
            level = re.search(r"(\d+)", style_name)
            value = "#" * min(int(level.group(1)) if level else 1, 6) + " " + value
        lines.append(value)
    for table in root.findall(".//w:tbl", ns):
        for row in table.findall("./w:tr", ns):
            cells = ["".join(node.text or "" for node in cell.findall(".//w:t", ns)).strip() for cell in row.findall("./w:tc", ns)]
            if any(cells):
                lines.append(" | ".join(cells))
    return _text_document("\n".join(lines).encode("utf-8"), filename)


_PDF_BULLET_ONLY_RE = re.compile(r"^\s*[\uf06c\uf0b7\uf0a7\uf0d8\uf0a8\u2022•●▪▫]+\s*$")
_PDF_BULLET_PREFIX_RE = re.compile(r"^\s*[\uf06c\uf0b7\uf0a7\uf0d8\uf0a8\u2022•●▪▫]+\s*(.+)$")
_PDF_PAGE_NUM_RE = re.compile(r"^[-—–\s]*(?:第\s*)?(\d{1,4})\s*(?:页)?[-—–\s]*$")
_PDF_SENTENCE_END_CHARS = frozenset("。！？：；…!?：:;”」』】》)>]")
_PDF_SHORT_LABEL_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9·・\s]{1,16}[：:]\s*\S")
_PDF_STAT_LINE_RE = re.compile(r"(?:HP|MP|SAN|STR|CON|SIZ|DEX|APP|INT|POW|EDU|MOV|DB|护甲|理智|生命|伤害)\s*[：:]", re.I)


def _is_pdf_page_number_line(line: str, page_number: int, total_pages: int) -> bool:
    """只剥离位于页首/页尾的孤立页码，避免误删正文或怪物卡里的数字。"""
    match = _PDF_PAGE_NUM_RE.match(line.strip())
    if not match:
        return False
    value = int(match.group(1))
    return 1 <= value <= max(total_pages + 6, page_number + 6)


def _should_reflow_join(prev_line: str, next_line: str) -> bool:
    """判断两行是否是 PDF 窄栏强制折断的同一句话（仅合并断行，不改任何文字）。"""
    prev = prev_line.strip()
    nxt = next_line.strip()
    if not prev or not nxt:
        return False
    if len(prev) < 12:
        return False
    if prev[-1] in _PDF_SENTENCE_END_CHARS:
        return False
    if _heading(prev) or _heading(nxt):
        return False
    if _TOC_HEADING_RE.match(prev) or _TOC_HEADING_RE.match(nxt):
        return False
    if _TOC_LEADER_RE.search(prev) or _TOC_LEADER_RE.search(nxt):
        return False
    if nxt.startswith(("- ", "* ", "• ", "— ")):
        return False
    if _PDF_STAT_LINE_RE.search(prev) or _PDF_STAT_LINE_RE.search(nxt):
        return False
    # 脚注行（如「1 见压缩包中……」「2 面团」）与短独立标题（如「模组概述」「灯塔小屋」）绝不拼接。
    if re.match(r"^\d{1,2}\s+\S", prev) and len(prev) <= 32:
        return False
    if len(nxt) <= 12 and nxt[-1] not in _PDF_SENTENCE_END_CHARS and not re.search(r"[，,、；;]", nxt):
        return False
    # 下一行若本身是简短标题或「标签：值」行，不强行拼到前一句末尾。
    if _PDF_SHORT_LABEL_RE.match(nxt) and len(nxt) <= 32:
        return False
    # 只在 CJK 断行场景拼接，避免误拼英文诗歌/表格/代码行。
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", prev[-3:]) and re.search(r"[\u4e00-\u9fff0-9A-Za-z，。、；：！？）》」』”]", nxt[:3]))
    return has_cjk


def _normalize_pdf_page_text(text: str, page_number: int, total_pages: int) -> str:
    """无损清洗单页 PDF 抽取文本：剥离页首/页尾孤立页码、归一项目符号、合并栏宽断行。"""
    raw_lines = [line.rstrip() for line in text.splitlines()]
    # 去掉页首与页尾的空行和孤立页码（最多检查边缘 2 行，绝不碰正文中间的纯数字）。
    while raw_lines and not raw_lines[0].strip():
        raw_lines.pop(0)
    if raw_lines and _is_pdf_page_number_line(raw_lines[0], page_number, total_pages):
        raw_lines.pop(0)
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()
    if raw_lines and _is_pdf_page_number_line(raw_lines[-1], page_number, total_pages):
        raw_lines.pop()

    # 1. 归一私有区/符号项目符（\uf06c 等）：孤立符号行与紧随的正文行合成「- 正文」。
    normalized: list[str] = []
    pending_bullet = False
    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped:
            if not pending_bullet:
                normalized.append("")
            continue
        if _PDF_BULLET_ONLY_RE.match(stripped):
            pending_bullet = True
            continue
        bullet_match = _PDF_BULLET_PREFIX_RE.match(stripped)
        if bullet_match:
            pending_bullet = False
            normalized.append(f"- {bullet_match.group(1).strip()}")
            continue
        if pending_bullet:
            pending_bullet = False
            normalized.append(f"- {stripped}")
        else:
            normalized.append(stripped)

    # 2. 合并被 PDF 栏宽硬折断的中文自然句，保留所有空行、标题、目录和条目边界。
    reflowed: list[str] = []
    for line in normalized:
        if not line:
            reflowed.append("")
            continue
        if reflowed and reflowed[-1] and _should_reflow_join(reflowed[-1], line):
            reflowed[-1] = reflowed[-1] + line
        else:
            reflowed.append(line)
    return "\n".join(reflowed).strip()


def _join_pdf_pages(pages: list[str]) -> str:
    """跨页拼接：如果上一页以未完的中文句子结尾、下一页以续句开头，无缝续接。"""
    if not pages:
        return ""
    merged = pages[0]
    for page in pages[1:]:
        prev_lines = merged.splitlines()
        next_lines = page.splitlines()
        if prev_lines and next_lines and _should_reflow_join(prev_lines[-1], next_lines[0]):
            merged = "\n".join(prev_lines[:-1] + [prev_lines[-1] + next_lines[0]] + next_lines[1:])
        else:
            merged = merged + "\n\n" + page
    return merged


def _pdf_document(raw: bytes, filename: str, ocr_provider=None) -> ParsedDocument:
    if fitz is None:
        raise ScenarioDocumentError("PDF support requires PyMuPDF")
    try:
        document = fitz.open(stream=raw, filetype="pdf")
        total_pages = len(document)
        pages: list[str] = []
        blocks: list[DocumentBlock] = []
        for page_number, page in enumerate(document, 1):
            text = page.get_text("text").strip()
            if not text and ocr_provider is not None:
                try:
                    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                    rows = ocr_provider.extract(pix.tobytes("png"))
                    text = "\n".join(str(row.get("text", "")) for row in rows if row.get("text"))
                except Exception:
                    text = ""
            if not text:
                continue
            cleaned_page = _normalize_pdf_page_text(text, page_number, total_pages)
            if not cleaned_page:
                continue
            pages.append(cleaned_page)
            for line in cleaned_page.splitlines():
                line = line.strip()
                if line:
                    heading = _heading(line)
                    blocks.append(DocumentBlock(line, page_number, heading[0] if heading else None, []))
        if not "".join(pages).strip():
            raise ScenarioDocumentError("PDF appears scanned; OCR is required")
        joined = _join_pdf_pages(pages)
        parsed = _text_document(joined.encode("utf-8"), filename)
        return ParsedDocument(filename, parsed.markdown, [DocumentBlock(b.text, blocks[i].page if i < len(blocks) else None, b.heading_level, b.chapter_path) for i, b in enumerate(parsed.blocks)], total_pages)
    except ScenarioDocumentError:
        raise
    except Exception as exc:
        raise ScenarioDocumentError("Unable to read PDF document") from exc


def _doc_document(raw: bytes, filename: str) -> ParsedDocument:
    """旧版 .doc 走 scenario_importer 的 OLE 解析；直接当文本解码会得到乱码。"""
    from trpg_server.scenario_importer import extract_script_text

    try:
        text = extract_script_text(raw, filename)
    except ValueError as exc:
        raise ScenarioDocumentError(str(exc)) from exc
    document = _text_document(text.encode("utf-8"), Path(filename).with_suffix(".txt").name)
    return ParsedDocument(filename=filename, markdown=document.markdown, blocks=document.blocks, page_count=None)


def parse_scenario_document(raw: bytes, filename: str, ocr_provider=None) -> ParsedDocument:
    validate_scenario_upload(filename, len(raw), max(len(raw), 1))
    suffix = Path(filename).suffix.casefold()
    if suffix == ".pdf":
        return _pdf_document(raw, filename, ocr_provider=ocr_provider)
    if suffix == ".docx":
        return _docx_document(raw, filename)
    if suffix == ".doc":
        return _doc_document(raw, filename)
    return _text_document(raw, filename)


# ---------------------------------------------------------------------------
# 目录（TOC）切分
#
# 真实 CoC 模组 PDF 多数没有 Markdown 标题，只有一页「目录」。按标题切块会把整本
# 书切成一个巨型块，模型与检索都吃不下；而这些书的目录页恰好给出了章节边界。
# 这一层只做「确定性」切分：先从目录页收集条目名，再在正文里找这些名字单独成行
# 的位置，按出现顺序切片。任何一步对不上就返回空，由调用方回退到原有逻辑。
# ---------------------------------------------------------------------------


def _strip_leading_numbering(text: str) -> str:
    """去掉行首的 Markdown ``#`` 与编号（``1.`` / ``（二）`` / ``第一章``）。"""
    value = text.lstrip("#").strip()
    value = re.sub(r"^第\s*[0-9一二三四五六七八九十百千零两]+\s*[章节幕场回部篇卷、,，:：.．]\s*", "", value)
    # 括号编号（`（三）结局`、`【2】背景`）与裸编号（`1. 简介`、`二、导入`）。
    value = re.sub(r"^[（(【\[]\s*[0-9一二三四五六七八九十百]+\s*[）)】\]]\s*[\.．、,，:：]?\s*", "", value)
    value = re.sub(r"^[0-9一二三四五六七八九十百]+\s*[\.．、,，:：)）]\s*", "", value)
    return value.strip()


def _normalize_title(text: str) -> str:
    """把目录条目 / 正文标题行归一成可比对的键（去编号、去点线、去标点）。"""
    value = _TOC_LEADER_RE.split(_strip_leading_numbering(str(text or "")), maxsplit=1)[0]
    value = re.sub(r"[\s\u3000]+", "", value)
    return value.strip(" .．。·、,，:：;；-—_").casefold()


def _toc_entry_from_dots(raw: str) -> str | None:
    """点线条目：``简介 ....... 3`` -> ``简介``；没有点线返回 None。"""
    if not _TOC_LEADER_RE.search(raw):
        return None
    name = _TOC_LEADER_RE.split(raw, maxsplit=1)[0]
    name = name.strip(" .．·　")
    if not _normalize_title(name):
        return None
    return name


def _toc_entry_plain(raw: str) -> str | None:
    """无点线目录条目：短、不像句子、不是页码，也没有点线。"""
    value = raw.strip()
    if not value or _TOC_LEADER_RE.search(value):
        return None
    if _TOC_PAGE_NUMBER_RE.match(value) or _heading(value):
        return None
    if len(value) > _TOC_PLAIN_MAX_CHARS:
        return None
    if any(mark in value for mark in _TOC_PLAIN_FORBIDDEN):
        return None
    return value if _normalize_title(value) else None


def _scan_toc_region(lines: list[str], start: int) -> tuple[list[str], int]:
    """从目录标题的下一行开始扫描，返回 (条目名, 目录段落结束行号)。"""
    dotted: list[str] = []
    end = start
    misses = 0
    index = start
    while index < len(lines):
        raw = lines[index].strip()
        if not raw:
            # PDF 分栏/分页会在目录中间留空行，不因此判定目录结束。
            index += 1
            continue
        if _heading(raw):
            break
        name = _toc_entry_from_dots(raw)
        if name is None:
            # 目录里夹的页码（`5`）容忍一次，连续两行对不上就认为目录段落结束。
            misses += 1
            if misses >= 2:
                break
            index += 1
            continue
        misses = 0
        dotted.append(name)
        end = index + 1
        index += 1
    if len(dotted) >= 2:
        return dotted, end

    # 没有点线时：整段连续 3 行以上都是短语，也当作目录。没有点线可依，空行就是
    # 段落边界——否则紧接着目录的第一个正文章节标题会被一起吞进目录。
    plain: list[str] = []
    plain_end = start
    index = start
    while index < len(lines):
        raw = lines[index].strip()
        if not raw:
            if plain:
                break
            index += 1
            continue
        name = _toc_entry_plain(raw)
        if name is None:
            break
        plain.append(name)
        plain_end = index + 1
        index += 1
    if len(plain) >= _TOC_PLAIN_MIN_ENTRIES:
        return plain, plain_end
    return [], start


def _find_toc(lines: list[str]) -> tuple[list[str], int] | None:
    """定位目录段落，返回 (条目名, 正文起始行号)；没有目录返回 None。"""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or not _TOC_HEADING_RE.match(stripped):
            continue
        entries, end = _scan_toc_region(lines, index + 1)
        if len(entries) >= 2:
            return entries, end
    return None


def detect_toc(lines: list[str]) -> list[str]:
    """识别文档目录页，返回其中的章节条目名（按出现顺序）。

    支持两种版式：

    - 点线目录：``简介 ......................... 3``（连续 3 个以上 ``.``/``．``/``·``
      或任意长度 ``…`` 前面的部分即章节名）；
    - 无点线目录：``目录`` 之后连续 3 行以上都是短语（≤30 字、不像句子、不是页码）。

    找不到「目录 / 目录页 / Contents」标记时返回空列表。
    """
    found = _find_toc(list(lines))
    return list(found[0]) if found else []


def _split_by_toc(lines: list[str], toc: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """按目录条目切段，返回 (``[(标题, 正文)]``, 未命中的目录项)。"""
    if not toc:
        return [], []
    found = _find_toc(lines)
    # 目录段落自身也含条目名，切分必须从目录之后开始。
    start = found[1] if found else 0
    matches: list[tuple[int, str]] = []
    missing: list[str] = []
    cursor = start
    for entry in toc:
        key = _normalize_title(entry)
        if not key:
            continue
        hit = None
        for index in range(cursor, len(lines)):
            if _normalize_title(lines[index]) == key:
                hit = index
                break
        if hit is None:
            missing.append(entry)
            continue
        matches.append((hit, entry))
        cursor = hit + 1
    if len(matches) < 2:
        return [], missing

    sections: list[tuple[str, str]] = []
    for position, (hit, title) in enumerate(matches):
        end = matches[position + 1][0] if position + 1 < len(matches) else len(lines)
        body = "\n".join(lines[hit + 1 : end]).strip()
        sections.append((title, body))

    total = sum(len(line.strip()) for line in lines[start:])
    covered = sum(len(body) for _, body in sections)
    # 命中的章节必须覆盖目录之后的大半正文，否则说明命中的是零星同名行，
    # 切出来会丢掉整本书，宁可回退到原有逻辑。
    if total <= 0 or covered * 2 <= total:
        return [], missing
    return sections, missing


def split_by_toc(lines: list[str], toc: list[str]) -> list[tuple[str, str]]:
    """按目录条目把正文切成 ``[(标题, 正文)]``；切不动时返回空列表。

    规则：目录名必须在「目录段落之后」作为独立行出现（允许行首编号，如 ``1.``、
    ``第一章``），按出现顺序切片；对不上的目录项跳过并记一条 warning。至少命中
    2 项且覆盖目录之后正文的 50% 以上才算成功。
    """
    sections, missing = _split_by_toc(list(lines), list(toc))
    for entry in missing:
        logger.warning("scenario_document.toc_entry_missing entry=%s", entry)
    return sections


def _split_oversized(text: str, limit: int) -> list[str]:
    """把超长正文按自然段边界（空行）切成不超过 ``limit`` 的片段。"""
    if limit <= 0:
        return [text] if text.strip() else []
    pieces: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        current.append(line)
        if len("\n".join(current)) < limit:
            continue
        split_at = None
        for index in range(len(current) - 1, 0, -1):
            if not current[index].strip():
                split_at = index
                break
        if split_at is not None and split_at >= len(current) // 3:
            tail = current[split_at + 1 :]
            del current[split_at:]
            pieces.append("\n".join(current).strip())
            current = tail
        else:
            pieces.append("\n".join(current).strip())
            current = []
    if current:
        pieces.append("\n".join(current).strip())
    return [piece for piece in pieces if piece]


def _chunk_by_toc(lines: list[str], target_max: int) -> list[DocumentChunk]:
    """目录切分为语义块；目录缺失/对不上时返回空列表（交给调用方回退）。"""
    toc = detect_toc(lines)
    if len(toc) < 2:
        return []
    sections, missing = _split_by_toc(lines, toc)
    for entry in missing:
        logger.warning("scenario_document.toc_entry_missing entry=%s", entry)
    if not sections:
        return []
    chunks: list[DocumentChunk] = []
    for title, body in sections:
        for piece in _split_oversized(body, target_max) or [""]:
            # 每块自带章节标记：续块被检索命中时也说得清自己属于哪一章。
            text = f"【{title}】\n{piece}" if piece else f"【{title}】"
            chunks.append(
                DocumentChunk(f"chunk-{len(chunks) + 1:04d}", text, None, None, [title], "toc")
            )
    return chunks


def chunk_parsed_document(document: ParsedDocument, target_min: int = 800, target_max: int = 800, overlap: int = 150) -> list[DocumentChunk]:
    """按标题把文档切分为语义块（一个场景/章节一个块）。

    直接导入要求「一个场景一个块」，Word/PDF 的标题（转为 Markdown ``#``）与
    ``第X章`` 等标题行即场景/章节边界，因此遇到标题就开启新块；只有正文超过
    ``target_max`` 时才继续拆分超大块。``target_min``/``overlap`` 保留以兼容
    既有调用签名。

    ``target_max`` 是「子块」上限：同一章节被拆出的多个子块共享同一
    ``chapter_path``，检索命中后可据此回填整章上下文。

    切块策略按顺序尝试，结果记录在每个块的 ``split_strategy`` 上：

    - ``toc``：没有标题（或只有 1 个标题）时，先用目录页做确定性切分；
    - ``heading``：标题数量足够，按标题切；
    - ``fallback``：既没有可用的标题也没有可用的目录，整篇兜底切（按长度断句）。
    """
    if not document.markdown.strip():
        return []
    lines = document.markdown.splitlines()
    heading_lines = sum(1 for line in lines if _heading(line))
    if heading_lines <= 1:
        toc_chunks = _chunk_by_toc(lines, target_max)
        if toc_chunks:
            return toc_chunks
    strategy = "heading" if heading_lines > 1 else "fallback"
    chunks: list[DocumentChunk] = []
    current: list[str] = []
    section_title: str | None = None

    def flush() -> None:
        if not current:
            return
        marker = section_title.lstrip("#").strip() if section_title else ""
        chapter_path = [marker] if marker else []
        text = "\n".join(current).strip()
        if text:
            first_line = text.splitlines()[0].lstrip("#").strip()
            # 被继续切分的续块不含标题行，补上所属章节，保证每块自带语境。
            if marker and not first_line.startswith(marker[:12]):
                text = f"【{marker}】\n{text}"
            chunks.append(
                DocumentChunk(f"chunk-{len(chunks)+1:04d}", text, None, None, chapter_path, strategy)
            )
        current.clear()

    for line in lines:
        # 标题行作为新的场景/章节起点；首个标题之前的内容自成一块。
        if _heading(line):
            flush()
            section_title = line.strip()
        current.append(line)
        if len("\n".join(current)) >= target_max:
            # 超过上限时优先在最近的空行（自然段边界）处切分，避免把句子拦腰截断。
            split_at = None
            for index in range(len(current) - 1, 0, -1):
                if not current[index].strip():
                    split_at = index
                    break
            if split_at is not None and split_at >= len(current) // 3:
                tail = current[split_at + 1:]
                del current[split_at:]
                flush()
                current.extend(tail)
            else:
                flush()
    flush()
    return chunks
