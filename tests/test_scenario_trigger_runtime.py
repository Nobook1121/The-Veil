"""剧本触发器运行时：目录注入、自动揭示、房规逃生舱与提示词零改动。

用三条线钉住行为：

1. **自动揭示只认服务端事实**（进入地点 / 拿到物品 / 检定成功），软条件只进目录；
2. **日志能回答「因为什么命中哪一条」**，字段里必须有 trigger_id 与 reason；
3. **老剧本零触发器时提示词与行为一字不变**，`kp_context_injection=off` 是逃生舱。
"""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from trpg_server.agents.kp_triggers import (
    auto_reveal_reason,
    auto_reveal_triggers,
    build_trigger_directive,
    fired_trigger_ids,
    resolve_kp_trigger_settings,
)
from trpg_server.agents.narrative.model import NarrativeBundle, NarrativeNode
from trpg_server.agents.narrative.runtime import NarrativeRuntime
from trpg_server.agents.narrative.state_store import load_narrative_state, save_narrative_state
from trpg_server.agents.narrative.store import save_bundle
from trpg_server.agents.prompt_builder import build_prompt_layers
from trpg_server.agents.token_accounting import SEGMENT_LABELS, attribute_prompt_segments
from trpg_server.agents.turn_pipeline import _cache_lookup_blockers
from trpg_server.room_ops.constants import HOUSE_RULE_DEFINITIONS


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _bundle() -> NarrativeBundle:
    """一个地点 + 四类触发器：自动揭示的 item/check/enter，以及纯软条件的 manual。"""
    return NarrativeBundle(
        scenario_id="s1",
        nodes=[
            NarrativeNode(id="room_hall", kind="location", title="门厅"),
            NarrativeNode(id="room_cellar", kind="location", title="地下室"),
        ],
        triggers=[
            {
                "id": "trg_key", "label": "钥匙卡片",
                # binding 是 manual 且没有 keyword，条件全是服务端事实 → 推定为 auto_kind=item
                "binding": {"kind": "manual"},
                "condition": {"item": "铜钥匙"},
                "content": "卡片上写着：钥匙已在你手里。",
            },
            {
                "id": "trg_spot", "label": "侦查卡片",
                "binding": {"kind": "manual"},
                "condition": {"check": {"skill": "侦查", "result": "success"}},
                "content": "你注意到地砖有一条细缝。",
            },
            {
                "id": "trg_enter_here", "label": "门厅首次进入",
                "binding": {"kind": "enter", "location_id": "room_hall"},
                "content": "门厅的钟停了。",
            },
            {
                "id": "trg_enter_elsewhere", "label": "地下室进入",
                "binding": {"kind": "enter", "location_id": "room_cellar"},
                "content": "地下室的冷气扑上来。",
            },
            {
                "id": "trg_enter_repeat", "label": "每次进门",
                # 非一次性进入由移动钩子按真实 first_time 求值，自动求值不得在原地反复揭示
                "binding": {"kind": "enter", "location_id": "room_hall"},
                "once": False,
                "content": "门厅的风又吹了一遍。",
            },
            {
                "id": "trg_talk", "label": "说服管家",
                # 旧 docx 的形状：binding 只能猜成 manual，条件是自然语言 → 软条件
                "binding": {"kind": "manual", "note": "玩家说服管家"},
                "condition": {"note": "玩家说服管家"},
                "needs_review": True,
                "content": "管家松了口。",
            },
            {
                "id": "trg_secret", "label": "KP 备忘",
                "binding": {"kind": "manual"},
                "condition": {"item": "铜钥匙"},
                "visibility": "kp_only",
                "content": "只有 KP 能看的内容。",
            },
        ],
    )


def _context(tmp_path: Path, narrative: dict | None = None) -> SimpleNamespace:
    scenarios = tmp_path / "scenarios"
    scenario_dir = scenarios / "s1"
    scenario_dir.mkdir(parents=True, exist_ok=True)
    (scenario_dir / "scenario.json").write_text('{"id": "s1", "modules": []}', encoding="utf-8")
    save_bundle(scenario_dir, _bundle())
    room_dir = tmp_path / "room"
    room_dir.mkdir(exist_ok=True)
    save_narrative_state(
        room_dir,
        narrative if narrative is not None else {"location": "room_hall", "clock": {"turn": 3}},
    )
    return SimpleNamespace(
        room_dir=room_dir,
        scenarios_dir=scenarios,
        room_id="room-1",
        room_info=lambda: {"scenario_id": "s1"},
    )


