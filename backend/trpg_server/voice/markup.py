"""叙事台词标记解析。

协议（同时写进 ``config/templates/roles/kp.md``）：

- ``【NPC:名字】`` 起一段 NPC 台词，全角/半角冒号都接受，名字可含空格；
- ``【旁白】`` 起一段旁白；
- 同一行内切换说话人必须重新标记；
- 没有标记的正文默认归旁白。

解析结果分两部分返回：
- ``clean_text``：剥离全部标记后的正文，唯一允许持久化/回灌模型的内容；
- ``segments``：按说话人切分并受单段/单回合上限约束的配音片段。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from trpg_server.voice.profiles import normalize_speaker_name

_MARKER = re.compile(
    r"【\s*(?P<kind>NPC|旁白)\s*(?:(?P<colon>[：:])\s*(?P<name>[^】\n]*?))?\s*】",
    re.IGNORECASE,
)
# 未闭合标记：只认「行首 + 有冒号 + 本行无右括号」的情况，避免误伤正常文案。
_UNCLOSED = re.compile(
    r"^【\s*(?P<kind>NPC|旁白)\s*[：:]\s*(?P<name>[^】\n]{1,40})(?=\n|$)",
    re.IGNORECASE | re.MULTILINE,
)
# 启发式兜底 1：整行「名字 + 可选说/道 + 冒号 + 引号台词」。
_HEURISTIC = re.compile(
    r"^\s*(?P<name>[^\s：:，。“”\"「」『』]{1,20})"
    r"\s*(?P<verb>说|说道|道|问|问道|喊|喊道|答|答道|低声道|沉声道|笑道|怒道|轻声道|冷声道)?"
    r"\s*[：:]\s*(?P<open>[“\"「『])(?P<text>.+?)(?P<close>[”\"」』])\s*$"
)
# 启发式兜底 2：段内「已知 NPC 名 + 说话动词/冒号 + 引号台词」，切出旁白 + NPC 对白。
_INLINE_QUOTE = re.compile(r"(?P<open>[“\"「『])(?P<text>[^”\"」』\n]{1,320})(?P<close>[”\"」』])")
_SPEECH_CUE = re.compile(
    r"[：:]|说|说道|道|问|问道|喊|喊道|叫|叫道|答|答道|回道|回答|笑|笑道|冷笑|苦笑|叹|叹道|低语|呢喃|喃喃"
    r"|开口|提醒|警告|催促|补充|解释|打断|咆哮|嘶吼|嘟囔|嘀咕|轻声|沉声|低声|高声|厉声|怒道|呵斥|斥道"
    r"|唤道|念道|唱道|吩咐|嘱咐|劝道|应道|插嘴|追问|反问|质问"
)
_SENTENCE_BREAK_CHAR = re.compile(r"[。！？!?；;\n]")
_MD_CODE_FENCE = re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE)
_MD_HR = re.compile(r"^[ \t]*[-_*]{3,}[ \t]*$", re.MULTILINE)
_MD_LINK = re.compile(r"\[([^\]\[\n]{1,200})\]\(([^)\n]{1,500})\)")
_MD_HEADING_OR_QUOTE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+|>[ \t]+|[-*+][ \t]+)", re.MULTILINE)
_MAX_SPEECH_CLEAN_CHARS = 32_000
_MD_EMPHASIS = re.compile(r"(\*\*|__|\*|~~|`)")
# 紧随标点之后的右引号/右括号；ASCII 直引号仅在后面不是字母/数字/汉字时视为闭合引号，避免吞掉下一句左引号。
_TRAILING_CLOSERS = r"(?:[”’」』）)】》〉〕]|[\"'](?![A-Za-z0-9\u4e00-\u9fff]))*"
# 一级断句：句末标点（保留连续标点如 ？！/…… 与后随右引号/右括号；不拆小数点/域名）。
_SENTENCE_SPLIT = re.compile(
    rf"(?:[。！？；…!?;]+|\.{2,}|(?<!\d)\.(?!\d)(?=\s|$|[”’\"'」』）)】》〉〕])){_TRAILING_CLOSERS}"
)
# 二级断句：从句标点（逗号、冒号、破折号；不拆数字中的千分位 1,000 或时间 23:30）。
_CLAUSE_SPLIT = re.compile(
    rf"(?:[，：]+|——+|──+|--+|—|(?<!\d)[,:](?!\d)){_TRAILING_CLOSERS}"
)
# 三级断句：较轻的顿号、间隔号与右括号后边界。
_SOFT_SPLIT = re.compile(
    rf"(?:[、·]+{_TRAILING_CLOSERS}|(?<=[）)】》〉〕])(?![。！？；…，、：!?;,:”’」』）)】》〉〕]))"
)
_HAS_SPEECH = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7afA-Za-z0-9]")
_CLOSER_ONLY = re.compile(r"^[”’\"'」』）)】》〉〕。！？；…!?;，,：:、]+$")
_ASCII_TAIL = re.compile(r"[A-Za-z0-9.,!?;:]$")
_ASCII_HEAD = re.compile(r"^[A-Za-z0-9]")
_SPACES = re.compile(r"\s+")

SOURCE_MARKUP = "markup"
SOURCE_HEURISTIC = "heuristic"
SOURCE_NARRATOR = "narrator"


@dataclass
class NpcEntry:
    name: str
    aliases: tuple[str, ...] = ()
    gender: str | None = None
    age_group: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def normalized(self) -> str:
        return normalize_speaker_name(self.name)


@dataclass
class ParsedNarration:
    clean_text: str
    segments: list[dict[str, Any]]
    raw_segment_count: int
    had_markup: bool
    truncated: bool


def _as_entry(item: Any) -> NpcEntry | None:
    if isinstance(item, str):
        name = item.strip()
        return NpcEntry(name=name, data={"name": name}) if name else None
    if not isinstance(item, dict):
        return None
    name = str(
        item.get("name")
        or item.get("title")
        or item.get("npc_name")
        or item.get("label")
        or ""
    ).strip()
    if not name:
        return None
    aliases_raw = item.get("aliases") or item.get("alias") or item.get("aka") or []
    if isinstance(aliases_raw, str):
        aliases = tuple(part.strip() for part in re.split(r"[,，、/|]", aliases_raw) if part.strip())
    elif isinstance(aliases_raw, (list, tuple)):
        aliases = tuple(str(part).strip() for part in aliases_raw if str(part).strip())
    else:
        aliases = ()
    return NpcEntry(name=name, aliases=aliases, data=dict(item))


def build_npc_roster(scenario: dict[str, Any] | None, scene: dict[str, Any] | None = None) -> list[NpcEntry]:
    """从房间剧本快照里尽量宽容地收集 NPC 名字与别名。

    只读取 ``scenario.npcs/key_npcs``、``scene.npcs`` 与 NPC 类型模块；字段缺失时跳过，
    不猜测、不创造剧本以外的角色。
    """
    entries: list[NpcEntry] = []
    seen: set[str] = set()

    def add(item: Any) -> None:
        entry = _as_entry(item)
        if entry is None:
            return
        key = entry.normalized
        if not key or key in seen:
            return
        seen.add(key)
        entries.append(entry)

    data = scenario if isinstance(scenario, dict) else {}
    for key in ("npcs", "key_npcs", "main_npcs"):
        value = data.get(key)
        if isinstance(value, list):
            for item in value:
                add(item)
    modules = data.get("modules")
    if isinstance(modules, list):
        for module in modules:
            if not isinstance(module, dict):
                continue
            module_type = str(module.get("card_type") or module.get("module_type") or "").casefold()
            if module_type in {"npc", "npcs", "character"}:
                add(module)
    if isinstance(scene, dict):
        scene_npcs = scene.get("npcs")
        if isinstance(scene_npcs, list):
            for item in scene_npcs:
                add(item)
    return entries


def _alias_index(roster: Iterable[NpcEntry]) -> dict[str, NpcEntry]:
    index: dict[str, NpcEntry] = {}
    for entry in roster:
        for name in (entry.name, *entry.aliases):
            normalized = normalize_speaker_name(name)
            if normalized and normalized not in index:
                index[normalized] = entry
    return index


def _speaker_of(kind: str, name: str, source: str, roster_index: dict[str, NpcEntry]) -> dict[str, Any]:
    if kind != "npc":
        return {
            "speaker_id": "narrator",
            "display_name": "旁白",
            "kind": "narrator",
            "source": source,
        }
    # 显示名保留标记里的写法（含空格），身份用归一后的 speaker_id 保证别名一致。
    display = _SPACES.sub(" ", str(name or "")).strip()
    if not display:
        display = "NPC"
    return {
        "speaker_id": "npc:" + (normalize_speaker_name(display) or "unknown"),
        "display_name": display,
        "kind": "npc",
        "source": source,
    }


def _close_unclosed_markers(text: str) -> str:
    """把行首未闭合标记补成完整标记，既避免正文残留 ``【NPC:名字``，也不误伤正文。"""
    return _UNCLOSED.sub(lambda m: f"【{m.group('kind')}：{m.group('name').strip()}】", text)


def _join_pieces(pieces: Iterable[str]) -> str:
    """拼接切分后的子句：中文直接相接，英文/数字相邻时保留单个空格。"""
    out = ""
    for raw in pieces:
        part = str(raw or "").strip()
        if not part:
            continue
        if not out:
            out = part
        elif _ASCII_TAIL.search(out) and _ASCII_HEAD.match(part):
            out = f"{out} {part}"
        else:
            out += part
    return out


def _split_by_pattern(text: str, pattern: re.Pattern[str]) -> list[str]:
    """按标点正则切分，并将标点与紧随其后的闭合引号/括号保留在前一段末尾。"""
    parts: list[str] = []
    cursor = 0
    for match in pattern.finditer(text):
        end = match.end()
        piece = text[cursor:end].strip()
        if piece:
            parts.append(piece)
        cursor = end
    tail = text[cursor:].strip()
    if tail:
        parts.append(tail)
    return parts


def _hard_split(text: str, limit: int) -> list[str]:
    """无标点超长串的兜底切分：尽量均衡长度，避免切出 1~3 字尾巴或截断英文/数字词。"""
    source = str(text or "").strip()
    if not source:
        return []
    safe_limit = max(1, int(limit))
    if len(source) <= safe_limit:
        return [source]
    chunks: list[str] = []
    pos = 0
    total = len(source)
    while pos < total:
        remaining = total - pos
        if remaining <= safe_limit:
            tail = source[pos:].strip()
            if tail:
                chunks.append(tail)
            break
        rem_parts = math.ceil(remaining / safe_limit)
        step = min(safe_limit, max(1, math.ceil(remaining / rem_parts)))
        end = pos + step
        if (
            end < total
            and source[end - 1].isascii()
            and source[end - 1].isalnum()
            and source[end].isascii()
            and source[end].isalnum()
        ):
            back = end - 1
            while back > pos and source[back - 1].isascii() and source[back - 1].isalnum():
                back -= 1
            if back > pos and (back - pos) >= max(2, safe_limit // 3):
                end = back
        part = source[pos:end].strip()
        if part:
            chunks.append(part)
        pos = end
    return chunks


def _pack_and_balance(units: list[str], limit: int) -> list[str]:
    """将子句贪心装块并在相邻块间均衡长度，避免前满后碎（如 58 字 + 4 字）。"""
    safe_limit = max(1, int(limit))
    groups: list[list[str]] = []
    for unit in units:
        part = unit.strip()
        if not part:
            continue
        if not groups:
            groups.append([part])
            continue
        candidate = _join_pieces([*groups[-1], part])
        if len(candidate) <= safe_limit:
            groups[-1].append(part)
        else:
            groups.append([part])
    # 反向均衡：在不增加块数、不超出 limit 的前提下把前块末子句匀给过短的后块。
    for idx in range(len(groups) - 1, 0, -1):
        prev = groups[idx - 1]
        curr = groups[idx]
        while len(prev) >= 2:
            moved = prev[-1]
            prev_len = len(_join_pieces(prev))
            curr_len = len(_join_pieces(curr))
            new_prev_len = len(_join_pieces(prev[:-1]))
            new_curr_len = len(_join_pieces([moved, *curr]))
            if new_curr_len > safe_limit:
                break
            if abs(new_prev_len - new_curr_len) < abs(prev_len - curr_len):
                prev.pop()
                curr.insert(0, moved)
            else:
                break
    return [_join_pieces(group) for group in groups if group]


def _split_oversized_sentence(sentence: str, limit: int) -> list[str]:
    """按「从句标点（，：——）→ 顿号/括号 → 空格 → 均衡硬切」逐级拆分超长单句。"""
    safe_limit = max(1, int(limit))
    if len(sentence) <= safe_limit:
        return [sentence]
    atoms: list[str] = []
    for clause in _split_by_pattern(sentence, _CLAUSE_SPLIT):
        if len(clause) <= safe_limit:
            atoms.append(clause)
            continue
        for soft in _split_by_pattern(clause, _SOFT_SPLIT):
            if len(soft) <= safe_limit:
                atoms.append(soft)
                continue
            words = [w for w in soft.split() if w]
            if len(words) > 1:
                for word in words:
                    if len(word) <= safe_limit:
                        atoms.append(word)
                    else:
                        atoms.extend(_hard_split(word, safe_limit))
            else:
                atoms.extend(_hard_split(soft, safe_limit))
    return _pack_and_balance(atoms, safe_limit)


def _chunk_text(text: str, limit: int) -> list[str]:
    """分层自然断句：
    1. 保留段落换行边界；
    2. 优先按完整句末标点切分，保留连续标点（？！/……）与后随右引号/右括号；
    3. 仅合并极短句（避免碎句频发），中等完整句独立成段以兼顾自然停顿与首句延迟；
    4. 超长单句依次按逗号/冒号/破折号 → 顿号/括号 → 空格 → 均衡硬切拆分，杜绝词中断裂；
    5. 丢弃无可读字符的纯标点孤块（闭合标点能并回前块时并回前块）。
    """
    cleaned = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []
    safe_limit = max(1, int(limit))
    merge_floor = min(14, max(6, safe_limit // 3))
    raw_chunks: list[str] = []
    for paragraph in cleaned.split("\n"):
        para = paragraph.strip()
        if not para:
            continue
        sentences = _split_by_pattern(para, _SENTENCE_SPLIT)
        buffer = ""
        for sentence in sentences:
            if not sentence:
                continue
            # 纯闭合标点孤块尽量贴回前一句，不单独成段。
            if not _HAS_SPEECH.search(sentence):
                if _CLOSER_ONLY.match(sentence):
                    if buffer and len(buffer) + len(sentence) <= safe_limit:
                        buffer += sentence
                    elif raw_chunks and len(raw_chunks[-1]) + len(sentence) <= safe_limit:
                        raw_chunks[-1] += sentence
                continue
            if len(sentence) > safe_limit:
                if buffer:
                    raw_chunks.append(buffer)
                    buffer = ""
                raw_chunks.extend(_split_oversized_sentence(sentence, safe_limit))
                continue
            if not buffer:
                buffer = sentence
                continue
            combined = _join_pieces([buffer, sentence])
            if len(combined) <= safe_limit and (len(buffer) < merge_floor or len(sentence) < merge_floor):
                buffer = combined
            else:
                raw_chunks.append(buffer)
                buffer = sentence
        if buffer:
            raw_chunks.append(buffer)

    result: list[str] = []
    for chunk in raw_chunks:
        item = chunk.strip()
        if not item:
            continue
        if not _HAS_SPEECH.search(item):
            if _CLOSER_ONLY.match(item) and result and len(result[-1]) + len(item) <= safe_limit:
                result[-1] += item
            continue
        result.append(item)
    return result


def _truncate_at_boundary(text: str, remaining: int) -> str:
    """命中单回合字符上限时，尽量退回到最近的句末/从句标点处收尾，避免截断在半个词上。"""
    source = str(text or "").strip()
    if remaining <= 0 or not source:
        return ""
    if len(source) <= remaining:
        return source
    prefix = source[:remaining]
    min_keep = max(2, remaining // 3)
    for pattern in (_SENTENCE_SPLIT, _CLAUSE_SPLIT, _SOFT_SPLIT):
        last_end = 0
        for match in pattern.finditer(prefix):
            if match.end() <= remaining:
                last_end = match.end()
        if last_end >= min_keep:
            candidate = prefix[:last_end].strip()
            if _HAS_SPEECH.search(candidate):
                return candidate
    space_idx = prefix.rfind(" ")
    if space_idx >= max(2, remaining // 2):
        candidate = prefix[:space_idx].strip()
        if _HAS_SPEECH.search(candidate):
            return candidate
    return prefix.strip()


def _explicit_segments(
    text: str, roster_index: dict[str, NpcEntry]
) -> tuple[str, list[tuple[dict[str, Any], str]], bool]:
    markers = list(_MARKER.finditer(text))
    if not markers:
        return text, [], False
    logical: list[tuple[dict[str, Any], str]] = []
    current = _speaker_of("narrator", "", SOURCE_MARKUP, roster_index)
    cursor = 0
    clean_parts: list[str] = []
    for marker in markers:
        chunk = text[cursor:marker.start()]
        if chunk:
            clean_parts.append(chunk)
            if chunk.strip():
                logical.append((current, chunk))
        kind = str(marker.group("kind") or "旁白").upper()
        name = str(marker.group("name") or "")
        current = _speaker_of("npc" if kind == "NPC" else "narrator", name, SOURCE_MARKUP, roster_index)
        cursor = marker.end()
    tail = text[cursor:]
    if tail:
        clean_parts.append(tail)
        if tail.strip():
            logical.append((current, tail))
    return "".join(clean_parts), logical, True


def _speech_clean(text: str) -> str:
    """清理朗读文本里的 Markdown 装饰符号，不修改用于展示/落库的 ``clean_text``。"""
    cleaned = _MD_CODE_FENCE.sub("", str(text or "")[:_MAX_SPEECH_CLEAN_CHARS])
    cleaned = _MD_HR.sub("", cleaned)
    cleaned = _MD_LINK.sub(r"\1", cleaned)
    cleaned = _MD_HEADING_OR_QUOTE.sub("", cleaned)
    cleaned = _MD_EMPHASIS.sub("", cleaned)
    return cleaned.strip()


def _match_prefix_npc(prefix: str, roster_index: dict[str, NpcEntry]) -> NpcEntry | None:
    """在引号前文末尾 24 字内查找最近出现的已知 NPC（含别名），要求同行未跨句且含说话提示词/冒号。"""
    if not roster_index:
        return None
    tail = prefix[-24:].strip()
    if not tail:
        return None
    lowered = tail.lower()
    best_pos = -1
    best_len = 0
    best_entry: NpcEntry | None = None
    for norm_name, entry in roster_index.items():
        if not norm_name:
            continue
        pos = lowered.rfind(norm_name)
        if pos > best_pos or (pos == best_pos and len(norm_name) > best_len):
            best_pos = pos
            best_len = len(norm_name)
            best_entry = entry
    if best_pos < 0 or best_entry is None:
        return None
    between = tail[best_pos + best_len:]
    # 若 NPC 名字和引号之间已经结束了一句话，或缺少冒号/说话动词（例如“看着墙上的‘禁止入内’”），不误判为 NPC 台词。
    if _SENTENCE_BREAK_CHAR.search(between):
        return None
    if not _SPEECH_CUE.search(between):
        return None
    return best_entry


def _heuristic_segments(
    text: str, roster_index: dict[str, NpcEntry]
) -> tuple[list[tuple[dict[str, Any], str]], int]:
    logical: list[tuple[dict[str, Any], str]] = []
    matched = 0
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        raw = line.strip()
        if not raw:
            continue
        match = _HEURISTIC.match(raw)
        entry = roster_index.get(normalize_speaker_name(match.group("name"))) if match else None
        if match and entry is not None:
            matched += 1
            speaker = _speaker_of("npc", entry.name, SOURCE_HEURISTIC, roster_index)
            logical.append((speaker, match.group("text").strip()))
            continue
        # 段内对白切分：如「艾德温压低声音说：“别碰那扇门。”随后后退。」
        inline_quotes = list(_INLINE_QUOTE.finditer(raw)) if roster_index else []
        if inline_quotes:
            line_parts: list[tuple[dict[str, Any], str]] = []
            cursor = 0
            line_matched = 0
            for quote in inline_quotes:
                before = raw[cursor:quote.start()]
                candidate = _match_prefix_npc(before, roster_index)
                if candidate is not None:
                    if before.strip():
                        line_parts.append((_speaker_of("narrator", "", SOURCE_NARRATOR, roster_index), before.strip()))
                    line_parts.append((_speaker_of("npc", candidate.name, SOURCE_HEURISTIC, roster_index), quote.group("text").strip()))
                    cursor = quote.end()
                    line_matched += 1
            if line_matched > 0:
                tail = raw[cursor:].strip()
                if tail:
                    line_parts.append((_speaker_of("narrator", "", SOURCE_NARRATOR, roster_index), tail))
                logical.extend(line_parts)
                matched += line_matched
                continue
        logical.append((_speaker_of("narrator", "", SOURCE_NARRATOR, roster_index), raw))
    return logical, matched


def parse_narration(
    raw_text: str,
    *,
    roster: Iterable[NpcEntry] | None = None,
    max_segment_chars: int = 60,
    max_turn_chars: int = 800,
    max_segments: int = 24,
    allow_heuristic: bool = True,
) -> ParsedNarration:
    """解析一段 AI 叙事，剥离标记并产出受配额的配音片段。"""
    source_text = str(raw_text or "")
    roster_index = _alias_index(roster or ())
    normalized_text = _close_unclosed_markers(source_text)
    explicit_text, explicit_logical, had_markup = _explicit_segments(normalized_text, roster_index)

    if had_markup:
        clean_text = explicit_text
        logical = explicit_logical
        heuristic_matched = 0
    else:
        clean_text = normalized_text
        if allow_heuristic:
            logical, heuristic_matched = _heuristic_segments(clean_text, roster_index)
        else:
            logical = []
            heuristic_matched = 0
        if not logical or heuristic_matched == 0:
            # 没有任何可用对白：整段作为旁白，保留原文换行。
            logical = [(_speaker_of("narrator", "", SOURCE_NARRATOR, roster_index), clean_text.strip())]

    segments: list[dict[str, Any]] = []
    total_chars = 0
    truncated = False
    for speaker, text in logical:
        speech = _speech_clean(text)
        if not speech:
            continue
        if len(segments) >= max_segments or total_chars >= max_turn_chars:
            truncated = True
            break
        for chunk in _chunk_text(speech, max_segment_chars):
            if len(segments) >= max_segments or total_chars >= max_turn_chars:
                truncated = True
                break
            remaining = max_turn_chars - total_chars
            if len(chunk) > remaining:
                chunk = _truncate_at_boundary(chunk, remaining)
                truncated = True
            if not chunk or not _HAS_SPEECH.search(chunk):
                if truncated:
                    break
                continue
            segments.append(
                {
                    "speaker_id": speaker["speaker_id"],
                    "display_name": speaker["display_name"],
                    "kind": speaker["kind"],
                    "text": chunk,
                    "source": speaker["source"],
                }
            )
            total_chars += len(chunk)
            if remaining <= len(chunk):
                truncated = truncated or total_chars >= max_turn_chars
                if total_chars >= max_turn_chars:
                    break

    return ParsedNarration(
        clean_text=clean_text.strip(),
        segments=segments,
        raw_segment_count=len(logical),
        had_markup=had_markup,
        truncated=truncated,
    )
