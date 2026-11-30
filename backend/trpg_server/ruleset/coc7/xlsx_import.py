"""CoC7 Excel（.xlsx）人物卡解析器。

零第三方依赖：只用 ``zipfile`` + ``xml.etree`` 读 SpreadsheetML。目标格式是
中文 CoC7 人物卡模板（「跑团工具/角色卡」一系），特征是**按单元格坐标排版、
没有表头行**：数据位置写死在模板里，所以本模块把坐标做成常量表，每张常量
都注明了对应的模板标签，方便对照 xlsx 人工核对。

模板结构（样例：调查局探员 / 古董商 / 海洋生物学家 / 艺术家）：

- 工作簿有 13 个 sheet，**第一个 sheet（rId1）是主卡**，其余是简化卡、
  职业列表、武器列表、附裱等；本模块只读主卡。
- 基础信息在第 2–8 行；属性两行一组（值 / 半值在上一行，1/5 值在下一行）；
  生命 / 理智 / 魔法在第 10–12 行。
- 技能表在第 16–49 行，且**左右各一列组**（左 F–V、右 AB–AR），两组合计
  才是完整技能表。
- 武器表第 53–56 行；资产第 61–62 行；背景第 60–77 行（标签在 W 列，值在
  同行右侧，唯独「背景故事」的值是本块底部的大文本框 W77）。
- 随身物品第 79–94 行（F 列）。

解析失败（不是 xlsx / 不是这套模板 / 关键区域认不出来）一律抛
:class:`XlsxCardError`，绝不返回半张卡。
"""

from __future__ import annotations

import logging
import re
import zipfile
from io import BytesIO
from typing import Any, Mapping
from xml.etree import ElementTree as ET

logger = logging.getLogger(__name__)

# xlsx 单文件上限：与角色卡导入请求体上限（16MB）同量级，防压缩炸弹。
MAX_XLSX_BYTES = 32 * 1024 * 1024
# 共享字符串表上限：正常人物卡约 2 万条，这里留一个防爆上限。
MAX_SHARED_STRINGS = 200_000

_SML_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DOC_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

# 主卡固定的 sheet 关系 id（工作簿第一张表）；找不到时退化为 sheet1.xml。
MAIN_SHEET_RID = "rId1"
MAIN_SHEET_FALLBACK = "xl/worksheets/sheet1.xml"

# ---------------------------------------------------------------- 坐标常量表
#
# 每一项都标注了模板里对应的人工可读标签，改模板时对着标签找坐标。

# 基础信息：左侧 B 列为标签，值在右侧（姓名/玩家/职业/年龄/住地同理）。
BASIC_INFO_CELLS: dict[str, str] = {
    "name": "E3",  # B3「姓名」
    "player_name": "E4",  # B4「玩家」
    "occupation": "E5",  # B5「职业」
    "age": "E6",  # B6「年龄」
    "residence": "E7",  # B7「住地」
    "birthplace": "M7",  # J7「故乡」
    "era": "M4",  # J4「时代」（样例为 1920s）
    "gender": "M6",  # J6「性别」
}
# 现时间：E8「公元」/ G8 年 / J8 月 / L8 日 / N8 时刻；时代为空时用年份推。
NOW_TIME_CELLS: dict[str, str] = {
    "calendar": "E8",  # B8「现时间」→ E8
    "year": "G8",
    "month": "J8",
    "day": "L8",
    "clock": "N8",
}

# 属性：标签 → 值 / 半值（同行右侧）/ 1/5 值（下一行的同一列）。
# 三组属性块分别是第 3、5、7 行；「1/5 值」固定在值列的第 +1 行。
ATTRIBUTE_CELLS: tuple[tuple[str, str, str, str, str], ...] = (
    # (站内键, 模板标签, 值, 半值, 1/5 值)
    ("STR", "力量STR", "U3", "W3", "W4"),
    ("DEX", "敏捷DEX", "AA3", "AC3", "AC4"),
    ("POW", "意志POW", "AG3", "AI3", "AI4"),
    ("CON", "体质CON", "U5", "W5", "W6"),
    ("APP", "外貌APP", "AA5", "AC5", "AC6"),
    ("EDU", "教育知识", "AG5", "AI5", "AI6"),
    ("SIZ", "体型SIZ", "U7", "W7", "W8"),
    ("INT", "智力灵感", "AA7", "AC7", "AC8"),
    ("LUC", "幸运Luck", "AG7", "AI7", "AI8"),
)
# 属性标签单元格（用于识别「这确实是 CoC7 主卡」）。
ATTRIBUTE_LABEL_CELLS: tuple[str, ...] = ("S3", "Y3", "AE3")

