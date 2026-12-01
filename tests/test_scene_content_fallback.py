"""场景静态卡的原文兜底链 + 剧本静态核心（core）的规则提炼。

背景（《无光的灯塔》实测）：图谱剧本的地点节点 ``body`` 是空字符串、``summary``
只有「登陆点」三个字，而房间运行态就把玩家放在这个节点上。只按「节点 id →
scene_manifest」匹配会让 KP 一行原文都拿不到，只能自己编。这里锁住三件事：

1. ``scene_static_payload`` 的兜底顺序：节点正文 → 节点指针/scene_id/id → 标题相似度
   → background 类模块，且每一步都在 ``source`` / ``reason`` 里留痕。
2. 超长正文截断时必须点名模块 id，模型才知道下一步读哪一个。
3. ``core.summary`` / ``core.facts`` 由规则从剧本显式内容提炼，不含任何生成内容。
"""
import json
import logging
from pathlib import Path

from trpg_server.agents.kp_narration import (
    SCENE_CONTENT_HEAD,
    SCENE_CONTENT_LIMIT,
    scene_content_truncation_note,
)
from trpg_server.agents.prompt_builder import build_prompt_layers
from trpg_server.agents.tools.room import scene_static_payload
from trpg_server.scenario_store import (
    derive_scenario_core,
    load_scenario_record,
    normalize_scenario_payload,
    save_scenario_record,
)

LIGHTHOUSE_TEXT = (
    "航标岛的北岸有个小码头。调查员可以驶出黑暗到达码头，来到航标岛最安全的登陆点。\n"
    "码头前方是一条肮脏的小径，被高高的杂草包围。\n"
    "机械维修或者电气维修检定成功会表明，声音是发电机发出的。"
)
INTRO_TEXT = "现在是 1926 年四月十二日，晚上八点十五分左右。航标岛上的灯塔熄灭了。"