def _runtime(context: SimpleNamespace) -> NarrativeRuntime:
    return NarrativeRuntime.load(context)


def _prompt_kwargs() -> dict:
    return {
        "global_rules": "你是 KP。",
        "scenario": {"id": "s1", "scenario_version": "1", "core": "雨夜"},
        "scene": {"id": "room_hall", "title": "门厅"},
        "room_state": {"turn": 3},
        "history": [{"role": "user", "content": "我推门"}],
        "user_input": "我看看桌子",
    }


# ---------------------------------------------------------------------------
# 房规：三档 + 自动揭示开关
# ---------------------------------------------------------------------------


def test_settings_default_to_full_context_and_auto_on() -> None:
    assert resolve_kp_trigger_settings({}) == {"context": "full", "auto": True}
    assert resolve_kp_trigger_settings(None) == {"context": "full", "auto": True}


def test_settings_off_hatch_disables_catalog_and_auto_together() -> None:
    """`kp_context_injection=off` 承诺「完全回到旧行为」，不能只关一半。"""
    settings = resolve_kp_trigger_settings({"kp_context_injection": "off", "kp_trigger_auto": "on"})
    assert settings == {"context": "off", "auto": False}


def test_settings_auto_off_keeps_catalog() -> None:
    assert resolve_kp_trigger_settings({"kp_trigger_auto": "off"}) == {"context": "full", "auto": False}
    assert resolve_kp_trigger_settings({"kp_context_injection": "lean", "kp_trigger_auto": "off"}) == {
        "context": "lean",
        "auto": False,
    }


def test_settings_unknown_values_fall_back_to_defaults() -> None:
    assert resolve_kp_trigger_settings({"kp_context_injection": "大半", "kp_trigger_auto": "也许"}) == {
        "context": "full",
        "auto": True,
    }


def test_kp_trigger_auto_house_rule_shape() -> None:
    spec = HOUSE_RULE_DEFINITIONS["kp_trigger_auto"]
    assert spec["type"] == "enum"
    assert spec["values"] == ["on", "off"]
    assert spec["default"] == "on"
    assert spec["default"] in spec["values"]
    assert spec["ai_prompt"] is False
    assert spec["group"] == "ai_kp"
    assert spec["group_label_i18n"] == {"zh-CN": "AI 主持", "en-US": "AI Keeper"}
    assert spec["label_i18n"]["zh-CN"] and spec["label_i18n"]["en-US"]
    assert spec["description_i18n"]["zh-CN"] and spec["description_i18n"]["en-US"]
    # 下拉文案必须覆盖每个可选值，否则界面会退回英文枚举值。
    assert set(spec["option_labels"]) == set(spec["values"])
    assert all(labels.get("zh-CN") and labels.get("en-US") for labels in spec["option_labels"].values())


# ---------------------------------------------------------------------------
# 目录注入
# ---------------------------------------------------------------------------


def test_directive_is_empty_without_triggers_for_every_level() -> None:
    """老剧本零触发器：任何档位都产出空串，调用方据此不注入。"""
    for level in ("full", "lean", "off", "nonsense"):
        assert build_trigger_directive([], level=level) == ""
        assert build_trigger_directive(None, level=level) == ""


def test_directive_full_lists_ids_and_hit_hints(tmp_path) -> None:
    runtime = _runtime(_context(tmp_path))
    text = build_trigger_directive(
        runtime.resolver().triggers,
        level="full",
        auto=True,
        location_id="room_hall",
    )

    assert "trg_key" in text and "钥匙卡片" in text
    assert "拿到对应物品后自动揭示" in text
    assert "检定成功后自动揭示" in text
    assert "进入本地点时自动揭示" in text
    assert "trigger.request" in text
    # 目录只回答「有什么、怎么取」，绝不带触发器正文。
    assert "卡片上写着" not in text
    assert "你注意到地砖有一条细缝" not in text


