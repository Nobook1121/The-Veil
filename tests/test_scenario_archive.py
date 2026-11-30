"""素材包导入：解压安全、主文档候选、补充材料归类，以及整条 ``/import/archive`` 链路。

三块分别验证：

- :mod:`trpg_server.scenario_archive` 的「解开」这一层——标准结构能解、能挑出 PDF 主文档，
  而路径穿越 / 绝对路径 / 符号链接 / 超数量 / 超体积一律拒绝并给出可读原因；
- 多候选时**不瞎猜**：返回候选清单，由用户选定后带 ``main`` + ``job`` 续传同一个任务；
- 归类规则：图片、xlsx 人物卡、文本各自落到对应的补充材料角色，走既有落盘清单。

所有外部依赖都是桩：AI 全链路用 ``_run_ai`` 替身，向量用固定维度的假 embedding。
"""
from __future__ import annotations

import io
import time
import zipfile

import pytest

from trpg_server.app_factory import create_app
from trpg_server.routes.scenario_import_archives import archive_entry_kind
from trpg_server.scenario_archive import (
    ArchiveError,
    extract_archive,
    is_archive,
    main_document_payload,
    pick_main_document,
)
from trpg_server.scenario_archive import _load_py7zr, find_seven_zip_executable
from trpg_server import scenario_archive
from trpg_server.routes import scenario_import_archives as archive_routes
from trpg_server.scenario_import_pipeline import ScenarioImportPipeline

CSRF = {"X-CSRF-Token": "csrf"}

PNG = b"\x89PNG\r\n\x1a\n" + b"png-bytes" * 8
XLSX = b"PK\x03\x04" + b"xlsx-bytes" * 8
SAMPLE_MARKDOWN = "# 无光的灯塔\n\n玩家在罗克波特登岛，灯塔已经熄灭三年。\n\n## 航标岛\n\n守塔人不在。\n".encode("utf-8")


# ---------------------------------------------------------------------------
# 造包工具
# ---------------------------------------------------------------------------


def zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def sample_package(*, main_name: str = "无光的灯塔.md", main_payload: bytes = SAMPLE_MARKDOWN) -> bytes:
    """与真实模组包同构：主剧本 + ``附件/`` 图片 + ``预设人物卡/`` xlsx。"""
    return zip_bytes(
        {
            f"无光的灯塔/{main_name}": main_payload,
            "无光的灯塔/附件/材料1.png": PNG,
            "无光的灯塔/附件/罗克波特地图.png": PNG,
            "无光的灯塔/预设人物卡/古董商.xlsx": XLSX,
        }
    )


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


