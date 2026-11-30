"""剧本预设角色卡的端到端验收：导入 → 建房深拷贝 → 绑定 → 同步 → 退出 / 继承。

全部走**真实路由 + 真 store**：``create_app`` 建真应用，剧本与房间都落在 ``tmp_path``
里，断言读的是磁盘上的 ``scenarios/*.json`` 与 ``rooms/<id>/info.json``，而不是内存
对象——「房间副本不回写剧本」「退出后绑定清空、数值留在房间里」这类承诺只有落盘
之后才作数。

三层形状见 :mod:`trpg_server.preset_characters`：

1. 剧本 ``preset_characters``：只读源，任何一局都改不动它；
2. 房间 ``info["preset_characters"][].sheet``：本房间的副本，绑定人记在
   ``preset_bound_user_id``；
3. ``member["character_card"]``：绑定那一刻的深拷贝，带 ``preset_card_id`` 指回房间副本。
"""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from trpg_server.app_factory import create_app

HEADERS = {"X-CSRF-Token": "csrf"}


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


class FakeManager:
    """最小用户管理器：``get_user_by_id`` 是房间成员解析与角色派生要用的。"""

    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": f"user{user_id}", "role": "USER"}


def _app(tmp_path, **overrides):
    config = {
        "TESTING": True,
        "SECRET_KEY": "test",
        "USER_MANAGER": FakeManager(),
        "CONFIG_DIR": tmp_path / "config",
        "ROOMS_DIR": tmp_path / "rooms",
        "SCENARIOS_DIR": tmp_path / "scenarios",
        "CHARACTERS_DIR": tmp_path / "characters",
        "ROOM_ARCHIVES_DIR": tmp_path / "room-archives",
        "HISTORY_DIR": tmp_path / "history",
    }
    config.update(overrides)
    return create_app(config)


def _client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(
            user_id=user_id,
            username=f"user{user_id}",
            role="USER",
            session_token="token",
            csrf_token="csrf",
        )
    return client


def _preset_card(card_id="preset_01", name="古董商", luck=0, skills=None):
    """剧本侧的预设卡：完整角色卡，带 ``LUC`` 与至少一条技能。"""
    return {
        "id": card_id,
        "name": name,
        "rulesetId": "coc7",
        "occupationName": name,
        "age": 39,
        "attributes": {
            "STR": 65,
            "DEX": 75,
            "POW": 55,
            "CON": 55,
            "APP": 60,
            "EDU": 75,
            "SIZ": 55,
            "INT": 55,
            "LUC": luck,
            "AGE": 39,
        },
        "maxHp": 11,
        "currentHp": 11,
        "maxSan": 99,
        "initialSan": 55,
        "currentSan": 55,
        "maxMp": 11,
        "currentMp": 11,
        "skills": (
            skills if skills is not None else [{"name": "会计", "value": 25}, {"name": "侦查", "value": 50}]
        ),
    }


def _write_scenario(tmp_path, presets, scenario_id=1, title="无光的灯塔"):
    """写一个最小剧本描述文件；``presets`` 为 ``None`` 时不写该字段。"""
    scenarios_dir = tmp_path / "scenarios"
    scenarios_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": scenario_id,
        "title": title,
        "scenario_version": "1.0.0",
        "modules": [
            {"id": 101, "module_type": "scene", "title": "开场", "content": "灯塔下的雾越来越厚。"}
        ],
    }
    if presets is not None:
        payload["preset_characters"] = presets
    path = scenarios_dir / f"{scenario_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _scenario_presets(tmp_path, scenario_id=1):
    payload = json.loads((tmp_path / "scenarios" / f"{scenario_id}.json").read_text(encoding="utf-8"))
    return payload.get("preset_characters")


def _room_info(tmp_path, room_id):
    return json.loads((tmp_path / "rooms" / room_id / "info.json").read_text(encoding="utf-8"))


def _member_of(info, user_id):
    return next(row for row in info["members"] if str(row.get("user_id")) == str(user_id))


def _preset_of(info, preset_id):
    return next(row for row in info["preset_characters"] if row.get("id") == preset_id)


