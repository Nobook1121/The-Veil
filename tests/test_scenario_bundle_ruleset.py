"""剧本包导入的规则集归属：先选规则集，再导包。

覆盖：
a. ``GET /api/scenario-import/rulesets`` 只返回已注册规则集的 id / 显示名 / 可用性；
b. 包内 ``scenario.ruleset_id`` 与所选一致 → 导入成功，记录里就是该规则集；
c. 不一致 → 400，且 message 同时说明「包里是什么」与「你选的是什么」，不静默覆盖；
d. 包内缺失 → 用所选写入；
e. 两边都没有 → 用站点默认规则集，并在导入报告里留一条 note；
f. 导出剧本包时一定写入 ``ruleset_id``（含历史剧本缺字段时的补默认值）。
"""
from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from trpg_server.app_factory import create_app
from trpg_server.ruleset import default_ruleset_id
from trpg_server.scenario_package import (
    MANIFEST_NAME,
    PACKAGE_FORMAT,
    PACKAGE_VERSION,
    SCENARIO_NAME,
    build_scenario_package,
)
from trpg_server.scenario_store import load_scenario_record

REGISTERED_RULESET = "coc7"
# 站内没有注册的规则集 id：用来构造「包内声明与所选不一致」的外部包。
FOREIGN_RULESET = "dnd5e"


class FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


class FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "tester", "role": "ADMIN"}


def _create_app(tmp_path: Path, scenarios_dir: Path):
    return create_app(
        {
            "TESTING": True,
            "USER_MANAGER": FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "KNOWLEDGE_BASES_DIR": tmp_path / "kb",
            "ROOMS_DIR": tmp_path / "rooms",
            "SCENARIOS_DIR": scenarios_dir,
            "SCENARIO_IMPORTS_DIR": tmp_path / "imports",
            "VECTOR_BACKEND": "embedded",
            "VECTOR_BACKEND_EXPLICIT": True,
            "EMBEDDED_VECTOR_DB_PATH": tmp_path / "vectors",
            "EMBEDDING_PROVIDER": FakeEmbedding(),
        }
    )


def _login(client):
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")


def _app_with_client(tmp_path: Path):
    scenarios_dir = tmp_path / "scenarios"
    scenarios_dir.mkdir(parents=True, exist_ok=True)
    app = _create_app(tmp_path, scenarios_dir)
    client = app.test_client()
    _login(client)
    return scenarios_dir, client


def _scenario_payload(**overrides) -> dict:
    payload = {
        "title": "旧宅惊魂",
        "author": "Alice",
        "playerCount": 1,
        "scenario_version": "1.0.0",
        "modules": [
            {"id": "hall", "module_type": "scene", "title": "大厅", "content": "大厅很暗。"},
            {"id": "escape", "module_type": "ending", "title": "逃出", "content": "调查员离开了旧宅。"},
        ],
    }
    for key, value in overrides.items():
        if value is None:
            payload.pop(key, None)
        else:
            payload[key] = value
    return payload


def _package_bytes(scenario: dict) -> bytes:
    """手写一个最小剧本包 zip：绕过导出逻辑，才能模拟「包里没有 ruleset_id」的旧包。"""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            MANIFEST_NAME,
            json.dumps({"format": PACKAGE_FORMAT, "version": PACKAGE_VERSION}, ensure_ascii=False),
        )
        archive.writestr(SCENARIO_NAME, json.dumps(scenario, ensure_ascii=False))
    return buffer.getvalue()


def _upload_bundle(client, raw: bytes, filename: str = "剧本包.zip", ruleset: str = ""):
    data: dict = {"file": (BytesIO(raw), filename)}
    if ruleset:
        data["ruleset"] = ruleset
    return client.post(
        "/api/scripts/import/bundle",
        data=data,
        headers={"X-CSRF-Token": "csrf"},
        content_type="multipart/form-data",
    )