# 生命 / 理智 / 魔法 / 战斗派生值。
VITAL_CELLS: dict[str, str] = {
    "hp_current": "E10",  # B10「生命值 Hit Points」
    "hp_max": "G10",
    "san_value": "N10",  # K10「理智 Sanity」→ 基础理智
    "san_max": "P10",  # 理智上限（100 - 克苏鲁神话）
    "san_remaining": "R12",  # P12「剩余：」→ 扣掉今日损失后的当前值
    "san_today_loss": "N12",  # K12「今日损失」
    "mp_current": "W10",  # T10「魔法 Magic Points」
    "mp_max": "Y10",
    "major_wound": "D12",  # B12「重伤值」
    "mov": "AF10",  # AC10「移动力 MOV」
    "damage_bonus": "AP52",  # AM52「伤害加值 Damage Bonus」
    "build": "AP55",  # AM55「体格 Build」
    "quick_dodge": "AP57",  # AM57「闪避 Dodge」（技能表之外的单行速查）
}

# 技能表：第 16–49 行（到「母语」那行为止），列名见 ROW 15 的表头。
SKILL_ROW_START = 16
SKILL_ROW_END = 49


class _SkillColumns:
    """技能表一列组的列坐标（模板左右两组各一份）。"""

    __slots__ = ("name", "specialty", "base", "growth", "occupation", "interest", "value", "duty", "check_box")

    def __init__(
        self,
        *,
        name: str,
        specialty: str,
        base: str,
        growth: str,
        occupation: str,
        interest: str,
        value: str,
        duty: str,
        check_box: str,
    ) -> None:
        self.name = name
        self.specialty = specialty
        self.base = base
        self.growth = growth
        self.occupation = occupation
        self.interest = interest
        self.value = value
        self.duty = duty
        self.check_box = check_box


# 左组：F=技能名，H=子类（「格斗：」+「斗殴」），J=初始，L=成长，N=职业，
# P=兴趣，R=成功率（普通，已含初始+职业+兴趣），D=本职标记，B=成功标勾选框。
SKILL_COLUMNS: tuple[_SkillColumns, ...] = (
    _SkillColumns(
        name="F", specialty="H", base="J", growth="L", occupation="N", interest="P", value="R", duty="D", check_box="B"
    ),
    # 右组：AB=技能名，AD=子类，AF=初始，AH=成长，AJ=职业，AL=兴趣，AN=成功率。
    _SkillColumns(
        name="AB", specialty="AD", base="AF", growth="AH", occupation="AJ", interest="AL", value="AN", duty="Z", check_box="X"
    ),
)

# 武器表：第 53 行起（样例只有一行「无」），列同 ROW 52 的表头。
WEAPON_ROW_START = 53
WEAPON_ROW_END = 56
WEAPON_CELLS: dict[str, str] = {
    "name": "B",  # B52「武器名称」
    "kind": "G",  # G52「类型」
    "skill": "M",  # M52「使用技能」
    "value": "Q",  # Q52「成功率」
    "damage": "W",  # W52「伤害」
    "range": "AA",  # AA52「基础射程」
    "impale": "AC",  # AC52「贯穿」
    "attacks": "AE",  # AE52「次数」
    "ammo": "AG",  # AG52「装弹量」
    "malfunction": "AJ",  # AJ52「故障值」
}
# 模板里表示「空槽位」的写法。
EMPTY_MARKERS = frozenset({"", "无", "——", "-", "—", "×", "／", "/"})

# 资产：第 61 行标签 / 第 62 行值。信用评级的值是「30%/15%/6%」这种三段式，
# 取第一段作为站内信用评级（与技能表「信用评级」成功率同值）。
ASSET_CELLS: dict[str, str] = {
    "credit_rating": "B62",  # B61「信用评级」
    "spending_level": "I62",  # I61「消费水平」
    "cash": "O62",  # O61「当前现金($)」
    "cash_unit": "S62",  # S61「单位」
    "other_assets": "L62",  # L61「其他资产」
    "living_standard": "F62",  # F61「生活水平」
    "living_note": "B63",  # 信用评级下方的生活水平说明
}

# 背景：标签在 W 列，值在同行右侧的 AA 列（模板 2 行一组）。唯一的例外是
# 「背景故事」：标签 W60 只起分区标题作用，正文写在本块底部的大文本框 W77。
BACKGROUND_FIELDS: tuple[tuple[str, str, int, str], ...] = (
    # (站内背景键, sheet 标签, 标签所在行, 值单元格)
    ("story", "背景故事", 60, "W77"),
    ("appearance", "形象描述", 61, "AA61"),
    ("ideology", "思想与信念", 63, "AA63"),
    ("significantPeople", "重要之人", 65, "AA65"),
    ("meaningfulLocations", "意义非凡之地", 67, "AA67"),
    ("treasuredPossessions", "宝贵之物", 69, "AA69"),
    ("traits", "特质", 71, "AA71"),
    ("injuriesScars", "伤口和疤痕", 73, "AA73"),
    ("phobiasManias", "恐惧症和躁狂症", 75, "AA75"),
)
BACKGROUND_LABEL_COLUMN = "W"