def _skill_value(card, name):
    return next(row["value"] for row in card.get("skills") or [] if row.get("name") == name)


def _create_room(client, *, scenario_id=1, name="灯屋"):
    response = client.post(
        "/api/rooms",
        json={"name": name, "room_mode": "scripted", "scenario_id": scenario_id},
        headers=HEADERS,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]["id"]


def _join(app, user_id, room_code):
    response = _client(app, user_id).post(
        "/api/rooms/join", json={"room_code": room_code}, headers=HEADERS
    )
    assert response.status_code == 200, response.get_json()
    return response


def _bind_preset(client, room_id, user_id, preset_id):
    return client.put(
        f"/api/rooms/{room_id}/members/{user_id}/character",
        json={"preset_card_id": preset_id},
        headers=HEADERS,
    )


def _console(client, room_id, command):
    """执行一条房间控制台命令；返回 ``(ok, message)``。"""
    response = client.post(
        f"/api/rooms/{room_id}/console/command", json={"command": command}, headers=HEADERS
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()["data"]
    return bool(data["ok"]), str(data["message"])


def _build_minimal_xlsx(cells: dict[str, str]) -> bytes:
    """极简 xlsx：只有 sheet1 的 inlineStr 单元格，够 CoC7 解析器读坐标即可。"""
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


def _coc7_cells(*, luck: str = "", name: str = "临时调查员") -> dict[str, str]:
    """最小 CoC7 主卡：标签 + 八个属性 + 一条技能；``luck`` 决定「幸运Luck」格。"""
    return {
        "B3": "姓名",
        "E3": name,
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
        "AG7": luck,
        "F16": "会计",
        "R16": "25",
    }


class FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


def _upload(filename: str, payload: bytes):
    return (io.BytesIO(payload), filename)


def _import_app(tmp_path):
    return _app(
        tmp_path,
        KNOWLEDGE_BASES_DIR=tmp_path / "kb",
        SCENARIO_IMPORTS_DIR=tmp_path / "imports",
        VECTOR_BACKEND="embedded",
        VECTOR_BACKEND_EXPLICIT=True,
        EMBEDDED_VECTOR_DB_PATH=tmp_path / "vectors",
        EMBEDDING_PROVIDER=FakeEmbedding(),
    )


def _wait_for_import(client, job_id, limit=400):
    job = {}
    for _ in range(limit):
        response = client.get(f"/api/scripts/import/{job_id}")
        assert response.status_code == 200, response.get_json()
        job = response.get_json()["data"]
        if job.get("status") in {"done", "failed", "cancelled"}:
            break
        time.sleep(0.05)
    assert job.get("status") == "done", job
    return job


# ---------------------------------------------------------------------------
# 1. 导入：xlsx 进 preset_characters，不进模块 / 知识块 / 触发器
# ---------------------------------------------------------------------------


def test_xlsx_supplement_lands_in_scenario_preset_characters_only(tmp_path):
    """Excel 人物卡只出现在剧本 ``preset_characters``，模块 / 知识 / 触发器里都没有它。

    这是「AI KP 拿不到预设卡」的第一道闸：数值一旦进模块或知识块，任何检索路径
    都会把它交给 AI。
    """
    app = _import_app(tmp_path)
    client = _client(app, 1)
    created = client.post(
        "/api/scripts/import",
        data={
            "file": _upload("剧本.md", ("# 第一章\n" + "雾" * 1200).encode("utf-8")),
            "title": "无光的灯塔",
            "mode": "direct",
            "supplements": [_upload("古董商.xlsx", _build_minimal_xlsx(_coc7_cells()))],
            "supplement_roles": json.dumps(["player"]),
        },
        headers=HEADERS,
    )
    assert created.status_code == 202, created.get_json()
    started = created.get_json()["data"]
    job = _wait_for_import(client, started["jobId"])

    preview = job["preview"]
    presets = preview.get("preset_characters") or []
    assert [card["name"] for card in presets] == ["临时调查员"]
    assert presets[0]["id"] == "preset_01"
    # 数值齐全（抽查属性与技能），说明它确实是被当作角色卡解析进来的。
    assert presets[0]["attributes"]["STR"] == 55
    assert _skill_value(presets[0], "会计") == 25

    # 模块里没有这张卡：导入只上传了剧本正文与一份 xlsx，人物卡不产模块。
    assert all(
        "临时调查员" not in str(module.get("content") or "")
        and "preset_01" not in str(module.get("id") or "")
        for module in preview.get("modules") or []
    )
    # 知识块里也没有它。
    store = app.extensions["scenario_import_store"]
    chunks = store.load_intermediate(started["jobId"], "knowledge", [])
    assert chunks
    assert not any("临时调查员" in str(chunk.get("text") or "") for chunk in chunks)
    assert not any("preset_01" in str(chunk.get("chunk_id") or "") for chunk in chunks)
    # 触发器里也没有它（含模块内触发器与顶层触发器）。
    triggers = list(preview.get("triggers") or [])
    for module in preview.get("modules") or []:
        triggers.extend(module.get("triggers") or [])
    assert not any("临时调查员" in json.dumps(trigger, ensure_ascii=False) for trigger in triggers)
    # 导入报告把这批卡单独计数，说明它走的是预设卡通道而不是补充材料通道。
    assert preview["import_report"]["preset_characters"] == 1
    assert preview["import_report"]["supplements_unparsed"] == 0


def test_zero_luck_sample_card_stays_zero(tmp_path):
    """幸运格留空的样例卡保持 0：导入、建房、绑定三处都不补值（产品决策）。

    不要为了「卡看起来更完整」按 POW 或随机补幸运——玩家手填多少就是多少，
    模板留空就是 0。
    """
    app = _import_app(tmp_path)
    client = _client(app, 1)
    created = client.post(
        "/api/scripts/import",
        data={
            "file": _upload("剧本.md", ("# 第一章\n" + "雾" * 1200).encode("utf-8")),
            "title": "无光的灯塔",
            "mode": "direct",
            "supplements": [_upload("古董商.xlsx", _build_minimal_xlsx(_coc7_cells(luck="")))],
            "supplement_roles": json.dumps(["player"]),
        },
        headers=HEADERS,
    )
    assert created.status_code == 202, created.get_json()
    started = created.get_json()["data"]
    job = _wait_for_import(client, started["jobId"])
    assert job["preview"]["preset_characters"][0]["attributes"]["LUC"] == 0

    published = client.post(
        f"/api/scripts/{started['scriptId']}/publish",
        json={"jobId": started["jobId"]},
        headers=HEADERS,
    )
    assert published.status_code == 201, published.get_json()
    published_presets = published.get_json()["data"]["preset_characters"]
    assert [card["attributes"]["LUC"] for card in published_presets] == [0]

    # 房间副本与成员卡上的幸运也必须是 0，派生链路不得偷偷补值。
    room_client = _client(app, 2)
    room_id = _create_room(room_client, scenario_id=started["scriptId"])
    assert _preset_of(_room_info(tmp_path, room_id), "preset_01")["sheet"]["attributes"]["LUC"] == 0
    assert _bind_preset(room_client, room_id, 2, "preset_01").status_code == 200
    member_card = _member_of(_room_info(tmp_path, room_id), 2)["character_card"]
    assert member_card["attributes"]["LUC"] == 0


# ---------------------------------------------------------------------------
# 2. AI 上下文拿不到待选预设卡
# ---------------------------------------------------------------------------


def test_ai_room_tools_cannot_see_available_preset_cards(tmp_path):
    """``room.get_character_cards`` 只遍历成员卡，因此待选的预设卡对 AI 不可见。

    玩家绑上之后他手里那张就是 ``member.character_card``，本来就该让 KP 看到——
    「AI 看不见」针对的是还没被谁拿走的候选卡。
    """
    from trpg_server.agents.context import AgentRequestContext
    from trpg_server.agents.tools.room import get_room_character_cards, get_room_snapshot

    _write_scenario(tmp_path, [_preset_card(name="古董商"), _preset_card("preset_02", name="调查局探员")])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    room_dir = tmp_path / "rooms" / room_id
    info = _room_info(tmp_path, room_id)
    # 房间侧确实带着两份待选预设卡（否则下面的断言是空转）。
    assert [card["name"] for card in info["preset_characters"]] == ["古董商", "调查局探员"]

    _join(app, 2, info["room_code"])
    context = AgentRequestContext(
        room_id=room_id, room_dir=room_dir, agent_id="kp", config_dir=tmp_path / "config"
    )

    cards_payload = json.dumps(get_room_character_cards({}, context), ensure_ascii=False)
    snapshot_payload = json.dumps(get_room_snapshot({}, context), ensure_ascii=False)
    for name in ("古董商", "调查局探员"):
        assert name not in cards_payload
        assert name not in snapshot_payload

    # 绑定之后，这张卡变成该成员的卡，AI 就能读到了。
    assert _bind_preset(owner, room_id, 2, "preset_01").status_code == 200
    bound_payload = json.dumps(get_room_character_cards({}, context), ensure_ascii=False)
    assert "古董商" in bound_payload
    assert "调查局探员" not in bound_payload


# ---------------------------------------------------------------------------
# 3. 建房：剧本预设卡深拷贝进房间
# ---------------------------------------------------------------------------


def test_room_creation_deep_copies_scenario_presets(tmp_path):
    """建房时把剧本预设卡深拷贝进 ``info["preset_characters"]``，副本与剧本互不影响。"""
    _write_scenario(tmp_path, [_preset_card()])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)

    info = _room_info(tmp_path, room_id)
    entry = _preset_of(info, "preset_01")
    assert entry["name"] == "古董商"
    assert entry["preset_bound_user_id"] == ""
    assert entry["sheet"]["name"] == "古董商"
    # ``sheet`` 是房间自己的副本：改它不会碰到剧本。
    entry["sheet"]["skills"] = [{"name": "会计", "value": 99}]
    entry["sheet"]["attributes"]["STR"] = 99
    (tmp_path / "rooms" / room_id / "info.json").write_text(
        json.dumps(info, ensure_ascii=False), encoding="utf-8"
    )

    scenario_card = _scenario_presets(tmp_path)[0]
    assert _skill_value(scenario_card, "会计") == 25
    assert scenario_card["attributes"]["STR"] == 65

    # 另一个房间拿到的是剧本原值，不受上一个房间改副本的影响。
    second_room = _create_room(owner, name="灯屋二")
    second_entry = _preset_of(_room_info(tmp_path, second_room), "preset_01")
    assert _skill_value(second_entry["sheet"], "会计") == 25