def _publish(client, started: dict) -> dict:
    published = client.post(
        f"/api/scripts/{started['scriptId']}/publish",
        json={"jobId": started["jobId"]},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert published.status_code == 201, published.get_json()
    return published.get_json()["data"]


def test_ruleset_endpoint_lists_registered_rulesets(tmp_path):
    _scenarios_dir, client = _app_with_client(tmp_path)

    response = client.get("/api/scenario-import/rulesets")
    assert response.status_code == 200
    items = response.get_json()["data"]

    assert isinstance(items, list) and items, items
    for item in items:
        assert set(item) == {"id", "label", "available"}
        assert item["available"] is True
        assert item["label"]
    assert REGISTERED_RULESET in [item["id"] for item in items]


def test_package_ruleset_matching_selection_imports(tmp_path):
    scenarios_dir, client = _app_with_client(tmp_path)
    raw = _package_bytes(_scenario_payload(ruleset_id=REGISTERED_RULESET))

    started = _upload_bundle(client, raw, ruleset=REGISTERED_RULESET)
    assert started.status_code == 201, started.get_json()
    data = started.get_json()["data"]
    assert data["preview"]["ruleset_id"] == REGISTERED_RULESET
    assert data["preview"]["import_report"]["ruleset"]["source"] == "package"
    assert data["preview"]["import_report"]["notes"] == [
        note for note in data["preview"]["import_report"]["notes"] if "默认规则集" not in note
    ]

    published = _publish(client, data)
    record = load_scenario_record(scenarios_dir / f"scenario-{published['id']}" / SCENARIO_NAME, scenarios_dir)
    assert record["ruleset_id"] == REGISTERED_RULESET


def test_package_ruleset_mismatch_returns_readable_400(tmp_path):
    scenarios_dir, client = _app_with_client(tmp_path)
    raw = _package_bytes(_scenario_payload(ruleset_id=FOREIGN_RULESET))

    response = _upload_bundle(client, raw, ruleset=REGISTERED_RULESET)
    assert response.status_code == 400, response.get_json()
    payload = response.get_json()
    message = payload["message"]
    # 原因必须同时说清「包里是什么」与「你选的是什么」，不能只报一句「不一致」。
    assert FOREIGN_RULESET in message, message
    assert REGISTERED_RULESET in message, message
    # 被拒绝的导入不能留下半个剧本或半个任务。
    assert not list(scenarios_dir.glob("scenario-*"))
    assert client.get("/api/scripts/import/jobs").get_json()["data"] == []


def test_package_without_ruleset_uses_selected(tmp_path):
    scenarios_dir, client = _app_with_client(tmp_path)
    raw = _package_bytes(_scenario_payload())

    response = _upload_bundle(client, raw, ruleset=REGISTERED_RULESET)
    assert response.status_code == 201, response.get_json()
    data = response.get_json()["data"]
    assert data["preview"]["ruleset_id"] == REGISTERED_RULESET
    report = data["preview"]["import_report"]
    assert report["ruleset"] == {
        "id": REGISTERED_RULESET,
        "label": report["ruleset"]["label"],
        "source": "selected",
    }

    published = _publish(client, data)
    record = load_scenario_record(scenarios_dir / f"scenario-{published['id']}" / SCENARIO_NAME, scenarios_dir)
    assert record["ruleset_id"] == REGISTERED_RULESET


def test_package_without_ruleset_anywhere_falls_back_to_default_with_note(tmp_path):
    scenarios_dir, client = _app_with_client(tmp_path)
    raw = _package_bytes(_scenario_payload())
    expected_default = default_ruleset_id()

    response = _upload_bundle(client, raw)
    assert response.status_code == 201, response.get_json()
    data = response.get_json()["data"]
    assert data["preview"]["ruleset_id"] == expected_default
    report = data["preview"]["import_report"]
    assert report["ruleset"]["source"] == "default"
    assert report["ruleset"]["id"] == expected_default
    assert any("默认规则集" in note for note in report["notes"]), report

    published = _publish(client, data)
    record = load_scenario_record(scenarios_dir / f"scenario-{published['id']}" / SCENARIO_NAME, scenarios_dir)
    assert record["ruleset_id"] == expected_default


def test_export_writes_ruleset_id(tmp_path):
    """导出必须带 ruleset_id；历史剧本缺字段时补注册表默认值。"""
    scenarios_dir = tmp_path / "scenarios"
    storage = scenarios_dir / "scenario-3333333333333"
    storage.mkdir(parents=True)
    descriptor = storage / SCENARIO_NAME
    descriptor.write_text(
        json.dumps(_scenario_payload(id=3333333333333, ruleset_id=REGISTERED_RULESET), ensure_ascii=False),
        encoding="utf-8",
    )

    with zipfile.ZipFile(BytesIO(build_scenario_package(descriptor, scenarios_dir))) as archive:
        scenario = json.loads(archive.read(SCENARIO_NAME).decode("utf-8"))
        manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
    assert scenario["ruleset_id"] == REGISTERED_RULESET
    assert manifest["ruleset_id"] == REGISTERED_RULESET

    # 老剧本（以及 camelCase 写法）导出时也要补齐，否则导回去只能在默认规则集下开房。
    for overrides in ({"ruleset_id": None}, {"ruleset_id": None, "rulesetId": REGISTERED_RULESET}):
        legacy_storage = scenarios_dir / "scenario-4444444444444"
        legacy_storage.mkdir(parents=True, exist_ok=True)
        legacy_descriptor = legacy_storage / SCENARIO_NAME
        legacy_descriptor.write_text(
            json.dumps(_scenario_payload(id=4444444444444, **overrides), ensure_ascii=False),
            encoding="utf-8",
        )
        with zipfile.ZipFile(BytesIO(build_scenario_package(legacy_descriptor, scenarios_dir))) as archive:
            legacy_scenario = json.loads(archive.read(SCENARIO_NAME).decode("utf-8"))
        assert legacy_scenario["ruleset_id"] == default_ruleset_id()
        assert "rulesetId" not in legacy_scenario


def test_json_bundle_ruleset_mismatch_is_rejected(tmp_path):
    """JSON 剧本包走同一条规则：包内声明与所选冲突就拒绝，不静默覆盖。"""
    _scenarios_dir, client = _app_with_client(tmp_path)
    bundle = {
        "format": "the-veil-scenario-bundle",
        "format_version": 1,
        "scenario": {"title": "冲突剧本", "author": "Bob", "ruleset_id": FOREIGN_RULESET},
        "modules": [
            {"id": "hall", "title": "大厅", "module_type": "scene", "content": "大厅很暗。"},
            {"id": "escape", "title": "逃出", "module_type": "ending", "content": "逃出旧宅。"},
        ],
        "narrative": {
            "topology": "linear",
            "start": {"location_id": "hall"},
            "nodes": [
                {"id": "hall", "kind": "location", "title": "大厅"},
                {"id": "escape", "kind": "ending", "title": "逃出"},
            ],
            "edges": [{"from": "hall", "to": "escape", "type": "leads_to"}],
        },
    }

    response = _upload_bundle(
        client,
        json.dumps(bundle, ensure_ascii=False).encode("utf-8"),
        filename="bundle.json",
        ruleset=REGISTERED_RULESET,
    )
    assert response.status_code == 400, response.get_json()
    message = response.get_json()["message"]
    assert FOREIGN_RULESET in message and REGISTERED_RULESET in message, message


@pytest.mark.parametrize("ruleset", ["", "no-such-ruleset"])
def test_unknown_or_absent_ruleset_handling(tmp_path, ruleset):
    """空串 = 不指定（走默认）；未注册的 id 直接 400，不静默换成默认。"""
    _scenarios_dir, client = _app_with_client(tmp_path)
    raw = _package_bytes(_scenario_payload())

    response = _upload_bundle(client, raw, ruleset=ruleset)
    if ruleset:
        assert response.status_code == 400, response.get_json()
        assert "no-such-ruleset" in response.get_json()["message"]
    else:
        assert response.status_code == 201, response.get_json()


def test_json_body_ruleset_is_used_for_json_bundle(tmp_path):
    """JSON 剧本包也能在请求体里带 ruleset（Skill/脚本走这条路，不必传表单）。"""
    _scenarios_dir, client = _app_with_client(tmp_path)
    bundle = {
        "format": "the-veil-scenario-bundle",
        "format_version": 1,
        "scenario": {"title": "选中规则集剧本", "author": "Bob"},
        "modules": [
            {"id": "hall", "title": "大厅", "module_type": "scene", "content": "大厅很暗。"},
            {"id": "escape", "title": "逃出", "module_type": "ending", "content": "逃出旧宅。"},
        ],
        "narrative": {
            "topology": "linear",
            "start": {"location_id": "hall"},
            "nodes": [
                {"id": "hall", "kind": "location", "title": "大厅"},
                {"id": "escape", "kind": "ending", "title": "逃出"},
            ],
            "edges": [{"from": "hall", "to": "escape", "type": "leads_to"}],
        },
        "ruleset": REGISTERED_RULESET,
    }

    response = client.post(
        "/api/scripts/import/bundle",
        json=bundle,
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 201, response.get_json()
    data = response.get_json()["data"]
    assert data["preview"]["ruleset_id"] == REGISTERED_RULESET
    assert data["preview"]["import_report"]["ruleset"]["source"] == "selected"
