"""KP 叙述指令、房规三档开关与场景原文注入。"""
import json

from trpg_server.agents.kp_narration import (
    DEFAULT_KP_CONTEXT_INJECTION,
    DEFAULT_KP_NARRATION_FIDELITY,
    DEFAULT_KP_NARRATION_VERBOSITY,
    SCENE_CONTENT_HEAD,
    SCENE_CONTENT_LIMIT,
    build_kp_directive_block,
    build_narration_directive,
    build_scene_directive,
    resolve_kp_narration_settings,
    scene_content_truncation_note,
)
from trpg_server.agents.runtime import AgentCompletionResult
from trpg_server.agents.tools.room import scene_static_payload
from trpg_server.app_factory import create_app
from trpg_server.room_ops.constants import DEFAULT_ROOM_HOUSE_RULES, HOUSE_RULE_DEFINITIONS

SCENE_TEXT = "门厅的青石台阶上积了一层薄灰，铁门半掩着，门后没有灯。"


def _write_scenario(tmp_path, content=SCENE_TEXT, scene_id=1):
    scenario_dir = tmp_path / "scenarios" / "scenario-1"
    scenario_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": 1,
        "title": "灰烬里的钟声",
        "ruleset_id": "coc7",
        "scenario_version": "1.0.0",
        "playerCount": 1,
        "modules": [
            {
                "id": "scene-module-1",
                "module_type": "scene",
                "scene_id": scene_id,
                "title": "旧宅·门厅",
                "summary": "积灰的门厅",
                "visibility": "kp",
                "send_to_ai": True,
                "content": content,
            }
        ],
    }
    (scenario_dir / "scenario.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return scenario_dir


def test_house_rule_definitions_expose_three_kp_narration_switches():
    """三个开关都是普通 enum（不是 nullable），默认值必须让老房间直接走新行为。"""
    expected = {
        "kp_context_injection": ("full", ["full", "lean", "off"]),
        "kp_narration_fidelity": ("balanced", ["strict", "balanced", "loose", "free"]),
        "kp_narration_verbosity": ("standard", ["concise", "standard", "immersive"]),
    }
    for key, (default, values) in expected.items():
        spec = HOUSE_RULE_DEFINITIONS[key]
        assert spec["type"] == "enum"
        assert spec["default"] == default
        assert spec["values"] == values
        # 带 ai_prompt 的开关会被全局提示开关门控：叙述开关不能被那个总开关挡住。
        assert spec["ai_prompt"] is False
        assert DEFAULT_ROOM_HOUSE_RULES[key] == default


def test_narration_directive_carries_block_and_sentence_limits():
    """每档浓度都必须写清块数与句数上限，否则弱模型不会遵守。"""
    limits = {
        "concise": ("旁白每块 ≤2 句", "1–2 块", "NPC 台词 ≤30 字"),
        "standard": ("旁白每块 ≤3 句", "2–3 块", "NPC 台词 ≤40 字"),
        "immersive": ("旁白每块 ≤4 句", "3–5 块", "NPC 台词 ≤50 字"),
    }
    for verbosity, fragments in limits.items():
        text = build_narration_directive("balanced", verbosity)
        for fragment in fragments:
            assert fragment in text, f"{verbosity} 缺少 {fragment}"
        # 输出结构与 few-shot 与浓度无关，始终存在。
        assert "【旁白】" in text
        assert "【NPC:名字】" in text
        assert "一个【旁白】块只推进一个信息单元" in text
        assert "不复述上一轮已经写过的环境" in text
        assert "不要模仿自己上一轮回复的篇幅" in text
        assert "4–6 块" in text


def test_narration_directive_covers_all_fidelity_tiers():
    """四档忠实度都要有「可以写 / 不可以写」，并统一收尾为「线索不能编」。"""
    for fidelity in ("strict", "balanced", "loose", "free"):
        text = build_narration_directive(fidelity, "standard")
        assert "可以写" in text
        assert "不可以写" in text
        assert "氛围可以扩写，线索不能编。" in text

    strict = build_narration_directive("strict", "standard")
    assert "只写剧本已经写明的部分" in strict
    assert "你没有看到更多" in strict

    balanced = build_narration_directive("balanced", "standard")
    assert "天气、光线、气味、声音、质感" in balanced
    assert "剧本没写的地点" in balanced

    loose = build_narration_directive("loose", "standard")
    assert "小道具" in loose
    assert "新增主线线索" in loose

    free = build_narration_directive("free", "standard")
    assert "即兴支线" in free
    assert "结局条件" in free


def test_narration_directive_ships_standard_and_concise_examples():
    text = build_narration_directive("balanced", "standard")
    assert "【标准档示例】" in text
    assert "【简洁档示例】" in text
    # immersive 复用标准档示例，不需要另写一份。
    assert "immersive 复用标准档示例" in text
    # 两段示例同时在场，所以必须声明「篇幅上限看浓度档」，否则 concise 会被撑长。
    assert "篇幅上限以上面的浓度档为准" in text
    # 示例本身要演示分块：旁白块与 NPC 块都出现。
    assert text.count("【旁白】") >= 3
    assert "【NPC:" in text


def test_off_mode_produces_no_directive():
    """off 档连叙述指令都不注入，完全回到旧提示词。"""
    assert build_kp_directive_block({"kp_context_injection": "off"}) == ""
    assert (
        build_kp_directive_block(
            {"kp_context_injection": "off", "kp_narration_fidelity": "strict"},
            scene_title="旧宅·门厅",
            has_full_text=True,
        )
        == ""
    )
    # 其余两档必须仍然产出指令（否则开关等于失效）。
    for mode in ("full", "lean"):
        assert build_kp_directive_block({"kp_context_injection": mode}) != ""


def test_unconfigured_room_defaults_to_full_balanced_standard():
    """老房间没有 house_rules：默认 full / balanced / standard。"""
    expected = {
        "context_injection": "full",
        "fidelity": "balanced",
        "verbosity": "standard",
    }
    assert resolve_kp_narration_settings(None) == expected
    assert resolve_kp_narration_settings({}) == expected
    assert resolve_kp_narration_settings("not-a-dict") == expected
    # 只存了别的房规（例如 BGM）也不能影响叙述开关的默认值。
    assert resolve_kp_narration_settings({"bgm_mode": "list"}) == expected
    # 非法取值同样退回默认，而不是把房间卡在一个无效档位上。
    assert resolve_kp_narration_settings({"kp_narration_fidelity": "cinematic"})["fidelity"] == "balanced"
    assert (
        resolve_kp_narration_settings({"kp_narration_verbosity": "verbose"})["verbosity"]
        == DEFAULT_KP_NARRATION_VERBOSITY
    )
    assert (
        resolve_kp_narration_settings({"kp_context_injection": "partial"})["context_injection"]
        == DEFAULT_KP_CONTEXT_INJECTION
    )
    assert DEFAULT_KP_NARRATION_FIDELITY == "balanced"
    # 未配置房间也要拿到叙述指令（新行为默认生效）。
    assert "线索不能编" in build_kp_directive_block({})


def test_scene_directive_points_at_module_tool_when_text_is_missing():
    with_text = build_scene_directive("旧宅·门厅", True)
    assert "【当前场景（剧本原文）·旧宅·门厅】" in with_text
    assert "本段是 KP 唯一的事实来源" in with_text
    assert "room.get_scenario_module" not in with_text

    without_text = build_scene_directive("", False)
    assert "【当前场景（仅摘要）】" in without_text
    assert "room.get_scenario_module" in without_text


def test_scene_static_payload_reads_module_content(tmp_path):
    _write_scenario(tmp_path)
    payload = scene_static_payload(tmp_path / "scenarios", 1, "1.0.0", 1)
    assert payload is not None
    assert payload["id"] == "1"
    assert payload["title"] == "旧宅·门厅"
    assert payload["content"] == SCENE_TEXT
    assert payload["content_truncated"] is False
    # 序号与 scene_manifest 对齐。
    assert payload["order"] == 1
    # 场景 id 对不上、剧本缺失时静默返回 None，不抛异常。
    assert scene_static_payload(tmp_path / "scenarios", 1, "1.0.0", 99) is None
    assert scene_static_payload(tmp_path / "scenarios", 4242, None, 1) is None
    assert scene_static_payload(None, 1, None, 1) is None


def test_scene_static_payload_keeps_manifest_order(tmp_path):
    """第二个场景的 order 必须是 2（只数 scene/ending，不把其它模块算进去）。"""
    scenario_dir = tmp_path / "scenarios" / "scenario-9"
    scenario_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": 9,
        "title": "两幕剧本",
        "ruleset_id": "coc7",
        "scenario_version": "1.0.0",
        "playerCount": 1,
        "modules": [
            {"id": "bg", "module_type": "background", "title": "背景", "content": "背景正文"},
            {"id": "m-1", "module_type": "scene", "scene_id": 11, "title": "第一幕", "content": "第一幕正文"},
            {"id": "m-2", "module_type": "scene", "scene_id": 12, "title": "第二幕", "content": "第二幕正文"},
        ],
    }
    (scenario_dir / "scenario.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    first = scene_static_payload(tmp_path / "scenarios", 9, "1.0.0", 11)
    second = scene_static_payload(tmp_path / "scenarios", 9, "1.0.0", 12)
    assert first["order"] == 1
    assert second["order"] == 2
    assert second["content"] == "第二幕正文"


def test_scene_static_payload_truncates_long_content(tmp_path):
    long_text = "灯" * (SCENE_CONTENT_LIMIT + 500)
    _write_scenario(tmp_path, content=long_text)
    payload = scene_static_payload(tmp_path / "scenarios", 1, "1.0.0", 1)
    assert payload is not None
    assert payload["content_truncated"] is True
    assert payload["content_length"] == SCENE_CONTENT_LIMIT + 500
    assert payload["content"].startswith("灯" * SCENE_CONTENT_HEAD)
    assert scene_content_truncation_note(SCENE_CONTENT_LIMIT + 500) in payload["content"]
    assert "room.get_scenario_module" in payload["content"]
    # 截断后的正文必须远小于原文，静态前缀才不会撑爆请求。
    assert len(payload["content"]) < SCENE_CONTENT_LIMIT


def _app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "USER_MANAGER": FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "ROOMS_DIR": tmp_path / "rooms",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": tmp_path / "characters",
            "ROOM_ARCHIVES_DIR": tmp_path / "room-archives",
            "HISTORY_DIR": tmp_path / "history",
            "LOGS_DIR": tmp_path / "logs",
            "KNOWLEDGE_BASES_DIR": tmp_path / "knowledge",
        }
    )


class FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "tester", "role": "ADMIN"}


class FakeKnowledgeBase:
    def __init__(self, **_kwargs):
        pass

    def search(self, *_args, **_kwargs):
        return []

    def catalog(self, *_args, **_kwargs):
        return []


def _write_scenario_room(tmp_path, house_rules):
    room_dir = tmp_path / "rooms" / "r-1"
    room_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "id": "r-1",
        "name": "Test Room",
        "creator_id": 1,
        "room_mode": "scripted",
        "ai_kp_enabled": True,
        "scenario_binding": "required",
        "ruleset_id": "coc7",
        "scenario_id": 1,
        "scenario_version": "1.0.0",
        "active_scene_id": 1,
        "scenario_started_at": "2025-01-01T00:00:00",
        "house_rules": house_rules,
        "members": [
            {
                "user_id": 1,
                "username": "tester",
                "role": "ADMIN",
                "status": "active",
                "is_active": True,
                "room_role": "owner",
            },
        ],
    }
    (room_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")


class _NoCache:
    """测试缓存桩：永不命中也不写入。

    流水线里的 exact/semantic/prefix 缓存是模块级单例，同一进程内的多个用例
    共用同一份内容，不隔离就会拿到上一个用例的回复（模型根本不会被调用）。
    """

    default_ttl = 0

    def get(self, *_args, **_kwargs):
        return None

    def set(self, *_args, **_kwargs):
        return None

    def lookup(self, *_args, **_kwargs):
        return None

    def record(self, *_args, **_kwargs):
        return None

    def remember(self, *_args, **_kwargs):
        return None


def _capture_prompt(tmp_path, monkeypatch, house_rules, content="我推开门"):
    """跑一轮真实 /api/chat，返回实际发给模型的全部系统提示文本。"""
    import trpg_server.agents.turn_pipeline as pipeline

    _write_scenario(tmp_path)
    _write_scenario_room(tmp_path, house_rules)
    client = _app(tmp_path).test_client()
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")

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
    # 缓存单例挂在路由层，按请求传进流水线；替换成永不命中的桩，避免跨用例串味。
    import trpg_server.routes.chat as chat_routes

    monkeypatch.setattr(chat_routes, "_EXACT_CACHE", _NoCache())
    monkeypatch.setattr(chat_routes, "_SEMANTIC_CACHE", _NoCache())
    monkeypatch.setattr(chat_routes, "_PREFIX_CACHE", _NoCache())

    captured = {}

    def fake_run_agent_completion(**kwargs):
        messages = kwargs["base_payload"].get("messages") or []
        captured["messages"] = [str(item.get("content") or "") for item in messages]
        captured["prompt"] = "\n".join(captured["messages"])
        return AgentCompletionResult(
            content="门厅里没有灯。",
            token_count=8,
            prompt_token_count=6,
            completion_token_count=2,
            direct_messages=[],
            tool_messages=[],
        )

    monkeypatch.setattr(pipeline, "run_agent_completion", fake_run_agent_completion)
    response = client.post(
        "/api/chat",
        json={"room_id": "r-1", "user_id": 1, "content": content},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200, response.get_json()
    assert captured["prompt"], "提示词没有被组装出来"
    return captured["prompt"], captured["messages"]


def test_full_mode_injects_scene_text_into_static_layer(tmp_path, monkeypatch):
    prompt, messages = _capture_prompt(
        tmp_path, monkeypatch, {"kp_context_injection": "full"}, content="我推开门走进门厅"
    )
    assert SCENE_TEXT in prompt
    # 原文必须落在静态层（场景静态卡那一条），不能塞进每轮都变的动态房间状态。
    scene_index = next(index for index, text in enumerate(messages) if "场景静态卡" in text)
    assert SCENE_TEXT in messages[scene_index]
    room_state_index = next(index for index, text in enumerate(messages) if "房间动态状态" in text)
    assert scene_index < room_state_index
    # 原文段落与叙述指令都在，且明确告知这是事实来源。
    assert "【当前场景（剧本原文）·旧宅·门厅】" in prompt
    assert "本段是 KP 唯一的事实来源" in prompt
    assert "线索不能编" in prompt
    # 旧的「够用就别读模块」劝退句必须消失，改成按 ID 读取其它模块。
    assert "检索结果足够回答时不要再调用" not in prompt
    assert "场景原文已在本轮提示词里" in prompt


def test_off_mode_pipeline_adds_no_directive(tmp_path, monkeypatch):
    """off 档连叙述指令都不注入：提示词回到旧行为，只剩原有摘要。"""
    prompt, messages = _capture_prompt(
        tmp_path, monkeypatch, {"kp_context_injection": "off"}, content="我在门厅里等着"
    )
    assert "线索不能编" not in prompt
    assert "【当前场景（" not in prompt
    assert SCENE_TEXT not in prompt
    # 摘要仍在房间快照的 scene_manifest 里——off 只关掉新注入，不动既有索引。
    assert "积灰的门厅" in prompt
    assert all("叙述指令·输出结构" not in text for text in messages)


def test_lean_mode_keeps_summary_only(tmp_path, monkeypatch):
    prompt, messages = _capture_prompt(
        tmp_path, monkeypatch, {"kp_context_injection": "lean"}, content="我在门厅里站一会儿"
    )
    assert SCENE_TEXT not in prompt
    scene_index = next(index for index, text in enumerate(messages) if "场景静态卡" in text)
    assert SCENE_TEXT not in messages[scene_index]
    assert "积灰的门厅" in prompt  # 摘要还在
    assert "【当前场景（仅摘要）·旧宅·门厅】" in prompt
    assert "room.get_scenario_module" in prompt
    assert "线索不能编" in prompt