def test_directive_lean_is_shorter_and_hintless(tmp_path) -> None:
    runtime = _runtime(_context(tmp_path))
    full = build_trigger_directive(runtime.resolver().triggers, level="full", location_id="room_hall")
    lean = build_trigger_directive(runtime.resolver().triggers, level="lean", location_id="room_hall")

    assert "trg_key" in lean and "钥匙卡片" in lean
    assert "自动揭示" not in lean
    assert "trigger.request" not in lean
    assert len(lean) < len(full)


def test_directive_filters_other_locations_disabled_and_disabled_triggers(tmp_path) -> None:
    runtime = _runtime(_context(tmp_path))
    specs = [dict(spec) for spec in runtime.resolver().triggers]
    for spec in specs:
        if spec["id"] == "trg_spot":
            spec["enabled"] = False

    text = build_trigger_directive(specs, level="full", location_id="room_hall")

    assert "trg_enter_elsewhere" not in text  # 不属于当前地点
    assert "trg_spot" not in text  # 作者停用了
    assert "trg_enter_here" in text


def test_directive_marks_already_revealed_once_triggers(tmp_path) -> None:
    runtime = _runtime(_context(tmp_path))
    text = build_trigger_directive(
        runtime.resolver().triggers,
        level="full",
        fired_ids={"trg_key"},
        location_id="room_hall",
    )
    line = next(item for item in text.splitlines() if item.startswith("- trg_key"))
    assert "已揭示" in line


def test_directive_says_so_when_auto_is_off(tmp_path) -> None:
    runtime = _runtime(_context(tmp_path))
    text = build_trigger_directive(
        runtime.resolver().triggers,
        level="full",
        auto=False,
        location_id="room_hall",
    )
    assert "自动揭示已关闭" in text
    assert "拿到对应物品后自动揭示" not in text


def test_directive_caps_entries(tmp_path) -> None:
    runtime = _runtime(_context(tmp_path))
    text = build_trigger_directive(
        runtime.resolver().triggers,
        level="full",
        location_id="room_hall",
        limit=1,
    )
    assert len([line for line in text.splitlines() if line.startswith("- ")]) == 1
    assert "未列出" in text


# ---------------------------------------------------------------------------
# 自动揭示
# ---------------------------------------------------------------------------


def test_auto_reveal_item_fires_and_logs_trigger_id_and_reason(tmp_path, caplog) -> None:
    context = _context(tmp_path, {"location": "room_hall", "items": ["铜钥匙"], "clock": {"turn": 3}})
    runtime = _runtime(context)

    with caplog.at_level(logging.INFO, logger="trpg_server.narrative"):
        result = auto_reveal_triggers(runtime)

    assert "trg_key" in result["triggers_fired"]
    assert result["reasons"]["trg_key"] == "item:铜钥匙"
    message = next(
        item for item in result["direct_messages"] if "trg_key" in item["metadata"]["trigger_ids"]
    )
    assert message["metadata"]["reveal_source"] == "auto"
    assert message["metadata"]["reveal_reasons"]["trg_key"] == "item:铜钥匙"
    assert "钥匙已在你手里" in message["content"]
    # 日志必须能回答「因为什么命中哪一条」。
    assert "narrative.trigger.auto_reveal" in caplog.text
    log_line = next(line for line in caplog.text.splitlines() if "trigger.auto_reveal" in line)
    assert "trg_key" in log_line
    assert "item:铜钥匙" in log_line
    # 揭示要落库，后续回合靠 trigger_fires 做一次性判断。
    assert load_narrative_state(runtime.room_dir)["trigger_fires"]["trg_key"]["count"] == 1


def test_auto_reveal_check_fires_once_only(tmp_path) -> None:
    context = _context(
        tmp_path,
        {"location": "room_hall", "checks": [{"skill": "侦查", "result": "success"}], "clock": {"turn": 3}},
    )
    runtime = _runtime(context)

    first = auto_reveal_triggers(runtime)
    assert first["reasons"]["trg_spot"] == "check:侦查=success"

    second = auto_reveal_triggers(_runtime(context))
    assert second["triggers_fired"] == []
    assert second["direct_messages"] == []


