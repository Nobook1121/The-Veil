"""CoC7 xlsx 人物卡解析 + 角色卡导入插件化的验收测试。

覆盖三件事：

1. :func:`parse_coc7_xlsx` 把中文 CoC7 Excel 人物卡模板读成站内角色卡；
   「抽查基准」是 ``古董商.xlsx``（力量 65 / 会计 25 / 格斗：斗殴 45 / 母语 75 /
   闪避 40 / HP 11 / SAN 55 / MP 11），数字与 xlsx 单元格逐一对照过。
2. 坏文件 / 不是这套模板的文件抛 :class:`XlsxCardError`，不产出半张卡。
3. 导入格式由插件声明：``GET /api/character-import/formats`` 同时列出 coc7 与
   dnd5e，``POST /api/characters/import`` 支持显式 ``ruleset`` / ``format``，
   缺省时按文件后缀猜。
"""

from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from trpg_server.app_factory import create_app
from trpg_server.ruleset import builtin_registry
from trpg_server.ruleset.capabilities import character_import_formats, character_import_parser
from trpg_server.ruleset.coc7.xlsx_import import XlsxCardError, parse_coc7_xlsx

# 样例人物卡放在外部剧本包里（本机绝对路径）。文件缺失时相关用例 skip，
# 不让「没有这份素材」的机器上整套测试变红。
SAMPLE_DIR = Path(r"C:\Users\19826\.config\alma\scratch\lighthouse\无光的灯塔\预设人物卡")
# 抽查基准卡：任务里给出的属性 / 技能数字都来自这张。
SAMPLE_DEALER = SAMPLE_DIR / "古董商.xlsx"
# 带真实武器行（.38 左轮手枪）的样例，用于验证武器表解析。
SAMPLE_AGENT = SAMPLE_DIR / "调查局探员.xlsx"


def _read(path: Path) -> bytes:
    if not path.exists():
        pytest.skip(f"样例人物卡不存在（外部素材，不硬依赖）：{path}")
    return path.read_bytes()


def _skill(points: dict, skill_key: str, specialty_key: str = "") -> dict:
    """按 (技能键, 专精键) 取技能：这是站内规范键，模板名（如「格斗：斗殴」）映射到它。"""
    key = (skill_key, specialty_key)
    assert key in points, f"缺少技能 {key}；实际有：{sorted(points)}"
    return points[key]


def _skill_index(card: dict) -> dict:
    return {(str(item.get("skillKey") or ""), str(item.get("specialtyKey") or "")): item for item in card["skills"]}


# --------------------------------------------------------------- 解析：主卡字段


def test_parses_basic_info_and_attributes_from_dealer_card():
    card = parse_coc7_xlsx(_read(SAMPLE_DEALER), SAMPLE_DEALER.name)

    assert card["rulesetId"] == "coc7"
    # B3「姓名」右侧（E3）为空 → 用文件名去扩展名。
    assert card["name"] == "古董商"
    assert card["occupationName"] == "古董商"  # E5
    assert card["age"] == 39  # E6
    assert card["era"] == "1920s"  # M4
    # 八个属性（U3/AA3/AG3/U5/AA5/AG5/U7/AA7）+ 幸运（AG7，模板留空 → 0）。
    assert card["attributes"] == {
        "STR": 65,
        "DEX": 75,
        "POW": 55,
        "CON": 55,
        "APP": 60,
        "EDU": 75,
        "SIZ": 55,
        "INT": 55,
        "LUC": 0,
        "AGE": 39,
    }


def test_parses_derived_vitals_from_dealer_card():
    card = parse_coc7_xlsx(_read(SAMPLE_DEALER), SAMPLE_DEALER.name)

    # 生命值 E10/G10；理智 N10（基础）/P10（上限）/R12（剩余）；魔法 W10/Y10。
    assert (card["currentHp"], card["maxHp"]) == (11, 11)
    assert (card["currentSan"], card["initialSan"], card["maxSan"]) == (55, 55, 99)
    assert (card["currentMp"], card["maxMp"], card["magicPoints"]) == (11, 11, 11)
    assert card["mov"] == 9  # AF10 移动力
    assert card["creditRating"] == 30  # B62「30%/15%/6%」取首段