def test_room_without_scenario_presets_stays_without(tmp_path):
    """剧本没有该字段时房间也不造：老剧本 / 手工剧本保持旧行为。"""
    _write_scenario(tmp_path, presets=None)
    app = _app(tmp_path)
    room_id = _create_room(_client(app, 1))

    info = _room_info(tmp_path, room_id)
    assert "preset_characters" not in info
    assert _client(app, 1).get(f"/api/rooms/{room_id}/preset-cards/available").get_json()["data"][
        "preset_cards"
    ] == []


# ---------------------------------------------------------------------------
# 4. 绑定：成员卡带 preset_card_id，房间副本记录绑定人
# ---------------------------------------------------------------------------


def test_binding_preset_marks_member_card_and_room_entry(tmp_path):
    """绑定把房间副本深拷贝给成员，并在卡上补 ``preset_card_id``、在房间侧记绑定人。"""
    _write_scenario(tmp_path, [_preset_card()])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    code = _room_info(tmp_path, room_id)["room_code"]
    player = _client(app, 2)
    _join(app, 2, code)

    available = player.get(f"/api/rooms/{room_id}/preset-cards/available")
    assert available.status_code == 200
    rows = available.get_json()["data"]["preset_cards"]
    assert rows == [
        {"id": "preset_01", "name": "古董商", "occupied": False, "bound_user_id": "", "bound_username": ""}
    ]

    assert _bind_preset(player, room_id, 2, "preset_01").status_code == 200

    info = _room_info(tmp_path, room_id)
    card = _member_of(info, 2)["character_card"]
    assert card["id"] == "preset_01"
    assert card["preset_card_id"] == "preset_01"
    assert card["name"] == "古董商"
    assert _skill_value(card, "会计") == 25
    # 房间副本记录绑定人；剧本仍然没有绑定概念。
    assert _preset_of(info, "preset_01")["preset_bound_user_id"] == "2"
    assert "preset_bound_user_id" not in _scenario_presets(tmp_path)[0]

    # 绑定后选卡列表标记占用，且卡面数值不外泄给普通玩家接口。
    rows = player.get(f"/api/rooms/{room_id}/preset-cards/available").get_json()["data"]["preset_cards"]
    assert rows[0]["occupied"] is True
    assert rows[0]["bound_user_id"] == "2"
    assert "attributes" not in rows[0]