def test_auto_reveal_skips_soft_conditions(tmp_path) -> None:
    """自然语言条件（docx 导入）永远不自动揭示，只出现在目录里。"""
    context = _context(tmp_path, {"location": "room_hall", "clock": {"turn": 3}})
    runtime = _runtime(context)
    specs = {spec["id"]: spec for spec in runtime.resolver().triggers}
    assert specs["trg_talk"]["auto"] is False
    assert specs["trg_talk"]["auto_kind"] is None

    result = auto_reveal_triggers(runtime)
    assert "trg_talk" not in result["triggers_fired"]


def test_auto_reveal_respects_kp_only_visibility(tmp_path) -> None:
    context = _context(tmp_path, {"location": "room_hall", "items": ["铜钥匙"], "clock": {"turn": 3}})
    runtime = _runtime(context)

    result = auto_reveal_triggers(runtime)

    assert "trg_secret" not in result["triggers_fired"]
    assert any(
        item["trigger_id"] == "trg_secret" and item["reason"] == "visibility_denied"
        for item in result["trigger_denied"]
    )
    assert all("只有 KP 能看的内容" not in message["content"] for message in result["direct_messages"])


def test_auto_reveal_enter_only_matches_current_location_and_fires_once(tmp_path) -> None:
    context = _context(tmp_path, {"location": "room_hall", "clock": {"turn": 3}})
    runtime = _runtime(context)

    result = auto_reveal_triggers(runtime)

    assert result["triggers_fired"] == ["trg_enter_here"]
    assert "门厅的钟停了" in result["direct_messages"][0]["content"]
    # 非一次性进入交给移动钩子：原地站着不该每回合都「进入一次」。
    assert "trg_enter_repeat" not in result["triggers_fired"]


def test_auto_reveal_returns_empty_shape_when_nothing_matches(tmp_path) -> None:
    """没有任何硬条件成立时返回空结构，不产生消息、不写状态。"""
    context = _context(tmp_path, {"location": "room_hall", "clock": {"turn": 3}})
    runtime = _runtime(context)
    # 去掉进入类触发器，剩下的 item/check 条件在空状态下都不成立。
    runtime.bundle.triggers = [
        spec for spec in runtime.bundle.triggers if (spec.get("binding") or {}).get("kind") != "enter"
    ]

    result = auto_reveal_triggers(runtime)

    assert result["triggers_fired"] == []
    assert result["direct_messages"] == []
    assert result["reasons"] == {}
    assert not load_narrative_state(runtime.room_dir).get("trigger_fires")


def test_fired_trigger_ids_reads_only_revealed_fires(tmp_path) -> None:
    context = _context(tmp_path, {"location": "room_hall", "clock": {"turn": 3}})
    runtime = _runtime(context)
    auto_reveal_triggers(runtime)

    fired = fired_trigger_ids(runtime.narrative)
    assert "trg_enter_here" in fired
    assert fired_trigger_ids({}) == set()
    assert fired_trigger_ids({"trigger_fires": {"trg_x": {"count": 0}}}) == set()


def test_auto_reveal_reason_shapes() -> None:
    assert auto_reveal_reason({"auto_kind": "item"}, {"auto_kind": "item", "item": "铜钥匙"}) == "item:铜钥匙"
    assert auto_reveal_reason({"auto_kind": "check"}, {"auto_kind": "check", "skill": "侦查"}) == "check:侦查=success"
    assert auto_reveal_reason({"auto_kind": "enter"}, {"auto_kind": "enter", "location_id": "room_hall"}) == (
        "enter:room_hall"
    )
    assert auto_reveal_reason({"auto_kind": "enter"}, {"auto_kind": "enter", "location_id": "room_hall", "first_time": True}) == (
        "enter:room_hall(first_time)"
    )


# ---------------------------------------------------------------------------
# 提示词：分段、顺序与「零触发器一字不变」
# ---------------------------------------------------------------------------


def test_prompt_layers_carry_trigger_directive_between_props_and_directive() -> None:
    layers = build_prompt_layers(
        **_prompt_kwargs(),
        props_directive="【道具】",
        trigger_directive="【触发器目录】- trg_key｜钥匙卡片",
        system_directive="【安全】",
    )

    assert "trigger" in layers.segments
    index = layers.segments.index("trigger")
    assert layers.messages[index]["content"] == "【触发器目录】- trg_key｜钥匙卡片"
    assert index < layers.segments.index("system_directive")
    assert index > layers.segments.index("props")
    totals = attribute_prompt_segments(layers.messages, layers.segments)
    assert totals["trigger"] > 0


