"""KP 叙述指令、房规三档开关与场景原文注入。"""
import json

import trpg_server.agents.kp_narration as kp_narration
from trpg_server.agents.kp_narration import (
    DEFAULT_KP_CONTEXT_INJECTION,
    DEFAULT_KP_NARRATION_FIDELITY,
    DEFAULT_KP_NARRATION_VERBOSITY,
    NARRATION_DIRECTIVE_CHAR_BUDGET,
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


def _example_paragraphs(example_body):
    """把 few-shot 正文切成模型要模仿的叙事段落（以块首标记开头）。

    说明行与「玩家：…」行不算示例正文；两个块首标记相邻时各算一段。
    """
    paragraphs = []
    current = []
    for line in str(example_body or "").splitlines():
        text = line.strip()
        if not text or text.startswith("玩家："):
            if current:
                paragraphs.append("\n".join(current))
                current = []
            continue
        is_marker = text.startswith("【旁白】") or text.startswith("【NPC:")
        if not is_marker and not current:
            continue
        if is_marker and current:
            paragraphs.append("\n".join(current))
            current = []
        current.append(text)
    if current:
        paragraphs.append("\n".join(current))
    return paragraphs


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


def test_narration_directive_carries_paragraph_and_sentence_limits():
    """每档浓度都必须写清段数、每段句数与字数，否则弱模型不会遵守。"""
    limits = {
        "concise": ("本轮 1–2 段", "每段 3–5 句", "50–140 字", "NPC 单次台词 ≤40 字"),
        "standard": ("本轮 2–3 段", "每段 3–6 句", "60–200 字", "NPC 单次台词 ≤60 字"),
        "immersive": ("本轮 3–5 段", "每段 4–7 句", "80–260 字", "NPC 单次台词 ≤80 字"),
    }
    for verbosity, fragments in limits.items():
        text = build_narration_directive("balanced", verbosity)
        for fragment in fragments:
            assert fragment in text, f"{verbosity} 缺少 {fragment}"
        # 输出结构与 few-shot 与浓度无关，始终存在。
        assert "【旁白】" in text
        assert "【NPC:名字】" in text
        # 旧的拆条协议（一块一个信息单元、块数上限、每块句数上限）必须彻底消失：
        # 它把「段落」重新定义成了「条目」，是「一句一句说话」的直接原因。
        assert "一个【旁白】块只推进一个信息单元" not in text
        assert "每块" not in text
        assert "3–5 块" not in text


def test_paragraph_structure_forbids_one_sentence_paragraphs():
    """自然段落条款：1–3 段、每段 3–6 句，禁止一句一段，也不许用空行切碎同一段。"""
    text = build_narration_directive("balanced", "standard")
    assert "【叙述指令·自然段落】" in text
    assert "1–3 个自然段" in text
    assert "禁止把单句拆成卡片式短条目" in text
    assert "也不要用空行把同一自然段切碎" in text
    assert "3–6 句" in text
    assert "不要重复上一轮已经交代过的环境" in text
    assert "不必每段都用景物收尾" in text
    assert "4–5 段" in text


def test_style_rules_ban_ai_flavored_words_and_protect_check_gated_clues():
    """去 AI 味与活人感：精准去除 AI 陈词滥调，保留自然节奏，同时严守检定线索门控。"""
    text = build_narration_directive("balanced", "standard")
    assert "【措辞与质感·真人守秘人口吻】" in text
    for word in ("空气中弥漫着", "不寒而栗", "令人窒息", "毛骨悚然", "死寂一片", "这一刻", "与此同时"):
        assert word in text, f"禁用 AI 腔缺少 {word}"
    assert "展示而非替玩家感受" in text
    assert "严守线索门控" in text
    assert "不是……而是……" in text
    assert "替玩家补写他没有声明的动作" in text


def test_output_self_check_is_the_last_block():
    """输出前自检：事实与线索门控 / 读白与记忆 / 语感与节奏 / 检定裁定，且排在指令块最末。"""
    block = build_kp_directive_block({})
    assert "【输出前自检】" in block
    assert "事实与线索门控" in block
    assert "读白与记忆" in block
    assert "语感与节奏" in block
    assert "检定裁定" in block
    assert block.rindex("【输出前自检】") > block.rindex("【检定时机】")
    assert block.rindex("【输出前自检】") > block.rindex("【读白协议")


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


def test_few_shot_examples_are_whole_paragraphs_per_density():
    """示例必须是整段，并且只按浓度档给一份：一句一块的示例会把每段句数锚成 1。"""
    standard = build_narration_directive("balanced", "standard")
    assert "【篇幅下限示范·标准档】" in standard
    assert "这是下限，不是上限" in standard
    assert "门轴先涩涩地卡了一下" in standard
    # 示例里的旁白段必须是整段（≥2 句且字数充足），不能是拆条。
    example_body = standard.split("【篇幅下限示范·标准档】", 1)[1]
    for paragraph in _example_paragraphs(example_body):
        sentence_count = len([part for part in paragraph.split("。") if part.strip()])
        assert sentence_count >= 2 and len(paragraph) >= 60, f"示例出现一句一段：{paragraph}"

    # 简洁档用短示例：既降 token，也不会把「简洁」的字数锚点抬回标准档。
    concise = build_narration_directive("balanced", "concise")
    assert "【篇幅下限示范·简洁档】" in concise
    assert "门轴先涩涩地卡了一下" not in concise
    assert len(concise) < len(standard)

    # immersive 复用标准档示例（篇幅看浓度档，示例只示范密度）。
    assert "【篇幅下限示范·沉浸档】" in build_narration_directive("balanced", "immersive")


def test_few_shot_examples_do_not_use_banned_words():
    """示例是模型的文风锚点：它自己不能含禁用词，否则禁词表等于自带反例。"""
    banned = (
        "仿佛", "似乎", "好像", "像是", "隐约", "某种", "你感到", "你意识到",
        "你注意到", "你觉得", "不禁", "忍不住", "不寒而栗", "令人窒息",
        "毛骨悚然", "死寂一片", "空气中弥漫着", "浮在空气里", "这一刻",
        "那一瞬间", "与此同时", "值得注意的是", "不得不说",
    )
    for example in (kp_narration._FEW_SHOT_COMPACT, kp_narration._FEW_SHOT_FULL):
        for word in banned:
            assert word not in example, f"示例含禁用词 {word}"


def test_verbatim_protocol_requires_reading_boxed_text_verbatim():
    """盒装文本（向玩家朗读/复述）必须逐字念出，不得改写或压缩。"""
    block = build_kp_directive_block({}, scene_title="导入", has_full_text=True)
    assert "【读白协议·盒装文本与导入】" in block
    for marker in ("向玩家朗读或复述", "对玩家朗读下段内容", "朗读下面的内容", "读给玩家", "盒装文本", "read aloud"):
        assert marker in block, f"缺少读白标记 {marker}"
    assert "逐字复述" in block
    assert "不改写、不压缩、不调换顺序、不合并段落" in block
    # 读白的结束标志与「KP 侧指令不朗读、转成动作」的分流都要写明。
    assert "守秘人笔记" in block
    assert "不朗读，转成动作" in block
    assert "本轮不要重复它" in block
    # 无剧本房间没有盒装文本可念：不注入这段（省 token，也不会误导沙盒房间）。
    assert "【读白协议" not in build_kp_directive_block({}, freeform=True)


def test_check_timing_encourages_proactive_checks_and_lists_exemptions():
    """检定由风险/代价/不确定性触发，不由玩家措辞触发；该免检的情形必须写清。"""
    block = build_kp_directive_block({})
    assert "【检定时机】" in block
    # 正向清单：允许并鼓励主动要求检定，且必须说清在做什么、失败会怎样。
    assert "允许并鼓励你主动要求检定" in block
    assert "不必等玩家说出技能名" in block
    assert "失败有代价" in block
    assert "说清在做什么、失败会怎样" in block
    # 不该检定的四类情形。
    assert "无风险环视" in block
    assert "看看周围" in block
    assert "职业领域直接相关的正常行为" in block
    assert "失败没有代价" in block
    assert "显明线索" in block
    assert "10.11" in block
    # 保留「避免连续重复检定」，并给灵感检定兜底。
    assert "避免连续重复检定" in block
    assert "灵感检定" in block
    # 检定由 KP 裁定，但不许把骰子推给玩家（旧常驻约束被误读成「一律不许检定」）。
    assert "请你过一个侦查检定" in block


def test_directive_block_stays_within_char_budget():
    """指令块进的是静态前缀：超预算时先退到简洁档示例，硬规则一条都不裁。"""
    for verbosity in ("concise", "standard", "immersive"):
        for fidelity in ("strict", "balanced", "loose", "free"):
            block = build_kp_directive_block(
                {"kp_narration_verbosity": verbosity, "kp_narration_fidelity": fidelity},
                scene_title="导入",
                has_full_text=True,
            )
            assert len(block) <= NARRATION_DIRECTIVE_CHAR_BUDGET, f"{verbosity}/{fidelity} 超预算"
            # 预算内不降级：示例必须在场。
            assert "【篇幅下限示范·" in block


def test_directive_block_degrades_examples_when_over_budget(monkeypatch):
    """超预算的降级顺序：先换简洁档示例，再整段丢掉示例；硬规则始终保留。"""
    tail_blocks = ("【叙述指令·自然段落】", "【措辞与质感·真人守秘人口吻】", "【读白协议", "【检定时机】", "【输出前自检】")

    monkeypatch.setattr(kp_narration, "NARRATION_DIRECTIVE_CHAR_BUDGET", 2900)
    compacted = kp_narration.build_kp_directive_block({}, scene_title="导入", has_full_text=True)
    assert "【篇幅下限示范·简洁档】" in compacted
    assert "门轴先涩涩地卡了一下" not in compacted
    for fragment in tail_blocks:
        assert fragment in compacted

    monkeypatch.setattr(kp_narration, "NARRATION_DIRECTIVE_CHAR_BUDGET", 1200)
    dropped = kp_narration.build_kp_directive_block({}, scene_title="导入", has_full_text=True)
    assert "【篇幅下限示范·" not in dropped
    for fragment in tail_blocks:
        assert fragment in dropped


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
    # 场景卡的定位用前缀匹配：提示词正文也会提到「场景静态卡」（检索纪律那段），
    # 用 in 匹配会命中系统提示本身。
    scene_index = next(index for index, text in enumerate(messages) if text.startswith("场景静态卡"))
    assert SCENE_TEXT in messages[scene_index]
    room_state_index = next(index for index, text in enumerate(messages) if "房间动态状态" in text)
    assert scene_index < room_state_index
    # 原文段落与叙述指令都在，且明确告知这是事实来源。
    assert "【当前场景（剧本原文）·旧宅·门厅】" in prompt
    assert "本段是 KP 唯一的事实来源" in prompt
    assert "线索不能编" in prompt
    # 旧的「够用就别读模块」劝退句必须消失，改成按 ID 读取其它模块。
    assert "检索结果足够回答时不要再调用" not in prompt
    # 尾部约束必须说「原文已注入 + 不够怎么检索 + 检索不到就照实说」，不再出现
    # 「精简版」这种自我豁免句（两句话并存会给模型「可以不读」的许可）。
    assert "当前场景原文已在「场景静态卡」" in prompt
    assert "章节索引已在「剧本静态核心」" in prompt
    assert "查不到就照实说明，不编造设定" in prompt
    assert "注入的上下文是精简版" not in prompt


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
    assert all("叙述指令·段落化" not in text for text in messages)
    assert all("【检定时机】" not in text for text in messages)


def test_lean_mode_keeps_summary_only(tmp_path, monkeypatch):
    prompt, messages = _capture_prompt(
        tmp_path, monkeypatch, {"kp_context_injection": "lean"}, content="我在门厅里站一会儿"
    )
    assert SCENE_TEXT not in prompt
    # 场景卡的定位用前缀匹配：提示词正文也会提到「场景静态卡」（检索纪律那段），
    # 用 in 匹配会命中系统提示本身。
    scene_index = next(index for index, text in enumerate(messages) if text.startswith("场景静态卡"))
    assert SCENE_TEXT not in messages[scene_index]
    assert "积灰的门厅" in prompt  # 摘要还在
    assert "【当前场景（仅摘要）·旧宅·门厅】" in prompt
    assert "room.get_scenario_module" in prompt
    assert "线索不能编" in prompt


def test_standing_constraint_lets_keeper_call_checks_itself(tmp_path, monkeypatch):
    """旧常驻约束把「不要塞选项」写成了「不得主动要求检定」，把裁定权交给了玩家措辞。

    现在只禁止「把检定布置给玩家」（正文写“请你过一个侦查检定”），KP 自己发起检定是正常主持。
    """
    prompt, _messages = _capture_prompt(
        tmp_path, monkeypatch, {"kp_context_injection": "full"}, content="我翻过那道铁栅栏"
    )
    assert "不得主动要求玩家进行检定" not in prompt
    assert "不得向玩家布置检定" in prompt
    assert "需要检定时由你在本轮直接调用检定工具并叙述结果" in prompt
    # 与叙述指令里的【检定时机】说的是同一件事，两者必须并存而不是互相抵消。
    assert "允许并鼓励你主动要求检定" in prompt
    assert "不得主动提示" in prompt


def test_opening_request_never_forbids_reading_the_intro_verbatim():
    """「不要逐字复述开场」与读白协议直接冲突，必须从三种开场模式里全部删掉。"""
    from trpg_server.routes.chat_helpers import _opening_request_text

    class _Plan:
        def __init__(self, mode):
            self.opening_mode = mode

    for mode in ("fixed", "hybrid", "model"):
        text = _opening_request_text(_Plan(mode))
        assert text.startswith("@KP [系统开场]")
        assert "不要逐字复述" not in text
        assert "叙述指令" not in text
        # 段落化口径：三种模式都按「段 + 每段句数」写篇幅。
        assert "段" in text and "句" in text
    # 系统已发布时：约束的是「本轮不要重复」，不是「不许逐字念」。
    assert "本轮不要重复或改写它" in _opening_request_text(_Plan("fixed"))
    # 模型自撰开场：盒装文本必须逐字原样复述。
    assert "逐字原样复述" in _opening_request_text(_Plan("model"))
    # 缺失独立盒装读白时：不得谎称已发布开场白，应引导 KP 依起始场景原文开场。
    class _MissingPlan:
        opening_mode = "hybrid"
        missing_intro = True

    missing_text = _opening_request_text(_MissingPlan())
    assert "未提供独立的盒装开场读白" in missing_text
    assert "已由系统原样发布" not in missing_text