def test_binding_unknown_preset_reports_readable_error(tmp_path):
    """不存在的预设卡 id 给 404 + 可读原因，而不是静默失败。"""
    _write_scenario(tmp_path, [_preset_card()])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)

    response = _bind_preset(owner, room_id, 1, "preset_99")

    assert response.status_code == 404
    payload = response.get_json()
    assert payload["error"] == "preset_card_not_found"
    assert "预设角色卡" in payload["message"]


# ---------------------------------------------------------------------------
# 5. 改数值后写盘：房间副本同步，剧本不变
# ---------------------------------------------------------------------------


def test_value_change_syncs_room_copy_only(tmp_path):
    """房间内的数值改动（这里走控制台 ``rule skill``）落盘即镜像进房间副本，剧本不动。"""
    _write_scenario(tmp_path, [_preset_card()])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    _join(app, 2, _room_info(tmp_path, room_id)["room_code"])
    assert _bind_preset(_client(app, 2), room_id, 2, "preset_01").status_code == 200

    ok, message = _console(owner, room_id, "rule skill user2 会计 33 --yes")
    assert ok is True, message

    info = _room_info(tmp_path, room_id)
    assert _skill_value(_member_of(info, 2)["character_card"], "会计") == 33
    # 唯一写入口（save_room_info）已经把它同步进房间副本。
    assert _skill_value(_preset_of(info, "preset_01")["sheet"], "会计") == 33
    # 剧本侧毫发无损：同一份剧本还能给别的房间用。
    assert _skill_value(_scenario_presets(tmp_path)[0], "会计") == 25