def test_prompt_layers_are_identical_without_trigger_directive() -> None:
    """硬要求：没有触发器时提示词逐字不变（不传 / 传 None / 传空串三种写法等价）。"""
    baseline = build_prompt_layers(**_prompt_kwargs())
    explicit_none = build_prompt_layers(**_prompt_kwargs(), trigger_directive=None)
    empty = build_prompt_layers(**_prompt_kwargs(), trigger_directive="")

    assert explicit_none == baseline
    assert empty == baseline
    assert "trigger" not in baseline.segments
    assert attribute_prompt_segments(empty.messages, empty.segments) == attribute_prompt_segments(
        baseline.messages, baseline.segments
    )


def test_zero_trigger_scenario_produces_no_prompt_change(tmp_path) -> None:
    """老剧本（无触发器）走完整链路后，提示词与「没有这个功能」时完全一致。"""
    context = _context(tmp_path, {"location": "room_hall", "clock": {"turn": 3}})
    runtime = _runtime(context)
    runtime.bundle.triggers = []
    settings = resolve_kp_trigger_settings({})

    directive = build_trigger_directive(
        runtime.resolver().triggers,
        level=settings["context"],
        auto=settings["auto"],
        fired_ids=fired_trigger_ids(runtime.narrative),
        location_id=runtime.location_id,
    )
    reveal = auto_reveal_triggers(runtime)

    assert directive == ""
    assert reveal["direct_messages"] == []
    assert build_prompt_layers(**_prompt_kwargs(), trigger_directive=directive) == build_prompt_layers(
        **_prompt_kwargs()
    )


def test_off_hatch_keeps_old_prompt_and_skips_auto_reveal(tmp_path) -> None:
    context = _context(tmp_path, {"location": "room_hall", "items": ["铜钥匙"], "clock": {"turn": 3}})
    runtime = _runtime(context)
    settings = resolve_kp_trigger_settings({"kp_context_injection": "off"})

    assert build_trigger_directive(runtime.resolver().triggers, level=settings["context"]) == ""
    assert settings["auto"] is False
    assert load_narrative_state(runtime.room_dir).get("trigger_fires") in (None, {})


def test_every_prompt_segment_has_a_label() -> None:
    layers = build_prompt_layers(
        **_prompt_kwargs(),
        retrieval_results=[{"chunk_id": "c1", "text": "线索"}],
        ruleset_fragments=["口径"],
        ruleset_results=[{"ruleset_id": "coc7", "text": "规则"}],
        room_snapshot_message="快照",
        narrative_summary="运行态",
        area_brief="区域",
        opening_pack="开场",
        memory_context="记忆",
        props_directive="道具",
        feedback_directive="反馈",
        trigger_directive="目录",
        system_directive="安全",
    )
    missing = [segment for segment in layers.segments if segment not in SEGMENT_LABELS]
    assert missing == []


# ---------------------------------------------------------------------------
# 本地缓存：自动揭示的回合必须直连上游
# ---------------------------------------------------------------------------


def test_cache_blockers_include_auto_reveal() -> None:
    def blockers(**overrides):
        base = {
            "scenario_start": False,
            "side_effect_requested": False,
            "world_override": False,
            "prop_id": "",
            "feedback_directive": "",
            "auto_reveal_messages": [],
        }
        base.update(overrides)
        return _cache_lookup_blockers(**base)

    assert blockers() == []
    assert blockers(auto_reveal_messages=[{"type": "trigger"}]) == ["auto_reveal"]
    assert blockers(auto_reveal_messages=[], scenario_start=True) == ["scenario_start"]
    assert "auto_reveal" in blockers(
        auto_reveal_messages=[{"type": "trigger"}], side_effect_requested=True
    )


@pytest.mark.parametrize("level", ["full", "lean", "off"])
def test_directive_never_leaks_trigger_bodies(tmp_path, level) -> None:
    runtime = _runtime(_context(tmp_path))
    text = build_trigger_directive(runtime.resolver().triggers, level=level, location_id="room_hall")
    assert "卡片上写着" not in text
    assert "只有 KP 能看的内容" not in text


