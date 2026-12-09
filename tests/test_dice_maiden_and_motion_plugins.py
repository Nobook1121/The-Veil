"""骰娘模式插件（dice-maiden）、陀螺仪插件（motion-dice）与 app.shell 宿主测试。"""

from __future__ import annotations

import io
import json
import struct
import wave
from pathlib import Path

import pytest

from trpg_server.app_factory import create_app
from trpg_server.plugins.contracts import STATE_LOADED
from trpg_server.plugins.registry import reset_plugin_registry

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_PLUGINS_DIR = REPO_ROOT / "data" / "plugins"

# 1x1 合法 PNG 字节
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _tiny_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(struct.pack("<4h", 0, 1200, -1200, 0))
    return buf.getvalue()


class _FakeManager:
    def is_session_current(self, _user_id, _token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": f"user_{user_id}", "role": "USER"}


@pytest.fixture(autouse=True)
def _clean():
    yield
    reset_plugin_registry()


def _make_app(tmp_path: Path):
    rooms = tmp_path / "rooms"
    room_dir = rooms / "room-coc"
    room_dir.mkdir(parents=True)
    (room_dir / "info.json").write_text(
        json.dumps(
            {
                "id": "room-coc",
                "name": "测试房",
                "room_code": "ROOMCOC",
                "creator_id": "u1",
                "ruleset_id": "coc7",
                "members": [
                    {"user_id": "u1", "username": "alice", "room_role": "owner", "status": "active", "is_active": True}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    app = create_app(
        {
            "TESTING": True,
            "PLUGIN_DIR": str(REAL_PLUGINS_DIR),
            "DICE_MAIDEN_DIR": str(tmp_path / "dice-maiden-runtime"),
            "USER_MANAGER": _FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "ROOMS_DIR": str(rooms),
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": tmp_path / "characters",
            "ROOM_ARCHIVES_DIR": tmp_path / "room-archives",
            "HISTORY_DIR": tmp_path / "history",
            "ROOM_LOG_EXPORT_DIR": tmp_path / "exports",
        }
    )
    return app


def _login(client, user_id: str = "u1") -> dict[str, str]:
    with client.session_transaction() as sess:
        sess.update(user_id=user_id, username=f"user_{user_id}", role="USER", session_token="tok", csrf_token="csrf-1")
    return {"X-CSRF-Token": "csrf-1"}


def test_app_shell_plugins_load_and_isolate_from_room_ui(tmp_path: Path):
    from trpg_server.plugins import plugin_registry

    app = _make_app(tmp_path)
    reg = plugin_registry()
    assert reg is not None
    assert reg.get("dice-maiden").state == STATE_LOADED
    assert reg.get("motion-dice").state == STATE_LOADED

    anon = app.test_client()
    assert anon.get("/api/plugins/ui").status_code == 401

    client = app.test_client()
    _login(client, "u1")

    ui_resp = client.get("/api/plugins/ui")
    assert ui_resp.status_code == 200
    slots = ui_resp.get_json()["data"]["slots"]
    ids = [slot["plugin_id"] for slot in slots]
    assert ids[:2] == ["dice-maiden", "motion-dice"]
    assert all(slot["slot"] == "app.shell" for slot in slots)

    # 音频资源可通过声明白名单访问且带 nosniff
    wav_resp = client.get("/api/plugins/dice-maiden/assets/audio/wood-hit-1.wav")
    assert wav_resp.status_code == 200
    assert wav_resp.data[:4] == b"RIFF"
    assert wav_resp.headers["X-Content-Type-Options"] == "nosniff"

    # app.shell 槽位不得泄漏到 /api/rooms/<id>/ui
    room_resp = client.get("/api/rooms/room-coc/ui")
    assert room_resp.status_code == 200
    room_slots = room_resp.get_json()["data"]["slots"]
    assert all(slot["slot"] != "app.shell" for slot in room_slots)


def test_dice_maiden_check_coc7_and_dnd5e(tmp_path: Path):
    app = _make_app(tmp_path)
    client = app.test_client()
    headers = _login(client, "u1")

    # CoC7 奖励骰：十位 7 与 2，个位 4 -> 候选 [74, 24]，奖励骰取 24 <= 32 (困难成功 65/2=32)
    r_coc = client.post(
        "/api/plugins/dice-maiden/check",
        headers=headers,
        json={
            "ruleset_id": "coc7",
            "player_name": "侦探",
            "check_name": "侦查",
            "target": 65,
            "difficulty": "hard",
            "bonus_dice": 1,
            "faces": [7, 4, 2],
        },
    )
    assert r_coc.status_code == 200
    data = r_coc.get_json()["data"]
    assert data["roll"] == 24
    assert data["candidates"] == [74, 24]
    assert data["success"] is True
    assert data["success_level"] == "hard"

    # CoC7 00 + 0 = 100 大失败
    r_fumble = client.post(
        "/api/plugins/dice-maiden/check",
        headers=headers,
        json={
            "ruleset_id": "coc7",
            "check_name": "图书馆使用",
            "target": 70,
            "difficulty": "regular",
            "faces": [0, 0],
        },
    )
    fumble_data = r_fumble.get_json()["data"]
    assert fumble_data["roll"] == 100
    assert fumble_data["success"] is False
    assert fumble_data["success_level"] == "fumble"

    # D&D 5e 优势：d20 掷出 [4, 18] 取 18，+5 = 23 vs DC 18 -> 通过
    r_dnd = client.post(
        "/api/plugins/dice-maiden/check",
        headers=headers,
        json={
            "ruleset_id": "dnd5e",
            "player_name": "游侠",
            "check_name": "察觉",
            "modifier": 5,
            "dc": 18,
            "advantage": True,
            "faces": [4, 18],
        },
    )
    assert r_dnd.status_code == 200
    dnd_data = r_dnd.get_json()["data"]
    assert dnd_data["natural"] == 18
    assert dnd_data["total"] == 23
    assert dnd_data["success"] is True


def test_dice_maiden_background_and_sfx_upload_security(tmp_path: Path):
    app = _make_app(tmp_path)
    alice = app.test_client()
    alice_headers = _login(alice, "u1")
    bob = app.test_client()
    _login(bob, "u2")

    # 拒绝伪造图片
    bad_bg = alice.post(
        "/api/plugins/dice-maiden/background",
        headers=alice_headers,
        data={"file": (io.BytesIO(b"not-a-png"), "fake.png")},
        content_type="multipart/form-data",
    )
    assert bad_bg.status_code == 400

    # 合法 PNG 上传、本人可读、他人 403、可删除
    ok_bg = alice.post(
        "/api/plugins/dice-maiden/background",
        headers=alice_headers,
        data={"file": (io.BytesIO(_TINY_PNG), "table.png")},
        content_type="multipart/form-data",
    )
    assert ok_bg.status_code == 200
    bg_url = ok_bg.get_json()["data"]["url"]
    assert alice.get(bg_url).status_code == 200
    assert bob.get(bg_url).status_code == 403
    assert alice.delete("/api/plugins/dice-maiden/background", headers=alice_headers).status_code == 200
    assert alice.get(bg_url).status_code == 404

    # 合法 WAV 上传与隔离
    ok_sfx = alice.post(
        "/api/plugins/dice-maiden/sfx",
        headers=alice_headers,
        data={"file": (io.BytesIO(_tiny_wav()), "roll.wav")},
        content_type="multipart/form-data",
    )
    assert ok_sfx.status_code == 200
    sfx_url = ok_sfx.get_json()["data"]["url"]
    assert alice.get(sfx_url).status_code == 200
    assert bob.get(sfx_url).status_code == 403
    assert alice.delete("/api/plugins/dice-maiden/sfx", headers=alice_headers).status_code == 200


def test_mobile_viewport_and_todolist_contract():
    head = (REPO_ROOT / "frontend" / "src" / "index" / "fragments" / "01-head-and-sidebar.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in head
    app_css = (REPO_ROOT / "frontend" / "src" / "react" / "app.css").read_text(encoding="utf-8")
    assert "17-mobile.css" in app_css
    todo = (REPO_ROOT / "docs" / "todolist.md").read_text(encoding="utf-8")
    assert "骰塔" in todo and "木块" in todo