def test_parses_skills_with_station_canonical_names():
    card = parse_coc7_xlsx(_read(SAMPLE_DEALER), SAMPLE_DEALER.name)
    points = _skill_index(card)

    # 任务抽查的四条：会计 25 / 格斗：斗殴 45 / 母语 75 / 闪避 40。
    # 模板名 → 站内 (skillKey, specialtyKey)：
    #   「会计」→ (accounting, "")；「格斗：」+「斗殴」→ (fighting, brawl)；
    #   「母语」+「英语」→ (languageOwn, english)；「闪避」→ (dodge, "")。
    assert _skill(points, "accounting")["value"] == 25
    assert _skill(points, "fighting", "brawl")["value"] == 45
    assert _skill(points, "languageOwn", "english")["value"] == 75
    assert _skill(points, "dodge")["value"] == 40

    # 站内规范：name 用目录标签，专精单独放 specialtyKey（与前端建卡一致）。
    fighting = _skill(points, "fighting", "brawl")
    assert fighting["name"] == "格斗"
    assert fighting["base"] == 25
    assert fighting["occupationPoints"] == 20
    assert fighting["category"] == "战斗"
    # 模板里带「Ω」时代标记的技能名要归一成目录名。
    assert _skill(points, "computerUse")["name"] == "计算机使用"
    # 左右两列组都要读到（右组 AB–AR：法律 / 图书馆使用 / 侦查 / 心理学…）。
    assert _skill(points, "law")["value"] == 55
    assert _skill(points, "libraryUse")["value"] == 45
    assert _skill(points, "spotHidden")["value"] == 50  # 模板写「侦查」，目录写「侦察」
    assert _skill(points, "psychology")["value"] == 10
    # 本职标记（D 列「★」）映射到 occupation / checked。
    assert _skill(points, "creditRating")["occupation"] is True


def test_parses_background_assets_and_equipment():
    card = parse_coc7_xlsx(_read(SAMPLE_DEALER), SAMPLE_DEALER.name)

    background = card["background"]
    assert "卡西迪" in background["story"]  # W77「背景故事」
    assert "生意伙伴" in background["significantPeople"]  # AA65「重要之人」
    assert "放大镜" in background["treasuredPossessions"]  # AA69「宝贵之物」
    assert background["traits"]  # AA71「特质」
    assert background["appearance"] == ""  # AA61 空 → 空串，不塞占位文本

    assert card["assets"]["cash"] == 60  # O62 当前现金
    assert card["assets"]["spendingLevel"] == 10  # I62 消费水平
    assert "标准" in card["assets"]["assetsText"]  # F62 生活水平

    names = [item["name"] for item in card["equipment"]]
    assert names == ["皱巴巴的信，卡西迪寄来的", "珠宝商的放大镜"]  # F79/F80


def test_template_weapon_row_with_no_weapon_is_skipped():
    """模板武器行写着「无」：不该造出一把叫「无」的武器。"""
    card = parse_coc7_xlsx(_read(SAMPLE_DEALER), SAMPLE_DEALER.name)
    assert card["weapons"] == []


def test_parses_real_weapon_row():
    card = parse_coc7_xlsx(_read(SAMPLE_AGENT), SAMPLE_AGENT.name)
    assert len(card["weapons"]) == 1
    weapon = card["weapons"][0]
    assert weapon["name"] == ".38 左轮手枪"  # B53
    assert weapon["skill"] == "手枪"  # M53
    assert weapon["damage"] == "1D10"  # W53
    assert weapon["attacks"] == "1(3)"  # AE53
    assert weapon["ammo"] == "6"  # AG53
    assert weapon["range"] == "15"  # AA53


