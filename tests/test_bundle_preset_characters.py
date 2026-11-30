"""剧本包 zip 携带**预设角色卡**（``scenario.preset_characters[]``）的端到端验收。

背景：站内导入**素材包**时，``.xlsx`` 人物卡会被 ``scenario_supplements`` 解析成剧本
的预设角色卡；而 Skill 产出的 ``.veil-scenario.zip`` 走的是另一条路
（``scenario_package.parse_scenario_package`` → ``prepare_package_scenario``），这条路上
原来看不到这个字段，Skill 解析出来的人物卡就整批丢了。

这组用例钉住四件事：

1. 包里带 ``preset_characters`` → 导入后的剧本记录里有卡，导入报告单独计数；
2. 缺 ``id`` 的卡被补成稳定 id（``preset_01``），无 ``name`` 的坏卡被丢弃；
3. **AI 永远看不到**：卡不进 ``modules``、不进知识块、不进触发器、不进图谱——
   这是「预设卡不是剧本正文」的唯一硬约束；
4. 不含该字段的旧包行为一字不变。

另外真跑一次 ``skills/scenario-import/scripts/build_package.py`` 与
``validate_bundle.py``，确认 Skill 侧把顶层 ``preset_characters`` 写进包内
``scenario.json``，且坏卡在交付前就报 ERROR。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

from trpg_server.agents.knowledge_base import load_knowledge_index
from trpg_server.app_factory import create_app
from trpg_server.scenario_package import (
    MANIFEST_NAME,
    NARRATIVE_NAME,
    PACKAGE_FORMAT,
    PACKAGE_VERSION,
    SCENARIO_NAME,
    parse_scenario_package,
)
from trpg_server.scenario_store import load_scenario_record

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "scenario-import" / "scripts"
HEADERS = {"X-CSRF-Token": "csrf"}


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


class FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


class FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "tester", "role": "ADMIN"}


def _preset_card(card_id="preset_01", name="古董商", strength=65):
    """剧本侧预设卡：带完整属性与技能，形状与 xlsx 解析结果一致。"""
    return {
        "id": card_id,
        "name": name,
        "rulesetId": "coc7",
        "occupationName": name,
        "age": 39,
        "attributes": {
            "STR": strength,
            "DEX": 75,
            "POW": 55,
            "CON": 55,
            "APP": 60,
            "EDU": 75,
            "SIZ": 55,
            "INT": 55,
            "LUC": 0,
            "AGE": 39,
        },
        "maxHp": 11,
        "currentHp": 11,
        "initialSan": 55,
        "currentSan": 55,
        "skills": [{"name": "会计", "value": 25}, {"name": "侦查", "value": 50}],
    }


def _scenario_payload(presets=None, *, title="无光的灯塔"):
    payload = {
        "id": 9191919191919,
        "scenario_version": "1.0.0",
        "title": title,
        "author": "Skill",
        "playerCount": 2,
        "ruleset_id": "coc7",
        "modules": [
            {"id": "tower", "module_type": "scene", "title": "灯塔", "content": "雾里只有灯塔。", "summary": "开场"},
            {"id": "escape", "module_type": "ending", "title": "离开", "content": "调查员离开灯塔。", "summary": "结局"},
        ],
    }
    if presets is not None:
        payload["preset_characters"] = presets
    return payload


def _narrative_payload():
    return {
        "schema_version": 2,
        "topology": "linear",
        "start": {"location_id": "tower"},
        "nodes": [
            {"id": "tower", "kind": "location", "title": "灯塔"},
            {"id": "escape", "kind": "ending", "title": "离开", "scene_role": "ending"},
        ],
        "edges": [{"from": "tower", "to": "escape", "type": "leads_to"}],
    }


def _zip_bytes(scenario: dict, narrative: dict | None = None) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            MANIFEST_NAME,
            json.dumps({"format": PACKAGE_FORMAT, "version": PACKAGE_VERSION}, ensure_ascii=False),
        )
        archive.writestr(SCENARIO_NAME, json.dumps(scenario, ensure_ascii=False))
        if narrative is not None:
            archive.writestr(NARRATIVE_NAME, json.dumps(narrative, ensure_ascii=False))
    return buffer.getvalue()


def _app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "USER_MANAGER": FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "KNOWLEDGE_BASES_DIR": tmp_path / "kb",
            "ROOMS_DIR": tmp_path / "rooms",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "SCENARIO_IMPORTS_DIR": tmp_path / "imports",
            "VECTOR_BACKEND": "embedded",
            "VECTOR_BACKEND_EXPLICIT": True,
            "EMBEDDED_VECTOR_DB_PATH": tmp_path / "vectors",
            "EMBEDDING_PROVIDER": FakeEmbedding(),
        }
    )


def _client(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")
    return client


def _start_import(client, raw: bytes, filename: str = "剧本.veil-scenario.zip") -> dict:
    response = client.post(
        "/api/scripts/import/bundle",
        data={"file": (BytesIO(raw), filename)},
        headers=HEADERS,
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]


def _publish(client, data: dict) -> dict:
    response = client.post(
        f"/api/scripts/{data['scriptId']}/publish",
        json={"jobId": data["jobId"]},
        headers=HEADERS,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]


def _knowledge_texts(tmp_path: Path, script_id) -> list[str]:
    descriptor = tmp_path / "scenarios" / f"scenario-{script_id}" / "scenario.json"
    chunks = load_knowledge_index(descriptor, "1.0.0")
    assert chunks, "发布后应写出知识索引，否则这条断言没有意义"
    return [f"{chunk.text} {chunk.chunk_id}" for chunk in chunks]


# ---------------------------------------------------------------------------
# 1. 包内预设卡：导入 / 发布后都在，且报告计数正确
# ---------------------------------------------------------------------------


def test_package_preset_characters_land_in_scenario(tmp_path):
    scenario = _scenario_payload([_preset_card(), _preset_card("preset_02", "海洋生物学家", 45)])
    raw = _zip_bytes(scenario, _narrative_payload())

    # 解析层：``ScenarioPackage.scenario`` 是整份 scenario.json，不该把字段过滤掉。
    package = parse_scenario_package(raw)
    assert [card["id"] for card in package.scenario["preset_characters"]] == ["preset_01", "preset_02"]

    app = _app(tmp_path)
    client = _client(app)
    data = _start_import(client, raw)

    preview = data["preview"]
    assert [card["name"] for card in preview["preset_characters"]] == ["古董商", "海洋生物学家"]
    assert preview["import_report"]["preset_characters"] == 2
    assert preview["import_report"]["warnings"] == []

    published = _publish(client, data)
    assert [card["name"] for card in published["preset_characters"]] == ["古董商", "海洋生物学家"]

    # 落盘的剧本记录里也是完整卡面（不是只有 name 的壳）。
    record = load_scenario_record(
        tmp_path / "scenarios" / f"scenario-{published['id']}" / "scenario.json",
        tmp_path / "scenarios",
    )
    presets = record["preset_characters"]
    assert [card["id"] for card in presets] == ["preset_01", "preset_02"]
    assert presets[0]["attributes"]["STR"] == 65
    assert presets[1]["attributes"]["STR"] == 45
    assert presets[0]["skills"][1] == {"name": "侦查", "value": 50}
    assert record["import_report"]["preset_characters"] == 2


def test_package_preset_characters_are_invisible_to_ai(tmp_path):
    """预设卡不进模块 / 知识块 / 触发器 / 图谱：AI KP 任何检索路径都拿不到它们。"""
    scenario = _scenario_payload([_preset_card(name="幽灵调查员")])
    raw = _zip_bytes(scenario, _narrative_payload())
    app = _app(tmp_path)
    client = _client(app)
    published = _publish(client, _start_import(client, raw))

    dump = json.dumps(published, ensure_ascii=False)
    assert "幽灵调查员" in dump, "剧本记录里必须有这张卡，否则下面「别处都没有」的断言不算数"

    # 模块（世界书 / 知识块的来源）里没有卡面，也没有卡的 id。
    for module in published["modules"]:
        text = json.dumps(module, ensure_ascii=False)
        assert "幽灵调查员" not in text
        assert "preset_01" not in text

    # 触发器与图谱里也没有它。
    narrative_path = tmp_path / "scenarios" / f"scenario-{published['id']}" / NARRATIVE_NAME
    narrative = json.loads(narrative_path.read_text(encoding="utf-8"))
    non_module_dump = json.dumps(narrative, ensure_ascii=False) + json.dumps(
        published.get("triggers") or [], ensure_ascii=False
    )
    assert "幽灵调查员" not in non_module_dump
    assert "preset_01" not in non_module_dump

    # 知识索引（向量库的来源）里也没有它。
    for text in _knowledge_texts(tmp_path, published["id"]):
        assert "幽灵调查员" not in text
        assert "preset_01" not in text


# ---------------------------------------------------------------------------
# 2. 归一化：缺 id 补稳定 id，无名坏卡丢弃，未解析卡不静默消失
# ---------------------------------------------------------------------------


def test_card_without_id_gets_stable_preset_id(tmp_path):
    cards = [
        {"name": "无编号调查员", "rulesetId": "coc7"},
        _preset_card("preset_07", "有编号调查员"),
    ]
    raw = _zip_bytes(_scenario_payload(cards), _narrative_payload())
    client = _client(_app(tmp_path))
    preview = _start_import(client, raw)["preview"]

    assert [card["id"] for card in preview["preset_characters"]] == ["preset_01", "preset_07"]
    assert [card["name"] for card in preview["preset_characters"]] == ["无编号调查员", "有编号调查员"]


def test_card_without_name_is_dropped(tmp_path):
    cards = [_preset_card(), {"id": "preset_02", "attributes": {"STR": 50}}, "不是对象"]
    raw = _zip_bytes(_scenario_payload(cards), _narrative_payload())
    app = _app(tmp_path)
    client = _client(app)
    data = _start_import(client, raw)

    preview = data["preview"]
    assert [card["name"] for card in preview["preset_characters"]] == ["古董商"]
    # 报告按「真正落盘的卡」计数，坏卡不会让计数虚高。
    assert preview["import_report"]["preset_characters"] == 1
    # 丢掉的两张（无 name 的对象、不是对象的条目）要在报告里点名，不能静默。
    warnings = preview["import_report"]["warnings"]
    assert any("缺少 name" in message and "2 张" in message for message in warnings), warnings

    published = _publish(client, data)
    assert [card["id"] for card in published["preset_characters"]] == ["preset_01"]


def test_unparsed_card_keeps_filename_and_is_reported(tmp_path):
    """打包环境没有 xlsx 解析器时 Skill 交的是 ``{"name": 文件名, "unparsed": true}``。

    这类卡**不能悄悄消失**：卡要进剧本记录，导入报告要提醒用户去站内补卡面。
    """
    cards = [{"name": "古董商.xlsx", "unparsed": True}, _preset_card("preset_02", "海洋生物学家")]
    raw = _zip_bytes(_scenario_payload(cards), _narrative_payload())
    client = _client(_app(tmp_path))
    preview = _start_import(client, raw)["preview"]

    assert [card["name"] for card in preview["preset_characters"]] == ["古董商.xlsx", "海洋生物学家"]
    assert preview["preset_characters"][0]["unparsed"] is True
    assert preview["import_report"]["preset_characters"] == 2
    warnings = preview["import_report"]["warnings"]
    assert any("古董商.xlsx" in message and "只有文件名" in message for message in warnings), warnings


# ---------------------------------------------------------------------------
# 3. 站内导出 → 导入 round-trip：预设卡连同卡面上的资源引用一起还原
# ---------------------------------------------------------------------------


PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00"
    b"\x00IEND\xaeB`\x82"
)


def test_station_export_round_trips_preset_characters(tmp_path):
    """站内导出的包也要带上预设卡（与 Skill 打的包同一条契约）。"""
    from trpg_server.scenario_package import build_scenario_package

    scenarios_dir = tmp_path / "scenarios"
    storage = scenarios_dir / "scenario-3333333333333"
    (storage / "assets").mkdir(parents=True)
    (storage / "assets" / "portrait.png").write_bytes(PNG_BYTES)
    card = _preset_card()
    # 卡面上的立绘是站内地址：导出改写成包内相对路径，导入再拼回新剧本目录。
    card["portrait"] = f"/assets/scenarios/{storage.name}/assets/portrait.png"
    (storage / "scenario.json").write_text(
        json.dumps(_scenario_payload([card], title="导出剧本"), ensure_ascii=False), encoding="utf-8"
    )

    raw = build_scenario_package(storage / "scenario.json", scenarios_dir)
    package = parse_scenario_package(raw)
    exported = package.scenario["preset_characters"]
    assert [item["name"] for item in exported] == ["古董商"]
    assert exported[0]["portrait"] == "assets/portrait.png"
    assert package.manifest["preset_character_count"] == 1

    client = _client(_app(tmp_path))
    published = _publish(client, _start_import(client, raw, "导出剧本.zip"))
    presets = published["preset_characters"]
    assert [item["id"] for item in presets] == ["preset_01"]
    assert presets[0]["attributes"]["STR"] == 65
    assert presets[0]["portrait"] == f"/assets/scenarios/scenario-{published['id']}/assets/portrait.png"


# ---------------------------------------------------------------------------
# 4. 不带该字段的旧包：行为一字不变
# ---------------------------------------------------------------------------


def test_package_without_preset_characters_is_unchanged(tmp_path):
    raw = _zip_bytes(_scenario_payload(), _narrative_payload())
    app = _app(tmp_path)
    client = _client(app)
    data = _start_import(client, raw)

    assert "preset_characters" not in data["preview"]
    assert data["preview"]["import_report"]["preset_characters"] == 0

    published = _publish(client, data)
    assert "preset_characters" not in published
    assert published["import_report"]["preset_characters"] == 0
    assert published["modules"], "旧包照旧导入了模块"


# ---------------------------------------------------------------------------
# 5. Skill 脚本：build_package.py 写进包，validate_bundle.py 拦住坏卡
# ---------------------------------------------------------------------------


def _skill_bundle(presets) -> dict:
    return {
        "format": "the-veil-scenario-bundle",
        "format_version": 1,
        "scenario": {"title": "Skill 预设卡剧本", "author": "Skill", "playerCount": 2},
        "preset_characters": presets,
        "modules": [
            {"id": "tower", "title": "灯塔", "module_type": "scene", "content": "雾里只有灯塔。", "keywords": ["灯塔"]},
            {"id": "escape", "title": "离开", "module_type": "ending", "content": "调查员离开。", "keywords": ["离开"]},
        ],
        "narrative": {
            "topology": "linear",
            "start": {"location_id": "tower"},
            "nodes": [
                {"id": "tower", "kind": "location", "title": "灯塔"},
                {"id": "escape", "kind": "ending", "title": "离开"},
            ],
            "edges": [{"from": "tower", "to": "escape", "type": "leads_to"}],
        },
    }


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    # PYTHONIOENCODING：Windows 控制台默认 cp936，脚本输出的中文会变成乱码，
    # 断言「报告里写了哪句话」就会读不到。
    return subprocess.run(
        [sys.executable, str(SKILL_DIR / script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=120,
    )


def test_skill_package_carries_preset_characters(tmp_path):
    """build_package.py 把顶层 ``preset_characters`` 原样写进包内 scenario.json。"""
    bundle = _skill_bundle(
        [
            {"name": "无编号调查员", "rulesetId": "coc7", "attributes": {"STR": 65}},
            _preset_card("preset_02", "海洋生物学家", 45),
        ]
    )
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
    package_path = tmp_path / "skill-presets.zip"

    checked = _run_script("validate_bundle.py", str(bundle_path), "--json")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    report = json.loads(checked.stdout)
    assert report["stats"]["preset_characters"] == 2
    assert report["errors"] == []

    built = _run_script("build_package.py", str(bundle_path), "-o", str(package_path))
    assert built.returncode == 0, built.stdout + built.stderr
    assert package_path.exists()

    package = parse_scenario_package(package_path.read_bytes())
    presets = package.scenario["preset_characters"]
    # 缺 id 的第一张卡由脚本补成 preset_01（与站内口径一致）。
    assert [card["id"] for card in presets] == ["preset_01", "preset_02"]
    assert [card["name"] for card in presets] == ["无编号调查员", "海洋生物学家"]
    assert package.manifest["preset_character_count"] == 2
    # 卡不进模块。
    assert not any("preset_" in json.dumps(module, ensure_ascii=False) for module in package.scenario["modules"])

    # 这个包能直接导进站内。
    app = _app(tmp_path)
    client = _client(app)
    published = _publish(client, _start_import(client, package_path.read_bytes(), "skill-presets.zip"))
    assert [card["name"] for card in published["preset_characters"]] == ["无编号调查员", "海洋生物学家"]
    assert published["import_report"]["preset_characters"] == 2


def test_skill_bundle_with_nameless_card_fails_validation(tmp_path):
    """无 name 的坏卡必须报 ERROR（不是静默丢弃），修好之前不许交付。"""
    bundle = _skill_bundle([{"id": "preset_09", "attributes": {"STR": 50}}])
    bundle_path = tmp_path / "bad.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")

    checked = _run_script("validate_bundle.py", str(bundle_path), "--json")
    assert checked.returncode == 1, checked.stdout + checked.stderr
    report = json.loads(checked.stdout)
    assert report["stats"]["preset_characters"] == 0
    messages = " ".join(item["message"] for item in report["errors"])
    assert "name" in messages

    # --fix 的输出里这张卡确实被丢掉了（而不是留在包里当空壳）。
    fixed_path = tmp_path / "bad.fixed.json"
    fixed = _run_script("validate_bundle.py", str(bundle_path), "--fix", "-o", str(fixed_path))
    assert fixed.returncode == 1
    written = json.loads(fixed_path.read_text(encoding="utf-8"))
    assert written["preset_characters"] == []
    assert "preset_characters" not in written["scenario"]


def test_skill_bundle_duplicate_preset_id_fails_validation(tmp_path):
    bundle = _skill_bundle([_preset_card("preset_01", "甲"), _preset_card("preset_01", "乙")])
    bundle_path = tmp_path / "dup.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")

    checked = _run_script("validate_bundle.py", str(bundle_path), "--json")
    assert checked.returncode == 1, checked.stdout + checked.stderr
    report = json.loads(checked.stdout)
    assert report["stats"]["preset_characters"] == 1
    assert any("重复" in item["message"] for item in report["errors"])


def test_skill_bundle_without_presets_is_unchanged(tmp_path):
    """不带预设卡的旧 bundle：包里没有该字段，脚本照常成功。"""
    bundle_path = tmp_path / "plain.json"
    bundle_path.write_text(json.dumps(_skill_bundle([]), ensure_ascii=False), encoding="utf-8")
    package_path = tmp_path / "plain.zip"

    built = _run_script("build_package.py", str(bundle_path), "-o", str(package_path))
    assert built.returncode == 0, built.stdout + built.stderr
    package = parse_scenario_package(package_path.read_bytes())
    assert "preset_characters" not in package.scenario
    assert package.manifest["preset_character_count"] == 0