# ---------------------------------------------------------------------------
# 6 / 7. 退出后绑定清空、数值留下；下一位玩家继承
# ---------------------------------------------------------------------------


def test_leave_clears_binding_but_keeps_values_for_next_player(tmp_path):
    """退出房间：绑定清空、数值留在房间副本，下一位玩家绑同一张时继承这些数值。"""
    _write_scenario(tmp_path, [_preset_card()])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    code = _room_info(tmp_path, room_id)["room_code"]
    first = _client(app, 2)
    _join(app, 2, code)
    assert _bind_preset(first, room_id, 2, "preset_01").status_code == 200
    assert _console(owner, room_id, "rule skill user2 会计 33 --yes")[0] is True

    left = first.post(f"/api/rooms/{room_id}/leave", json={"confirm_pending": True}, headers=HEADERS)

    assert left.status_code == 200, left.get_json()
    info = _room_info(tmp_path, room_id)
    entry = _preset_of(info, "preset_01")
    # 绑定人清空，但这一局打出来的数值留在房间副本里。
    assert entry["preset_bound_user_id"] == ""
    assert _skill_value(entry["sheet"], "会计") == 33
    assert _member_of(info, 2)["status"] == "removed"
    # 预设卡没有跟着玩家离开房间，剧本也没被写回。
    assert _skill_value(_scenario_presets(tmp_path)[0], "会计") == 25

    # 新玩家绑同一张：拿到的是上一轮留在房间里的数值。
    _join(app, 3, code)
    assert _bind_preset(_client(app, 3), room_id, 3, "preset_01").status_code == 200
    inherited = _member_of(_room_info(tmp_path, room_id), 3)["character_card"]
    assert inherited["id"] == "preset_01"
    assert _skill_value(inherited, "会计") == 33