# 随身物品：第 79–94 行，F 列（F78「物品名称」表头）。
ITEM_ROW_START = 79
ITEM_ROW_END = 94
ITEM_NAME_COLUMN = "F"

# 模板里的技能名 → 站内技能目录标签。只收「同义但字面不同」的写法：
# - 「侦查」→ 站内目录的「侦察」（与 ``checks.CHECK_NAME_ALIASES`` 同口径）；
# - 「自定义技能」→ 站内目录的「自定义」。
# 注意「驾驶」不在别名里：模板的「驾驶：船」对应站内 pilot，其基础标签就是「驾驶」，
# 改名反而会把它错配到「汽车驾驶」。
SKILL_NAME_ALIASES: dict[str, str] = {
    "侦查": "侦察",
    "自定义技能": "自定义",
}

# 模板里纯占位、进卡只会是噪音的技能槽（用户没填也没有数值时整个跳过）。
# 「自定义技能」是模板给玩家手填的槽位，名字本身就是占位符。
IGNORED_SKILL_NAMES = frozenset({"自定义技能"})

# 技能名里的占位符（「技艺①」「外语②」「科学③」）；没有填子类时整行跳过。
_PLACEHOLDER_RE = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]")
# 模板用「Ω」标注「本时代尚未普及」的技能，站内没有这个概念。
_MARKER_CHARS = ("Ω", "Ω")
_SPACE_RE = re.compile(r"\s+")
_INT_RE = re.compile(r"-?\d+")


class XlsxCardError(ValueError):
    """xlsx 人物卡解析失败；``code`` 供路由层转成稳定错误码。"""

    def __init__(self, message: str, code: str = "invalid_xlsx_card") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ------------------------------------------------------------------- 读取层


def _clean(value: Any) -> str:
    """用于匹配的规范化：去空白、去「Ω」时代标记。"""
    text = _SPACE_RE.sub("", str(value or ""))
    for marker in _MARKER_CHARS:
        text = text.replace(marker, "")
    return text.strip()


def _text(value: Any) -> str:
    """单元格文本 → 去首尾空白、把模板里的软换行压成真换行。"""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return text


def _as_int(value: Any, fallback: int = 0) -> int:
    text = _text(value)
    if not text:
        return fallback
    match = _INT_RE.search(text)
    if not match:
        return fallback
    try:
        return int(match.group(0))
    except ValueError:
        return fallback


def _column_index(column: str) -> int:
    """A→1, AA→27：列号（1 起）。"""
    total = 0
    for char in str(column).upper():
        if not "A" <= char <= "Z":
            raise XlsxCardError(f"非法的列引用：{column}")
        total = total * 26 + (ord(char) - 64)
    return total


def _split_ref(ref: str) -> tuple[str, str]:
    """「AA12」→ ("AA", "12")。"""
    match = re.match(r"^([A-Za-z]+)(\d+)$", str(ref or "").strip())
    if not match:
        raise XlsxCardError(f"非法的单元格坐标：{ref}")
    return match.group(1).upper(), match.group(2)


