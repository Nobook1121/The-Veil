"""Phase 2a 安全修复与主题/更新器回归测试。"""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
from pathlib import Path

import pytest
import requests

from trpg_server import update_apply, update_service
from trpg_server.app_factory import create_app
from trpg_server.plugins.registry import reset_plugin_registry
from trpg_server.routes import dice_rolls as dice_rolls_route

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_PLUGINS_DIR = REPO_ROOT / "data" / "plugins"

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeManager:
    def is_session_current(self, _user_id, _token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": f"user_{user_id}", "role": "USER"}


@pytest.fixture(autouse=True)
def _cleanup():
    with dice_rolls_route._ROLL_RATE_LOCK:
        dice_rolls_route._ROLL_RATE_HITS.clear()
    yield
    with dice_rolls_route._ROLL_RATE_LOCK:
        dice_rolls_route._ROLL_RATE_HITS.clear()
    reset_plugin_registry()


def _make_app(tmp_path: Path):
    rooms = tmp_path / "rooms"
    room_dir = rooms / "room-1"
    room_dir.mkdir(parents=True)
    (room_dir / "info.json").write_text(
        json.dumps(
            {
                "id": "room-1",
                "name": "测试房",
                "room_code": "R1",
                "creator_id": "u1",
                "ruleset_id": "coc7",
                "members": [
                    {"user_id": "u1", "username": "user_u1", "room_role": "owner", "status": "active", "is_active": True}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return create_app(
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


def _login(client, user_id: str = "u1", role: str = "USER") -> dict[str, str]:
    with client.session_transaction() as sess:
        sess.update(
            user_id=user_id,
            username=f"user_{user_id}",
            role=role,
            session_token="tok",
            csrf_token="csrf-1",
        )
    return {"X-CSRF-Token": "csrf-1"}


def _dice_maiden_entry():
    import sys

    for mod in sys.modules.values():
        if getattr(mod, "__file__", "") and Path(mod.__file__).resolve() == (REAL_PLUGINS_DIR / "dice-maiden" / "entry.py").resolve():
            return mod
    raise AssertionError("dice-maiden module not loaded")


def test_dice_maiden_character_ownership_and_traversal(tmp_path: Path):
    app = _make_app(tmp_path)
    char_dir = tmp_path / "characters"
    char_dir.mkdir(parents=True, exist_ok=True)
    # 即使卡片含旧字段 isPublic=True，非所有者也不能读取（H8）
    (char_dir / "victim.json").write_text(
        json.dumps({"id": "victim", "name": "秘密调查员", "userId": "u2", "isPublic": True, "skills": {"spotHidden": 90}}),
        encoding="utf-8",
    )
    (char_dir / "mine.json").write_text(
        json.dumps({"id": "mine", "name": "我的调查员", "userId": "u1", "skills": {"spotHidden": 50}}),
        encoding="utf-8",
    )

    client = app.test_client()
    headers = _login(client, "u1")

    # 读取他人卡时回退无技能加成（按 50 默认与 fallback，不泄漏 90）
    resp_other = client.post(
        "/api/plugins/dice-maiden/check",
        json={"character_id": "victim", "check_name": "spotHidden", "faces": [1, 8, 5]},
        headers=headers,
    )
    assert resp_other.status_code == 200
    assert resp_other.get_json()["data"]["base_target"] != 90

    # 路径穿越 character_id 被拒绝加载（同样不命中）
    resp_trav = client.post(
        "/api/plugins/dice-maiden/check",
        json={"character_id": "../victim", "check_name": "spotHidden", "faces": [1, 8, 5]},
        headers=headers,
    )
    assert resp_trav.status_code == 200
    assert resp_trav.get_json()["data"]["base_target"] != 90

    # 读取自己的卡且物理骰面触发 CoC7 大失败（faces=[0, 0] -> roll=100, fumble）保留“大失败”（M21）
    resp_own = client.post(
        "/api/plugins/dice-maiden/check",
        json={"character_id": "mine", "check_name": "侦查", "faces": [0, 0]},
        headers=headers,
    )
    assert resp_own.status_code == 200
    data_own = resp_own.get_json()["data"]
    assert data_own["base_target"] == 50
    assert data_own["roll"] == 100
    assert data_own["success_level"] == "fumble"
    assert data_own["verdict"] == "大失败"


def test_dice_maiden_limits_sanitization_assets_and_audio_magic(tmp_path: Path):
    app = _make_app(tmp_path)
    entry = _dice_maiden_entry()
    with entry._RATE_LOCK:
        entry._RATE_HITS.clear()

    # M14: bool/nan/inf 被安全夹紧
    assert entry._clamp_int(True, 0, 0, 10) == 0
    assert entry._clamp_int(float("nan"), 7, 0, 10) == 7
    assert entry._clamp_int(float("inf"), 7, 0, 10) == 7

    client = app.test_client()
    headers = _login(client, "u1")

    # H9: 超过 8 个 faces 拒绝
    r_faces = client.post(
        "/api/plugins/dice-maiden/check",
        json={"check_name": "侦查", "target": 50, "faces": [1] * 9},
        headers=headers,
    )
    assert r_faces.status_code == 400

    # H9: 超过 64KB 的请求被 413 拒绝
    r_big = client.post(
        "/api/plugins/dice-maiden/check",
        data="{" + '"x":"' + ("a" * 70000) + '"}',
        content_type="application/json",
        headers=headers,
    )
    assert r_big.status_code == 413

    # M16: 假 mp3（无 ID3 / MPEG 帧头）和纯视频 mp4 ftyp（isom 无 M4A）被拒绝
    r_fake_mp3 = client.post(
        "/api/plugins/dice-maiden/sfx",
        data={"file": (io.BytesIO(b"ID2not-an-mp3-payload"), "fake.mp3")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r_fake_mp3.status_code == 400

    r_video_mp4 = client.post(
        "/api/plugins/dice-maiden/sfx",
        data={"file": (io.BytesIO(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00isommp42"), "vid.m4a")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r_video_mp4.status_code == 400

    # 合法 ID3 MP3 与 M4A 接收并隔离目录（M15）
    r_ok_mp3 = client.post(
        "/api/plugins/dice-maiden/sfx",
        data={"file": (io.BytesIO(b"ID3\x03\x00\x00\x00\x00\x00\x10" + b"\x00" * 16), "ok.mp3")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r_ok_mp3.status_code == 200

    r_ok_bg = client.post(
        "/api/plugins/dice-maiden/background",
        data={"file": (io.BytesIO(_TINY_PNG), "bg.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r_ok_bg.status_code == 200
    bg_url = r_ok_bg.get_json()["data"]["url"]
    bg_name = bg_url.rsplit("/", 1)[-1]
    assert (tmp_path / "dice-maiden-runtime" / "bg" / "u1" / bg_name).is_file()

    r_get_bg = client.get(bg_url)
    assert r_get_bg.status_code == 200
    assert "private" in (r_get_bg.headers.get("Cache-Control") or "")

    # H9: 上传超过速率限制（12 次/分钟）返回 429
    with entry._RATE_LOCK:
        entry._RATE_HITS[("upload", "u1")] = [1e9] * 12
    # 手工写入当前 monotonic 时间确保未过期
    import time

    with entry._RATE_LOCK:
        entry._RATE_HITS[("upload", "u1")] = [time.monotonic()] * 12
    r_429 = client.post(
        "/api/plugins/dice-maiden/background",
        data={"file": (io.BytesIO(_TINY_PNG), "bg2.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r_429.status_code == 429
    entry._RATE_HITS.clear()


def test_dice_rolls_rate_limit_m19(tmp_path: Path):
    app = _make_app(tmp_path)
    client = app.test_client()
    headers = _login(client, "u1")

    for _ in range(dice_rolls_route._ROLL_RATE_LIMIT):
        resp = client.post("/api/rooms/room-1/secret-roll", json={"formula": "1d100"}, headers=headers)
        assert resp.status_code != 429

    limited = client.post("/api/rooms/room-1/secret-roll", json={"formula": "1d100"}, headers=headers)
    assert limited.status_code == 429
    assert limited.get_json()["error"] == "dice.rate_limited"


def test_update_service_sha256_fail_closed_and_filename_guard_h14(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("AI_TRPG_DISABLE_UPDATE_CHECK", raising=False)
    app = create_app(
        {
            "TESTING": False,
            "CONFIG_DIR": tmp_path / "config",
            "DATA_DIR": tmp_path / "data",
            "LOGS_DIR": tmp_path / "logs",
            "ROOMS_DIR": tmp_path / "rooms",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": tmp_path / "characters",
        }
    )
    # 非法文件名含路径穿越应直接中止
    update_service._write_state(
        app,
        {
            **update_service._default_state(),
            "state": "available",
            "tag": "v9.9.9",
            "latest": "9.9.9",
            "download": {"url": "https://example.invalid/a.zip", "sha256_url": "https://example.invalid/a.sha256", "file": "../evil.zip"},
        },
    )
    res_bad_file = update_service.download_update(app)
    assert res_bad_file["state"] == "error"

    # 缺少有效的 .sha256 时在下载 zip 前中止（fail-closed）
    called_urls: list[str] = []

    class _Resp:
        ok = True
        status_code = 200
        text = "not-a-valid-sha"

    def _fake_get(url, **_kwargs):
        called_urls.append(url)
        return _Resp()

    monkeypatch.setattr(update_service.requests, "get", _fake_get)
    update_service._write_state(
        app,
        {
            **update_service._default_state(),
            "state": "available",
            "tag": "v9.9.9",
            "latest": "9.9.9",
            "download": {"url": "https://example.invalid/the-veil-v9.9.9.zip", "sha256_url": "https://example.invalid/the-veil-v9.9.9.zip.sha256", "file": "the-veil-v9.9.9.zip"},
        },
    )
    res_no_sha = update_service.download_update(app)
    assert res_no_sha["state"] == "error"
    assert called_urls == ["https://example.invalid/the-veil-v9.9.9.zip.sha256"]

    # RequestException 在 _expected_sha256 也会按网络失败处理
    def _boom(_url, **_kwargs):
        raise requests.ConnectionError("net down")

    monkeypatch.setattr(update_service.requests, "get", _boom)
    update_service._write_state(
        app,
        {
            **update_service._default_state(),
            "state": "available",
            "tag": "v9.9.9",
            "latest": "9.9.9",
            "download": {"url": "https://example.invalid/the-veil-v9.9.9.zip", "sha256_url": "https://example.invalid/the-veil-v9.9.9.zip.sha256", "file": "the-veil-v9.9.9.zip"},
        },
    )
    res_net = update_service.download_update(app)
    assert res_net["state"] == "error"
    assert "下载失败" in res_net["message"]


def test_update_apply_security_boundaries_h15(tmp_path: Path):
    update_dir = tmp_path / "update"
    update_dir.mkdir(parents=True)

    # 1. zip 内含 Unix 符号链接或盘符必须被 _safe_extract / stage_zip 拒绝
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("link.txt")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(ValueError):
        update_apply.stage_zip(sym_zip, update_dir, "9.9.9")

    drive_zip = tmp_path / "drive.zip"
    with zipfile.ZipFile(drive_zip, "w") as zf:
        zf.writestr("C:/evil.txt", "x")
    with pytest.raises(ValueError):
        update_apply.stage_zip(drive_zip, update_dir, "9.9.9")

    # 2. version.py 缺少版本串时，带 expected_version 应报错（不能跳过校验）
    empty_ver_zip = tmp_path / "empty_ver.zip"
    with zipfile.ZipFile(empty_ver_zip, "w") as zf:
        for req in update_apply.REQUIRED_FILES:
            zf.writestr(req, "# placeholder" if req != "backend/trpg_server/version.py" else "OTHER = 1\n")
    with pytest.raises(ValueError):
        update_apply.stage_zip(empty_ver_zip, update_dir, "9.9.9")

    # 3. apply_pending 拒绝 staging 目录超出 <update_dir>/staging/
    outside_stage = tmp_path / "outside-stage"
    outside_stage.mkdir()
    pending = update_apply.write_pending(update_dir, outside_stage, "9.9.9")
    install_root = tmp_path / "install"
    install_root.mkdir()
    with pytest.raises(ValueError):
        update_apply.apply_pending(pending, root=install_root)

    # 4. 合法 cleanup 只删除本次 staged 顶级版本目录，不伤及兄弟 staged 目录
    sibling = update_dir / "staging" / "1.0.0"
    sibling.mkdir(parents=True)
    (sibling / "keep.txt").write_text("keep", encoding="utf-8")

    good_staged = update_dir / "staging" / "9.9.9" / "release"
    (good_staged / "backend" / "trpg_server").mkdir(parents=True)
    (good_staged / "backend" / "trpg_server" / "version.py").write_text('APP_VERSION = "9.9.9"\n', encoding="utf-8")
    (good_staged / "server.py").write_text("print('ok')\n", encoding="utf-8")
    pending_ok = update_apply.write_pending(update_dir, good_staged, "9.9.9")
    res = update_apply.apply_pending(pending_ok, root=install_root, cleanup=True)
    assert res["applied"] is True
    assert not (update_dir / "staging" / "9.9.9").exists()
    assert (sibling / "keep.txt").exists()


def test_theme_raf_zero_gradients_css_overrides_and_release_bom():
    # PowerShell 5.1 BOM 约束
    ps_bytes = (REPO_ROOT / "scripts" / "update-release.ps1").read_bytes()
    assert ps_bytes.startswith(b"\xef\xbb\xbf")

    # rAF 绘制函数内部零 createRadialGradient / createLinearGradient
    for rel, fn_names in (
        ("frontend/src/app/themes/abyss/eye.ts", ["paintClassicEye"]),
        ("frontend/src/app/themes/abyss/spores.ts", ["drawClassicBeams"]),
        ("frontend/src/app/themes/tome/illuminations.ts", ["drawSunbeams", "drawBackdrop"]),
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for fn in fn_names:
            m = re.search(rf"function\s+{fn}\b[\s\S]*?\n    \}}", text)
            assert m is not None, f"{fn} not found in {rel}"
            assert "createRadialGradient" not in m.group(0)
            assert "createLinearGradient" not in m.group(0)

    # 移动端与赛博精简模式 backdrop-filter 豁免
    mobile_css = (REPO_ROOT / "frontend/src/styles/17-mobile.css").read_text(encoding="utf-8")
    assert "body.theme-tome .mobile-app-bar" in mobile_css
    assert "body.theme-cyber-2.theme-fx-simplified .mobile-app-bar" in mobile_css
    assert "body.theme-fx-static .mobile-app-bar" in mobile_css
    assert "backdrop-filter: none !important;" in mobile_css

    cyber_css = (REPO_ROOT / "frontend/src/styles/10-theme-cyber-components.css").read_text(encoding="utf-8")
    assert "body.theme-cyber-2.theme-fx-simplified .modal-backdrop.world-override-backdrop" in cyber_css


def test_plugin_ui_phase2b3_security_isolation_and_leak_fixes():
    dm_parts = [
        "data/plugins/dice-maiden/ui/dice-maiden-core.js",
        "data/plugins/dice-maiden/ui/dice-maiden-rules.js",
        "data/plugins/dice-maiden/ui/dice-maiden-views.js",
        "data/plugins/dice-maiden/ui/dice-maiden.js",
    ]
    dm_js = "\n".join((REPO_ROOT / p).read_text(encoding="utf-8") for p in dm_parts)
    assert "TrpgPluginKit.loadDice3DBundle" in dm_js
    assert "Object.create(null)" in dm_js
    assert "isSafeBgUrl(settings.bgImageUrl" in dm_js
    assert "isSafeBgUrl(settings.bgSkinUrl" in dm_js
    assert "TrpgPluginKit.readUserStorage" in dm_js
    assert "settings.soundVolume" in dm_js
    assert "Number.isFinite(rawVol)" in dm_js
    assert "if (unmounted || rSeq !== rollSeq" in dm_js
    assert "if (unmounted || seq !== checkSeq" in dm_js

    dm_manifest = json.loads((REPO_ROOT / "data/plugins/dice-maiden/plugin.json").read_text(encoding="utf-8"))
    dm_scripts = [a["path"] for a in dm_manifest["capabilities"]["frontend_assets"] if a.get("type") == "script"]
    assert dm_scripts == [
        "ui/dice-maiden-audio.js",
        "ui/dice-maiden-core.js",
        "ui/dice-maiden-rules.js",
        "ui/dice-maiden-views.js",
        "ui/dice-maiden.js",
    ]

    hud_parts = [
        "data/plugins/dnd5e-vtt/ui/dnd5e-combat-fx.js",
        "data/plugins/dnd5e-vtt/ui/dnd5e-combat-aoe.js",
        "data/plugins/dnd5e-vtt/ui/dnd5e-combat-render.js",
        "data/plugins/dnd5e-vtt/ui/dnd5e-combat-hud.js",
    ]
    hud_js = "\n".join((REPO_ROOT / p).read_text(encoding="utf-8") for p in hud_parts)
    assert 'onclick="' not in hud_js
    assert "if (destroyed) return null;" in hud_js
    assert "Object.create(null)" in hud_js
    assert "audioCtx.close()" in hud_js
    assert "vfxTimers" in hud_js
    assert "if (typing) return;" in hud_js
    assert "if (state.is_manager)" in hud_js
    assert "trpg:combat-dm-handoff" in hud_js

    vtt_manifest = json.loads((REPO_ROOT / "data/plugins/dnd5e-vtt/plugin.json").read_text(encoding="utf-8"))
    vtt_scripts = [a["path"] for a in vtt_manifest["capabilities"]["frontend_assets"] if a.get("type") == "script"]
    assert vtt_scripts == [
        "ui/dnd5e-combat-fx.js",
        "ui/dnd5e-combat-aoe.js",
        "ui/dnd5e-combat-render.js",
        "ui/dnd5e-combat-hud.js",
        "ui/dnd5e-vtt.js",
    ]

    hud_css = (REPO_ROOT / "data/plugins/dnd5e-vtt/ui/dnd5e-combat-hud.css").read_text(encoding="utf-8")
    assert "@media (max-width: 768px)" in hud_css
    assert "bottom: 168px;" in hud_css