# ---------------------------------------------------------------------------
# 8. 一人只能绑一张
# ---------------------------------------------------------------------------


def test_one_card_per_player_releases_previous_binding(tmp_path):
    """成员槽只有一张卡：换绑时先把上一张放回房间池子（同步数值 + 清绑定人）。"""
    _write_scenario(tmp_path, [_preset_card(), _preset_card("preset_02", name="调查局探员")])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    _join(app, 2, _room_info(tmp_path, room_id)["room_code"])
    player = _client(app, 2)

    own_card = {
        "id": "own_card_1",
        "name": "我自己的调查员",
        "playerId": "2",
        "rulesetId": "coc7",
        "attributes": {"STR": 50, "POW": 50, "LUC": 50},
        "maxHp": 10,
        "currentHp": 10,
        "skills": [{"name": "会计", "value": 70}],
    }
    bound_own = player.put(
        f"/api/rooms/{room_id}/members/2/character",
        json={"character_card": own_card},
        headers=HEADERS,
    )
    assert bound_own.status_code == 200, bound_own.get_json()

    # 已绑自己的卡 → 再绑预设卡：成员槽被预设卡顶替（自己的持久卡不受影响）。
    assert _bind_preset(player, room_id, 2, "preset_01").status_code == 200
    info = _room_info(tmp_path, room_id)
    assert _member_of(info, 2)["character_card"]["id"] == "preset_01"
    assert _preset_of(info, "preset_01")["preset_bound_user_id"] == "2"

    # 已绑预设卡 → 再绑另一张预设卡：先释放上一张（数值回房间副本、绑定人清空）。
    assert _console(owner, room_id, "rule skill user2 会计 41 --yes")[0] is True
    assert _bind_preset(player, room_id, 2, "preset_02").status_code == 200
    info = _room_info(tmp_path, room_id)
    assert _member_of(info, 2)["character_card"]["preset_card_id"] == "preset_02"
    assert _preset_of(info, "preset_01")["preset_bound_user_id"] == ""
    assert _skill_value(_preset_of(info, "preset_01")["sheet"], "会计") == 41
    assert _preset_of(info, "preset_02")["preset_bound_user_id"] == "2"

    # 已绑预设卡 → 换回自己的卡：预设卡同样先被释放，数值留在房间里。
    assert _console(owner, room_id, "rule skill user2 会计 55 --yes")[0] is True
    rebound = player.put(
        f"/api/rooms/{room_id}/members/2/character",
        json={"character_card": own_card},
        headers=HEADERS,
    )
    assert rebound.status_code == 200, rebound.get_json()
    info = _room_info(tmp_path, room_id)
    assert _member_of(info, 2)["character_card"]["id"] == "own_card_1"
    assert _preset_of(info, "preset_02")["preset_bound_user_id"] == ""
    assert _skill_value(_preset_of(info, "preset_02")["sheet"], "会计") == 55
    # 同一玩家名下不会同时挂着第二张预设卡。
    assert [card["preset_bound_user_id"] for card in info["preset_characters"]] == ["", ""]


# ---------------------------------------------------------------------------
# 9. 房管改绑 / 强制绑定 / 解绑、403、409
# ---------------------------------------------------------------------------