def _open_zip(raw: bytes) -> zipfile.ZipFile:
    if not raw:
        raise XlsxCardError("xlsx 内容为空。", "empty_xlsx_card")
    if len(raw) > MAX_XLSX_BYTES:
        raise XlsxCardError("xlsx 文件超过解析上限。", "xlsx_card_too_large")
    try:
        return zipfile.ZipFile(BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise XlsxCardError(f"文件不是有效的 xlsx（ZIP 解析失败：{exc}）。") from exc


def _read_member(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        return archive.read(name)
    except KeyError as exc:
        raise XlsxCardError(f"xlsx 缺少必需部件：{name}") from exc
    except (OSError, zipfile.BadZipFile) as exc:
        raise XlsxCardError(f"xlsx 部件无法读取：{name}（{exc}）") from exc


def _parse_xml(raw: bytes, name: str) -> ET.Element:
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise XlsxCardError(f"xlsx 部件不是有效的 XML：{name}（{exc}）") from exc


def _normalize_target(target: str) -> str:
    """把 rels 里的 Target 规范化成压缩包内路径。"""
    path = str(target or "").replace("\\", "/").strip()
    if not path:
        return ""
    if path.startswith("/"):
        return path.lstrip("/")
    if path.startswith("xl/"):
        return path
    return f"xl/{path}"


def _workbook_sheet_paths(archive: zipfile.ZipFile) -> dict[str, str]:
    """rId → worksheet 路径（读 workbook.xml + 它的 rels）。"""
    workbook = _parse_xml(_read_member(archive, "xl/workbook.xml"), "xl/workbook.xml")
    rels_name = "xl/_rels/workbook.xml.rels"
    rels: dict[str, str] = {}
    try:
        rel_root = _parse_xml(_read_member(archive, rels_name), rels_name)
    except XlsxCardError:
        rel_root = None
    if rel_root is not None:
        for rel in rel_root.findall(f"{_PKG_REL_NS}Relationship"):
            rel_id = str(rel.get("Id") or "")
            if rel_id:
                rels[rel_id] = _normalize_target(str(rel.get("Target") or ""))
    paths: dict[str, str] = {}
    for sheet in workbook.iter(f"{_SML_NS}sheet"):
        rel_id = str(sheet.get(f"{_DOC_REL_NS}id") or "")
        target = rels.get(rel_id)
        if rel_id and target:
            paths[rel_id] = target
    return paths


def _main_sheet_path(archive: zipfile.ZipFile) -> str:
    names = set(archive.namelist())
    try:
        paths = _workbook_sheet_paths(archive)
    except XlsxCardError:
        paths = {}
    for candidate in (paths.get(MAIN_SHEET_RID), MAIN_SHEET_FALLBACK):
        if candidate and candidate in names:
            return candidate
    # 退一步：取压缩包里第一个 worksheet（工作簿顺序不可用时）。
    worksheets = sorted(name for name in names if name.startswith("xl/worksheets/sheet"))
    if worksheets:
        return worksheets[0]
    raise XlsxCardError("xlsx 里找不到工作表。")


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in set(archive.namelist()):
        return []
    root = _parse_xml(_read_member(archive, "xl/sharedStrings.xml"), "xl/sharedStrings.xml")
    values: list[str] = []
    for item in root.findall(f"{_SML_NS}si"):
        if len(values) >= MAX_SHARED_STRINGS:
            logger.warning("coc7_xlsx_shared_strings_truncated limit=%s", MAX_SHARED_STRINGS)
            break
        # 富文本会被拆成多个 <r><t>，按顺序拼回；注音（rPh）不参与拼装。
        parts: list[str] = []
        for child in item:
            if child.tag == f"{_SML_NS}t":
                parts.append(child.text or "")
            elif child.tag == f"{_SML_NS}r":
                for text in child.iter(f"{_SML_NS}t"):
                    parts.append(text.text or "")
        values.append("".join(parts))
    return values


def _sheet_cells(archive: zipfile.ZipFile, sheet_path: str) -> dict[str, str]:
    """工作表 → {坐标: 文本}。只保留有缓存值的单元格。"""
    shared = _shared_strings(archive)
    root = _parse_xml(_read_member(archive, sheet_path), sheet_path)
    cells: dict[str, str] = {}
    for cell in root.iter(f"{_SML_NS}c"):
        ref = str(cell.get("r") or "").strip().upper()
        if not ref:
            continue
        cell_type = str(cell.get("t") or "")
        value_node = cell.find(f"{_SML_NS}v")
        inline_node = cell.find(f"{_SML_NS}is")
        raw_value: str | None = None
        if cell_type == "inlineStr" and inline_node is not None:
            raw_value = "".join(node.text or "" for node in inline_node.iter(f"{_SML_NS}t"))
        elif value_node is not None and value_node.text is not None:
            raw_value = value_node.text
            if cell_type == "s":
                try:
                    raw_value = shared[int(raw_value)]
                except (ValueError, IndexError):
                    raw_value = ""
        if raw_value is None:
            continue
        cells[ref] = _text(raw_value)
    return cells


class _Sheet:
    """单元格读取小包装：坐标 or (行, 列) 两种取法。"""

    def __init__(self, cells: Mapping[str, str]) -> None:
        self._cells = dict(cells)

    def at(self, ref: str) -> str:
        return self._cells.get(str(ref).upper(), "")

    def row(self, line: int, column: str) -> str:
        return self.at(f"{str(column).upper()}{int(line)}")

    def int_at(self, ref: str, fallback: int = 0) -> int:
        return _as_int(self.at(ref), fallback)

    def has_any(self, refs: tuple[str, ...] | list[str]) -> bool:
        return any(self.at(ref) for ref in refs)


# --------------------------------------------------------------- 技能名归一


class _SkillCatalog:
    """站内技能目录的查表包装：标签 → 技能键 / 专精键。"""

    def __init__(self, catalog: Mapping[str, Any] | None) -> None:
        data = catalog if isinstance(catalog, Mapping) else {}
        skills = data.get("skills") if isinstance(data.get("skills"), list) else []
        locales = data.get("locales") if isinstance(data.get("locales"), Mapping) else {}
        locale = str(data.get("defaultLocale") or "zh-CN")
        labels = locales.get(locale) if isinstance(locales.get(locale), Mapping) else {}
        self.label_by_key: dict[str, str] = {}
        self.category_by_key: dict[str, str] = {}
        self.base_by_key: dict[str, int] = {}
        self.key_by_name: dict[str, str] = {}
        self.specialty_by_key: dict[str, dict[str, str]] = {}
        self.specialty_owner: dict[str, str] = {}
        for item in skills:
            if not isinstance(item, Mapping):
                continue
            key = str(item.get("key") or "").strip()
            if not key:
                continue
            label = str(labels.get(str(item.get("labelKey") or "")) or key)
            self.label_by_key[key] = label
            self.category_by_key[key] = str(item.get("category") or "其他")
            try:
                self.base_by_key[key] = int(item.get("base") or 0)
            except (TypeError, ValueError):
                self.base_by_key[key] = 0
            self.key_by_name.setdefault(_clean(key), key)
            self.key_by_name.setdefault(_clean(label), key)
            specialties = item.get("specialties") if isinstance(item.get("specialties"), list) else []
            table: dict[str, str] = {}
            for specialty in specialties:
                if not isinstance(specialty, Mapping):
                    continue
                specialty_key = str(specialty.get("key") or "").strip()
                if not specialty_key:
                    continue
                specialty_label = str(labels.get(str(specialty.get("labelKey") or "")) or specialty_key)
                table[_clean(specialty_key)] = specialty_key
                table[_clean(specialty_label)] = specialty_key
                self.specialty_owner.setdefault(_clean(specialty_label), key)
            if table:
                self.specialty_by_key[key] = table

    def key_for(self, name: str) -> str:
        return self.key_by_name.get(_clean(name), "")

    def label_for(self, key: str) -> str:
        return self.label_by_key.get(key, "")

    def specialty_for(self, skill_key: str, name: str) -> str:
        table = self.specialty_by_key.get(skill_key) or {}
        found = table.get(_clean(name))
        if found:
            return found
        return ""

    def category_for(self, key: str) -> str:
        return self.category_by_key.get(key, "其他")


def _load_skill_catalog() -> _SkillCatalog:
    try:
        from trpg_server.ruleset.coc7.catalogs import Coc7Catalogs

        catalog = Coc7Catalogs().skills()
    except Exception:  # noqa: BLE001 - 目录缺失不阻断导入，退化为「全部保留原名 + 告警」
        logger.warning("coc7_xlsx_skill_catalog_unavailable", exc_info=True)
        catalog = {}
    return _SkillCatalog(catalog)


# ----------------------------------------------------------------- 各区块解析


def _read_basic_info(sheet: _Sheet) -> dict[str, str]:
    return {key: sheet.at(ref) for key, ref in BASIC_INFO_CELLS.items()}


def _read_now_time(sheet: _Sheet) -> dict[str, str]:
    return {key: sheet.at(ref) for key, ref in NOW_TIME_CELLS.items()}


def _read_attributes(sheet: _Sheet) -> dict[str, int]:
    attributes: dict[str, int] = {}
    for key, _label, value_cell, _half, _fifth in ATTRIBUTE_CELLS:
        raw = sheet.at(value_cell)
        # 属性为空时（如模板里的「幸运 Luck」）保持 0：宁可明确为 0，
        # 也不替用户凭空生成一个 3d6×5 的假值。
        attributes[key] = _as_int(raw, 0)
        if not raw:
            logger.info("coc7_xlsx_attribute_empty key=%s cell=%s", key, value_cell)
    return attributes


def _read_vitals(sheet: _Sheet) -> dict[str, int]:
    return {key: _as_int(sheet.at(ref), 0) for key, ref in VITAL_CELLS.items()}


def _parse_credit_rating(raw: str) -> int:
    """「30%/15%/6%」→ 30；纯数字照抄。"""
    text = _text(raw)
    if not text:
        return 0
    match = _INT_RE.search(text)
    return int(match.group(0)) if match else 0


def _read_assets(sheet: _Sheet) -> tuple[dict[str, Any], int]:
    credit_text = sheet.at(ASSET_CELLS["credit_rating"])
    credit_rating = _parse_credit_rating(credit_text)
    cash = _as_int(sheet.at(ASSET_CELLS["cash"]), 0)
    spending = _as_int(sheet.at(ASSET_CELLS["spending_level"]), 0)
    other_assets = sheet.at(ASSET_CELLS["other_assets"])
    unit = sheet.at(ASSET_CELLS["cash_unit"])
    living_standard = sheet.at(ASSET_CELLS["living_standard"])
    notes: list[str] = []
    if credit_text:
        notes.append(f"信用评级：{credit_text}")
    if other_assets:
        notes.append(f"其他资产：{other_assets}{(' ' + unit) if unit else ''}")
    if living_standard:
        notes.append(f"生活水平：{living_standard}")
    assets = {
        "cash": max(0, cash),
        "spendingLevel": max(0, spending),
        "assetsText": "；".join(notes),
    }
    return assets, max(0, min(99, credit_rating))


def _read_background(sheet: _Sheet) -> dict[str, str]:
    """按标签定位背景各段；标签被挪行时按文本重新找行（模板容错）。"""
    label_rows: dict[str, int] = {}
    for line in range(56, 82):
        label = _clean(sheet.row(line, BACKGROUND_LABEL_COLUMN))
        if label and label not in label_rows:
            label_rows[label] = line
    background: dict[str, str] = {}
    for key, label, default_line, value_cell in BACKGROUND_FIELDS:
        line = label_rows.get(_clean(label), default_line)
        if line == default_line:
            cell = value_cell
        elif key == "story":
            # 「背景故事」是大文本框：标签挪行时，值固定落在本块底部一行。
            _column, value_line = _split_ref(value_cell)
            cell = f"{BACKGROUND_LABEL_COLUMN}{value_line}"
        else:
            cell = f"{value_cell[: len(value_cell) - len(str(default_line))]}{line}"
        background[key] = sheet.at(cell)
        if not _clean(sheet.at(f"{BACKGROUND_LABEL_COLUMN}{line}")) and line != default_line:
            logger.warning("coc7_xlsx_background_label_missing key=%s label=%s", key, label)
    for key in ("arcaneTomes", "spells", "encounters"):
        background.setdefault(key, "")
    return background


def _skill_display_name(base_name: str, specialty: str) -> str:
    return f"{base_name}：{specialty}" if specialty else base_name


def _skill_sheet_name(raw_name: str, specialty: str) -> tuple[str, str, bool]:
    """把模板里的一格技能名拆成 (基础名, 子类, 是否占位行)。

    - 「格斗：」+「斗殴」→ ("格斗", "斗殴", False)
    - 「技艺②」+「绘画」→ ("技艺", "绘画", True)
    - 「格斗①」+ 空     → ("格斗", "", True)  ← 模板固有空白，调用方跳过
    """
    name = _text(raw_name).rstrip(":：").strip()
    sub = _text(specialty)
    if _PLACEHOLDER_RE.search(name):
        base = _PLACEHOLDER_RE.sub("", name).strip()
        return base, sub, True
    return name, sub, False


def _read_skills(sheet: _Sheet, catalog: _SkillCatalog) -> tuple[list[dict[str, Any]], list[str]]:
    skills: list[dict[str, Any]] = []
    warnings: list[str] = []
    occurrences: dict[str, int] = {}
    for line in range(SKILL_ROW_START, SKILL_ROW_END + 1):
        for columns in SKILL_COLUMNS:
            raw_name = sheet.row(line, columns.name)
            if not raw_name:
                continue
            specialty = sheet.row(line, columns.specialty)
            base_name, sub_name, is_placeholder = _skill_sheet_name(raw_name, specialty)
            if not base_name or base_name in IGNORED_SKILL_NAMES:
                continue
            value_raw = sheet.row(line, columns.value)
            base_raw = sheet.row(line, columns.base)
            if not value_raw and not base_raw:
                # 空行 / 只有占位名的模板行（如未填的「格斗①」）。
                if not is_placeholder:
                    warnings.append(f"{columns.name}{line} 技能「{base_name}」没有数值，已跳过")
                continue
            if is_placeholder and not sub_name:
                # 占位行没填子类：模板固有空白，静默跳过。
                continue
            lookup = SKILL_NAME_ALIASES.get(_clean(base_name), base_name)
            catalog_key = catalog.key_for(lookup)
            base_value = _as_int(base_raw, 0)
            value_value = _as_int(value_raw, 0)
            if not catalog_key and base_value <= 0 and value_value <= 0:
                # 模板自带的空槽（如「学识：」「自定义技能」0/0）：进卡只会是噪音。
                continue
            display = base_name
            specialty_key = ""
            if catalog_key:
                display = catalog.label_for(catalog_key) or base_name
                specialty_key = catalog.specialty_for(catalog_key, sub_name) if sub_name else ""
                if not specialty_key and sub_name:
                    # 子类不在目录里（如「外语②：意大利语」「技艺①：艺术史」）：
                    # 保留成「基础名：子类」，信息不丢，但不写 specialtyKey。
                    display = _skill_display_name(display, sub_name)
                skill_key = catalog_key
            else:
                display = _skill_display_name(base_name, sub_name)
                skill_key = _slug(display)
                warnings.append(f"技能「{display}」不在站点技能目录中，按自定义技能保留（key={skill_key}）")
            duty = _clean(sheet.row(line, columns.duty))
            occupation = duty.startswith("★") or duty in {"*", "√", "✓"}
            occurrence = occurrences.get(skill_key, 0)
            occurrences[skill_key] = occurrence + 1
            skill: dict[str, Any] = {
                "id": skill_key if occurrence == 0 else f"{skill_key}__{occurrence + 1}",
                "skillKey": skill_key,
                "name": display,
                "base": base_value,
                "value": value_value,
                "category": catalog.category_for(catalog_key) if catalog_key else "其他",
                "checked": occupation,
                "occupation": occupation,
                "isProfessional": occupation,
                "occupationPoints": _as_int(sheet.row(line, columns.occupation), 0),
                "interestPoints": _as_int(sheet.row(line, columns.interest), 0),
                "growthPoints": _as_int(sheet.row(line, columns.growth), 0),
            }
            if specialty_key:
                skill["specialtyKey"] = specialty_key
            skills.append(skill)
    return skills, warnings


def _read_weapons(sheet: _Sheet) -> list[dict[str, Any]]:
    weapons: list[dict[str, Any]] = []
    for line in range(WEAPON_ROW_START, WEAPON_ROW_END + 1):
        name = _text(sheet.row(line, WEAPON_CELLS["name"]))
        if name in EMPTY_MARKERS:
            continue
        kind = _text(sheet.row(line, WEAPON_CELLS["kind"]))
        impale_raw = _clean(sheet.row(line, WEAPON_CELLS["impale"]))
        weapon: dict[str, Any] = {
            "name": name,
            "skill": _text(sheet.row(line, WEAPON_CELLS["skill"])),
            "damage": _text(sheet.row(line, WEAPON_CELLS["damage"])),
            "range": _text(sheet.row(line, WEAPON_CELLS["range"])),
            "attacks": _text(sheet.row(line, WEAPON_CELLS["attacks"])),
            "ammo": _text(sheet.row(line, WEAPON_CELLS["ammo"])),
            "malfunction": _text(sheet.row(line, WEAPON_CELLS["malfunction"])),
            "weight": "",
            "note": f"类型：{kind}" if kind else "",
            "impale": impale_raw in {"是", "√", "✓", "Y", "yes", "TRUE"},
        }
        weapons.append(weapon)
    return weapons


def _read_equipment(sheet: _Sheet) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in range(ITEM_ROW_START, ITEM_ROW_END + 1):
        name = _text(sheet.row(line, ITEM_NAME_COLUMN))
        if not name or name in EMPTY_MARKERS:
            continue
        items.append({"name": name, "quantity": 1, "weight": 0, "notes": ""})
    return items


def _slug(value: str) -> str:
    slug = re.sub(r"\s+", "-", str(value or "").strip().lower())
    slug = re.sub(r"[^a-z0-9\-\u4e00-\u9fff]", "", slug)
    return slug or "skill"


def _filename_stem(filename: str) -> str:
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    for suffix in (".xlsx", ".xlsm", ".xls", ".XLSX", ".XLSM", ".XLS"):
        if name.lower().endswith(suffix.lower()):
            return name[: -len(suffix)].strip()
    return name.rsplit(".", 1)[0].strip() if "." in name else name


def _detect_era(era_text: str, year: str) -> str:
    era = _text(era_text)
    if era:
        return era
    year_value = _as_int(year, 0)
    if year_value:
        decade = (year_value // 10) * 10
        return f"{decade}s"
    return "1920s"


def _assert_is_coc7_card(sheet: _Sheet, cells: Mapping[str, str]) -> None:
    """确认这是 CoC7 人物卡主卡；不是就抛错，不产出半张卡。"""
    name_label = _clean(sheet.at("B3"))
    attribute_labels = [_clean(sheet.at(ref)) for ref in ATTRIBUTE_LABEL_CELLS]
    if name_label != "姓名":
        raise XlsxCardError(
            "这不是 CoC7 人物卡：B3 应为「姓名」标签，实际为「"
            f"{sheet.at('B3') or '空'}」。请使用 CoC7 人物卡模板另存为 .xlsx 后重试。",
            "not_coc7_xlsx_card",
        )
    if not any(attribute_labels):
        raise XlsxCardError(
            "这不是 CoC7 人物卡：S3/Y3/AE3 的属性标签区为空。",
            "not_coc7_xlsx_card",
        )
    if not any(sheet.at(ref) for ref in ("U3", "AA3", "AG3", "U5", "AA5", "AG5", "U7", "AA7")):
        raise XlsxCardError(
            "CoC7 人物卡没有可用的属性值（U3/AA3/… 全为空），无法导入。",
            "empty_coc7_attributes",
        )
    del cells  # 仅用于调试时可打印整张表；保留签名以便日后扩展


# --------------------------------------------------------------------- 入口


def parse_coc7_xlsx(raw: bytes, filename: str = "") -> dict[str, Any]:
    """解析 CoC7 xlsx 人物卡，返回**站内角色卡（运行时形状）**的 dict。

    返回值与 ``routes/characters.py`` 的 ``/api/characters/import`` 期望的
    角色卡 JSON 同构（可直接交给 ``character_card_io.validate_import_payload``）：
    ``rulesetId`` + 信封字段 + ``attributes``（STR/DEX/…/LUC/AGE 大写键）+
    ``skills`` / ``weapons`` / ``equipment`` / ``assets`` / ``background``
    + HP / SAN / MP 与派生战斗值。

    解析失败（不是 xlsx、不是这套模板、关键区域为空）抛 :class:`XlsxCardError`。
    """
    archive = _open_zip(bytes(raw or b""))
    with archive:
        sheet_path = _main_sheet_path(archive)
        cells = _sheet_cells(archive, sheet_path)
    if not cells:
        raise XlsxCardError("xlsx 主卡没有任何单元格内容。", "empty_xlsx_card")
    sheet = _Sheet(cells)
    _assert_is_coc7_card(sheet, cells)

    basic = _read_basic_info(sheet)
    now_time = _read_now_time(sheet)
    attributes = _read_attributes(sheet)
    vitals = _read_vitals(sheet)
    assets, credit_rating = _read_assets(sheet)
    catalog = _load_skill_catalog()
    skills, skill_warnings = _read_skills(sheet, catalog)
    weapons = _read_weapons(sheet)
    equipment = _read_equipment(sheet)
    background = _read_background(sheet)

    name = _text(basic.get("name")) or _filename_stem(filename) or "未命名调查员"
    age = _as_int(_text(basic.get("age")), 0)
    if age <= 0:
        # 模板没填年龄时按 CoC7 建卡默认值（与站内默认一致），并留日志。
        logger.info("coc7_xlsx_age_missing filename=%s", filename)
        age = 25

    hp_max = vitals.get("hp_max", 0) or vitals.get("hp_current", 0)
    hp_current = vitals.get("hp_current", 0) or hp_max
    san_max = vitals.get("san_max", 0) or 99
    san_current = vitals.get("san_remaining", 0)
    if not san_current:
        san_current = max(0, vitals.get("san_value", 0) - vitals.get("san_today_loss", 0))
    san_initial = vitals.get("san_value", 0) or san_current
    mp_max = vitals.get("mp_max", 0) or vitals.get("mp_current", 0)
    mp_current = vitals.get("mp_current", 0) or mp_max

    card: dict[str, Any] = {
        "rulesetId": "coc7",
        "name": name[:80],
        "playerName": _text(basic.get("player_name")),
        "era": _detect_era(basic.get("era", ""), now_time.get("year", "")),
        "gender": _text(basic.get("gender")),
        "age": max(0, min(999, age)),
        "occupationName": _text(basic.get("occupation")),
        "residence": _text(basic.get("residence")),
        "birthplace": _text(basic.get("birthplace")),
        "attributes": {**attributes, "AGE": max(0, min(999, age))},
        "maxHp": max(0, hp_max),
        "currentHp": max(0, hp_current),
        "maxSan": max(0, min(999, san_max)),
        "initialSan": max(0, san_initial),
        "currentSan": max(0, san_current),
        "maxMp": max(0, mp_max),
        "currentMp": max(0, mp_current),
        "magicPoints": max(0, mp_current),
        "mov": max(0, vitals.get("mov", 0)),
        "build": vitals.get("build", 0),
        "damageBonus": _text(sheet.at(VITAL_CELLS["damage_bonus"])),
        "armor": 0,
        "skills": skills,
        "weapons": weapons,
        "equipment": equipment,
        "assets": assets,
        "creditRating": credit_rating,
        "background": background,
        "relationships": [],
        "experiencedScenarios": [],
    }
    if skill_warnings:
        for message in skill_warnings:
            logger.warning("coc7_xlsx_skill_warning message=%s filename=%s", message, filename)
    logger.info(
        "coc7_xlsx_parsed name=%s skills=%s weapons=%s items=%s filename=%s",
        card["name"],
        len(skills),
        len(weapons),
        len(equipment),
        filename,
    )
    return card