# ------------------------------------------------------------------- 解析：异常


def test_rejects_non_zip_bytes():
    with pytest.raises(XlsxCardError) as exc_info:
        parse_coc7_xlsx(b"definitely not an xlsx", "broken.xlsx")
    assert "xlsx" in exc_info.value.message


def test_rejects_empty_bytes():
    with pytest.raises(XlsxCardError):
        parse_coc7_xlsx(b"", "empty.xlsx")


def _build_minimal_xlsx(cells: dict[str, str]) -> bytes:
    """极简 xlsx：只有 sheet1 的 inlineStr 单元格，够解析器读坐标即可。"""
    rows: dict[int, list[tuple[str, str]]] = {}
    for ref, value in cells.items():
        match = re.match(r"^([A-Z]+)(\d+)$", ref)
        assert match, ref
        rows.setdefault(int(match.group(2)), []).append((ref, value))
    xml_rows = "".join(
        f'<row r="{line}">'
        + "".join(
            f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'
            for ref, text in sorted(items, key=lambda pair: pair[0])
        )
        + "</row>"
        for line, items in sorted(rows.items())
    )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{xml_rows}</sheetData></worksheet>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="主卡" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return buffer.getvalue()


def _minimal_coc7_cells() -> dict[str, str]:
    """最小可用主卡：标签 + 八个属性值（用于验证非样例路径）。"""
    return {
        "B3": "姓名",
        "E3": "临时调查员",
        "B5": "职业",
        "E5": "记者",
        "B6": "年龄",
        "E6": "33",
        "J4": "时代",
        "M4": "1920s",
        "S3": "力量\nSTR",
        "U3": "55",
        "Y3": "敏捷\nDEX",
        "AA3": "60",
        "AE3": "意志\nPOW",
        "AG3": "50",
        "S5": "体质\nCON",
        "U5": "45",
        "Y5": "外貌\nAPP",
        "AA5": "50",
        "AE5": "教育知识",
        "AG5": "70",
        "S7": "体型\nSIZ",
        "U7": "60",
        "Y7": "智力灵感",
        "AA7": "65",
        "AE7": "幸运Luck",
        "AG7": "40",
    }


def test_rejects_xlsx_that_is_not_the_coc7_template():
    cells = _minimal_coc7_cells()
    cells["B3"] = "角色名"  # 不是「姓名」
    with pytest.raises(XlsxCardError) as exc_info:
        parse_coc7_xlsx(_build_minimal_xlsx(cells), "other.xlsx")
    assert exc_info.value.code == "not_coc7_xlsx_card"


def test_rejects_template_without_attributes():
    cells = {"B3": "姓名", "S3": "力量\nSTR", "Y3": "敏捷\nDEX", "AE3": "意志\nPOW"}
    with pytest.raises(XlsxCardError) as exc_info:
        parse_coc7_xlsx(_build_minimal_xlsx(cells), "empty-attrs.xlsx")
    assert exc_info.value.code == "empty_coc7_attributes"


def test_parses_minimal_template_with_weapon_row():
    """样例卡的武器行都是「无」，这里用合成的最小卡覆盖武器表分支。"""
    cells = _minimal_coc7_cells()
    cells.update(
        {
            "B53": "短棍",
            "G53": "肉搏",
            "M53": "斗殴",
            "Q53": "45",
            "W53": "1D6+DB",
            "AA53": "接触",
            "AC53": "是",
            "AE53": "1",
            "AG53": "——",
            "AJ53": "——",
            "B79": "",
            "F79": "手电筒",
        }
    )
    card = parse_coc7_xlsx(_build_minimal_xlsx(cells), "custom-card.xlsx")

    assert card["name"] == "临时调查员"  # E3 有值 → 不用文件名
    assert card["occupationName"] == "记者"
    assert card["age"] == 33
    assert card["attributes"]["LUC"] == 40
    assert card["weapons"] == [
        {
            "name": "短棍",
            "skill": "斗殴",
            "damage": "1D6+DB",
            "range": "接触",
            "attacks": "1",
            "ammo": "——",
            "malfunction": "——",
            "weight": "",
            "note": "类型：肉搏",
            "impale": True,
        }
    ]
    assert [item["name"] for item in card["equipment"]] == ["手电筒"]


