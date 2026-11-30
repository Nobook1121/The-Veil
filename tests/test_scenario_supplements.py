"""补充材料导入：角色分流、上限、报告与「不传时行为不变」。

这些用例只碰 ``scenario_supplements`` 与导入路由的补充材料分支，不调 AI：
上传 → 落盘 → 解析 → 投影成模块这条链是纯函数组合，可以直接断言。
"""
from __future__ import annotations

import io as _io
import json

import pytest
from flask import Flask

from trpg_server.routes.scenario_imports import bp as scenario_imports_bp
from trpg_server.scenario_supplements import (
    SupplementError,
    build_supplement_report_fields,
    collect_supplement_uploads,
    infer_supplement_role,
    parse_supplement_roles,
    prepare_supplements,
    stage_supplement_sources,
    supplement_modules,
    supplement_warnings,
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path):
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(scenario_imports_bp)
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def _upload(filename: str, payload: bytes):
    return (_io.BytesIO(payload), filename)


def _stage(tmp_path, files, roles=None):
    uploads = collect_supplement_uploads(
        [_UploadFile(name, data) for name, data in files],
        roles,
    )
    return stage_supplement_sources(tmp_path, uploads), uploads


class _UploadFile:
    """最小化的 werkzeug FileStorage 替身，只提供 ``filename`` 与 ``read()``。"""

    def __init__(self, filename: str, payload: bytes) -> None:
        self.filename = filename
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


# ---------------------------------------------------------------------------
# 角色推断与表单解析
# ---------------------------------------------------------------------------


def test_infer_role_from_filename():
    assert infer_supplement_role("KP地图-灯塔.png") == "kp"
    assert infer_supplement_role("主持人笔记.md") == "kp"
    assert infer_supplement_role("gm_mail.png") == "kp"
    assert infer_supplement_role("gmail.png") == "player"
    assert infer_supplement_role("玩家线索-剪报.png") == "player"


def test_parse_roles_supports_json_repeat_and_comma():
    names = ["a.png", "b.png", "c.png"]
    assert parse_supplement_roles(['["kp","player","kp"]'], names) == ["kp", "player", "kp"]
    assert parse_supplement_roles(["kp", "player", "kp"], names) == ["kp", "player", "kp"]
    assert parse_supplement_roles(["kp,player,kp"], names) == ["kp", "player", "kp"]
    # 缺位/非法值回落到文件名推断，长度始终等于文件名数
    assert parse_supplement_roles(["kp"], names) == ["kp", "player", "player"]


# ---------------------------------------------------------------------------
# 上限与安全
# ---------------------------------------------------------------------------


def test_collect_rejects_too_many_and_too_large():
    files = [_UploadFile(f"s{i}.txt", b"x") for i in range(11)]
    with pytest.raises(SupplementError, match="最多"):
        collect_supplement_uploads(files, None)
    with pytest.raises(SupplementError, match="上限"):
        collect_supplement_uploads(
            [_UploadFile("big.txt", b"x" * 32)],
            None,
            max_bytes=16,
        )
    with pytest.raises(SupplementError, match="总大小"):
        collect_supplement_uploads(
            [_UploadFile("a.txt", b"x" * 10), _UploadFile("b.txt", b"y" * 10)],
            None,
            max_total_bytes=15,
        )


def test_collect_rejects_path_traversal():
    with pytest.raises(SupplementError):
        collect_supplement_uploads([_UploadFile("../evil.txt", b"x")], None)


# ---------------------------------------------------------------------------
# 解析与投影
# ---------------------------------------------------------------------------


def test_kp_note_becomes_kp_only_module(tmp_path):
    entries, uploads = _stage(tmp_path, [("KP真相笔记.md", "真相：灯塔看守人是凶手。".encode("utf-8"))])
    results = prepare_supplements(tmp_path, {"supplements": entries})
    modules = supplement_modules(results)

    assert len(modules) == 1
    module = modules[0]
    assert module["visibility"] == "kp_only"
    assert module["module_type"] == "background"
    assert "灯塔看守人是凶手" in module["content"]
    assert (module.get("metadata") or {}).get("supplement_role") == "kp"


def test_player_handout_becomes_public_module(tmp_path):
    entries, _upload_list = _stage(
        tmp_path,
        [("玩家线索-收据.txt", "收据：四十三美元，灯塔维护基金。".encode("utf-8"))],
        ['["player"]'],
    )
    results = prepare_supplements(tmp_path, {"supplements": entries})
    modules = supplement_modules(results)

    assert len(modules) == 1
    assert modules[0]["visibility"] == "public"
    assert modules[0]["module_type"] == "handout"


def test_kp_map_gets_flag_and_asset(tmp_path):
    png = b"PNGDATA-lighthouse-map"
    entries, _upload_list = _stage(tmp_path, [("KP地图.png", png)], ['["kp"]'])
    results = prepare_supplements(tmp_path, {"supplements": entries})
    modules = supplement_modules(results)

    assert len(modules) == 1
    module = modules[0]
    assert module["visibility"] == "kp_only"
    assert (module.get("metadata") or {}).get("supplement_map") is True
    assert (module.get("metadata") or {}).get("asset", "").startswith("assets/")
    assert (tmp_path / "source" / "supplements" / entries[0]["stored_name"]).is_file()


