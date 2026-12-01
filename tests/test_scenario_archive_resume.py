"""素材包「待选主文档」任务的续传与删除。

一条 ``needs_main`` 任务停在「包已解开、还没提交流水线」的位置：前端关掉弹窗或刷新
页面后，它必须还能被续上（``job`` + ``select=1`` 重新拿候选），也必须能被删掉——
否则剧本页顶部会永远挂着一条 0% 的「请选择主剧本文档」，点开只是重新问一遍。

三条边界都在这里钉住：

- ``DELETE /api/scripts/import/jobs/<id>`` 能删掉 ``needs_main``，删完任务目录与
  ``active_for_owner`` 都不再有它；
- 非属主删除返回 403，任务保留；
- 进行中的任务拒绝删除（409），必须先取消。
"""
from __future__ import annotations

import io
import zipfile

import pytest

from trpg_server.app_factory import create_app

CSRF = {"X-CSRF-Token": "csrf"}
CSRF_OTHER = {"X-CSRF-Token": "csrf-other"}

PNG = b"\x89PNG\r\n\x1a\n" + b"png-bytes" * 8
SAMPLE_MARKDOWN = "# 无光的灯塔\n\n玩家在罗克波特登岛，灯塔已经熄灭三年。\n\n## 航标岛\n\n守塔人不在。\n".encode("utf-8")


def zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def sample_package() -> bytes:
    """与真实模组包同构：单份主剧本 + 附件图片。"""
    return zip_bytes(
        {
            "无光的灯塔/无光的灯塔.md": SAMPLE_MARKDOWN,
            "无光的灯塔/附件/材料1.png": PNG,
            "无光的灯塔/附件/预告.png": PNG,
        }
    )


class FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


class FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": f"tester{user_id}", "role": "ADMIN"}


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


def _login(client, user_id: int, csrf: str) -> None:
    with client.session_transaction() as session:
        session.update(user_id=user_id, username=f"tester{user_id}", role="ADMIN", session_token=f"token-{user_id}", csrf_token=csrf)


@pytest.fixture()
def client(app):
    client = app.test_client()
    _login(client, 1, "csrf")
    return client


@pytest.fixture()
def other_client(app):
    """另一个用户：用来验证「只能删自己的任务」。"""
    client = app.test_client()
    _login(client, 2, "csrf-other")
    return client


def post_archive(client, payload: bytes, filename: str, **fields):
    data = {"file": (io.BytesIO(payload), filename), **{k: str(v) for k, v in fields.items()}}
    return client.post("/api/scripts/import/archive", data=data, headers=CSRF)


def start_awaiting_main(client) -> str:
    """走一遍「素材包 → 解压 → 等选主文档」，返回停在 needs_main 的任务 id。"""
    response = post_archive(client, sample_package(), "无光的灯塔.zip", select="1")
    assert response.status_code == 200, response.get_json()
    body = response.get_json()["data"]
    assert body["needsMain"] is True
    return body["jobId"]


def test_needs_main_job_can_be_deleted(client, app):
    """``select=1`` 产生的待选任务：DELETE 能删，删完列表与磁盘都不再有它。"""
    store = app.extensions["scenario_import_store"]
    job_id = start_awaiting_main(client)
    assert store.get(job_id)["status"] == "needs_main"
    job_dir = store.root / job_id
    assert (job_dir / "archive" / "无光的灯塔" / "无光的灯塔.md").is_file()
    # 待选任务不占后台线程，也不该挡住该用户的下一次导入
    assert store.active_for_owner("1") is None

    deleted = client.delete(f"/api/scripts/import/jobs/{job_id}", headers=CSRF)
    assert deleted.status_code == 200, deleted.get_json()
    assert deleted.get_json()["data"]["jobId"] == job_id

    assert store.get(job_id) is None
    assert store.active_for_owner("1") is None
    assert [job for job in store.list_by_owner("1") if job.get("id") == job_id] == []
    # 解压出来的临时目录一并清掉，不会在 data/runtime 里越堆越多
    assert not job_dir.exists()

    # 再删一次是 404 而不是 500
    again = client.delete(f"/api/scripts/import/jobs/{job_id}", headers=CSRF)
    assert again.status_code == 404


def test_delete_needs_main_job_rejects_non_owner(client, other_client, app):
    """非属主删不动别人的任务：403，任务原样保留。"""
    store = app.extensions["scenario_import_store"]
    job_id = start_awaiting_main(client)

    forbidden = other_client.delete(f"/api/scripts/import/jobs/{job_id}", headers=CSRF_OTHER)
    assert forbidden.status_code == 403
    assert "只能删除自己的导入任务" in forbidden.get_json()["message"]
    assert store.get(job_id) is not None
    assert store.get(job_id)["status"] == "needs_main"


def test_delete_job_rejects_running_import(client, app):
    """进行中的任务必须先取消：直接删目录会让流水线读不到检查点。"""
    store = app.extensions["scenario_import_store"]
    job_id = start_awaiting_main(client)
    store.update(job_id, status="pending", current_stage="pending", progress=5)

    rejected = client.delete(f"/api/scripts/import/jobs/{job_id}", headers=CSRF)
    assert rejected.status_code == 409
    assert "先取消" in rejected.get_json()["message"]
    assert store.get(job_id) is not None
    assert store.get(job_id)["status"] == "pending"


def test_delete_job_requires_login(app):
    """未登录不能删任务（也不泄露任务是否存在）。"""
    anonymous = app.test_client()
    response = anonymous.delete("/api/scripts/import/jobs/whatever")
    assert response.status_code == 401


def test_resume_without_upload_returns_same_candidates(client, app):
    """关掉弹窗后从任务卡片继续：只带 job + select=1 就能拿回候选与文件清单。"""
    job_id = start_awaiting_main(client)

    resumed = client.post(
        "/api/scripts/import/archive",
        data={"job": job_id, "select": "1"},
        headers=CSRF,
    )
    assert resumed.status_code == 200, resumed.get_json()
    body = resumed.get_json()["data"]
    assert body["jobId"] == job_id
    assert body["needsMain"] is True
    assert [item["path"] for item in body["candidates"]] == ["无光的灯塔/无光的灯塔.md"]
    # 清单含主文档在内的全部文件，前端自己把主文档摘掉
    assert {item["path"] for item in body["files"]} == {
        "无光的灯塔/无光的灯塔.md",
        "无光的灯塔/附件/材料1.png",
        "无光的灯塔/附件/预告.png",
    }
    # 续传也仍然停在待选状态，没有被当成「已开始」而占住导入名额
    assert app.extensions["scenario_import_store"].active_for_owner("1") is None