# ------------------------------------------------------- 插件能力：格式发现 / 导入


class _FakeSessionUserManager:
    def is_session_current(self, user_id, token):  # noqa: ARG002 - 测试桩
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "owner", "role": "USER"}


def _create_app(tmp_path: Path):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "CHARACTERS_DIR": tmp_path / "characters",
            "CHARACTER_GALLERY_DIR": tmp_path / "character_gallery",
            "ROOMS_DIR": tmp_path / "rooms",
            "CONFIG_DIR": tmp_path / "config",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "USERS_DIR": tmp_path / "users",
            "LOGS_DIR": tmp_path / "logs",
            "WEAPONS_DIR": tmp_path / "weapons",
            "OCCUPATIONS_DIR": tmp_path / "occupations",
            "USER_MANAGER": _FakeSessionUserManager(),
        }
    )


def _login(client, user_id: int = 7, username: str = "owner") -> None:
    with client.session_transaction() as session:
        session["user_id"] = str(user_id)
        session["username"] = username
        session["role"] = "USER"
        session["session_token"] = "token"
        session["csrf_token"] = "csrf"


CSRF = {"X-CSRF-Token": "csrf"}


def _format_ids(entry: dict) -> set[str]:
    return {str(item.get("id") or "") for item in entry.get("formats") or []}


def test_plugins_declare_character_import_capability(tmp_path: Path):
    _create_app(tmp_path)  # 触发插件加载（内置 coc7 + data/plugins/dnd5e）
    coc7 = builtin_registry().get("coc7")
    dnd5e = builtin_registry().get("dnd5e")

    assert _format_ids({"formats": character_import_formats(coc7)}) == {"json", "coc7-xlsx"}
    # dnd5e 本批次只有 json 占位，但接口必须通。
    assert _format_ids({"formats": character_import_formats(dnd5e)}) == {"json"}
    # json 是核心保留格式：解析器不由插件提供（走核心 character_card_io）。
    assert character_import_parser(coc7, "json") is None
    assert callable(character_import_parser(coc7, "coc7-xlsx"))
    assert character_import_parser(dnd5e, "coc7-xlsx") is None


def test_formats_endpoint_lists_coc7_and_dnd5e(tmp_path: Path):
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.get("/api/character-import/formats")
    assert response.status_code == 200, response.get_json()
    entries = response.get_json()["data"]
    by_id = {entry["ruleset_id"]: entry for entry in entries}

    assert "coc7" in by_id and "dnd5e" in by_id
    assert by_id["coc7"]["ruleset_label"]
    assert _format_ids(by_id["coc7"]) == {"json", "coc7-xlsx"}
    assert _format_ids(by_id["dnd5e"]) == {"json"}
    xlsx_format = next(item for item in by_id["coc7"]["formats"] if item["id"] == "coc7-xlsx")
    assert ".xlsx" in xlsx_format["suffixes"]
    assert xlsx_format["label"]
    # 可用性标记：coc7 真的能导 → available=True 且无原因；dnd5e 只有 JSON 占位、
    # 真卡解析还没做 → 明确标 False 并给出原因（界面据此置灰而不是假装能用）。
    assert by_id["coc7"]["available"] is True
    assert by_id["coc7"]["unavailable_reason"] == ""
    assert by_id["dnd5e"]["available"] is False
    assert "5e" in by_id["dnd5e"]["unavailable_reason"]


def test_formats_endpoint_requires_login(tmp_path: Path):
    app = _create_app(tmp_path)
    assert app.test_client().get("/api/character-import/formats").status_code == 401


