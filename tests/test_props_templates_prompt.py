"""道具工坊：房间开关、指令模板表格、props.publish 与触发器模板接口。

覆盖本批四件事：

1. 房间级开关 ``kp_props_enabled`` 的判定（全局关一定关；全局开+房间关也关）；
2. 【道具】指令从「你可以」改成判定式，模板清单升级成动态表格；
3. ``props.publish`` 一步完成创建 + 投递，并能区分「建好了但没发出去」；
4. 触发器 ``template`` 声明的鸭子类型接口：能渲染就渲染，取不到回退纯文本。
"""
from __future__ import annotations

import json
import logging

from trpg_server.agents.context import AgentRequestContext
from trpg_server.agents.runtime import AgentCompletionResult
from trpg_server.agents.tools.props import (
    PROPS_TOOL_NAMES,
    execute_create_prop,
    execute_publish_prop,
)
from trpg_server.agents.tools.trigger import reveal_scenario_trigger
from trpg_server.app_factory import create_app
from trpg_server.props import prompt as props_prompt
from trpg_server.props import props_enabled, registry, store
from trpg_server.room_ops.constants import HOUSE_RULE_DEFINITIONS


# ---------------------------------------------------------------- 构造工具


def _write_config(tmp_path, *, enabled: bool = True):
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "general.toml").write_text(
        f"[props]\nenabled = {'true' if enabled else 'false'}\n",
        encoding="utf-8",
    )
    return config_dir