# ---------------------------------------------------------------------------
# 回合管线接线：注入点、消息合并与逃生舱
# ---------------------------------------------------------------------------


class _FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {
            "id": user_id,
            "username": "tester" if int(user_id) == 1 else f"user{user_id}",
            "role": "ADMIN" if int(user_id) == 1 else "USER",
        }


class _FakeKnowledgeBase:
    def __init__(self, **_kwargs):
        pass

    def search(self, *_args, **_kwargs):
        return []

    def catalog(self, *_args, **_kwargs):
        return []


def _graph_app(tmp_path):
    from trpg_server.app_factory import create_app

    return create_app(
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
    )


def _write_graph_room(tmp_path, house_rules: dict | None = None) -> None:
    import json

    sessions = _context(tmp_path)  # 复用夹具：写好 scenario.json + narrative.json + 房间状态
    room_dir = tmp_path / "rooms" / "r-1"
    room_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "id": "r-1",
        "name": "Graph Room",
        "creator_id": 1,
        "room_mode": "scripted",
        "ai_kp_enabled": True,
        "scenario_binding": "required",
        "scenario_id": "s1",
        "scenario_started_at": "2026-01-01 00:00:00",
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
    if house_rules:
        info["house_rules"] = house_rules
    (room_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    # 把夹具里的叙事状态搬到真实房间目录，模拟「上一回合已经拿到铜钥匙」。
    save_narrative_state(
        room_dir,
        {"location": "room_hall", "items": ["铜钥匙"], "clock": {"turn": 3}},
    )
    assert sessions.room_dir.exists()


def _run_turn(client, monkeypatch, tmp_path) -> tuple[dict, str]:
    import trpg_server.agents.turn_pipeline as pipeline
    from trpg_server.agents.runtime import AgentCompletionResult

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

    captured = {}

    def fake_run_agent_completion(**kwargs):
        captured["prompt"] = str(kwargs["base_payload"].get("messages"))
        return AgentCompletionResult(
            content="门厅的钟摆停住了。",
            token_count=12,
            prompt_token_count=10,
            completion_token_count=2,
            direct_messages=[],
            tool_messages=[],
        )

    monkeypatch.setattr(pipeline, "run_agent_completion", fake_run_agent_completion)
    response = client.post(
        "/api/chat",
        json={"room_id": "r-1", "user_id": 1, "content": "我看看桌子"},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json(), captured["prompt"]


def _login(client) -> None:
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")


def test_turn_injects_trigger_directive_and_delivers_auto_reveal(tmp_path, monkeypatch) -> None:
    """接线检查：目录进提示词，自动揭示的资料进 direct_messages，并带命中原因。"""
    _write_graph_room(tmp_path)
    client = _graph_app(tmp_path).test_client()
    _login(client)

    payload, prompt = _run_turn(client, monkeypatch, tmp_path)

    assert "【触发器目录】" in prompt
    assert "trg_key" in prompt
    trigger_messages = [
        item for item in payload.get("direct_messages") or [] if (item.get("metadata") or {}).get("trigger_id")
    ]
    revealed = next(
        item for item in trigger_messages if "trg_key" in (item.get("metadata") or {}).get("trigger_ids", [])
    )
    assert (revealed["metadata"] or {}).get("reveal_reasons", {}).get("trg_key") == "item:铜钥匙"
    assert payload["content"] == "门厅的钟摆停住了。"


def test_turn_off_hatch_keeps_old_prompt_and_reveals_nothing(tmp_path, monkeypatch) -> None:
    """`kp_context_injection=off`：目录不进提示词，自动揭示也不执行。"""
    _write_graph_room(tmp_path, house_rules={"kp_context_injection": "off"})
    client = _graph_app(tmp_path).test_client()
    _login(client)

    payload, prompt = _run_turn(client, monkeypatch, tmp_path)

    assert "【触发器目录】" not in prompt
    assert not [item for item in payload.get("direct_messages") or [] if (item.get("metadata") or {}).get("trigger_id")]
    fires = load_narrative_state(tmp_path / "rooms" / "r-1").get("trigger_fires") or {}
    assert fires == {}