def _payload_b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def test_import_guesses_xlsx_format_from_suffix(tmp_path: Path):
    raw = _read(SAMPLE_DEALER)
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        json={"payload": _payload_b64(raw), "filename": SAMPLE_DEALER.name},
        headers=CSRF,
    )
    assert response.status_code == 201, response.get_json()
    card = response.get_json()["data"]["character"]

    assert card["rulesetId"] == "coc7"
    assert card["name"] == "古董商"
    assert card["creditRating"] == 30  # 插件声明的 preserved_fields 生效
    assert card["attributes"]["STR"] == 65
    skills = {(str(s.get("skillKey") or ""), str(s.get("specialtyKey") or "")): s["value"] for s in card["skills"]}
    assert skills[("accounting", "")] == 25
    assert skills[("fighting", "brawl")] == 45
    assert skills[("languageOwn", "english")] == 75
    assert skills[("dodge", "")] == 40


def test_import_accepts_multipart_upload(tmp_path: Path):
    raw = _read(SAMPLE_DEALER)
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        data={"file": (io.BytesIO(raw), SAMPLE_DEALER.name)},
        content_type="multipart/form-data",
        headers=CSRF,
    )
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["data"]["character"]["name"] == "古董商"


def test_import_rejects_unknown_suffix_and_lists_options(tmp_path: Path):
    raw = _read(SAMPLE_DEALER)
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        json={"payload": _payload_b64(raw), "filename": "card.bin"},
        headers=CSRF,
    )
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["error"] == "unsupported_import_format"
    assert "coc7-xlsx" in payload["message"]
    assert "json" in payload["message"]


def test_import_rejects_corrupt_xlsx_with_readable_reason(tmp_path: Path):
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        json={"payload": _payload_b64(b"broken bytes, not a zip"), "filename": "broken.xlsx"},
        headers=CSRF,
    )
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["error"] == "invalid_xlsx_card"
    assert "xlsx" in payload["message"]


def test_import_explicit_ruleset_and_format(tmp_path: Path):
    """显式给 ruleset / format 时不看后缀，直接走该插件格式。"""
    raw = _read(SAMPLE_DEALER)
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        json={
            "payload": _payload_b64(raw),
            "filename": "no-suffix-file",
            "ruleset": "coc7",
            "format": "coc7-xlsx",
        },
        headers=CSRF,
    )
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["data"]["character"]["occupationName"] == "古董商"


def test_import_rejects_format_not_declared_by_ruleset(tmp_path: Path):
    raw = _read(SAMPLE_DEALER)
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        json={
            "payload": _payload_b64(raw),
            "filename": SAMPLE_DEALER.name,
            "ruleset": "dnd5e",
            "format": "coc7-xlsx",
        },
        headers=CSRF,
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "unsupported_import_format"


def test_import_json_format_behaviour_unchanged(tmp_path: Path):
    """站内角色卡 JSON 仍走核心解析 / 校验（规则集来自卡自身）。"""
    character = {
        "rulesetId": "coc7",
        "name": "JSON 调查员",
        "attributes": {"STR": 50, "DEX": 50, "CON": 50, "APP": 50, "POW": 50, "SIZ": 50, "EDU": 50, "INT": 50, "LUC": 50},
        "skills": [{"name": "侦察", "skillKey": "spotHidden", "base": 25, "value": 35, "category": "探索"}],
        "weapons": [],
        "equipment": [],
    }
    app = _create_app(tmp_path)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/characters/import",
        json={"payload": json.dumps(character, ensure_ascii=False), "filename": "card.json"},
        headers=CSRF,
    )
    assert response.status_code == 201, response.get_json()
    card = response.get_json()["data"]["character"]
    assert card["name"] == "JSON 调查员"
    assert card["rulesetId"] == "coc7"
    assert card["attributes"]["STR"] == 50