def _write_room(tmp_path, *, house_rules=None, room_id="room-1", scenario_id=None):
    room_dir = tmp_path / "rooms" / room_id
    room_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "id": room_id,
        "name": "道具测试房",
        "creator_id": 1,
        "house_rules": dict(house_rules or {}),
        "members": [
            {"user_id": 1, "username": "owner", "is_active": True, "room_role": "owner"},
            {"user_id": 2, "username": "player2", "is_active": True, "room_role": "member"},
        ],
    }
    if scenario_id is not None:
        info["scenario_id"] = scenario_id
    (room_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    (room_dir / "messages.json").write_text("[]", encoding="utf-8")
    return room_dir


def _tool_context(tmp_path, *, house_rules=None, enabled=True, scenario_id=None):
    config_dir = _write_config(tmp_path, enabled=enabled)
    room_dir = _write_room(tmp_path, house_rules=house_rules, scenario_id=scenario_id)
    return AgentRequestContext(
        room_id="room-1",
        room_dir=room_dir,
        config_dir=config_dir,
        user_id=1,
        agent_id="kp",
    )


def _create_args(**overrides):
    args = {
        "template_id": "letter-1920",
        "title": "一封密信",
        "fields": {"salutation": "致 何清越", "body": "钥匙藏在书房。", "signature": "冯亦阳"},
    }
    args.update(overrides)
    return args


def _messages(room_dir):
    return json.loads((room_dir / "messages.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 房间开关


def test_kp_props_enabled_house_rule_shape():
    spec = HOUSE_RULE_DEFINITIONS["kp_props_enabled"]
    assert spec["type"] == "enum"
    assert spec["values"] == ["on", "off"]
    assert spec["default"] == "on"
    assert spec["ai_prompt"] is False
    assert spec["group"] == "ai_kp"
    assert spec["group_label_i18n"] == {"zh-CN": "AI 主持", "en-US": "AI Keeper"}
    assert spec["label_i18n"]["zh-CN"] and spec["label_i18n"]["en-US"]
    assert spec["description_i18n"]["zh-CN"] and spec["description_i18n"]["en-US"]
    assert set(spec["option_labels"]) == set(spec["values"])
    assert all(labels.get("zh-CN") and labels.get("en-US") for labels in spec["option_labels"].values())


def test_room_switch_is_an_and_with_the_global_switch():
    on = {"enabled": True}
    off = {"enabled": False}
    assert props_enabled(on, None) is True
    assert props_enabled(on, {"kp_props_enabled": "on"}) is True
    # 全局开 + 房间关 → 关
    assert props_enabled(on, {"kp_props_enabled": "off"}) is False
    # 全局关 → 房间怎么写都开不回来
    assert props_enabled(off, {"kp_props_enabled": "on"}) is False
    assert props_enabled(off, {"kp_props_enabled": "off"}) is False
    # 不认识的取值按默认 on 处理，不能因为拼错把工具整组关掉
    assert props_enabled(on, {"kp_props_enabled": "也许"}) is True


def test_directive_is_empty_when_room_switch_off():
    templates = registry.list_templates()
    assert (
        props_prompt.build_props_directive(
            {"enabled": True}, templates, [], {"kp_props_enabled": "off"}
        )
        == ""
    )
    assert (
        props_prompt.build_props_directive(
            {"enabled": False}, templates, [], {"kp_props_enabled": "on"}
        )
        == ""
    )
    assert props_prompt.build_props_directive(
        {"enabled": True}, templates, [], {"kp_props_enabled": "on"}
    )


def test_tools_refuse_when_room_switch_off(tmp_path):
    context = _tool_context(tmp_path, house_rules={"kp_props_enabled": "off"})
    created = execute_create_prop(_create_args(), context)
    assert created["ok"] is False
    assert "kp_props_enabled=off" in created["error"]
    published = execute_publish_prop({**_create_args(), "to": "all"}, context)
    assert published["ok"] is False
    assert store.list_index(context.room_dir) == []


# ---------------------------------------------------------------- 端到端：工具排除 + 指令不注入


class _FakeManager:
    def is_session_current(self, _user_id, _token):
        return True

    def get_user_by_id(self, user_id):
        role = "ADMIN" if int(user_id) == 1 else "USER"
        return {"id": user_id, "username": f"user{user_id}", "role": role}


def _app(tmp_path):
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


class _FakeKnowledgeBase:
    def __init__(self, **_kwargs):
        pass

    def search(self, *_args, **_kwargs):
        return []

    def catalog(self, *_args, **_kwargs):
        return []


def _patch_pipeline(monkeypatch):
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
    monkeypatch.setattr(pipeline, "KnowledgeBaseService", _FakeKnowledgeBase)

    captured: dict[str, object] = {}

    def fake_run_agent_completion(**kwargs):
        captured["payload"] = json.dumps(kwargs["base_payload"], ensure_ascii=False)
        captured["excluded"] = set(kwargs.get("excluded_tools") or set())
        return AgentCompletionResult(
            content="门后的走廊安静得反常。",
            token_count=12,
            prompt_token_count=10,
            completion_token_count=2,
            direct_messages=[],
            tool_messages=[],
        )

    monkeypatch.setattr(pipeline, "run_agent_completion", fake_run_agent_completion)
    return captured


def _chat(client, content):
    """content 每个用例都不同：本地回复缓存按「房间 + 输入」命中，复用会绕过被测代码。"""
    response = client.post(
        "/api/chat",
        json={"room_id": "room-1", "user_id": 1, "content": content},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _login(client):
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")


def test_room_switch_off_excludes_tools_and_skips_directive(tmp_path, monkeypatch):
    _write_config(tmp_path)
    _write_room(tmp_path, house_rules={"kp_props_enabled": "off"})
    client = _app(tmp_path).test_client()
    _login(client)
    captured = _patch_pipeline(monkeypatch)

    _chat(client, "我推开门")

    assert set(PROPS_TOOL_NAMES) <= captured["excluded"]
    assert "【道具】" not in captured["payload"]
    # 没有道具指令时，动态模板表格也不能漏进去
    assert "适合：" not in captured["payload"]


def test_global_switch_off_beats_room_switch_on(tmp_path, monkeypatch):
    _write_config(tmp_path, enabled=False)
    _write_room(tmp_path, house_rules={"kp_props_enabled": "on"})
    client = _app(tmp_path).test_client()
    _login(client)
    captured = _patch_pipeline(monkeypatch)

    _chat(client, "我推开窗")

    assert set(PROPS_TOOL_NAMES) <= captured["excluded"]
    assert "【道具】" not in captured["payload"]


def test_switches_on_keep_props_tools_and_directive(tmp_path, monkeypatch):
    """对照组：两个开关都开时工具照发、指令照注入，证明上面两条不是「永远为空」。"""
    _write_config(tmp_path)
    _write_room(tmp_path, house_rules={"kp_props_enabled": "on"})
    client = _app(tmp_path).test_client()
    _login(client)
    captured = _patch_pipeline(monkeypatch)

    _chat(client, "我走下楼梯")

    assert not (set(PROPS_TOOL_NAMES) & captured["excluded"])
    assert "【道具】" in captured["payload"]
    assert "props.publish" in captured["payload"]


# ---------------------------------------------------------------- 指令与模板表格


def test_directive_is_prescriptive_not_permissive():
    directive = props_prompt.build_props_directive({"enabled": True}, registry.list_templates(), [])
    assert "线索是实体文件时，用道具呈现" in directive
    assert "你可以把线索做成实物" not in directive
    # 一步式工具必须写进指令，否则弱模型仍然会漏掉 reveal
    assert "props.publish" in directive
    assert "redaction" in directive


def test_template_table_uses_manifest_field_keys():
    directive = props_prompt.build_props_directive({"enabled": True}, registry.list_templates(), [])
    manifest = registry.get_template("newspaper")
    row = next(line for line in directive.splitlines() if line.startswith("newspaper（"))
    assert "适合：" in row and "字段：" in row
    listed = [key.strip() for key in row.split("字段：", 1)[1].rstrip("…").split(",")]
    # 字段名原样来自 manifest，且按 manifest 顺序
    assert listed == [
        field["key"] for field in manifest["fields"][: props_prompt.MAX_TEMPLATE_FIELDS]
    ]
    # 7 个字段的模板只列 6 个，剩下的用 … 收尾
    assert row.endswith("…")
    assert len(manifest["fields"]) > props_prompt.MAX_TEMPLATE_FIELDS
    # 清单里的模板名来自注册表，不是写死在提示词里的
    assert "letter-1920（私人书信）" in directive


def test_template_table_truncates_by_order_and_reports_remaining():
    templates = [
        {
            "id": f"t{index:02d}",
            "name": f"模板{index}",
            "order": index,
            "description": "一段用来把表格撑长的场景描述" * 3,
            "fields": [{"key": f"field{n}"} for n in range(8)],
        }
        for index in range(40)
    ]
    directive = props_prompt.build_props_directive({"enabled": True}, templates, [])
    rows = [line for line in directive.splitlines() if line.startswith("t") and "（" in line]
    assert 0 < len(rows) < len(templates)
    assert rows[0].startswith("t00（") and not any(row.startswith("t39（") for row in rows)
    assert sum(len(row) + 1 for row in rows) <= props_prompt.MAX_TEMPLATE_TABLE_CHARS
    assert f"还有 {len(templates) - len(rows)} 个模板未列出" in directive


def test_directive_without_templates_forbids_creation():
    directive = props_prompt.build_props_directive({"enabled": True}, [], [])
    assert "禁止调用 props.create" in directive


# ---------------------------------------------------------------- props.publish


def test_publish_creates_and_delivers_in_one_call(tmp_path):
    context = _tool_context(tmp_path)
    result = execute_publish_prop(
        {**_create_args(), "to": "all", "message": "他把信推过来。"}, context
    )
    assert result["ok"] is True
    assert result["stage"] == "revealed" and result["created"] is True
    assert result["visibility"] == "revealed"
    spec = store.read_prop(context.room_dir, result["prop_id"])
    assert spec["visibility"] == {"mode": "revealed", "revealed_to": []}
    messages = _messages(context.room_dir)
    assert len(messages) == 1
    assert messages[-1]["type"] == "prop"
    assert messages[-1]["metadata"]["prop_id"] == result["prop_id"]
    assert messages[-1]["content"] == "他把信推过来。"


def test_publish_distinguishes_reveal_failure_from_create_failure(tmp_path):
    context = _tool_context(tmp_path)
    # 收件人都不在房间里：创建成功，投递失败。
    failed_reveal = execute_publish_prop(
        {**_create_args(), "to": [999]}, context
    )
    assert failed_reveal["ok"] is False
    assert failed_reveal["stage"] == "reveal"
    assert failed_reveal["created"] is True
    assert failed_reveal["prop_id"]
    assert "已创建" in failed_reveal["summary"] and "补发" in failed_reveal["summary"]
    spec = store.read_prop(context.room_dir, failed_reveal["prop_id"])
    assert spec["visibility"]["mode"] == "hidden"
    assert _messages(context.room_dir) == []

    # 单回合配额已经用掉 1 件，重置后才能测到「创建阶段就失败」。
    context.tool_state["props_created"] = 0

    # 模板名错：什么都没建，报的是创建阶段。
    failed_create = execute_publish_prop(
        {**_create_args(template_id="no-such-template"), "to": "all"}, context
    )
    assert failed_create["ok"] is False
    assert failed_create["stage"] == "create"
    assert failed_create["created"] is False
    assert "no-such-template" not in failed_create["error"]
    assert "letter-1920" in failed_create["error"]


def test_publish_counts_against_the_per_turn_limit(tmp_path):
    context = _tool_context(tmp_path)
    assert execute_publish_prop({**_create_args(), "to": "all"}, context)["ok"] is True
    second = execute_publish_prop({**_create_args(title="第二封"), "to": "all"}, context)
    assert second["ok"] is False and second["stage"] == "create"


# ---------------------------------------------------------------- 触发器模板接口


def _trigger_scenario(tmp_path, trigger):
    scenarios_dir = tmp_path / "scenarios"
    scenarios_dir.mkdir(parents=True, exist_ok=True)
    scenario = {
        "id": 7,
        "modules": [
            {
                "id": "scene-1",
                "module_type": "scene",
                "triggers": [trigger],
            }
        ],
    }
    (scenarios_dir / "scenario-record.json").write_text(
        json.dumps(scenario, ensure_ascii=False), encoding="utf-8"
    )
    return scenarios_dir


def _trigger_context(tmp_path, trigger, *, house_rules=None, enabled=True):
    scenarios_dir = _trigger_scenario(tmp_path, trigger)
    context = _tool_context(
        tmp_path,
        house_rules=house_rules,
        enabled=enabled,
        scenario_id=7,
    )
    return AgentRequestContext(
        room_id=context.room_id,
        room_dir=context.room_dir,
        scenarios_dir=scenarios_dir,
        config_dir=context.config_dir,
        user_id=context.user_id,
        agent_id="kp",
    )


def _trigger(**overrides):
    spec = {
        "id": 1,
        "display_name": "烧焦的信",
        "keyword": "reveal_letter",
        "condition": "玩家同意",
        "content": "钥匙藏在书房。",
    }
    spec.update(overrides)
    return spec


def _patch_trigger_lookup(monkeypatch, trigger):
    """让揭示路径拿到带 ``template`` 的 spec。

    触发器 schema 由另一条线在改，``normalize_trigger`` 现在会把未登记字段丢掉，
    所以这里只替换「按 id 取 spec」这一步，模拟那条线落地后的输入，不去动 schema。
    """
    import trpg_server.agents.tools.trigger as trigger_mod

    monkeypatch.setattr(
        trigger_mod,
        "find_trigger_by_id",
        lambda scenario, trigger_id: dict(trigger),
    )


def test_trigger_with_template_renders_a_prop(tmp_path, monkeypatch):
    trigger = _trigger(
        template={
            "template_id": "letter-1920",
            "title": "烧焦的信",
            "fields": {
                "salutation": "致 何清越",
                "body": "钥匙藏在书房。",
                "signature": "冯亦阳",
            },
        }
    )
    context = _trigger_context(tmp_path, _trigger())
    _patch_trigger_lookup(monkeypatch, trigger)

    result = reveal_scenario_trigger({"trigger_id": 1, "condition_met": True}, context)

    assert result["triggered"] is True
    assert result["rendered_as"] == "prop"
    spec = store.read_prop(context.room_dir, result["prop_id"])
    assert spec["template_id"] == "letter-1920"
    assert spec["fields"]["body"] == "钥匙藏在书房。"
    assert spec["visibility"]["mode"] == "revealed"
    # 渲染成道具后不再走纯文本直发，避免同一条线索出现两次
    assert "direct_message" not in result


def test_trigger_with_bare_template_id_fills_the_content_field(tmp_path, monkeypatch):
    context = _trigger_context(tmp_path, _trigger())
    _patch_trigger_lookup(monkeypatch, _trigger(template="diary-page"))

    result = reveal_scenario_trigger({"trigger_id": 1, "condition_met": True}, context)

    assert result["rendered_as"] == "prop"
    spec = store.read_prop(context.room_dir, result["prop_id"])
    assert spec["template_id"] == "diary-page"
    assert spec["fields"]["body"] == "钥匙藏在书房。"


def test_trigger_with_unknown_template_falls_back_to_text(tmp_path, monkeypatch, caplog):
    context = _trigger_context(tmp_path, _trigger())
    _patch_trigger_lookup(monkeypatch, _trigger(template="no-such-template"))

    with caplog.at_level(logging.WARNING):
        result = reveal_scenario_trigger({"trigger_id": 1, "condition_met": True}, context)

    assert result["triggered"] is True
    assert "rendered_as" not in result
    assert result["direct_message"]["content"] == "钥匙藏在书房。"
    assert "fallback_reason" in caplog.text and "no-such-template" in caplog.text
    assert store.list_index(context.room_dir) == []


def test_trigger_template_respects_room_switch(tmp_path, monkeypatch, caplog):
    trigger = _trigger(
        template={
            "template_id": "letter-1920",
            "fields": {"body": "钥匙藏在书房。"},
        }
    )
    context = _trigger_context(tmp_path, _trigger(), house_rules={"kp_props_enabled": "off"})
    _patch_trigger_lookup(monkeypatch, trigger)

    with caplog.at_level(logging.WARNING):
        result = reveal_scenario_trigger({"trigger_id": 1, "condition_met": True}, context)

    assert result["triggered"] is True
    assert "rendered_as" not in result
    assert result["direct_message"]["content"] == "钥匙藏在书房。"
    assert "fallback_reason" in caplog.text and "kp_props_enabled=off" in caplog.text
    assert store.list_index(context.room_dir) == []


def test_trigger_without_template_stays_plain_text(tmp_path, caplog):
    context = _trigger_context(tmp_path, _trigger())

    with caplog.at_level(logging.WARNING):
        result = reveal_scenario_trigger({"trigger_id": 1, "condition_met": True}, context)

    assert "rendered_as" not in result
    assert result["direct_message"]["sender_name"] == "烧焦的信"
    assert "fallback_reason" not in caplog.text