def test_admin_bind_and_unbind_with_permission_gates(tmp_path):
    """房管可代绑与解绑；普通成员调管理接口 403；绑一张已被占用的卡 409。"""
    _write_scenario(tmp_path, [_preset_card(), _preset_card("preset_02", name="调查局探员")])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    code = _room_info(tmp_path, room_id)["room_code"]
    _join(app, 2, code)
    _join(app, 3, code)
    second = _client(app, 2)
    third = _client(app, 3)

    assert _bind_preset(second, room_id, 2, "preset_01").status_code == 200

    admin_path = f"/api/rooms/{room_id}/preset-cards/preset_01/bind"
    # 普通成员不能房管别人。
    denied = third.put(admin_path, json={"user_id": 3}, headers=HEADERS)
    assert denied.status_code == 403

    # 已被占用的卡：房管也不能直接抢，返回 409（要改绑先解绑或让原持有人换卡）。
    occupied = owner.put(admin_path, json={"user_id": 3}, headers=HEADERS)
    assert occupied.status_code == 409
    payload = occupied.get_json()
    assert payload["error"] == "preset_card_in_use"
    assert payload["bound_user_id"] == "2"
    assert payload["preset_card_id"] == "preset_01"
    assert "user2" in payload["message"]
    info = _room_info(tmp_path, room_id)
    assert _preset_of(info, "preset_01")["preset_bound_user_id"] == "2"
    assert _member_of(info, 3).get("character_card") is None

    # 房管强制绑定：先解绑（user_id 为空）再绑给目标玩家，两步都走管理接口。
    released = owner.put(admin_path, json={"user_id": ""}, headers=HEADERS)
    assert released.status_code == 200, released.get_json()
    info = _room_info(tmp_path, room_id)
    assert _preset_of(info, "preset_01")["preset_bound_user_id"] == ""
    assert _member_of(info, 2).get("character_card") is None

    again = owner.put(admin_path, json={"user_id": ""}, headers=HEADERS)
    assert again.status_code == 400
    assert again.get_json()["error"] == "preset_card_not_bound"

    assigned = owner.put(admin_path, json={"user_id": 3}, headers=HEADERS)
    assert assigned.status_code == 200, assigned.get_json()
    info = _room_info(tmp_path, room_id)
    assert _member_of(info, 3)["character_card"]["preset_card_id"] == "preset_01"
    assert _preset_of(info, "preset_01")["preset_bound_user_id"] == "3"
    # 管理面板返回完整卡面与绑定玩家，供房管核对。
    rows = {row["id"]: row for row in assigned.get_json()["data"]["preset_cards"]}
    assert rows["preset_01"]["bound_username"] == "user3"
    assert "attributes" in rows["preset_01"]["sheet"]

    # 房管改绑到另一个玩家：目标玩家原来的卡被释放，新卡上位。
    assert _bind_preset(third, room_id, 3, "preset_02").status_code == 200
    info = _room_info(tmp_path, room_id)
    assert [card["preset_bound_user_id"] for card in info["preset_characters"]] == ["", "3"]


# ---------------------------------------------------------------------------
# 10. 预设卡不能带出房间：幕间成长被拒
# ---------------------------------------------------------------------------


def test_interlude_growth_refused_for_preset_cards(tmp_path):
    """预设卡没有持久成长账本：幕间成长与幕间训练都给出可读拒绝，而不是静默跳过。"""
    from trpg_server import room_interlude

    _write_scenario(tmp_path, [_preset_card(skills=[{"name": "会计", "value": 25}])])
    app = _app(tmp_path)
    owner = _client(app, 1)
    room_id = _create_room(owner)
    _join(app, 2, _room_info(tmp_path, room_id)["room_code"])
    assert _bind_preset(_client(app, 2), room_id, 2, "preset_01").status_code == 200
    enabled = owner.put(
        f"/api/rooms/{room_id}/house-rules",
        json={"house_rules": {"coc7_growth_training": True}},
        headers=HEADERS,
    )
    assert enabled.status_code == 200, enabled.get_json()

    started = owner.post(f"/api/rooms/{room_id}/interlude/start", json={}, headers=HEADERS)

    assert started.status_code == 200, started.get_json()
    errors = (started.get_json()["data"].get("settlement") or {}).get("errors") or []
    assert [row.get("code") for row in errors] == ["preset_card_growth_refused"]
    assert "预设角色卡" in errors[0]["error"]

    # 幕间训练（可选房规）在入口就拒绝，并把原因写给 KP 看。
    ok, message = _console(owner, room_id, "rule train user2 会计 weeks 2 yes")
    assert ok is False
    assert "剧本预设角色卡不能在房间外成长" in message

    # 直接调用也抛同一条可读错误（供工具 / 命令层统一转换成 400）。
    info = _room_info(tmp_path, room_id)
    try:
        room_interlude.train_skill(
            tmp_path / "rooms" / room_id,
            info,
            _member_of(info, 2),
            skill="会计",
            weeks=2,
        )
    except room_interlude.InterludeError as exc:
        assert exc.code == "preset_card_growth_refused"
        assert exc.status == 400
        assert exc.message == "剧本预设角色卡不能在房间外成长"
    else:  # pragma: no cover - 走到这里说明拒绝逻辑被删了
        raise AssertionError("预设角色卡不应允许幕间训练")

    # 被拒之后成员卡与房间副本都没变。
    after = _room_info(tmp_path, room_id)
    assert _skill_value(_member_of(after, 2)["character_card"], "会计") == 25
    assert _skill_value(_preset_of(after, "preset_01")["sheet"], "会计") == 25


