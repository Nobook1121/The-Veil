"""玩家给单条 KP 回复打分：存储、接口、聚合与「最近 3 轮」纠偏注入。"""

import json
import threading
from dataclasses import replace

import pytest

from trpg_server.agents.runtime import AgentCompletionResult
from trpg_server.app_factory import create_app
from trpg_server.feedback_store import (
    FEEDBACK_FILENAME,
    RECENT_LIMIT,
    build_feedback_directive,
    load_feedback,
    set_message_feedback,
)

KP_MESSAGE_ID = "m-kp-1"
PLAYER_MESSAGE_ID = "m-player-1"
DICE_MESSAGE_ID = "m-dice-1"

DIRECTIVE_HEADER = "【玩家反馈（最近）】"


@pytest.fixture(autouse=True)
def _reset_shared_route_caches():
    """chat 路由的响应缓存是模块级单例：跨用例复用会让「本轮是否真的请求了模型」失真。

    有反馈的回合本来就绕开缓存（否则会复现被投诉的那条回复），所以这里统一清空，
    让每个用例都从「没有缓存」开始。
    """
    from trpg_server.routes import chat as chat_routes

    caches = (chat_routes._PREFIX_CACHE, chat_routes._EXACT_CACHE, chat_routes._SEMANTIC_CACHE)
    for cache in caches:
        cache.clear()
    yield
    for cache in caches:
        cache.clear()


class FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        role = "ADMIN" if int(user_id) == 1 else "USER"
        username = "tester" if int(user_id) == 1 else f"user{user_id}"
        return {"id": user_id, "username": username, "role": role}


class FakeKnowledgeBase:
    def __init__(self, **_kwargs):
        pass

    def search(self, *_args, **_kwargs):
        return []

    def catalog(self, *_args, **_kwargs):
        return []


def _member(user_id, room_role="member"):
    return {
        "user_id": user_id,
        "username": "tester" if int(user_id) == 1 else f"user{user_id}",
        "role": "ADMIN" if int(user_id) == 1 else "USER",
        "room_role": room_role,
        "status": "active",
        "is_active": True,
        "avatar": "",
    }


def _message(message_id, message_type, content, sender_id=None):
    return {
        "id": message_id,
        "type": message_type,
        "sender_id": sender_id,
        "sender_name": "KP" if message_type == "kp" else f"user{sender_id}",
        "content": content,
        "time": "20:00",
        "created_at": "2026-01-01 20:00:00",
        "metadata": {},
    }


def _make_app(tmp_path):
    rooms_dir = tmp_path / "rooms"
    rooms_dir.mkdir()
    characters_dir = tmp_path / "characters"
    characters_dir.mkdir()
    app = create_app(
        {
            "TESTING": True,
            "USER_MANAGER": FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "ROOMS_DIR": rooms_dir,
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": characters_dir,
            "ROOM_ARCHIVES_DIR": tmp_path / "room-archives",
            "HISTORY_DIR": tmp_path / "history",
            "LOGS_DIR": tmp_path / "logs",
            "KNOWLEDGE_BASES_DIR": tmp_path / "knowledge",
        }
    )
    return app, rooms_dir