def _write_lighthouse_scenario(tmp_path: Path, modules=None, **extra) -> Path:
    """仿《无光的灯塔》：12 个模块里 0 个 narrative 正文，地点节点 body 全空。"""
    scenario_dir = tmp_path / "scenarios" / "scenario-100"
    scenario_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": 100,
        "title": "无光的灯塔",
        "ruleset_id": "coc7",
        "scenario_version": "1.0.0",
        "playerCount": 4,
        "import_mode": "package",
        "notes": "中文译本",
        **extra,
    }
    payload["modules"] = modules if modules is not None else [
        {
            "id": "sec_2",
            "module_type": "background",
            "title": "模组概述",
            "summary": "玩家作为受雇者前往航标岛。",
            "content": "模组概述\n玩家作为受雇者，于 1926 年四月十二日前往航标岛。",
        },
        {
            "id": "sec_4",
            "module_type": "scene",
            "scene_id": 1796107761276,
            "title": "导入",
            "summary": "向玩家朗读或复述：现在是 1926 年四月十二日。",
            "content": INTRO_TEXT,
        },
        {
            "id": "sec_6",
            "module_type": "scene",
            "scene_id": 1796107761278,
            "title": "熄灭的灯塔",
            "summary": "熄灭的灯塔\n航标岛的北岸有个小码头，是最安全的登陆点。",
            "content": LIGHTHOUSE_TEXT,
        },
        {
            "id": "sec_9",
            "module_type": "background",
            "title": "怪物档案",
            "content": "两栖类深潜者的属性数据。",
        },
    ]
    (scenario_dir / "scenario.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return scenario_dir


def _write_narrative(scenario_dir: Path, nodes) -> None:
    (scenario_dir / "narrative.json").write_text(
        json.dumps({"schema_version": 2, "nodes": nodes, "edges": []}, ensure_ascii=False),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 1. 兜底链
# ---------------------------------------------------------------------------
def test_empty_node_body_falls_back_to_scene_module_by_node_id(tmp_path):
    """节点 body 为空时，按节点 id/scene_id 精确命中模块，并取到完整正文。"""
    _write_lighthouse_scenario(tmp_path)
    payload = scene_static_payload(
        tmp_path / "scenarios",
        100,
        "1.0.0",
        "sec_6",
        node={"id": "sec_6", "title": "熄灭的灯塔", "summary": "熄灭的灯塔", "body": ""},
    )
    assert payload is not None
    assert payload["source"] == "module"
    assert payload["module_id"] == "sec_6"
    assert payload["content"] == LIGHTHOUSE_TEXT
    assert "节点指针" in payload["reason"] or "scene_id" in payload["reason"] or "命中模块" in payload["reason"]
    # scene_manifest 的顺序：sec_4 是第 1 个场景，sec_6 是第 2 个。
    assert payload["order"] == 2


def test_title_similarity_matches_landing_node_to_lighthouse_module(tmp_path):
    """「北码头 / 登陆点」这类图谱地点节点只能靠标题相似度对上剧本模块。"""
    _write_lighthouse_scenario(tmp_path)
    payload = scene_static_payload(
        tmp_path / "scenarios",
        100,
        "1.0.0",
        "north_dock",
        node={"id": "north_dock", "title": "北码头", "summary": "登陆点", "body": "", "objects": []},
    )
    assert payload is not None
    # 关键：不能落地到「导入」（sec_4），必须落到写着小码头的「熄灭的灯塔」（sec_6）。
    assert payload["module_id"] == "sec_6"
    assert payload["source"] == "module"
    assert "标题相似度" in payload["reason"]
    assert "北码头" in payload["reason"]
    assert payload["content"] == LIGHTHOUSE_TEXT


def test_title_similarity_also_covers_grounds_and_tower_nodes(tmp_path):
    """「灯塔场院 / 灯塔塔顶」也读同一段场景原文，而不是退回背景模块。"""
    _write_lighthouse_scenario(tmp_path)
    for node_id, title, summary in (
        ("lighthouse_grounds", "灯塔场院", "通向北码头与小屋"),
        ("lighthouse_tower", "灯塔塔顶", "灯已熄灭"),
    ):
        payload = scene_static_payload(
            tmp_path / "scenarios",
            100,
            "1.0.0",
            node_id,
            node={"id": node_id, "title": title, "summary": summary, "body": ""},
        )
        assert payload is not None, node_id
        assert payload["module_id"] == "sec_6", node_id
        assert payload["source"] == "module", node_id


def test_node_body_wins_over_module_text(tmp_path):
    """节点自带正文（作者按地点切好的切片）优先于模块全文。"""
    _write_lighthouse_scenario(tmp_path)
    payload = scene_static_payload(
        tmp_path / "scenarios",
        100,
        "1.0.0",
        "north_dock",
        node={
            "id": "north_dock",
            "title": "北码头",
            "summary": "登陆点",
            "body": "木板被海水泡得发涨。",
        },
    )
    assert payload is not None
    assert payload["source"] == "node"
    assert payload["content"] == "木板被海水泡得发涨。"
    # 仍然带上可读模块 id，方便模型需要更多细节时按 ID 读原文。
    assert payload["module_id"] == "sec_6"


def test_narrative_node_is_loaded_from_disk_when_not_passed(tmp_path):
    """调用方只给节点 id 时，payload 自己从 narrative.json 读出标题与摘要。"""
    scenario_dir = _write_lighthouse_scenario(tmp_path)
    _write_narrative(
        scenario_dir,
        [
            {
                "id": "north_dock",
                "kind": "location",
                "title": "北码头",
                "summary": "登陆点",
                "body": "",
                "objects": [],
            }
        ],
    )
    payload = scene_static_payload(tmp_path / "scenarios", 100, "1.0.0", "north_dock")
    assert payload is not None
    assert payload["module_id"] == "sec_6"
    assert payload["title"] == "熄灭的灯塔"


def test_background_fallback_marks_source_and_reason(tmp_path):
    """连标题相似度都没有命中时，退回「模组概述 / 背景」类模块并标明来源与原因。"""
    _write_lighthouse_scenario(tmp_path)
    payload = scene_static_payload(
        tmp_path / "scenarios",
        100,
        "1.0.0",
        "cathedral",
        node={"id": "cathedral", "title": "废弃教堂", "summary": "钟楼", "body": ""},
    )
    assert payload is not None
    assert payload["source"] == "background"
    # 命中的是概述类模块，不是「怪物档案」（档案/怪物在排除名单里）。
    assert payload["module_ids"] == ["sec_2"]
    assert "背景类模块" in payload["reason"]
    assert "废弃教堂" in payload["reason"]
    assert "模组概述" in payload["content"]
    # 内容里逐字带出模块正文，正文标题行也保留，方便模型指回模块。
    assert "玩家作为受雇者" in payload["content"]


def test_background_fallback_includes_background_module(tmp_path):
    """「背景」类模块也是合法兜底来源（顺序：模组概述 → 背景）。"""
    modules = [
        {"id": "bg-overview", "module_type": "background", "title": "模组概述", "content": "概述正文。"},
        {"id": "bg-setting", "module_type": "background", "title": "背景", "content": "背景正文：航标岛很危险。"},
        {"id": "bg-scene", "module_type": "scene", "scene_id": 5, "title": "灯塔", "content": "灯塔正文。"},
    ]
    _write_lighthouse_scenario(tmp_path, modules=modules)
    payload = scene_static_payload(
        tmp_path / "scenarios",
        100,
        "1.0.0",
        "harbor",
        node={"id": "harbor", "title": "礼拜堂", "summary": "祭坛", "body": ""},
    )
    assert payload is not None
    assert payload["source"] == "background"
    assert payload["module_ids"] == ["bg-overview", "bg-setting"]
    assert "概述正文" in payload["content"]
    assert "背景正文" in payload["content"]


def test_unknown_location_still_gets_background_modules(tmp_path):
    """地点完全陌生时也不能空手：退回背景类模块并标 source="background"。"""
    _write_lighthouse_scenario(tmp_path)
    payload = scene_static_payload(tmp_path / "scenarios", 100, "1.0.0", "999999")
    assert payload is not None
    assert payload["source"] == "background"
    assert payload["module_id"] == "sec_2"


def test_no_background_modules_returns_none(tmp_path):
    """连背景类模块都没有时返回 None（调用方静默退回摘要，不抛异常）。"""
    modules = [
        {"id": "sc-1", "module_type": "scene", "scene_id": 1, "title": "开场", "content": "玩家推开门。"},
    ]
    _write_lighthouse_scenario(tmp_path, modules=modules)
    assert scene_static_payload(tmp_path / "scenarios", 100, "1.0.0", "north_dock") is None
    assert scene_static_payload(tmp_path / "scenarios", 4242, None, "north_dock") is None
    assert scene_static_payload(None, 100, None, "north_dock") is None


# ---------------------------------------------------------------------------
# 2. 截断
# ---------------------------------------------------------------------------
def test_truncation_names_the_module_id(tmp_path):
    long_text = "灯塔" * ((SCENE_CONTENT_LIMIT // 2) + 500)
    modules = [
        {"id": "sec_6", "module_type": "scene", "scene_id": 6, "title": "熄灭的灯塔", "content": long_text},
    ]
    _write_lighthouse_scenario(tmp_path, modules=modules)
    payload = scene_static_payload(tmp_path / "scenarios", 100, "1.0.0", "sec_6")
    assert payload is not None
    assert payload["content_truncated"] is True
    assert payload["content_length"] == len(long_text)
    assert payload["content"].startswith(long_text[:SCENE_CONTENT_HEAD])
    # 两行说明都要在：一行指向工具，一行点名被截断的模块 id。
    assert scene_content_truncation_note(len(long_text)) in payload["content"]
    assert "需要完整内容请读模块 sec_6" in payload["content"]
    assert len(payload["content"]) < SCENE_CONTENT_LIMIT


# ---------------------------------------------------------------------------
# 3. 剧本静态核心：规则提炼
# ---------------------------------------------------------------------------
def _labeled_scenario() -> dict:
    return {
        "id": 7,
        "title": "灰烬里的钟声",
        "ruleset_id": "coc7",
        "scenario_version": "1.0.0",
        "global_summary": "1926 年四月十二日，调查员被困在航标岛，灯塔已熄灭。",
        # 实测 bug：notes 是译注，绝不能顶到「剧本静态核心」。
        "notes": "中文译本",
        "modules": [
            {
                "id": "bg-1",
                "module_type": "background",
                "title": "模组概述",
                "content": (
                    "模组概述\n这是一个关于灯塔的短模组。\n"
                    "时间：1926 年四月十二日\n"
                    "地点：航标岛\n"
                    "目标：查明灯塔熄灭的原因\n"
                    "禁忌：不要在塔顶点燃灯火"
                ),
            },
            {
                "id": "sc-1",
                "module_type": "scene",
                "scene_id": 1,
                "title": "熄灭的灯塔",
                "content": "航标岛的北岸有个小码头。",
            },
        ],
    }


def test_core_summary_and_facts_come_from_explicit_fields_only():
    core = normalize_scenario_payload(_labeled_scenario())["core"]
    assert core["derived_by"] == "rules"
    assert core["summary"].startswith("1926 年四月十二日")
    assert core["summary_source"] == "scenario.global_summary"
    labels = {fact["label"] for fact in core["facts"]}
    assert {"时间", "地点", "目标", "禁忌"} <= labels
    source_text = _labeled_scenario()["modules"][0]["content"]
    for fact in core["facts"]:
        assert fact["value"]
        # 每条事实都必须能指回剧本原文（不允许生成内容）。
        assert fact["value"] in source_text or fact["value"] in _labeled_scenario()["global_summary"]
        assert fact["source"].startswith(("scenario.", "module:"))
    assert core["facts"][0]["source"].startswith("module:bg-1")


def test_derive_scenario_core_is_deterministic():
    """规则提炼是纯函数：同样输入两次结果逐字相同（没有随机、没有时间、没有 AI）。"""
    first = derive_scenario_core(normalize_scenario_payload(_labeled_scenario()))
    second = derive_scenario_core(normalize_scenario_payload(_labeled_scenario()))
    assert first == second
    assert first["summary_source"] == "scenario.global_summary"


def test_core_summary_falls_back_to_overview_module_first_paragraph():
    payload = _labeled_scenario()
    payload.pop("global_summary")
    core = normalize_scenario_payload(payload)["core"]
    # 首段取模块正文（标题行被跳过），来源写明是哪个模块。
    assert core["summary"].startswith("这是一个关于灯塔的短模组")
    assert core["summary_source"] == "module:bg-1·模组概述"


def test_core_stays_empty_and_warns_when_nothing_explicit(caplog, monkeypatch):
    # warning 按剧本去重（归一化每次读剧本都会跑一遍），这里清空去重表再断言。
    import trpg_server.scenario_store as scenario_store

    monkeypatch.setattr(scenario_store, "_CORE_WARNED", set())
    payload = {
        "id": 8,
        "title": "空剧本",
        "modules": [
            {"id": "sc-1", "module_type": "scene", "scene_id": 1, "title": "开场", "content": "玩家推开门。"},
        ],
    }
    with caplog.at_level(logging.WARNING):
        core = normalize_scenario_payload(payload)["core"]
    # 宁可空，也不要假：没有显式内容就留空。
    assert core["summary"] == ""
    assert core["facts"] == []
    assert any("core.summary 留空" in record.message for record in caplog.records)
    assert any("core.facts 留空" in record.message for record in caplog.records)


def test_core_is_persisted_and_survives_round_trip(tmp_path):
    scenarios_dir = tmp_path / "scenarios"
    descriptor = save_scenario_record(scenarios_dir, _labeled_scenario())
    stored = json.loads(Path(descriptor).read_text(encoding="utf-8"))
    assert stored["core"]["summary"].startswith("1926 年")
    reloaded = load_scenario_record(Path(descriptor), scenarios_dir)
    assert reloaded["core"]["summary"] == stored["core"]["summary"]
    assert {fact["label"] for fact in reloaded["core"]["facts"]} >= {"时间", "地点"}
    # 幂等：反复归一化不改变结果（推导是纯函数，不依赖随机或时间）。
    assert normalize_scenario_payload(reloaded)["core"] == reloaded["core"]


# ---------------------------------------------------------------------------
# 4. 提示词静态层：core 不再为空，也不再拿译注顶替
# ---------------------------------------------------------------------------
def _scenario_card(messages) -> dict:
    line = next(text for text in messages if text.startswith("剧本静态核心"))
    return json.loads(line.split("：", 1)[1])


def test_prompt_card_exposes_rule_derived_core():
    scenario = normalize_scenario_payload(_labeled_scenario())
    layers = build_prompt_layers(
        global_rules="rules",
        scenario=scenario,
        scene=None,
        room_state={},
        history=[],
        user_input="我看看周围",
    )
    card = _scenario_card([message["content"] for message in layers.messages])
    assert card["core"].startswith("1926 年四月十二日")
    assert card["facts"]
    assert card["facts"][0]["label"] == "时间"


def test_scene_card_includes_source_and_module_id():
    """静态卡要带上来源与判定原因，模型才知道这段原文是从哪来的、要不要再读模块。"""
    scenario = normalize_scenario_payload(_labeled_scenario())
    layers = build_prompt_layers(
        global_rules="rules",
        scenario=scenario,
        scene={
            "id": "north_dock",
            "title": "北码头",
            "content": LIGHTHOUSE_TEXT,
            "module_id": "sec_6",
            "source": "module",
            "reason": "按标题相似度匹配",
        },
        room_state={},
        history=[],
        user_input="我看看周围",
    )
    line = next(text for text in [m["content"] for m in layers.messages] if text.startswith("场景静态卡"))
    card = json.loads(line.split("：", 1)[1])
    assert card["module_id"] == "sec_6"
    assert card["source"] == "module"
    assert "标题相似度" in card["reason"]
    assert card["content"] == LIGHTHOUSE_TEXT


def test_prompt_card_does_not_use_notes_as_core():
    """备注（实测值「中文译本」）不是剧情摘要，不能顶到 core 栏。"""
    layers = build_prompt_layers(
        global_rules="rules",
        scenario={"id": 1, "notes": "中文译本", "description": "中文译本"},
        scene=None,
        room_state={},
        history=[],
        user_input="我看看周围",
    )
    card = _scenario_card([message["content"] for message in layers.messages])
    assert card["core"] == ""


# ---------------------------------------------------------------------------
# 5. 端到端：房间运行态在 north_dock 上时，提示词里必须出现场景原文
# ---------------------------------------------------------------------------
class _FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "tester", "role": "ADMIN"}


class _FakeKnowledgeBase:
    def __init__(self, **_kwargs):
        pass

    def search(self, *_args, **_kwargs):
        return []

    def catalog(self, *_args, **_kwargs):
        return []


class _NoCache:
    """流水线里的缓存是模块级单例，测试必须换成永不命中也不写入的桩。"""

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


def _graph_room(tmp_path: Path) -> None:
    """房间运行态：图谱位置 north_dock，但 room_info 的 active_scene_id 还停在「导入」。"""
    scenario_dir = _write_lighthouse_scenario(tmp_path)
    _write_narrative(
        scenario_dir,
        [
            {
                "id": "north_dock",
                "kind": "location",
                "title": "北码头",
                "summary": "登陆点",
                "body": "",
                "objects": [],
            }
        ],
    )
    room_dir = tmp_path / "rooms" / "r-1"
    room_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "id": "r-1",
        "name": "灯塔房",
        "creator_id": 1,
        "room_mode": "scripted",
        "ai_kp_enabled": True,
        "scenario_binding": "required",
        "ruleset_id": "coc7",
        "scenario_id": 100,
        "scenario_version": "1.0.0",
        # 实测 bug：这里指向「导入」（sec_4），玩家实际却在 north_dock 上。
        "active_scene_id": 1796107761276,
        "scenario_started_at": "2025-01-01T00:00:00",
        "house_rules": {"kp_context_injection": "full"},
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
    state = {"narrative": {"location": "north_dock", "visit_log": ["north_dock"]}}
    (room_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _capture_prompt(tmp_path: Path, monkeypatch) -> list[str]:
    """跑一轮真实 /api/chat，返回实际发给模型的全部消息文本。"""
    import trpg_server.agents.turn_pipeline as pipeline
    from trpg_server.agents.runtime import AgentCompletionResult
    from trpg_server.app_factory import create_app

    _graph_room(tmp_path)
    client = create_app(
        {
            "TESTING": True,
            "USER_MANAGER": _FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "ROOMS_DIR": tmp_path / "rooms",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": tmp_path / "characters",
            "ROOM_ARCHIVES_DIR": tmp_path / "room-archives",
            "HISTORY_DIR": tmp_path / "history",
            "LOGS_DIR": tmp_path / "logs",
            "KNOWLEDGE_BASES_DIR": tmp_path / "knowledge",
        }
    ).test_client()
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
    monkeypatch.setattr(pipeline, "KnowledgeBaseService", _FakeKnowledgeBase)
    import trpg_server.routes.chat as chat_routes

    monkeypatch.setattr(chat_routes, "_EXACT_CACHE", _NoCache())
    monkeypatch.setattr(chat_routes, "_SEMANTIC_CACHE", _NoCache())
    monkeypatch.setattr(chat_routes, "_PREFIX_CACHE", _NoCache())

    captured: dict = {}

    def fake_run_agent_completion(**kwargs):
        captured["messages"] = [str(item.get("content") or "") for item in kwargs["base_payload"].get("messages") or []]
        return AgentCompletionResult(
            content="码头上只有杂草和小径。",
            token_count=8,
            prompt_token_count=6,
            completion_token_count=2,
            direct_messages=[],
            tool_messages=[],
        )

    monkeypatch.setattr(pipeline, "run_agent_completion", fake_run_agent_completion)
    response = client.post(
        "/api/chat",
        json={"room_id": "r-1", "user_id": 1, "content": "我看看周围"},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200, response.get_json()
    return captured["messages"]


def _scene_card(messages: list[str]) -> dict:
    line = next(text for text in messages if text.startswith("场景静态卡"))
    return json.loads(line.split("：", 1)[1])


def test_runtime_location_wins_over_stale_active_scene_id(tmp_path, monkeypatch):
    """玩家站在 north_dock 上时，注入的必须是 sec_6 的原文，而不是「导入」。"""
    messages = _capture_prompt(tmp_path, monkeypatch)
    card = _scene_card(messages)
    assert card["module_id"] == "sec_6"
    assert card["source"] == "module"
    # 这段正文在实测日志里从未出现在提示词里。
    assert "航标岛的北岸有个小码头" in card["content"]
    assert INTRO_TEXT not in card["content"]
    # 卡片带出正文长度是否被截断，模型据此决定要不要再读模块。
    assert card["content_truncated"] is False
    assert card["module_ids"] == ["sec_6"]
    prompt = "\n".join(messages)
    # 提示词里不能再有「上下文是精简版」这种自我豁免句。
    assert "注入的上下文是精简版" not in prompt