@pytest.fixture()
def app(tmp_path):
    return create_app(
        {
            "TESTING": True,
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


@pytest.fixture()
def client(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")
    return client


def wait_job(client, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"/api/scripts/import/{job_id}").get_json()["data"]
        if job.get("status") in {"done", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    return job


def post_archive(client, payload: bytes, filename: str, **fields):
    data = {"file": (io.BytesIO(payload), filename), **{k: str(v) for k, v in fields.items()}}
    return client.post("/api/scripts/import/archive", data=data, headers=CSRF)


# ---------------------------------------------------------------------------
# 解压与主文档识别
# ---------------------------------------------------------------------------


def test_is_archive_accepts_zip_and_7z_only():
    assert is_archive("模组包.zip")
    assert is_archive("模组包.7Z")
    assert not is_archive("模组包.rar")
    assert not is_archive("剧本.pdf")
    assert not is_archive("")


def test_zip_extracts_sample_structure_and_spots_main_pdf(tmp_path):
    payload = zip_bytes(
        {
            "无光的灯塔/无光的灯塔.pdf": b"%PDF-1.4" + b"script" * 200,
            "无光的灯塔/附件/材料1.png": PNG,
            "无光的灯塔/附件/航标岛地图.png": PNG,
            "无光的灯塔/预设人物卡/古董商.xlsx": XLSX,
            # macOS 打包残留不该成为候选
            "__MACOSX/._无光的灯塔.pdf": b"junk",
        }
    )
    target = tmp_path / "extract"
    paths = extract_archive(payload, "无光的灯塔.zip", target)

    assert "无光的灯塔/无光的灯塔.pdf" in paths
    assert "无光的灯塔/附件/材料1.png" in paths
    assert "无光的灯塔/预设人物卡/古董商.xlsx" in paths
    assert not [path for path in paths if path.startswith("__MACOSX")]
    assert (target / "无光的灯塔" / "无光的灯塔.pdf").stat().st_size == 8 + 6 * 200

    sizes = {rel: (target / rel).stat().st_size for rel in paths}
    candidates = main_document_payload(paths, sizes)
    assert [item["path"] for item in candidates] == ["无光的灯塔/无光的灯塔.pdf"]
    assert candidates[0]["name"] == "无光的灯塔.pdf"
    assert candidates[0]["size"] == 8 + 6 * 200


def test_pick_main_document_returns_all_candidates_instead_of_guessing(tmp_path):
    target = tmp_path / "extract"
    paths = extract_archive(
        zip_bytes(
            {
                "包/正文.pdf": b"p" * 400,
                "包/附录.pdf": b"p" * 40,
                "包/笔记.txt": b"n" * 10,
                "包/封面.png": PNG,
            }
        ),
        "pack.zip",
        target,
    )
    sizes = {rel: (target / rel).stat().st_size for rel in paths}

    # 体积降序；图片不入候选；三份文档都要交回调用方（不能只挑一份）
    assert pick_main_document(paths, sizes=sizes) == ["包/正文.pdf", "包/附录.pdf", "包/笔记.txt"]


def test_zip_rejects_path_traversal(tmp_path):
    payload = zip_bytes({"../evil.pdf": b"x"})
    with pytest.raises(ArchiveError) as info:
        extract_archive(payload, "evil.zip", tmp_path / "out")
    assert "向上跳转" in str(info.value)
    assert not (tmp_path / "evil.pdf").exists()

    nested = zip_bytes({"无光的灯塔/../../evil.pdf": b"x"})
    with pytest.raises(ArchiveError):
        extract_archive(nested, "evil.zip", tmp_path / "out2")


def test_zip_rejects_absolute_paths(tmp_path):
    for name in ("/etc/passwd", "C:/evil.pdf", "\\\\server\\share\\evil.pdf"):
        payload = zip_bytes({name: b"x"})
        with pytest.raises(ArchiveError) as info:
            extract_archive(payload, "abs.zip", tmp_path / "out")
        assert "绝对路径" in str(info.value)


def test_zip_rejects_symlink_entries(tmp_path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("link.pdf")
        info.external_attr = (0o120777 & 0xFFFF) << 16  # S_IFLNK
        archive.writestr(info, "/etc/passwd")
    with pytest.raises(ArchiveError) as info:
        extract_archive(buffer.getvalue(), "link.zip", tmp_path / "out")
    assert "符号链接" in str(info.value)


def test_zip_rejects_too_many_files_and_oversized_packs(tmp_path):
    many = zip_bytes({f"包/{index}.txt": b"x" for index in range(5)})
    with pytest.raises(ArchiveError) as info:
        extract_archive(many, "many.zip", tmp_path / "a", max_files=4)
    assert "文件太多" in str(info.value)

    big = zip_bytes({"包/大.pdf": b"x" * 4096})
    with pytest.raises(ArchiveError) as info:
        extract_archive(big, "big.zip", tmp_path / "b", max_total_bytes=1024)
    assert "上限" in str(info.value)


def test_seven_zip_without_any_backend_gives_readable_error(tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_archive, "_load_py7zr", lambda: None)
    monkeypatch.setattr(scenario_archive, "find_seven_zip_executable", lambda: "")
    assert scenario_archive.seven_zip_backend() == ""

    with pytest.raises(ArchiveError) as info:
        extract_archive(b"7z\xbc\xaf\x27\x1c-not-really", "无光的灯塔.7z", tmp_path / "out")
    message = str(info.value)
    # 必须是「怎么办」而不是 ImportError：告诉用户解压后重打成 zip 上传
    assert ".7z" in message
    assert "zip" in message


def test_backend_probes_default_to_callable_contract():
    """两个探测函数在被替换后仍保持原契约：返回模块或 None / 返回路径或空串。"""
    assert _load_py7zr() is None or hasattr(_load_py7zr(), "SevenZipFile")
    assert isinstance(find_seven_zip_executable(), str)


# ---------------------------------------------------------------------------
# 归类规则
# ---------------------------------------------------------------------------


def test_archive_entry_kind_maps_suffixes_to_supplement_kinds():
    assert archive_entry_kind("无光的灯塔/附件/材料1.png") == "image"
    assert archive_entry_kind("无光的灯塔/预设人物卡/古董商.xlsx") == "character_card"
    assert archive_entry_kind("无光的灯塔/预设人物卡/艺术家.xlsm") == "character_card"
    assert archive_entry_kind("无光的灯塔/笔记.md") == "text"
    assert archive_entry_kind("无光的灯塔/附录.pdf") == "document"
    assert archive_entry_kind("无光的灯塔/片头.mp4") == "other"


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


def test_import_archive_happy_path_imports_package(client, app):
    """解压 → 认主文档 → 其余文件落成补充材料 → 走既有流水线跑完（直接导入）。"""
    started = post_archive(client, sample_package(), "无光的灯塔.zip", mode="direct", title="无光的灯塔")
    assert started.status_code == 202, started.get_json()
    data = started.get_json()["data"]
    assert data["needsMain"] is False
    assert data["main"] == "无光的灯塔/无光的灯塔.md"
    assert data["sourceFilename"] == "无光的灯塔.md"

    job = wait_job(client, data["jobId"])
    assert job["status"] == "done", job
    assert job["source_filename"] == "无光的灯塔.md"

    entries = job["metadata"]["supplements"]
    assert [entry["filename"] for entry in entries] == ["材料1.png", "罗克波特地图.png", "古董商.xlsx"]
    # 图片与 xlsx 默认都给玩家（文件名里没有 KP/DM/真相 之类的提示）
    assert [entry["role"] for entry in entries] == ["player", "player", "player"]
    assert job["metadata"]["archive_main"] == "无光的灯塔/无光的灯塔.md"

    # 主文档与补充材料都真的落了盘：发布链路按这些路径读文件
    job_dir = app.extensions["scenario_import_store"].root / data["jobId"]
    assert (job_dir / "source" / "无光的灯塔.md").is_file()
    stored = {entry["filename"]: entry["stored_name"] for entry in entries}
    assert (job_dir / "source" / "supplements" / stored["材料1.png"]).is_file()
    assert (job_dir / "source" / "supplements" / stored["古董商.xlsx"]).is_file()
    # 解压结果留在任务目录里，供续传 / 排障复用
    assert (job_dir / "archive" / "无光的灯塔" / "附件" / "材料1.png").is_file()


def test_import_archive_select_mode_returns_candidate_without_starting(client):
    """``select=1`` 只解压不导入：单候选也回 ``needsMain``，让前端先问模式与剧本信息。"""
    started = post_archive(client, sample_package(), "无光的灯塔.zip", select="1")
    assert started.status_code == 200, started.get_json()
    body = started.get_json()["data"]
    assert body["needsMain"] is True
    assert [item["name"] for item in body["candidates"]] == ["无光的灯塔.md"]
    # 清单含全部文件（前端自己把主文档从那列表里摘掉），归类按扩展名给出
    assert {"image", "character_card", "text"} <= {item["kind"] for item in body["files"]}
    assert {item["name"]: item["kind"] for item in body["files"]}["材料1.png"] == "image"
    assert {item["name"]: item["kind"] for item in body["files"]}["古董商.xlsx"] == "character_card"

    job = client.get(f"/api/scripts/import/{body['jobId']}").get_json()["data"]
    assert job["status"] == "needs_main"


def test_import_archive_returns_candidates_then_resumes_same_job(client, app, monkeypatch):
    """多候选时不瞎猜：先回候选，带 ``main``+``job`` 再提交并复用同一个任务。"""
    captured: dict = {}

    def fake_run_ai(self, job_id, job, parsed, supplements=None):
        captured["document"] = parsed.filename
        captured["supplements"] = [item.filename for item in (supplements or [])]
        captured["main"] = (job.get("metadata") or {}).get("archive_main")
        self.store.update(job_id, status="done", current_stage="done", progress=100, stage_meta={"mode": "ai"})

    monkeypatch.setattr(ScenarioImportPipeline, "_run_ai", fake_run_ai)

    # 主文档用 Markdown：本用例只关心「候选怎么交给用户、续传怎么接上」，
    # 主文档真正的解析交给流水线（PDF 解析另有 test_scenario_documents 覆盖）。
    payload = zip_bytes(
        {
            "包/正文.md": SAMPLE_MARKDOWN * 4,
            "包/附录.md": SAMPLE_MARKDOWN,
            "包/附件/材料1.png": PNG,
            "包/附件/KP地图.png": PNG,
        }
    )
    first = post_archive(client, payload, "包.zip")
    assert first.status_code == 200, first.get_json()
    body = first.get_json()["data"]
    assert body["needsMain"] is True
    assert [item["path"] for item in body["candidates"]] == ["包/正文.md", "包/附录.md"]
    assert [item["name"] for item in body["candidates"]] == ["正文.md", "附录.md"]
    assert {item["path"] for item in body["files"]} == {
        "包/正文.md",
        "包/附录.md",
        "包/附件/材料1.png",
        "包/附件/KP地图.png",
    }
    job_id = body["jobId"]
    waiting = client.get(f"/api/scripts/import/{job_id}").get_json()["data"]
    assert waiting["status"] == "needs_main"

    # 续传：不带压缩包（复用已解压的文件），只带 main 与 job
    second = client.post(
        "/api/scripts/import/archive",
        data={
            "job": job_id,
            "main": "包/正文.md",
            "mode": "ai",
            # 只留两张图里的一张，并把 KP 地图改成给 KP
            "supplements": '["包/附件/材料1.png", "包/附件/KP地图.png"]',
            "supplement_roles": '["player", "kp"]',
        },
        headers=CSRF,
    )
    assert second.status_code == 202, second.get_json()
    resumed = second.get_json()["data"]
    assert resumed["jobId"] == job_id
    assert resumed["main"] == "包/正文.md"

    job = wait_job(client, job_id)
    assert job["status"] == "done", job
    assert captured["document"] == "正文.md"
    assert captured["main"] == "包/正文.md"
    assert captured["supplements"] == ["材料1.png", "KP地图.png"]
    assert [entry["role"] for entry in job["metadata"]["supplements"]] == ["player", "kp"]


def test_import_archive_rejects_bad_main_and_unsafe_pack(client, tmp_path):
    payload = sample_package()
    bad = post_archive(client, payload, "无光的灯塔.zip", main="无光的灯塔/不存在.pdf")
    assert bad.status_code == 400
    assert "主文档" in bad.get_json()["message"]

    evil = post_archive(client, zip_bytes({"../evil.pdf": b"x"}), "evil.zip")
    assert evil.status_code == 400
    assert "向上跳转" in evil.get_json()["message"]

    not_archive = post_archive(client, b"plain", "剧本.pdf")
    assert not_archive.status_code == 400
    assert "仅支持 .zip 与 .7z" in not_archive.get_json()["message"]


def test_import_archive_reports_missing_7z_backend(client, monkeypatch):
    monkeypatch.setattr(archive_routes, "seven_zip_backend", lambda: "")
    response = post_archive(client, b"7z\xbc\xaf\x27\x1c", "无光的灯塔.7z")
    assert response.status_code == 400
    message = response.get_json()["message"]
    assert "zip" in message
