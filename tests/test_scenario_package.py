"""剧本包（zip）导出 / 导入 round-trip 与非法包拒绝。

覆盖：
a. 导出带 narrative + 资产的剧本 → zip 内文件齐全、manifest 正确、资产 URL 已重写；
b. 把 zip 导回 → 标题 / 模块数 / 图谱节点边数 / 资产数量一致，且分配到新 id；
c. 非法包（缺 manifest / 缺 scenario.json / zip 炸弹）被拒绝并给可读错误；
d. Skill 脚本产出的包能被导入（真跑一次 build_package.py）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from trpg_server.agents.vector_store import EmbeddedVectorStore
from trpg_server.app_factory import create_app
from trpg_server.scenario_package import (
    MANIFEST_NAME,
    NARRATIVE_NAME,
    PACKAGE_FORMAT,
    README_NAME,
    SCENARIO_NAME,
    PackageError,
    build_scenario_package,
    parse_scenario_package,
)
from trpg_server.scenario_store import load_scenario_record

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "scenario-import" / "scripts"

# 1x1 PNG：资产只要能被原样搬运，内容不重要。
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00"
    b"\x00IEND\xaeB`\x82"
)

SCENARIO_ID = 1111111111111


class FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


class FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "tester", "role": "ADMIN"}


def _write_sample_scenario(root: Path) -> Path:
    """在临时目录里造一个「带图谱 + 封面 + 插图」的剧本，用于导出。"""
    storage = root / f"scenario-{SCENARIO_ID}"
    (storage / "assets" / "maps").mkdir(parents=True)
    (storage / "assets" / "cover.png").write_bytes(PNG_BYTES)
    (storage / "assets" / "maps" / "hall.png").write_bytes(PNG_BYTES + b"hall")
    # 不该进包的目录：历史版本与向量索引。
    (storage / "versions").mkdir()
    (storage / "versions" / "1.0.0.json").write_text("{}", encoding="utf-8")
    (storage / "knowledge-index").mkdir()
    (storage / "knowledge-index" / "1.0.0.json").write_text("[]", encoding="utf-8")

    url = f"/assets/scenarios/{storage.name}/assets/maps/hall.png"
    modules = [
        {"id": "hall", "module_type": "scene", "title": "旧宅大厅", "content": "大厅很暗，墙上有挂画。", "summary": "大厅", "visibility": "public"},
        {"id": "cellar", "module_type": "scene", "title": "地下室", "content": "地下室有一扇铁门。", "summary": "地下室", "visibility": "public"},
        {"id": "escape", "module_type": "ending", "title": "逃出旧宅", "content": "调查员离开旧宅。", "summary": "结局", "visibility": "public", "open_ending": False},
    ]
    scenario = {
        "id": SCENARIO_ID,
        "scenario_version": "1.0.0",
        "title": "旧宅惊魂",
        "author": "Alice",
        "creator_username": "tester",
        "playerCount": 2,
        "ruleset_id": "coc7",
        "cover": f"/assets/scenarios/{storage.name}/assets/cover.png",
        "notes": f"场景参考图：![]({url})",
        "modules": modules,
        "import_mode": "ai",
    }
    (storage / "scenario.json").write_text(json.dumps(scenario, ensure_ascii=False, indent=2), encoding="utf-8")

    narrative = {
        "schema_version": 2,
        "scenario_id": str(SCENARIO_ID),
        "scenario_version": "1.0.0",
        "topology": "linear",
        "start": {"location_id": "hall"},
        "nodes": [
            {"id": "hall", "kind": "location", "title": "旧宅大厅", "body": f"挂画：![]({url})"},
            {"id": "cellar", "kind": "location", "title": "地下室"},
            {"id": "escape", "kind": "ending", "title": "逃出旧宅", "scene_role": "ending"},
            {"id": "butler", "kind": "npc", "title": "管家", "parent": "hall"},
            {"id": "key", "kind": "item", "title": "铜钥匙", "parent": "hall"},
        ],
        "edges": [
            {"id": "e1", "from": "hall", "to": "cellar", "type": "adjacent", "bidirectional": True},
            {"id": "e2", "from": "cellar", "to": "escape", "type": "leads_to"},
            {"id": "e3", "from": "butler", "to": "hall", "type": "inhabits"},
            {"id": "e4", "from": "hall", "to": "key", "type": "contains"},
        ],
    }
    (storage / "narrative.json").write_text(json.dumps(narrative, ensure_ascii=False, indent=2), encoding="utf-8")
    return storage / "scenario.json"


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


def _import_and_publish(client, raw: bytes, filename: str) -> dict:
    started = client.post(
        "/api/scripts/import/bundle",
        data={"file": (BytesIO(raw), filename)},
        headers={"X-CSRF-Token": "csrf"},
        content_type="multipart/form-data",
    )
    assert started.status_code == 201, started.get_json()
    started_data = started.get_json()["data"]
    published = client.post(
        f"/api/scripts/{started_data['scriptId']}/publish",
        json={"jobId": started_data["jobId"]},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert published.status_code == 201, published.get_json()
    return published.get_json()["data"]


def test_export_package_contains_expected_entries_and_rewritten_assets(tmp_path):
    scenarios_dir = tmp_path / "scenarios"
    descriptor = _write_sample_scenario(scenarios_dir)

    raw = build_scenario_package(descriptor, scenarios_dir)
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        names = set(archive.namelist())
        assert {MANIFEST_NAME, SCENARIO_NAME, NARRATIVE_NAME, README_NAME} <= names
        assert {"assets/cover.png", "assets/maps/hall.png"} <= names
        # 历史版本与向量索引不得进包。
        assert not any(name.startswith("versions/") for name in names)
        assert not any(name.startswith("knowledge-index/") for name in names)

        manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
        scenario_text = archive.read(SCENARIO_NAME).decode("utf-8")
        narrative_text = archive.read(NARRATIVE_NAME).decode("utf-8")

    assert manifest["format"] == PACKAGE_FORMAT
    assert manifest["version"] == 1
    assert manifest["exported_at"]
    assert manifest["app_version"]
    assert manifest["asset_count"] == 2

    # 资产引用必须重写成包内相对路径，否则导入后会指向别人目录里的图。
    assert "/assets/scenarios/" not in scenario_text
    assert "/assets/scenarios/" not in narrative_text
    scenario = json.loads(scenario_text)
    assert scenario["cover"] == "assets/cover.png"
    assert "assets/maps/hall.png" in scenario["notes"]
    narrative = json.loads(narrative_text)
    assert "assets/maps/hall.png" in json.dumps(narrative, ensure_ascii=False)


def test_export_import_round_trip(tmp_path):
    scenarios_dir = tmp_path / "scenarios"
    descriptor = _write_sample_scenario(scenarios_dir)
    original = json.loads(descriptor.read_text(encoding="utf-8"))
    original_assets = sorted(
        path.relative_to(descriptor.parent).as_posix()
        for path in (descriptor.parent / "assets").rglob("*")
        if path.is_file()
    )

    app = _create_app(tmp_path, scenarios_dir)
    client = app.test_client()
    _login(client)

    exported = client.get(f"/api/scenarios/{SCENARIO_ID}/export")
    assert exported.status_code == 200
    assert exported.mimetype == "application/zip"
    disposition = exported.headers["Content-Disposition"]
    assert "attachment" in disposition
    assert "filename*=UTF-8''" in disposition and ".zip" in disposition
    raw = exported.get_data()
    parse_scenario_package(raw)  # 导出的包必须能被解析器识别

    published = _import_and_publish(client, raw, "旧宅惊魂.zip")
    new_id = published["id"]
    assert str(new_id) != str(SCENARIO_ID), "导入必须分配新 id，避免覆盖已有剧本"

    new_descriptor = scenarios_dir / f"scenario-{new_id}" / "scenario.json"
    assert new_descriptor.exists()
    imported = load_scenario_record(new_descriptor, scenarios_dir)

    assert imported["title"] == original["title"]
    assert len(imported["modules"]) == len(original["modules"])
    assert imported["cover"] == f"/assets/scenarios/scenario-{new_id}/assets/cover.png"

    imported_assets = sorted(
        path.relative_to(new_descriptor.parent).as_posix()
        for path in (new_descriptor.parent / "assets").rglob("*")
        if path.is_file()
    )
    assert imported_assets == original_assets

    narrative_path = new_descriptor.parent / NARRATIVE_NAME
    assert narrative_path.exists()
    narrative = json.loads(narrative_path.read_text(encoding="utf-8"))
    assert len(narrative["nodes"]) == 5
    assert len(narrative["edges"]) == 4
    assert narrative["scenario_id"] == str(new_id)
    # 图谱里的资源引用同样要映射回新剧本目录。
    assert f"/assets/scenarios/scenario-{new_id}/assets/maps/hall.png" in json.dumps(narrative, ensure_ascii=False)


def test_package_without_narrative_and_assets_round_trips(tmp_path):
    """无图谱、无资产的剧本也要能导出导入（图谱文件可选）。"""
    scenarios_dir = tmp_path / "scenarios"
    storage = scenarios_dir / "scenario-2222222222222"
    storage.mkdir(parents=True)
    (storage / "scenario.json").write_text(
        json.dumps(
            {
                "id": 2222222222222,
                "title": "空白剧本",
                "author": "Bob",
                "playerCount": 1,
                "modules": [{"id": "only", "module_type": "scene", "title": "唯一场景", "content": "什么都没有。"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    raw = build_scenario_package(storage / "scenario.json", scenarios_dir)
    package = parse_scenario_package(raw)
    assert package.narrative is None
    assert package.assets == {}

    app = _create_app(tmp_path, scenarios_dir)
    client = app.test_client()
    _login(client)
    published = _import_and_publish(client, raw, "空白剧本.zip")
    assert published["title"] == "空白剧本"


@pytest.mark.parametrize(
    "make_zip, expected",
    [
        # 缺 manifest.json
        (
            lambda: _zip_bytes({SCENARIO_NAME: json.dumps({"title": "x", "modules": []})}),
            "manifest.json",
        ),
        # manifest 合法但缺 scenario.json
        (
            lambda: _zip_bytes(
                {MANIFEST_NAME: json.dumps({"format": PACKAGE_FORMAT, "version": 1})}
            ),
            "scenario.json",
        ),
        # format 不是剧本包
        (
            lambda: _zip_bytes(
                {
                    MANIFEST_NAME: json.dumps({"format": "foundry-world", "version": 1}),
                    SCENARIO_NAME: json.dumps({"title": "x", "modules": []}),
                }
            ),
            "不是剧本包",
        ),
    ],
)
def test_invalid_package_is_rejected_with_readable_error(tmp_path, make_zip, expected):
    scenarios_dir = tmp_path / "scenarios"
    scenarios_dir.mkdir()
    app = _create_app(tmp_path, scenarios_dir)
    client = app.test_client()
    _login(client)

    response = client.post(
        "/api/scripts/import/bundle",
        data={"file": (BytesIO(make_zip()), "bad.zip")},
        headers={"X-CSRF-Token": "csrf"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400, response.get_json()
    payload = response.get_json()
    assert expected in (payload.get("message") or ""), payload


def test_zip_bomb_entry_is_rejected(tmp_path):
    """高压缩比的大条目按 zip 炸弹拒绝，避免解压把内存吃光。"""
    bomb = _zip_bytes(
        {
            MANIFEST_NAME: json.dumps({"format": PACKAGE_FORMAT, "version": 1}),
            SCENARIO_NAME: json.dumps({"title": "bomb", "modules": []}),
            "assets/huge.bin": b"\0" * (12 * 1024 * 1024),
        }
    )
    with pytest.raises(PackageError) as excinfo:
        parse_scenario_package(bomb)
    assert "压缩比" in str(excinfo.value)


def test_skill_build_package_output_is_importable(tmp_path):
    """真实跑一次 Skill 脚本：文档 → bundle JSON → zip → 站内导入。"""
    bundle = {
        "format": "the-veil-scenario-bundle",
        "format_version": 1,
        "scenario": {"title": "Skill 剧本", "author": "Skill", "playerCount": 2, "notes": "由 skill 打包"},
        "modules": [
            {"id": "hall", "title": "大厅", "module_type": "scene", "content": "大厅很暗。", "keywords": ["大厅"]},
            {"id": "cellar", "title": "地下室", "module_type": "scene", "content": "地下室有铁门。", "keywords": ["地下室"]},
            {"id": "escape", "title": "逃出", "module_type": "ending", "content": "调查员离开。", "keywords": ["逃出"]},
        ],
        "narrative": {
            "topology": "linear",
            "start": {"location_id": "hall"},
            "nodes": [
                {"id": "hall", "kind": "location", "title": "大厅"},
                {"id": "cellar", "kind": "location", "title": "地下室"},
                {"id": "escape", "kind": "ending", "title": "逃出"},
                {"id": "key", "kind": "item", "title": "铜钥匙", "parent": "hall"},
            ],
            "edges": [
                {"from": "hall", "to": "cellar", "type": "adjacent"},
                {"from": "cellar", "to": "escape", "type": "leads_to"},
                {"from": "hall", "to": "key", "type": "contains"},
            ],
        },
    }
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
    package_path = tmp_path / "skill-package.zip"

    built = subprocess.run(
        [sys.executable, str(SKILL_DIR / "build_package.py"), str(bundle_path), "-o", str(package_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    assert package_path.exists()

    checked = subprocess.run(
        [sys.executable, str(SKILL_DIR / "validate_package.py"), str(package_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr

    package = parse_scenario_package(package_path.read_bytes())
    assert package.manifest["format"] == PACKAGE_FORMAT
    assert package.narrative is not None
    assert len(package.narrative["nodes"]) == 4
    assert len(package.narrative["edges"]) == 3

    scenarios_dir = tmp_path / "scenarios"
    scenarios_dir.mkdir()
    app = _create_app(tmp_path, scenarios_dir)
    client = app.test_client()
    _login(client)
    published = _import_and_publish(client, package_path.read_bytes(), "skill-package.zip")

    assert published["title"] == "Skill 剧本"
    assert len(published["modules"]) == 3
    narrative = json.loads(
        (scenarios_dir / f"scenario-{published['id']}" / NARRATIVE_NAME).read_text(encoding="utf-8")
    )
    assert len(narrative["nodes"]) == 4
    assert len(narrative["edges"]) == 3


def test_skill_build_package_generates_graph_skeleton(tmp_path):
    """bundle 完全没给图谱时，脚本要生成「地点 + 结局 + 边」骨架。"""
    bundle = {
        "format": "the-veil-scenario-bundle",
        "scenario": {"title": "无图谱剧本"},
        "modules": [
            {"id": "a", "title": "甲地", "module_type": "scene", "content": "甲地。"},
            {"id": "b", "title": "乙地", "module_type": "scene", "content": "乙地。"},
            {"id": "end", "title": "结束", "module_type": "ending", "content": "结束。"},
        ],
    }
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
    package_path = tmp_path / "skeleton.zip"
    built = subprocess.run(
        [sys.executable, str(SKILL_DIR / "build_package.py"), str(bundle_path), "-o", str(package_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert built.returncode == 0, built.stdout + built.stderr

    package = parse_scenario_package(package_path.read_bytes())
    assert package.narrative is not None
    assert len(package.narrative["nodes"]) >= 3
    assert package.narrative["edges"], "骨架图谱必须有边，否则导入后地点不连通"


def _zip_bytes(entries: dict[str, str | bytes]) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()