# ---------------------------------------------------------------------------
# 三处「自然失败」改成可读拒绝
# ---------------------------------------------------------------------------


def test_export_explains_preset_cards_cannot_leave_the_room(tmp_path):
    """导出接口按 ``preset_`` 前缀识别预设卡，返回 400 + 可读原因，而不是 404「不存在」。"""
    app = _app(tmp_path)
    client = _client(app, 1)

    plain = client.get("/api/characters/preset_01/export")
    gallery = client.get("/api/character-gallery/preset_01/export")

    for response in (plain, gallery):
        assert response.status_code == 400, response.get_json()
        payload = response.get_json()
        assert payload["error"] == "preset_card_not_exportable"
        assert "预设角色卡属于房间" in payload["message"]
        assert payload["preset_card_id"] == "preset_01"

    # 非预设 id 仍走原路径（不存在的普通卡照旧 404）。
    assert client.get("/api/characters/not-exist/export").status_code == 404


def test_archive_skips_preset_cards_explicitly(tmp_path, caplog):
    """归档写模组记录时显式跳过预设卡，并留一条 debug 日志。

    以前它只是「``characters/preset_01.json`` 恰好不存在」才被跳过；这里故意造一份
    同名文件，证明跳过靠的是分支判断而不是文件缺失。
    """
    import logging

    from trpg_server.room_ops.views import _append_character_archive_records

    characters_dir = tmp_path / "characters"
    characters_dir.mkdir(parents=True, exist_ok=True)
    preset_file = characters_dir / "preset_01.json"
    preset_file.write_text(json.dumps({"id": "preset_01", "name": "古董商"}, ensure_ascii=False), encoding="utf-8")
    stored_file = characters_dir / "own_card_1.json"
    stored_file.write_text(json.dumps({"id": "own_card_1", "name": "我自己的卡"}, ensure_ascii=False), encoding="utf-8")

    app = _app(tmp_path)
    info = {
        "id": "r-1",
        "name": "灯屋",
        "scenario_title": "无光的灯塔",
        "members": [
            {
                "user_id": 2,
                "username": "user2",
                "status": "active",
                "is_active": True,
                "character_card": {"id": "preset_01", "name": "古董商", "preset_card_id": "preset_01"},
                "character_state": {"current_san": 50, "initial_san": 55, "max_san": 99},
            },
            {
                "user_id": 3,
                "username": "user3",
                "status": "active",
                "is_active": True,
                "character_card": {"id": "own_card_1", "name": "我自己的卡"},
                "character_state": {"current_san": 50, "initial_san": 55, "max_san": 99},
            },
        ],
    }

    with caplog.at_level(logging.DEBUG, logger="trpg_server.routes.rooms"):
        with app.app_context():
            _append_character_archive_records(info)

    # 预设卡那份「文件」一个字都没被改写。
    assert json.loads(preset_file.read_text(encoding="utf-8")) == {"id": "preset_01", "name": "古董商"}
    # 持久卡照常拿到三行记录。
    stored = json.loads(stored_file.read_text(encoding="utf-8"))
    assert json.loads(stored["experiencedModules"])[0]["name"] == "无光的灯塔"
    # 显式跳过留了痕（而不是靠文件不存在恰好跳过）。
    assert any("跳过预设角色卡的模组记录" in record.getMessage() for record in caplog.records)