def test_video_is_unparsed_with_warning(tmp_path):
    entries, _upload_list = _stage(tmp_path, [("守秘人讲解.mp4", b"fake-video")])
    results = prepare_supplements(tmp_path, {"supplements": entries}, )
    modules = supplement_modules(results)

    # 不生成空模块，但要在报告与警告里出现
    assert modules == []
    fields = build_supplement_report_fields(results)
    assert fields["supplements_unparsed"] == 1
    assert any("未解析" in message for message in supplement_warnings(results))


def test_report_counts(tmp_path):
    entries, _upload_list = _stage(
        tmp_path,
        [
            ("KP笔记.md", "真相".encode("utf-8")),
            ("玩家来信.txt", "亲爱的调查员".encode("utf-8")),
            ("讲解.mp4", b"v"),
        ],
        ['["kp","player","player"]'],
    )
    results = prepare_supplements(tmp_path, {"supplements": entries})
    fields = build_supplement_report_fields(results)

    assert fields["kp_modules"] == 1
    assert fields["player_handouts"] == 1
    assert fields["supplements_unparsed"] == 1


# ---------------------------------------------------------------------------
# 路由：不传补充材料时行为不变
# ---------------------------------------------------------------------------


def test_create_import_without_supplements_keeps_metadata(monkeypatch, tmp_path):
    """不传 supplements 时，job metadata 与改前一致（没有 supplements 键）。"""
    captured: dict = {}

    class _Store:
        root = str(tmp_path)

        def active_for_owner(self, owner_id):
            return None

        def create(self, owner_id=None, filename=None, metadata=None):
            captured["metadata"] = dict(metadata or {})
            return {"id": "job-1", "script_id": 7, "owner_id": owner_id}

        def update(self, job_id, **kwargs):
            captured["update"] = kwargs
            return {"id": job_id, **kwargs}

    app = Flask(__name__)
    app.secret_key = "test"
    app.config["SCENARIO_IMPORT_MAX_BYTES"] = 10 * 1024 * 1024
    app.extensions["scenario_import_store"] = _Store()
    app.register_blueprint(scenario_imports_bp)
    submitted: list[str] = []
    monkeypatch.setattr("trpg_server.routes.scenario_imports.submit_import_job", lambda _app, job_id: submitted.append(job_id))

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "tester"
            sess["role"] = "OWNER"
        response = client.post(
            "/api/scripts/import",
            data={"file": _upload("剧本.txt", "第一章 灯塔".encode("utf-8")), "mode": "direct"},
            content_type="multipart/form-data",
        )

    assert response.status_code in {200, 202}, response.get_data(as_text=True)
    assert "supplements" not in captured["metadata"]
    assert submitted == ["job-1"]


def test_create_import_with_supplements_records_manifest(monkeypatch, tmp_path):
    captured: dict = {}

    class _Store:
        root = str(tmp_path)

        def active_for_owner(self, owner_id):
            return None

        def create(self, owner_id=None, filename=None, metadata=None):
            # 路由会在 create 之后把 supplements 清单追加进同一个 metadata 对象，
            # 这里必须保存引用而不是当场的浅拷贝。
            captured["metadata"] = metadata if metadata is not None else {}
            return {"id": "job-2", "script_id": 8, "owner_id": owner_id}

        def update(self, job_id, **kwargs):
            captured["update"] = kwargs
            return {"id": job_id, **kwargs}

        def get(self, job_id):
            return {"id": job_id, "stage_meta": {}}

    app = Flask(__name__)
    app.secret_key = "test"
    app.config["SCENARIO_IMPORT_MAX_BYTES"] = 10 * 1024 * 1024
    app.extensions["scenario_import_store"] = _Store()
    app.register_blueprint(scenario_imports_bp)
    submitted: list[str] = []
    monkeypatch.setattr("trpg_server.routes.scenario_imports.submit_import_job", lambda _app, job_id: submitted.append(job_id))

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "tester"
            sess["role"] = "OWNER"
        response = client.post(
            "/api/scripts/import",
            data={
                "file": _upload("剧本.txt", "第一章 灯塔".encode("utf-8")),
                "mode": "direct",
                "supplements": [_upload("KP笔记.md", "真相".encode("utf-8"))],
                "supplement_roles": json.dumps(["kp"]),
            },
            content_type="multipart/form-data",
        )

    assert response.status_code in {200, 202}, response.get_data(as_text=True)
    entries = captured["metadata"].get("supplements")
    assert isinstance(entries, list) and len(entries) == 1
    assert entries[0]["role"] == "kp"
    assert (tmp_path / "job-2" / "source" / "supplements" / entries[0]["stored_name"]).is_file()