def _make_room(rooms_dir, *, room_id="r-1", messages=None, members=None, room_mode="freeform"):
    room_dir = rooms_dir / room_id
    room_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "id": room_id,
        "name": "反馈测试房间",
        "room_code": "CODE-FB",
        "creator_id": 1,
        "room_mode": room_mode,
        "ai_kp_enabled": True,
        "scenario_binding": "none",
        "members": members
        if members is not None
        else [_member(1, "owner"), _member(2)],
    }
    (room_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    rows = messages
    if rows is None:
        rows = [
            _message(PLAYER_MESSAGE_ID, "player", "我推开门", sender_id=2),
            _message(KP_MESSAGE_ID, "kp", "【旁白】门后是一条窄走廊。"),
            _message(DICE_MESSAGE_ID, "dice", "侦查检定：成功"),
        ]
    (room_dir / "messages.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return room_dir


def _client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(
            user_id=user_id,
            username="tester" if int(user_id) == 1 else f"user{user_id}",
            role="ADMIN" if int(user_id) == 1 else "USER",
            session_token="token",
            csrf_token="csrf",
        )
    return client


def _feedback_url(room_id="r-1", message_id=KP_MESSAGE_ID):
    return f"/api/rooms/{room_id}/messages/{message_id}/feedback"


def _rate(client, label, room_id="r-1", message_id=KP_MESSAGE_ID):
    return client.post(
        _feedback_url(room_id, message_id),
        json={"label": label},
        headers={"X-CSRF-Token": "csrf"},
    )


# ---------------------------------------------------------------- 接口与存储


def test_submit_overwrite_and_cancel_keeps_one_label_per_player(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    room_dir = _make_room(rooms_dir)
    player = _client(app, 2)

    created = _rate(player, "too_long")
    assert created.status_code == 200, created.get_json()
    payload = created.get_json()["data"]
    assert payload["message_id"] == KP_MESSAGE_ID
    assert payload["label"] == "too_long"
    assert payload["counts"] == {"too_long": 1, "too_short": 0, "off_script": 0, "just_right": 0}
    assert (room_dir / FEEDBACK_FILENAME).exists()

    # 同一个玩家重复提交同一标签是幂等覆盖，不会重复计数。
    assert _rate(player, "too_long").get_json()["data"]["counts"]["too_long"] == 1

    # 后写覆盖：换标签后旧标签清零。
    overwritten = _rate(player, "just_right").get_json()["data"]
    assert overwritten["label"] == "just_right"
    assert overwritten["counts"] == {"too_long": 0, "too_short": 0, "off_script": 0, "just_right": 1}

    loaded = player.get(_feedback_url()).get_json()["data"]
    assert loaded["label"] == "just_right"
    assert loaded["counts"]["just_right"] == 1

    cancelled = _rate(player, "")
    assert cancelled.status_code == 200
    cancelled_payload = cancelled.get_json()["data"]
    assert cancelled_payload["label"] == ""
    assert cancelled_payload["counts"] == {"too_long": 0, "too_short": 0, "off_script": 0, "just_right": 0}

    # null 同样表示取消，且取消后不再留下空条目。
    assert _rate(player, None).status_code == 200
    stored = json.loads((room_dir / FEEDBACK_FILENAME).read_text(encoding="utf-8"))
    assert stored["messages"] == {}
    assert stored["recent"] == []


def test_feedback_storage_shape_and_aggregation(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    room_dir = _make_room(rooms_dir)

    assert _rate(_client(app, 2), "too_long").status_code == 200
    assert _rate(_client(app, 1), "off_script").status_code == 200

    stored = json.loads((room_dir / FEEDBACK_FILENAME).read_text(encoding="utf-8"))
    entry = stored["messages"][KP_MESSAGE_ID]
    assert entry["labels"] == {"2": "too_long", "1": "off_script"}
    assert entry["updated_at"]
    assert [item["label"] for item in stored["recent"]] == ["too_long", "off_script"]
    assert stored["recent"][0]["user_id"] == "2"

    # 每个玩家看到自己的选择，但聚合计数是整条消息的。
    viewer2 = _client(app, 2).get(_feedback_url()).get_json()["data"]
    viewer1 = _client(app, 1).get(_feedback_url()).get_json()["data"]
    assert viewer2["label"] == "too_long"
    assert viewer1["label"] == "off_script"
    assert viewer2["counts"] == {"too_long": 1, "too_short": 0, "off_script": 1, "just_right": 0}


def test_feedback_rejects_non_members_bad_labels_and_foreign_messages(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    _make_room(rooms_dir)

    outsider = _client(app, 3)
    assert _rate(outsider, "too_long").status_code == 403
    assert outsider.get(_feedback_url()).status_code == 403

    member = _client(app, 2)
    assert _rate(member, "amazing").status_code == 400
    assert _rate(member, "TOO_LONG").status_code == 200  # 大小写不敏感，收敛为标准标签

    # 消息不属于该房间 / 房间不存在 / 消息类型不可评，都不写脏数据。
    assert _rate(member, "too_long", message_id="m-missing").status_code == 404
    assert _rate(member, "too_long", room_id="r-missing").status_code == 404
    assert _rate(member, "too_long", message_id=PLAYER_MESSAGE_ID).status_code == 400
    assert _rate(member, "too_long", message_id=DICE_MESSAGE_ID).status_code == 400
    assert member.get(_feedback_url(message_id=DICE_MESSAGE_ID)).status_code == 400

    anonymous = app.test_client()
    assert anonymous.post(_feedback_url(), json={"label": "too_long"}).status_code == 401


def test_recent_log_is_capped_and_cancel_removes_entry(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    room_dir = _make_room(rooms_dir, messages=[])
    rows = [
        _message(f"m-kp-{index}", "kp", f"第 {index} 轮")
        for index in range(RECENT_LIMIT + 5)
    ]
    (room_dir / "messages.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    for index in range(RECENT_LIMIT + 5):
        set_message_feedback(room_dir, f"m-kp-{index}", 2, "too_long")

    feedback = load_feedback(room_dir)
    assert len(feedback["recent"]) == RECENT_LIMIT
    assert feedback["recent"][-1]["message_id"] == f"m-kp-{RECENT_LIMIT + 4}"

    set_message_feedback(room_dir, f"m-kp-{RECENT_LIMIT + 4}", 2, "")
    assert all(item["message_id"] != f"m-kp-{RECENT_LIMIT + 4}" for item in load_feedback(room_dir)["recent"])


def test_concurrent_writes_keep_both_labels(tmp_path):
    _, rooms_dir = _make_app(tmp_path)
    room_dir = _make_room(rooms_dir)

    barrier = threading.Barrier(2)

    def write(user_id, label):
        barrier.wait()
        for _ in range(20):
            set_message_feedback(room_dir, KP_MESSAGE_ID, user_id, label)

    threads = [
        threading.Thread(target=write, args=(2, "too_long")),
        threading.Thread(target=write, args=(1, "off_script")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    stored = load_feedback(room_dir)
    assert stored["messages"][KP_MESSAGE_ID]["labels"] == {"2": "too_long", "1": "off_script"}
    # recent 每个 (消息, 玩家) 只保留最新一条，不会因为重复写入而膨胀。
    assert len(stored["recent"]) == 2
    assert json.loads((room_dir / FEEDBACK_FILENAME).read_text(encoding="utf-8"))["messages"][KP_MESSAGE_ID]["labels"] == {
        "2": "too_long",
        "1": "off_script",
    }


# ------------------------------------------------------------- 纠偏注入（提示词）


def _post_chat(app, monkeypatch, *, room_id="r-1", user_id=1):
    """跑一次 /api/chat（stub 掉平台与模型），返回这次请求的完整 messages。"""
    import trpg_server.agents.turn_pipeline as pipeline

    monkeypatch.setattr(
        pipeline,
        "_load_enabled_platform",
        lambda provider, purpose=None: (
            "fake",
            {"config": {"api_key": "k", "base_url": "http://fake.local/v1"}},
        ),
    )
    monkeypatch.setattr(pipeline, "_load_enabled_platforms", lambda provider, purpose=None: [])
    monkeypatch.setattr(pipeline, "_post_ai_request", lambda *args, **kwargs: (lambda payload: {}))
    monkeypatch.setattr(pipeline, "KnowledgeBaseService", FakeKnowledgeBase)

    captured = {}

    def fake_run_agent_completion(**kwargs):
        captured["messages"] = list((kwargs.get("base_payload") or {}).get("messages") or [])
        return AgentCompletionResult(
            content="【旁白】走廊尽头的门半掩着。",
            token_count=12,
            prompt_token_count=10,
            completion_token_count=2,
            direct_messages=[],
            tool_messages=[],
        )

    monkeypatch.setattr(pipeline, "run_agent_completion", fake_run_agent_completion)
    client = _client(app, user_id)
    response = client.post(
        "/api/chat",
        json={"room_id": room_id, "user_id": user_id, "content": "我推开门往里看"},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200, response.get_json()
    assert captured.get("messages"), "模型请求未发生"
    return captured["messages"]


def _system_texts(messages):
    return [str(item.get("content") or "") for item in messages if str(item.get("role")) == "system"]


def test_feedback_directive_reaches_system_prompt_for_kp(tmp_path, monkeypatch):
    app, rooms_dir = _make_app(tmp_path)
    room_dir = _make_room(rooms_dir)
    set_message_feedback(room_dir, KP_MESSAGE_ID, 2, "too_long")

    messages = _post_chat(app, monkeypatch)

    systems = _system_texts(messages)
    directive = next((text for text in systems if DIRECTIVE_HEADER in text), "")
    assert directive, systems
    assert "太长" in directive
    # 篇幅纠偏必须按自然段说：旧的「压缩到 2 个块以内」会把段落压回一句一条。
    assert "压到 1–2 个自然段" in directive
    assert "个块" not in directive
    # 动态层：不在静态前缀（前三条 system 消息）里，避免每轮让缓存失效。
    assert all(DIRECTIVE_HEADER not in text for text in systems[:3])
    # 老房间的静态前缀没有被改动（feedback 只影响动态段）。
    assert DIRECTIVE_HEADER not in messages[0]["content"]


def test_feedback_directive_absent_without_feedback(tmp_path, monkeypatch):
    app, rooms_dir = _make_app(tmp_path)
    _make_room(rooms_dir)

    messages = _post_chat(app, monkeypatch)

    assert all(DIRECTIVE_HEADER not in text for text in _system_texts(messages))


def test_feedback_directive_ignores_feedback_older_than_three_rounds(tmp_path, monkeypatch):
    app, rooms_dir = _make_app(tmp_path)
    rated = _message("m-kp-0", "kp", "【旁白】被投诉的那一轮。")
    rows = [
        _message(PLAYER_MESSAGE_ID, "player", "我推开门", sender_id=2),
        rated,
        _message("m-kp-1", "kp", "【旁白】第二轮。"),
        _message("m-kp-2", "kp", "【旁白】第三轮。"),
        _message("m-kp-3", "kp", "【旁白】第四轮。"),
    ]
    room_dir = _make_room(rooms_dir, messages=rows)
    set_message_feedback(room_dir, "m-kp-0", 2, "off_script")

    messages = _post_chat(app, monkeypatch)

    assert all(DIRECTIVE_HEADER not in text for text in _system_texts(messages))

    # 同样的评价落在最近一条 KP 回复上时，提示必须重新出现。
    set_message_feedback(room_dir, "m-kp-3", 2, "off_script")
    refreshed = _post_chat(app, monkeypatch)
    assert any(DIRECTIVE_HEADER in text for text in _system_texts(refreshed))


def test_feedback_directive_not_injected_for_non_kp_agent(tmp_path, monkeypatch):
    app, rooms_dir = _make_app(tmp_path)
    room_dir = _make_room(rooms_dir)
    set_message_feedback(room_dir, KP_MESSAGE_ID, 2, "too_long")

    import trpg_server.agents.turn_pipeline as pipeline

    original = pipeline.resolve_agent_profile
    monkeypatch.setattr(
        pipeline,
        "resolve_agent_profile",
        lambda *args, **kwargs: replace(original(*args, **kwargs), id="narrator"),
    )

    messages = _post_chat(app, monkeypatch)

    assert all(DIRECTIVE_HEADER not in text for text in _system_texts(messages))


def test_build_feedback_directive_limits_and_normalizes_labels():
    assert build_feedback_directive([]) == ""
    assert build_feedback_directive(["bogus"]) == ""

    direct = build_feedback_directive(["too_long", "off_script", "just_right"])
    lines = direct.splitlines()
    assert lines[0] == DIRECTIVE_HEADER
    assert len([line for line in lines if line.startswith("- ")]) == 2
    assert "太长" in lines[1]
    assert "跑题" in lines[2]

    # 重复标签只展开一次。
    assert build_feedback_directive(["too_short", "too_short"]).count("太短") == 1


# ------------------------------------------------------- 房间设置里的反馈汇总


def _summary_url(room_id="r-1", limit=None):
    base = f"/api/rooms/{room_id}/feedback/summary"
    return f"{base}?limit={limit}" if limit is not None else base


def _make_room_with_feedback(rooms_dir, labels, *, room_id="r-1"):
    """按标签顺序造一个房间，每条评价落在一条独立的 KP 回复上。"""
    rows = [
        _message(f"m-kp-{index}", "kp", f"【旁白】第 {index} 轮。")
        for index in range(len(labels))
    ]
    room_dir = _make_room(rooms_dir, room_id=room_id, messages=rows)
    for index, label in enumerate(labels):
        set_message_feedback(room_dir, f"m-kp-{index}", 2, label)
    return room_dir


def test_feedback_summary_counts_and_suggestion(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    _make_room_with_feedback(
        rooms_dir,
        ["too_long"] * 7 + ["too_short"] + ["off_script"] * 2 + ["just_right"] * 2,
    )

    response = _client(app, 1).get(_summary_url())
    assert response.status_code == 200, response.get_json()
    payload = response.get_json()["data"]
    assert payload["total"] == 12
    assert payload["counts"] == {"too_long": 7, "too_short": 1, "off_script": 2, "just_right": 2}
    # recent 只保留 label + at，按写入顺序取最近 limit 条。
    assert len(payload["recent"]) == 12
    assert set(payload["recent"][0]) == {"label", "at"}
    assert [item["label"] for item in payload["recent"]].count("too_long") == 7
    # 太长占 58% ≥ 50%：优先给出「调低浓度」的建议。
    assert payload["suggestion"] == "太长占比偏高，可把叙述浓度调到简洁"


def test_feedback_summary_suggestion_priority_and_empty_room(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    # 空房间：整块隐藏依赖 total == 0，suggestion 必须为空串。
    _make_room(rooms_dir)
    empty = _client(app, 1).get(_summary_url()).get_json()["data"]
    assert empty["total"] == 0
    assert empty["counts"] == {"too_long": 0, "too_short": 0, "off_script": 0, "just_right": 0}
    assert empty["recent"] == []
    assert empty["suggestion"] == ""

    # 太长 1/4 = 25%（未达 50%）、跑题 2/4 = 50%：命中跑题规则（≥30%）。
    _make_room_with_feedback(rooms_dir, ["too_long", "off_script", "off_script", "just_right"], room_id="r-5")
    summary = _client(app, 1).get(_summary_url(room_id="r-5")).get_json()["data"]
    assert summary["counts"]["off_script"] == 2
    assert summary["suggestion"] == "跑题占比偏高，可把剧本忠实度调高"

    # 太短 ≥30% 且没有更高优先级命中时，建议调高浓度。
    _make_room_with_feedback(
        rooms_dir,
        ["too_short"] * 3 + ["just_right"] * 2,
        room_id="r-2",
    )
    too_short = _client(app, 1).get(_summary_url(room_id="r-2")).get_json()["data"]
    assert too_short["suggestion"] == "太短占比偏高，可把叙述浓度调高"

    # 四舍五入前先算比例：正好 1/3 = 33% 仍算命中。
    _make_room_with_feedback(rooms_dir, ["off_script", "off_script", "just_right"], room_id="r-3")
    borderline = _client(app, 1).get(_summary_url(room_id="r-3")).get_json()["data"]
    assert borderline["suggestion"] == "跑题占比偏高，可把剧本忠实度调高"

    # 全「正好」时不提任何建议。
    _make_room_with_feedback(rooms_dir, ["just_right"] * 3, room_id="r-4")
    neutral = _client(app, 1).get(_summary_url(room_id="r-4")).get_json()["data"]
    assert neutral["counts"]["just_right"] == 3
    assert neutral["suggestion"] == ""


def test_feedback_summary_only_counts_recent_window_and_requires_manage(tmp_path):
    app, rooms_dir = _make_app(tmp_path)
    _make_room_with_feedback(rooms_dir, ["too_long"] * 5 + ["just_right"] * 5)

    windowed = _client(app, 1).get(_summary_url(limit=3)).get_json()["data"]
    assert windowed["total"] == 3
    assert windowed["counts"] == {"too_long": 0, "too_short": 0, "off_script": 0, "just_right": 3}
    assert len(windowed["recent"]) == 3

    # limit 越界收敛到 [1, RECENT_LIMIT]，非法值回落到默认 20。
    assert _client(app, 1).get(_summary_url(limit=0)).get_json()["data"]["total"] == 1
    assert _client(app, 1).get(_summary_url(limit="bad")).get_json()["data"]["total"] == 10

    # 权限与房间接口一致：房主/房管/站点管理员可看，普通成员与站外用户 403。
    admin = _make_room(rooms_dir, room_id="r-admin", messages=[])
    info = json.loads((admin / "info.json").read_text(encoding="utf-8"))
    info["members"] = [_member(1, "owner"), _member(2), _member(3, "admin")]
    (admin / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    assert _client(app, 3).get(_summary_url(room_id="r-admin")).status_code == 200
    assert _client(app, 2).get(_summary_url(room_id="r-admin")).status_code == 403
    assert _client(app, 4).get(_summary_url(room_id="r-admin")).status_code == 403
    assert app.test_client().get(_summary_url()).status_code == 401
    assert _client(app, 1).get(_summary_url(room_id="r-missing")).status_code == 404
