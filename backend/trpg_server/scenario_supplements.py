"""剧本导入的补充材料：把「额外上传的几份材料」转成剧本内容。

主剧本文档之外的附件（KP 的真相笔记、时间线、手绘地图照片、要发给玩家的收据图…）
不该再走一遍 AI 分模块：它们本身篇幅短、归属明确，按扩展名解析成本地文本/资产即可。

本模块只负责「一份补充材料 → 一个统一的 :class:`SupplementResult`」，以及把结果投影成

- 剧本模块（``kp`` → ``visibility: kp_only``；``player`` → ``handout`` + ``public``）；
- 剧本目录里的资产（图片原文落进 ``assets/``，与剧本包资产共用同一暂存/铺开链路）；
- 图谱补充（KP 侧地图 OCR 文本里显式写出的「地点 - 地点」连接）。

角色推断与模块投影都是纯函数，便于单测；真正落盘的路径全部复用既有约定：

- 资产暂存复用 :mod:`trpg_server.scenario_package` 的 ``package-assets`` 目录与
  ``package`` 中间结果，发布时由 ``restore_staged_assets`` 一次性铺进
  ``scenarios/scenario-<id>/assets/``；
- 文档解析复用 :func:`trpg_server.scenario_documents.parse_scenario_document`（PDF 扫描件
  在启用 OCR 时逐页识别）。

图片材料除了 OCR 还可以要一段**识图概述**（见 :mod:`trpg_server.agents.vision_provider`）：
调用方把识图回调作为 ``vision=`` 传给 :func:`prepare_supplements`，成功时描述以
``（图片内容：…）`` 写进正文（OCR 文本跟在后面），失败时只在 ``warnings`` 里记一句
原因。回调缺席（``None``）表示本次导入不启用识图，行为与引入该功能之前一致。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from trpg_server.scenario_documents import ScenarioDocumentError, parse_scenario_document
from trpg_server.scenario_package import PACKAGE_INTERMEDIATE, STAGED_ASSETS_DIR
from trpg_server.security import normalize_filename, safe_join

# 按扩展名分派的三组；不在任一组里的（视频、压缩包等）一律「未解析」而不是报错。
TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".text", ".csv", ".json"}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
# Excel 人物卡：不产出模块，而是解析成剧本的**预设角色卡**（见
# :func:`preset_character_cards`）。能否解析由规则集插件声明，核心不写死 xlsx。
CHARACTER_CARD_EXTENSIONS = {".xlsx", ".xlsm"}

SUPPLEMENT_ROLES = ("kp", "player")
ROLE_KP = "kp"
ROLE_PLAYER = "player"

# 上传上限。故意留在模块级（而不是 config）：路由与测试都读同一处，改一处即可。
MAX_SUPPLEMENT_FILES = 10
MAX_SUPPLEMENT_BYTES = 20 * 1024 * 1024
MAX_SUPPLEMENT_TOTAL_BYTES = 100 * 1024 * 1024

# 图片资产统一放进剧本目录的 ``assets/``（不新造目录）。
SUPPLEMENT_ASSET_DIR = "assets"

# 文件名里出现这些词按 KP 侧材料处理（与剧本创作 Skill 的约定一致）。
_KP_NAME_HINTS = ("KP", "DM", "GM", "主持人", "带标注", "答案", "真相", "时间线")
_LATIN_KP_RE = re.compile(r"(?<![a-z])(?:kp|dm|gm)(?![a-z])", re.IGNORECASE)
# 「地图」判定：文件名或 OCR 文本里出现这些词。
_MAP_HINTS = ("地图", "平面图", "map")

# 地图连线：``A - B`` / ``A→B`` / ``A — B`` / ``A -> B``。左右两侧不允许再含分隔符本身，
# 免得把整句正文当成两个地点。
_CONNECTION_RE = re.compile(
    r"^\s*(?P<left>[^\n→⟶\-–—<>=~|]{1,40}?)\s*"
    r"(?:→|⟶|->|=>|—|–|--|-)\s*"
    r"(?P<right>[^\n→⟶\-–—<>=~|]{1,40}?)\s*$"
)
_BULLET_RE = re.compile(r"^(?:[-*•·+]|\d{1,2}[.)、])\s+")
# 一次最多补多少条地图连线：手工地图的 OCR 噪声很大，宁少不滥。
MAX_MAP_CONNECTIONS = 20
# 单条连线两端名字的合理长度（中文地名极少超过 14 字）。
_MAX_LOCATION_NAME = 20


class SupplementError(ValueError):
    """补充材料上传不合规（数量/体积/文件名）；由路由转成 400。"""


@dataclass(frozen=True)
class SupplementUpload:
    """路由层收到的、已校验过的一份上传物。"""

    filename: str
    role: str
    raw: bytes


@dataclass
class SupplementResult:
    """一份补充材料的解析结果。

    ``kind`` 为 ``text`` / ``document`` / ``image`` / ``unsupported``；``content`` 是可直接
    写进模块正文的文本（图片类为空时由后续步骤补一句「未能识图」的说明）。

    ``vision_described`` / ``vision_failed`` 记录识图这一步的结果，导入报告据此给出
    ``images_described`` / ``images_vision_failed`` 两个计数；调用方没传识图回调时
    两者都是 ``False``（等价于「本次导入没启用识图」，不算失败）。

    ``kind == "character_card"`` 的条目是 Excel 人物卡：``card`` 里是解析好的站内
    角色卡，它**不产出模块、不进知识库、不出触发器**，只作为剧本的预设角色卡。
    """

    filename: str
    display_name: str
    role: str
    kind: str
    content: str = ""
    asset: str = ""
    payload: bytes | None = None
    warnings: list[str] = field(default_factory=list)
    ocr_missing: bool = False
    unparsed: bool = False
    connections: list[tuple[str, str]] = field(default_factory=list)
    vision_described: bool = False
    vision_failed: bool = False
    card: dict[str, Any] | None = None

    @property
    def is_kp(self) -> bool:
        return str(self.role).strip().lower() == ROLE_KP

    @property
    def is_image(self) -> bool:
        return self.kind == "image"

    @property
    def is_character_card(self) -> bool:
        return self.kind == "character_card" and isinstance(self.card, dict)

    def to_dict(self) -> dict[str, Any]:
        """落进任务中间结果的可读形态（不带原始字节）。"""
        payload: dict[str, Any] = {
            "filename": self.filename,
            "display_name": self.display_name,
            "role": self.role,
            "kind": self.kind,
            "content_chars": len(self.content or ""),
            "asset": self.asset,
            "warnings": list(self.warnings),
            "ocr_missing": self.ocr_missing,
            "unparsed": self.unparsed,
            "connections": [list(item) for item in self.connections],
            "vision_described": self.vision_described,
            "vision_failed": self.vision_failed,
        }
        if self.is_character_card:
            # 人物卡只记名字与规则集，不把整张卡塞进可读清单（真正落盘在
            # 剧本记录的 preset_characters 里）。
            payload["character_card"] = {
                "name": _text((self.card or {}).get("name")),
                "ruleset_id": _text((self.card or {}).get("rulesetId")),
            }
        return payload


def _text(value: Any) -> str:
    return str(value or "").strip()


def _clean_text(value: str) -> str:
    text = value.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def normalize_supplement_role(value: Any) -> str:
    """把表单里的一格角色收敛成 ``kp`` / ``player``；无法识别时返回空串。"""
    text = _text(value).lower()
    if text in {"kp", "kp_only", "gm", "dm", "keeper", "主持人", "守秘人"}:
        return ROLE_KP
    if text in {"player", "players", "public", "player_visible", "玩家"}:
        return ROLE_PLAYER
    return ""


def infer_supplement_role(filename: Any) -> str:
    """按文件名推断角色：含 KP/DM/GM/主持人/带标注/答案/真相/时间线 → ``kp``，其余 ``player``。

    拉丁缩写要求词边界（``gm_mail.png`` 命中，``gmail.png`` 不命中），中文提示词按子串匹配。
    """
    raw = _text(filename)
    if not raw:
        return ROLE_PLAYER
    for hint in _KP_NAME_HINTS:
        if hint.isascii():
            continue
        if hint in raw:
            return ROLE_KP
    if _LATIN_KP_RE.search(raw):
        return ROLE_KP
    return ROLE_PLAYER


def parse_supplement_roles(values: Sequence[str] | None, filenames: Sequence[str]) -> list[str]:
    """把 ``supplement_roles`` 表单值摊平成与文件一一对应的角色列表。

    支持三种写法（前端用第一种）：

    - JSON 数组：``["kp","player"]``（``File`` 列表无法用重复字段表达顺序时最可靠）；
    - 重复表单字段：``supplement_roles=kp&supplement_roles=player``；
    - 逗号分隔的单字段：``supplement_roles=kp,player``。

    合法值缺位/非法时按文件名推断，保证长度始终等于 ``filenames``。

    传进来的既可能是一个字符串（单字段写法），也可能是列表；字符串按**整体**
    处理，不能逐字符迭代——否则一个 JSON 数组会被拆成 ``[``、``"``、``k`` …
    """
    names = [str(item or "") for item in filenames]
    if isinstance(values, str):
        values = [values]
    declared: list[str] = []
    for raw in values or ():
        text = _text(raw)
        if not text:
            continue
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                declared.extend(_text(item) for item in parsed)
                continue
        # 单字段里塞多个值时按逗号/中文逗号/空白切开。
        parts = [part for part in re.split(r"[,，\s]+", text) if part]
        declared.extend(parts)
    roles: list[str] = []
    for index, name in enumerate(names):
        candidate = normalize_supplement_role(declared[index]) if index < len(declared) else ""
        roles.append(candidate or infer_supplement_role(name))
    return roles


def _safe_basename(filename: Any) -> str:
    """拒绝 ``..`` 与绝对路径，返回安全的文件名（保持原名便于提示）。"""
    raw = str(filename or "").replace("\\", "/")
    if not raw.strip():
        raise SupplementError("补充材料缺少文件名")
    if "\x00" in raw or raw.lstrip().startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise SupplementError(f"补充材料文件名不合法：{filename}")
    parts = [part for part in raw.split("/") if part]
    if not parts or any(part in {"..", "."} for part in parts):
        raise SupplementError(f"补充材料文件名不合法：{filename}")
    return parts[-1]


def collect_supplement_uploads(
    files: Iterable[Any],
    role_values: Sequence[str] | None,
    *,
    max_files: int = MAX_SUPPLEMENT_FILES,
    max_bytes: int = MAX_SUPPLEMENT_BYTES,
    max_total_bytes: int = MAX_SUPPLEMENT_TOTAL_BYTES,
) -> list[SupplementUpload]:
    """校验并读出上传的补充材料；超限/非法文件名一律抛 :class:`SupplementError`。

    这里**不静默丢弃**任何一份：用户主动上传了 11 份或一份 30MB 的视频，应当看到明确的
    400 与原因，而不是「导入完成了但少了几份材料」。
    """
    uploaded = [item for item in files if item is not None and getattr(item, "filename", "")]
    if not uploaded:
        return []
    filenames = [_safe_basename(item.filename) for item in uploaded]
    if len(filenames) > max_files:
        raise SupplementError(f"补充材料最多 {max_files} 份（收到 {len(filenames)} 份）")
    roles = parse_supplement_roles(role_values, filenames)
    result: list[SupplementUpload] = []
    total = 0
    for item, name, role in zip(uploaded, filenames, roles):
        raw = item.read()
        size = len(raw or b"")
        if size <= 0:
            raise SupplementError(f"补充材料「{name}」是空文件")
        if size > max_bytes:
            raise SupplementError(
                f"补充材料「{name}」超过 {max_bytes // 1024 // 1024} MiB 上限"
            )
        total += size
        if total > max_total_bytes:
            raise SupplementError(
                f"补充材料总大小超过 {max_total_bytes // 1024 // 1024} MiB 上限"
            )
        result.append(SupplementUpload(filename=name, role=role, raw=raw))
    return result


def _suffix(filename: str) -> str:
    return Path(str(filename or "")).suffix.casefold()


# 图片扩展名 → MIME。识图回调需要 MIME，但这里只作为「提示」传给视觉模块：
# 它仍会按文件头魔数复核，避免扩展名写错（.png 里其实是 jpeg）时把类型传错。
_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
}


def image_mime(filename: str) -> str:
    """按扩展名给出图片 MIME；未知扩展名返回空串（由视觉模块自行嗅探）。"""
    return _IMAGE_MIME_BY_SUFFIX.get(_suffix(filename), "")


def _asset_path(filename: str, index: int, used: set[str]) -> str:
    """图片在剧本目录里的相对路径：``assets/<name>``，同名时加序号前缀。"""
    base = normalize_filename(Path(str(filename or "")).name, fallback="supplement.png")
    candidate = f"{SUPPLEMENT_ASSET_DIR}/{base}"
    if candidate in used:
        candidate = f"{SUPPLEMENT_ASSET_DIR}/{index:02d}-{base}"
    while candidate in used:
        candidate = f"{SUPPLEMENT_ASSET_DIR}/{index:02d}-{int(len(used)) + 1}-{base}"
    used.add(candidate)
    return candidate


def looks_like_map(result: SupplementResult) -> bool:
    """文件名或 OCR 文本里是否出现「地图/平面图/map」（只用于给模块打标记）。"""
    haystack = f"{result.filename}\n{result.display_name}\n{result.content}".casefold()
    return any(hint in haystack for hint in _MAP_HINTS)


def is_map_supplement(result: SupplementResult) -> bool:
    """KP 侧图片是否按「地图/参考图」处理。

    判定规则（与需求一致）：``role=kp`` 的图片一律按参考图处理——KP 特意上传的照片要么
    是地图、要么是给 KP 自己看的图；两类都落成 ``kp_only`` 模块（正文 + ``assets/`` 引用），
    并尝试从 OCR 文本里抽地点连线。``looks_like_map`` 只影响模块上的标记。
    """
    return bool(result.is_image and result.is_kp)


def _map_locations(source: SupplementResult) -> bool:
    """是否值得从这份材料里抽连线：只看 KP 侧图片的 OCR 文本。"""
    return source.is_image and source.is_kp and bool(_text(source.content))


def extract_location_connections(text: str, *, limit: int = MAX_MAP_CONNECTIONS) -> list[tuple[str, str]]:
    """从 OCR 文本里抽「A - B」形态的地点连线；抽不到就返回空（绝不编造）。"""
    result: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for line in str(text or "").splitlines():
        candidate = _BULLET_RE.sub("", line.strip())
        if not candidate or "http" in candidate.casefold() or "assets/" in candidate.casefold():
            continue
        match = _CONNECTION_RE.match(candidate)
        if not match:
            continue
        left = match.group("left").strip(" \t:：,，.。")
        right = match.group("right").strip(" \t:：,，.。")
        if not left or not right or left == right:
            continue
        if len(left) > _MAX_LOCATION_NAME or len(right) > _MAX_LOCATION_NAME:
            continue
        key = (left, right)
        if key in seen:
            continue
        seen.add(key)
        result.append(key)
        if len(result) >= limit:
            break
    return result


def _apply_vision(result: SupplementResult, raw: bytes, vision: Any) -> None:
    """把一张图片交给视觉模型，成功就把描述写进正文，失败只记一条 warning。

    ``vision`` 的签名是 ``(raw, mime) -> {"ok", "text", "model", "reason"}``。这里对
    返回值一律按「不可信」处理：不是 Mapping、``ok`` 为真但正文为空、回调直接抛异常，
    都算失败——识图是锦上添花，任何一种都不能让整条导入失败。

    写进正文的格式是 ``（图片内容：<描述>）``，已有 OCR 文本时**描述在前、OCR 在后**：
    先让 KP 看到「这张图画的是什么」，再是图上的文字——线索图往往字很少，反过来读
    会误以为正文只有那几个词。
    """
    try:
        outcome = vision(raw, image_mime(result.filename))
    except Exception as exc:  # noqa: BLE001 - 识图失败不该让导入失败
        outcome = {"ok": False, "text": "", "reason": f"识图回调异常：{exc}"}
    if not isinstance(outcome, Mapping):
        outcome = {"ok": False, "text": "", "reason": "识图结果格式不合法"}
    description = _clean_text(str(outcome.get("text") or "")) if outcome.get("ok") else ""
    if description:
        described = f"（图片内容：{description}）"
        ocr = _text(result.content)
        result.content = f"{described}\n{ocr}".strip() if ocr else described
        result.vision_described = True
        return
    reason = _text(outcome.get("reason")) or "没有拿到图片描述"
    result.vision_failed = True
    result.warnings.append(f"补充材料「{result.filename}」未能识图：{reason}")


def _character_card_parser(ruleset_plugin: Any, suffix: str) -> tuple[Any, str]:
    """按规则集插件声明找 Excel 人物卡解析器；返回 ``(parser, 格式标签)``。"""
    if ruleset_plugin is None:
        return None, ""
    from trpg_server.ruleset.capabilities import character_import_format_for_suffix
    from trpg_server.ruleset.capabilities import character_import_parser

    format_info = character_import_format_for_suffix(ruleset_plugin, suffix)
    if not isinstance(format_info, Mapping):
        return None, ""
    format_id = str(format_info.get("id") or "")
    return character_import_parser(ruleset_plugin, format_id), str(format_info.get("label") or format_id)


def _read_character_card(
    result: SupplementResult,
    raw: bytes,
    name: str,
    suffix: str,
    *,
    ruleset_plugin: Any = None,
) -> None:
    """Excel 人物卡 → 预设角色卡（原地改 ``result``，永不抛异常）。

    解析失败只记一条 warning：一份填错的 xlsx 不该让整条剧本导入失败，用户按提示
    修好后重新导入即可。成功时 ``result.card`` 是可直接落进
    ``scenario.preset_characters`` 的站内角色卡。
    """
    parser, label = _character_card_parser(ruleset_plugin, suffix)
    if parser is None:
        result.kind = "unsupported"
        result.unparsed = True
        result.payload = None
        result.warnings.append(
            f"补充材料「{name}」未解析：当前规则集没有可用的 Excel 人物卡解析器"
            f"（{label or suffix}）"
        )
        return
    try:
        parsed = parser(raw, name)
    except Exception as exc:  # noqa: BLE001 - 解析失败只影响这一份材料
        result.kind = "unsupported"
        result.unparsed = True
        result.payload = None
        message = str(getattr(exc, "message", "") or exc) or "未知错误"
        result.warnings.append(f"补充材料「{name}」未能解析成人物卡：{message}")
        return
    if not isinstance(parsed, dict):
        result.kind = "unsupported"
        result.unparsed = True
        result.payload = None
        result.warnings.append(f"补充材料「{name}」未能解析成人物卡：解析器没有返回角色卡对象")
        return
    try:
        from trpg_server.character_card_io import validate_import_payload

        card = validate_import_payload(parsed)
    except Exception as exc:  # noqa: BLE001 - 校验失败按「未解析」处理并保留原因
        result.kind = "unsupported"
        result.unparsed = True
        result.payload = None
        message = str(getattr(exc, "message", "") or exc) or "未知错误"
        result.warnings.append(f"补充材料「{name}」不是可用的角色卡：{message}")
        return
    result.kind = "character_card"
    result.card = dict(card)
    result.content = ""
    result.payload = None


def preset_character_cards(results: Iterable[SupplementResult]) -> list[dict[str, Any]]:
    """把 Excel 人物卡材料收成剧本的 ``preset_characters``（带稳定 id）。

    这些卡**只**进剧本记录的 ``preset_characters``：不产出模块、不进知识库、
    不生成触发器，因此 AI KP 在任何检索路径上都看不到它们。
    """
    cards: list[dict[str, Any]] = []
    for item in results:
        if not item.is_character_card:
            continue
        card = dict(item.card or {})
        name = _text(card.get("name")) or Path(item.filename).stem or "预设角色"
        card["name"] = name[:80]
        card["id"] = f"preset_{len(cards) + 1:02d}"
        card["preset_source_filename"] = item.filename
        cards.append(card)
    return cards


def read_supplement(
    raw: bytes,
    filename: str,
    role: str,
    *,
    ocr_provider: Any = None,
    vision: Any = None,
    used_assets: set[str] | None = None,
    index: int = 0,
    ruleset_plugin: Any = None,
) -> SupplementResult:
    """按扩展名把一份补充材料解析成统一结果（永不抛异常，问题写进 ``warnings``）。

    ``vision`` 是可选的识图回调，只对图片生效：给了就为图片要一段概述写进正文
    （KP 与玩家两类图片都要，区别只在触发器），不给则行为与引入识图之前一致。

    ``ruleset_plugin`` 是本次导入目标规则集的插件：Excel 人物卡按它声明的导入格式
    解析（coc7 声明了 xlsx）。插件缺席或没声明该格式时，xlsx 保持「未解析」+ warning，
    与引入预设角色卡之前的行为一致。
    """
    name = _safe_basename(filename)
    suffix = _suffix(name)
    display_name = Path(name).stem.strip() or name
    result = SupplementResult(
        filename=name,
        display_name=display_name,
        role=normalize_supplement_role(role) or ROLE_PLAYER,
        kind="unsupported",
        payload=raw,
    )
    used = used_assets if used_assets is not None else set()

    if suffix in CHARACTER_CARD_EXTENSIONS:
        _read_character_card(result, raw, name, suffix, ruleset_plugin=ruleset_plugin)
        return result

    if suffix in TEXT_EXTENSIONS:
        result.kind = "text"
        result.content = _clean_text(raw.decode("utf-8-sig", errors="replace"))
        if not result.content:
            result.warnings.append(f"补充材料「{name}」没有可读文本")
        return result

    if suffix in DOCUMENT_EXTENSIONS:
        result.kind = "document"
        try:
            parsed = parse_scenario_document(raw, name, ocr_provider=ocr_provider)
        except ScenarioDocumentError as exc:
            message = str(exc)
            result.content = ""
            if "ocr" in message.casefold() or "scanned" in message.casefold():
                # 扫描件没识别出文字：设备/材料都在，缺的是 OCR，需要单独计数。
                result.ocr_missing = True
                result.warnings.append(f"补充材料「{name}」是扫描件，未能识图（OCR 不可用或未启用）")
            else:
                result.unparsed = True
                result.warnings.append(f"补充材料「{name}」未解析：{message}")
            result.payload = None
            return result
        result.content = _clean_text(parsed.markdown)
        result.payload = None
        if not result.content:
            result.ocr_missing = True
            result.warnings.append(f"补充材料「{name}」没有提取到文字")
        return result

    if suffix in IMAGE_EXTENSIONS:
        result.kind = "image"
        result.asset = _asset_path(name, index, used)
        ocr_text = ""
        if ocr_provider is None:
            result.ocr_missing = True
            result.warnings.append(f"补充材料「{name}」是图片，未能识图（OCR 未启用）")
        else:
            rows: Any = []
            try:
                rows = ocr_provider.extract(raw)
            except Exception as exc:  # noqa: BLE001 - OCR 引擎缺模型/依赖时不该让整条导入失败
                result.ocr_missing = True
                result.warnings.append(f"补充材料「{name}」未能识图：{exc}")
            texts = [str(row.get("text", "")).strip() for row in rows or [] if isinstance(row, Mapping)]
            ocr_text = _clean_text("\n".join(item for item in texts if item))
            if not ocr_text:
                result.ocr_missing = True
                result.warnings.append(f"补充材料「{name}」未能识图（没有识别出文字）")
        result.content = ocr_text
        # 地图连线只从 OCR 文本里抽：视觉模型的概述是自由文字，从它里面解析「A — B」
        # 等于让模型间接决定图谱结构，与「确定性建图」的约定冲突。
        if ocr_text and _map_locations(result):
            result.connections = extract_location_connections(ocr_text)
        # KP 侧与玩家侧图片都要识图：描述写进剧本是为了让 KP 知道这张图是什么，
        # 两类材料的差别只在触发器（玩家侧出触发器、KP 侧不出），不在正文。
        if vision is not None:
            _apply_vision(result, raw, vision)
        return result

    # 视频、压缩包等：不报错、不建模块，只留一条可读 warning 与占位名。
    result.kind = "unsupported"
    result.unparsed = True
    result.payload = None
    result.display_name = name
    result.warnings.append(f"补充材料「{name}」未解析（不支持的类型：{suffix or '无扩展名'}）")
    return result


def _resolve_ruleset_plugin(ruleset_id: Any = None) -> Any:
    """本次导入目标规则集的插件；解析不到时返回 ``None``（Excel 人物卡按未解析处理）。"""
    from trpg_server.ruleset import builtin_registry
    from trpg_server.ruleset import default_ruleset_id

    target = _text(ruleset_id)
    if not target:
        try:
            target = default_ruleset_id()
        except Exception:  # noqa: BLE001 - 没有可用插件时不阻断导入
            return None
    try:
        return builtin_registry().get(target)
    except Exception:  # noqa: BLE001 - 同上
        return None


def prepare_supplements(
    job_root: Path | str,
    metadata: Mapping[str, Any],
    *,
    ocr_provider: Any = None,
    vision: Any = None,
    ruleset_id: Any = None,
) -> list[SupplementResult]:
    """从导入任务目录读回补充材料并逐份解析（顺序与上传顺序一致）。

    Args:
        job_root: 导入任务目录（读 ``source/supplements/`` 下的原文）。
        metadata: 任务 metadata（其中 ``supplements`` 是落盘清单）。
        ocr_provider: 可选 OCR 提供者（``extract(raw) -> rows``）。
        vision: 可选识图回调（``(raw, mime) -> {"ok", "text", "reason", ...}``）。
            ``None``（默认）表示本次导入不启用识图，行为与引入识图之前完全一致。
        ruleset_id: 本次导入目标规则集；决定 Excel 人物卡由哪个插件解析。缺省时
            取 metadata 的 ``ruleset``／``ruleset_id``，再缺省用默认规则集。
    """
    entries = metadata.get("supplements") if isinstance(metadata, Mapping) else None
    if not isinstance(entries, list) or not entries:
        return []
    if not _text(ruleset_id) and isinstance(metadata, Mapping):
        ruleset_id = metadata.get("ruleset") or metadata.get("ruleset_id")
    ruleset_plugin = _resolve_ruleset_plugin(ruleset_id)
    source_dir = Path(job_root) / "source" / "supplements"
    used_assets: set[str] = set()
    results: list[SupplementResult] = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, Mapping):
            continue
        filename = _text(entry.get("filename")) or f"supplement-{index}"
        role = normalize_supplement_role(entry.get("role")) or infer_supplement_role(filename)
        stored_name = _text(entry.get("stored_name")) or normalize_filename(filename, fallback="supplement")
        try:
            path = safe_join(source_dir, stored_name)
            raw = path.read_bytes() if path.is_file() else b""
        except (OSError, ValueError):
            raw = b""
        if not raw:
            results.append(
                SupplementResult(
                    filename=filename,
                    display_name=Path(filename).stem or filename,
                    role=role,
                    kind="unsupported",
                    unparsed=True,
                    warnings=[f"补充材料「{filename}」未解析（上传内容已丢失）"],
                )
            )
            continue
        results.append(
            read_supplement(
                raw,
                filename,
                role,
                ocr_provider=ocr_provider,
                vision=vision,
                used_assets=used_assets,
                index=index,
                ruleset_plugin=ruleset_plugin,
            )
        )
    return results


def supplement_modules(results: Iterable[SupplementResult]) -> list[dict[str, Any]]:
    """把补充材料投影成剧本模块：``kp`` → ``kp_only``，``player`` → ``handout``/``public``。

    「未解析」的条目**不生成模块**：一份视频给不出任何正文，造一个空模块只会让审核页
    多出一张看不懂的卡片；它会出现在导入报告的 ``supplements_unparsed`` 与 warning 里。
    """
    modules: list[dict[str, Any]] = []
    for index, item in enumerate(results, 1):
        if item.unparsed or item.is_character_card:
            # 人物卡不是剧本内容：它是房间开局用的预设角色卡（见
            # :func:`preset_character_cards`），进模块就等于把数值塞给 AI。
            continue
        module = _supplement_module(item, index)
        if module is not None:
            modules.append(module)
    return modules


def _supplement_module_id(item: SupplementResult, index: int) -> str:
    """补充材料模块的 id；``supplement_triggers`` 与 :func:`_supplement_module` 必须用同一个。"""
    return f"supp_{index:02d}_{Path(item.filename).stem or 'supplement'}"


def _supplement_module(item: SupplementResult, index: int) -> dict[str, Any] | None:
    content = _text(item.content)
    if item.asset:
        label = "KP 侧参考图" if item.is_kp else "玩家用图"
        content = f"{content}\n（{label}：{item.asset}）".strip()
    if not content:
        # 既没有正文又没有任何可指代的资产：不生成空模块（normalize 也会丢掉它）。
        return None
    module_id = _supplement_module_id(item, index)
    module: dict[str, Any] = {
        "id": module_id,
        "title": item.display_name,
        "module_type": "background" if item.is_kp else "handout",
        "visibility": "kp_only" if item.is_kp else "public",
        "content": content,
        "summary": content[:120],
        "metadata": {
            "supplement": True,
            "supplement_role": item.role,
            "supplement_kind": item.kind,
            "supplement_filename": item.filename,
        },
    }
    if item.asset:
        module["metadata"]["asset"] = item.asset
    if item.is_image and item.is_kp:
        module["metadata"]["supplement_map"] = looks_like_map(item)
    return module


# 材料型触发器的条件一律 manual：素材该什么时候交给玩家由 KP 现场判断。
_SUPPLEMENT_TRIGGER_NOTE = "当玩家获得或查看这份材料时交给他们"


def supplement_triggers(results: Iterable[SupplementResult], scene_id: str = "") -> list[dict[str, Any]]:
    """玩家侧素材 → 触发器（确定性，不做任何推断）。

    触发器存在的意义就是把剧本包里带的「线索素材」交给玩家，所以这里只处理真正
    有素材的材料：``role=player``、``kind=image|document``、``asset`` 非空。

    - **KP 侧材料绝不生成触发器**：KP 的地图、真相信笔记是给他自己看的，变成触发器
      就等于把它推给玩家；
    - 图片 → ``content_mode=image``，其它（PDF/Word 等文档）→ ``file``；
    - ``audience`` 恒为 ``player``、``once=true``、``condition.kind=manual``。

    Args:
        results: :func:`prepare_supplements` 的产物（顺序与上传顺序一致）。
        scene_id: 该材料挂在哪个场景。给了就写 ``scene_id``（AI 全链路导入走这一步）；
            没给（直接导入没有场景卡）则改写 ``module_id``，调用方据此把触发器挂到
            这份材料自己的模块上。

    Returns:
        待合并进剧本包 ``triggers[]`` 的字典列表。
    """
    from trpg_server.agents.narrative.model import slugify_id

    triggers: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    scene = _text(scene_id)
    for index, item in enumerate(results, 1):
        if item.is_kp or item.unparsed:
            continue
        if item.kind not in {"image", "document"}:
            continue
        asset = _text(item.asset)
        if not asset:
            continue
        display_name = _text(item.display_name) or Path(item.filename).stem or "补充材料"
        base = f"trg_{slugify_id(display_name, prefix='material')}"
        trigger_id = base
        suffix = 2
        while trigger_id in used_ids:
            trigger_id = f"{base}_{suffix}"
            suffix += 1
        used_ids.add(trigger_id)
        trigger: dict[str, Any] = {
            "id": trigger_id,
            "display_name": display_name[:120],
            "condition": {"kind": "manual", "note": _SUPPLEMENT_TRIGGER_NOTE},
            "content_mode": "image" if item.kind == "image" else "file",
            "asset": asset,
            "audience": "player",
            "once": True,
        }
        if scene:
            trigger["scene_id"] = scene
        else:
            # 没有场景卡可挂：留模块坐标，让调用方把触发器登记在这份材料上。
            trigger["module_id"] = _supplement_module_id(item, index)
        triggers.append(trigger)
    return triggers


def build_supplement_chunks(
    modules: Sequence[Mapping[str, Any]],
    *,
    scenario_id: str,
    scenario_version: str,
) -> list[Any]:
    """把补充材料模块转成知识块（直接导入没有场景卡，但仍要让 KP 检索得到）。"""
    from trpg_server.agents.knowledge_base import KnowledgeChunk

    chunks: list[Any] = []
    for index, module in enumerate(modules, 1):
        text = _text(module.get("content"))
        if not text:
            continue
        chunks.append(
            KnowledgeChunk(
                scenario_id=str(scenario_id),
                scenario_version=str(scenario_version),
                scene_id=None,
                card_type=str(module.get("module_type") or "custom"),
                visibility=str(module.get("visibility") or "public"),
                spoiler_level=0,
                unlock_condition=None,
                text=text,
                chunk_id=f"supplement-{index:04d}",
                source_ref={"chapter": [str(module.get("title") or "")]},
                metadata={"title": str(module.get("title") or ""), "section": "补充材料"},
                keywords=[],
                is_constant=False,
                tier="background",
                trigger_chunks=False,
            )
        )
    return chunks


def _title_key(value: Any) -> str:
    return re.sub(r"[\s\u3000·・:：\-—_（）()【】\[\]「」『』\"'“”]+", "", _text(value)).casefold()


def apply_supplement_narrative(narrative: Any, results: Iterable[SupplementResult]) -> int:
    """把地图补充材料里的「地点 — 连接」并进图谱；返回新增边数。

    只在**两端都能对上已有地点节点**时才建边（按标题或 id 匹配）：OCR 文本噪声很大，
    从它凭空造地点等于编剧本。建出来的边一律 ``kp_only`` —— 它们是 KP 私有材料上的
    关系，玩家侧不该据此看到新出口。抽不到、对不上时什么也不做。
    """
    from trpg_server.agents.narrative.model import (
        VISIBILITY_KP_ONLY,
        NarrativeEdge,
    )

    nodes = list(getattr(narrative, "nodes", None) or [])
    edges = list(getattr(narrative, "edges", None) or [])
    location_ids = {node.id for node in nodes if str(getattr(node, "kind", "")) in {"location", "area", "ending"}}
    by_key: dict[str, str] = {}
    for node in nodes:
        node_id = str(getattr(node, "id", "") or "")
        if not node_id or node_id not in location_ids:
            continue
        for value in (node_id, getattr(node, "title", "")):
            key = _title_key(value)
            if key:
                by_key.setdefault(key, node_id)
    edge_keys = {(edge.from_id, edge.to_id, edge.type) for edge in edges}
    added = 0
    for item in results:
        if not item.is_kp or not item.connections:
            continue
        for left, right in item.connections:
            from_id = by_key.get(_title_key(left))
            to_id = by_key.get(_title_key(right))
            if not from_id or not to_id or from_id == to_id:
                continue
            key = (from_id, to_id, "adjacent")
            if key in edge_keys:
                continue
            edges.append(
                NarrativeEdge(
                    id="",
                    from_id=from_id,
                    to_id=to_id,
                    type="adjacent",
                    visibility=VISIBILITY_KP_ONLY,
                    source="supplement_map",
                )
            )
            edge_keys.add(key)
            added += 1
    if added:
        narrative.edges = edges
    return added


def stage_supplement_sources(job_dir: Path | str, uploads: Iterable[SupplementUpload]) -> list[dict[str, Any]]:
    """把上传的补充材料原文写进任务目录，返回进 job metadata 的清单。

    清单里保留**原始文件名**（提示与报告用它），``stored_name`` 是落盘名（已归一化，
    同名时加序号），解析阶段按它读回文件。
    """
    target_dir = Path(job_dir) / "source" / "supplements"
    entries: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, item in enumerate(uploads, 1):
        stored = normalize_filename(Path(item.filename).name, fallback=f"supplement-{index}")
        candidate = stored
        while candidate.casefold() in used:
            candidate = f"{index}-{stored}"
        used.add(candidate.casefold())
        path = safe_join(target_dir, candidate)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(item.raw)
        entries.append(
            {
                "filename": item.filename,
                "role": item.role,
                "stored_name": candidate,
                "size": len(item.raw),
            }
        )
    return entries


def force_supplement_audiences(
    triggers: Iterable[Mapping[str, Any]],
    modules: Sequence[Mapping[str, Any]],
) -> int:
    """按补充材料角色强制触发器的 ``audience``，返回被改写的条数。

    两条硬规则：

    1. 触发器挂到补充材料模块上时，``audience`` 由该材料的角色决定——玩家 handout
       产出的只能是 player，KP 材料产出的只能是 kp_only；
    2. 正文原样来自 KP 材料（可能只是被截取）的触发器一律收成 ``kp_only``：这是
       「不要把 KP 的真相写成玩家可见线索」的确定性兜底，不依赖模型自觉。

    入参是就地修改的字典列表（``extract_triggers`` 的产物），便于在 AI 阶段末尾调用。
    """
    role_by_module: dict[str, str] = {}
    kp_texts: list[str] = []
    for module in modules:
        if not isinstance(module, Mapping):
            continue
        # 角色由 ``_supplement_module`` 写在 ``metadata`` 里（模块顶层只放剧本字段），
        # 这里两种位置都认，避免上游改写形状后受众兜底静默失效。
        meta = module.get("metadata") if isinstance(module.get("metadata"), Mapping) else {}
        role = normalize_supplement_role(module.get("supplement_role") or meta.get("supplement_role"))
        if not role:
            continue
        for key in ("id", "scene_id"):
            value = _text(module.get(key))
            if value:
                role_by_module[value] = role
        if role == ROLE_KP:
            text = _text(module.get("content"))
            if text:
                kp_texts.append(text)
    changed = 0
    for trigger in triggers:
        if not isinstance(trigger, dict):
            continue
        declared = {
            _text(trigger.get("scene_id")),
            _text(trigger.get("module_id")),
        }
        roles = {role_by_module[key] for key in declared if key in role_by_module}
        wanted = ROLE_KP if ROLE_KP in roles else (ROLE_PLAYER if roles else "")
        content = _text(trigger.get("content") or trigger.get("text"))
        if content and any(content in text for text in kp_texts):
            wanted = ROLE_KP
        if not wanted:
            continue
        audience = "kp_only" if wanted == ROLE_KP else "player"
        if _text(trigger.get("audience") or trigger.get("visibility")).lower() != audience:
            trigger["audience"] = audience
            trigger.pop("visibility", None)
            changed += 1
    return changed


def stage_supplement_assets(store: Any, job_id: str, results: Iterable[SupplementResult]) -> list[str]:
    """把补充材料的图片原文暂存进任务目录，发布时由 ``restore_staged_assets`` 铺开。

    复用剧本包资产的暂存目录与 ``package`` 中间结果（同一份清单、同一条发布链路），
    只是把清单**合并**而不是覆盖，避免包导入与补充材料互相清空。
    """
    staged_root = Path(store.root) / str(job_id) / "intermediate" / STAGED_ASSETS_DIR
    written: list[str] = []
    for item in results:
        if not item.asset or not item.payload:
            continue
        target = safe_join(staged_root, item.asset)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(item.payload)
        written.append(item.asset)
    if not written:
        return written
    meta = store.load_intermediate(job_id, PACKAGE_INTERMEDIATE, None)
    existing = meta.get("assets") if isinstance(meta, dict) else None
    merged = sorted({str(name) for name in (existing or [])} | set(written))
    store.save_intermediate(job_id, PACKAGE_INTERMEDIATE, {**(meta if isinstance(meta, dict) else {}), "assets": merged})
    return written


def build_supplement_report_fields(results: Iterable[SupplementResult]) -> dict[str, int]:
    """导入报告里的补充材料计数。

    六个计数：模块（``kp_modules``）、玩家 handout、未解析、未能 OCR，以及识图这一步
    的 ``images_described``（拿到了概述）/ ``images_vision_failed``（试了但失败）。
    后两个只在本次导入启用识图时可能非零：没启用时两者都是 0，不算失败。
    """
    items = list(results)
    return {
        "kp_modules": sum(
            1 for item in items if item.is_kp and not item.unparsed and not item.is_character_card
        ),
        "player_handouts": sum(
            1 for item in items if not item.is_kp and not item.unparsed and not item.is_character_card
        ),
        "supplements_unparsed": sum(1 for item in items if item.unparsed),
        "supplements_ocr_missing": sum(1 for item in items if item.ocr_missing),
        "images_described": sum(1 for item in items if item.vision_described),
        "images_vision_failed": sum(1 for item in items if item.vision_failed),
        # Excel 人物卡单独计数：它们不进模块/知识库，只变成剧本预设角色卡。
        "preset_characters": sum(1 for item in items if item.is_character_card),
    }


def supplement_vision_warnings(results: Iterable[SupplementResult]) -> list[str]:
    """识图失败时的一条聚合 warning（每份材料的具体原因由 :func:`supplement_warnings` 给）。

    有图片识图失败时，导入报告要让用户一眼看到「这次有几张图没看懂」，而不是在十几条
    材料 warning 里自己数。全部成功时返回空列表。
    """
    failed = [item for item in results if item.vision_failed]
    if not failed:
        return []
    names = "、".join(item.display_name or item.filename for item in failed[:5])
    more = f" 等 {len(failed)} 张" if len(failed) > 5 else ""
    return [
        f"有 {len(failed)} 张图片未能识图（{names}{more}），已按原样导入；KP 需自行查看图片内容。"
    ]


def supplement_warnings(results: Iterable[SupplementResult]) -> list[str]:
    """按上传顺序汇总每份材料的 warning（去重、保持稳定顺序）。"""
    messages: list[str] = []
    for item in results:
        for message in item.warnings:
            text = _text(message)
            if text and text not in messages:
                messages.append(text)
    return messages


__all__ = [
    "CHARACTER_CARD_EXTENSIONS",
    "DOCUMENT_EXTENSIONS",
    "IMAGE_EXTENSIONS",
    "MAX_SUPPLEMENT_BYTES",
    "MAX_SUPPLEMENT_FILES",
    "MAX_SUPPLEMENT_TOTAL_BYTES",
    "ROLE_KP",
    "ROLE_PLAYER",
    "SUPPLEMENT_ASSET_DIR",
    "SUPPLEMENT_ROLES",
    "TEXT_EXTENSIONS",
    "SupplementError",
    "SupplementResult",
    "SupplementUpload",
    "apply_supplement_narrative",
    "build_supplement_chunks",
    "build_supplement_report_fields",
    "collect_supplement_uploads",
    "extract_location_connections",
    "force_supplement_audiences",
    "image_mime",
    "infer_supplement_role",
    "is_map_supplement",
    "looks_like_map",
    "normalize_supplement_role",
    "parse_supplement_roles",
    "prepare_supplements",
    "preset_character_cards",
    "read_supplement",
    "stage_supplement_assets",
    "stage_supplement_sources",
    "supplement_modules",
    "supplement_triggers",
    "supplement_vision_warnings",
    "supplement_warnings",
]