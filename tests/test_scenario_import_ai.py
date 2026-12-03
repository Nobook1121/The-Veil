from __future__ import annotations

import time

import pytest

from trpg_server.scenario_import_ai import (
    AnalysisReport,
    AIBudgetExceeded,
    EmptyAIResponse,
    GraphGenerationError,
    MAX_GRAPH_DETAIL_MODULES,
    _detail_batches,
    _graph_detail,
    _request_json,
    _scan_bounds,
    apply_noise_removal,
    analyze_script,
    build_graph,
    extract_json_object,
    locate_exclusion,
    response_content,
    salvage_partial_json,
)

SCRIPT = "\n".join(
    [
        "# 旧宅",
        "调查员在雨夜抵达旧宅。",
        "",
        "# 作者吐槽",
        "这个本真难写，我边写边想睡觉。",
        "",
        "# 地下室",
        "地下室有一扇锁着的铁门，钥匙在管家身上。",
        "",
        "## 结局",
        "玩家打开铁门逃出旧宅。",
    ]
)


def _fake_requester(prompt: str) -> str:
    """按阶段返回固定 JSON；用于验证「AI 出内容、程序做归一化」的链路。"""
    if "无关的文字" in prompt:
        return (
            '{"exclusions":[{"prefix":"作者吐槽","line_start":4,"line_end":5,'
            '"category":"author_note","reason":"作者自述，与剧情无关"}]}'
        )
    if "划分成可独立检索的模块" in prompt:
        # 剔除 4-5 行后原文剩 8 行，模块行号基于清洗后的文档。
        return (
            '{"modules":['
            '{"title":"旧宅","module_type":"scene","start_line":1,"end_line":3,"summary":"雨夜抵达旧宅。"},'
            '{"title":"地下室","module_type":"scene","start_line":4,"end_line":6,"summary":"锁着的铁门与管家。"},'
            '{"title":"结局","module_type":"ending","start_line":7,"end_line":8,"summary":"逃出旧宅。"}]}'
        )
    if "世界书" in prompt:
        return (
            '{"modules":['
            '{"id":"module_001","keywords":["旧宅","雨夜"],"is_constant":false,"tier":"background"},'
            '{"id":"module_002","keywords":["地下室","铁门"],"is_constant":false,"tier":"core"},'
            '{"id":"module_003","keywords":["结局","逃出旧宅"],"is_constant":false,"tier":"core"}]}'
        )
    if "生成世界树图谱" in prompt:
        return (
            '{"topology":"hub","start":"module_001",'
            '"nodes":[{"id":"module_001","kind":"location","title":"旧宅","summary":"雨夜的旧宅。"},'
            '{"id":"butler","kind":"npc","title":"管家","summary":"身上带着钥匙。"},'
            '{"id":"key","kind":"item","title":"铜钥匙"}],'
            '"edges":[{"from":"module_001","to":"module_002","type":"adjacent","label":"楼梯"},'
            '{"from":"module_001","to":"nowhere","type":"portal"},'
            '{"from":"butler","to":"key","type":"uses"},'
            '{"from":"butler","to":"module_001","type":"inhabits"}]}'
        )
    return "{}"


def test_analyze_script_runs_full_chain_and_reports_exclusions():
    bundle = analyze_script(SCRIPT, title="旧宅", request=_fake_requester, scenario_id="77")

    assert bundle["format"] == "the-veil-scenario-bundle"
    assert len(bundle["modules"]) == 3
    assert bundle["modules"][0]["id"] == "module_001"
    assert bundle["modules"][0]["keywords"] == ["旧宅", "雨夜"]
    # 剔除内容与理由必须回传到剧本包，便于导入后审计。
    assert bundle["exclusions"][0]["prefix"] == "作者吐槽"
    assert bundle["exclusions"][0]["category"] == "author_note"
    assert bundle["exclusions"][0]["reason"] == "作者自述，与剧情无关"
    assert bundle["analysis"]["ai_calls"] >= 4
    # AI 只给了第一个地点节点，另外两个由 normalize_bundle 补齐。
    assert {"module_001", "butler", "key"} <= {node["id"] for node in bundle["narrative"]["nodes"]}


def test_scan_noise_is_not_applied_when_prefix_cannot_be_located():
    lines = SCRIPT.split("\n")
    located = locate_exclusion(lines, {"prefix": "不存在的段落", "line_start": 3}, window_start=1, window_end=len(lines))
    assert located is None


def test_apply_noise_removal_merges_overlapping_ranges_and_keeps_other_lines():
    cleaned = apply_noise_removal(
        "a\nb\nc\nd\ne",
        [
            {"line_start": 2, "line_end": 2},
            {"line_start": 3, "line_end": 4},
        ],
    )
    assert cleaned.split("\n") == ["a", "e"]


def test_build_graph_always_runs_asset_pass_and_merges_same_npc():
    """短剧本也必须补资产；补全批次用不同 id 的同一 NPC 要并入已有节点。"""
    modules = [
        {"id": "car4", "title": "四号车厢", "module_type": "scene", "content": "乘务员在四号车厢。"},
        {"id": "car3", "title": "三号车厢", "module_type": "scene", "content": "三号车厢有钥匙和怪物。"},
    ]

    def request(prompt: str) -> str:
        if "补全资产节点" in prompt:
            return (
                '{"nodes":['
                '{"id":"steward","kind":"npc","title":"乘务员"},'
                '{"id":"key","kind":"item","title":"钥匙"},'
                '{"id":"monster","kind":"npc","title":"怪物"}],'
                '"edges":['
                '{"from":"steward","to":"car4","type":"inhabits"},'
                '{"from":"car3","to":"key","type":"contains"},'
                '{"from":"monster","to":"car3","type":"inhabits"}]}'
            )
        return (
            '{"topology":"linear","start":"car4",'
            '"nodes":['
            '{"id":"car4","kind":"location","title":"四号车厢"},'
            '{"id":"car3","kind":"location","title":"三号车厢"},'
            '{"id":"npc1","kind":"npc","title":"乘务员"}],'
            '"edges":[{"from":"car4","to":"car3","type":"adjacent"}]}'
        )

    graph = build_graph("常暗之厢", modules, "乘务员在四号车厢。三号车厢有钥匙和怪物。", request, AnalysisReport())

    ids = {node["id"] for node in graph["nodes"]}
    assert {"car4", "car3", "npc1", "key", "monster"} == ids  # steward 合并进 npc1，没有重复
    keys = {(edge["from"], edge["to"], edge["type"]) for edge in graph["edges"]}
    assert ("npc1", "car4", "inhabits") in keys
    assert ("car3", "key", "contains") in keys
    assert ("monster", "car3", "inhabits") in keys


def test_build_graph_rejects_location_only_result():
    """AI 只返回地点时不能静默发布骨架图，必须中止并说明原因。"""
    modules = [{"id": "car4", "title": "四号车厢", "module_type": "scene", "content": "四号车厢。"}]

    def request(_prompt: str) -> str:
        return '{"topology":"linear","start":"car4","nodes":[{"id":"car4","kind":"location","title":"四号车厢"}],"edges":[]}'

    with pytest.raises(GraphGenerationError):
        build_graph("常暗之厢", modules, "四号车厢。", request, AnalysisReport())


def test_locate_exclusion_tolerates_ellipsis_and_script_variants():
    lines = ["# 标题", "模组来源：原作者：8版，改动说明如下。", "正文"]
    located = locate_exclusion(
        lines,
        {"prefix": "模組來源: 原作者: 8…", "line_start": 2, "line_end": 2, "category": "meta", "reason": "来源说明"},
        window_start=1,
        window_end=3,
    )
    assert located is not None
    assert (located["line_start"], located["line_end"]) == (2, 2)


def test_salvage_partial_json_keeps_complete_nodes():
    truncated = (
        '{"topology":"linear","start":"car4","nodes":['
        '{"id":"car4","kind":"location","title":"四号车厢"},'
        '{"id":"car3","kind":"location","title":"三号车厢"},'
        '{"id":"cut","kind":"location","tit'
    )
    saved = salvage_partial_json(truncated)
    assert saved is not None
    assert [node["id"] for node in saved["nodes"]] == ["car4", "car3"]
    assert saved["topology"] == "linear"
    assert saved["start"] == "car4"


def test_request_json_retries_when_output_is_incomplete():
    replies = iter(
        [
            '{"nodes":[{"id":"car4","kind":"location","tit',  # 截断到没有完整对象，无法 salvage
            '{"nodes":[{"id":"car4","kind":"location","title":"四号车厢"}],"edges":[]}',
        ]
    )
    report = AnalysisReport()
    data = _request_json(lambda _prompt: next(replies), "prompt", report=report, stage="graph", attempts=2)
    assert data is not None
    assert data["nodes"][0]["id"] == "car4"
    assert report.ai_calls == 2
    assert any("重试" in note.message for note in report.notes)


def test_analyze_script_reports_progress_for_every_ai_stage():
    """前端靠这些回调显示「正在通读/正在补全」；阶段顺序与文案都必须齐全。"""
    events: list[tuple[str, int, int, str]] = []

    analyze_script(
        SCRIPT,
        title="旧宅",
        request=_fake_requester,
        scenario_id="77",
        progress=lambda stage, done, total, message: events.append((stage, done, total, message)),
    )

    stages = {event[0] for event in events}
    assert {"scan", "clean", "segment", "worldbook", "graph", "graph_detail"} <= stages
    assert all(message for _, _, _, message in events)
    # 进度必须是单调完成的（done/total 从 0 到 total），否则前端进度条会倒退。
    assert any(event[1] == event[2] and event[2] > 0 for event in events)


def test_request_json_aborts_when_budget_is_exhausted():
    report = AnalysisReport(deadline=time.monotonic() - 1)
    with pytest.raises(AIBudgetExceeded):
        _request_json(lambda _prompt: "{}", "prompt", report=report, stage="scan")
    assert report.ai_calls == 0


def test_scan_bounds_single_pass_for_short_script_and_windows_for_long_one():
    short = SCRIPT.split("\n")
    assert _scan_bounds(short) == [(1, len(short))]
    long_lines = ["台词" * 200] * 200  # 远超单次提示词上限，必须切窗
    bounds = _scan_bounds(long_lines)
    assert len(bounds) > 1
    assert bounds[0][0] == 1 and bounds[-1][1] == len(long_lines)


def test_response_content_falls_back_to_reasoning_json_when_content_is_empty():
    """推理模型把输出预算花在思考上时，content 为空、reasoning_content 里有 JSON。"""
    payload = {
        "choices": [
            {
                "message": {"content": "", "reasoning_content": '分析完成，结果：{"nodes":[],"edges":[]}'},
                "finish_reason": "length",
            }
        ],
        "usage": {"completion_tokens": 8192},
    }
    content, finish_reason, usage = response_content(payload)
    assert '"nodes"' in content
    assert finish_reason == "length"
    assert usage["completion_tokens"] == 8192


def test_request_json_retries_empty_response_with_direct_output_hint():
    prompts: list[str] = []

    def request(prompt: str) -> str:
        prompts.append(prompt)
        if len(prompts) == 1:
            raise EmptyAIResponse("AI 平台未返回正文")
        return '{"nodes":[{"id":"key","kind":"item","title":"钥匙"}],"edges":[]}'

    report = AnalysisReport()
    data = _request_json(request, "补全资产节点", report=report, stage="graph_detail", attempts=2)
    assert data is not None
    assert data["nodes"][0]["id"] == "key"
    assert "不要输出思考过程" in prompts[1]  # 第二轮改用「直接输出」提示，而不是重复原请求


def test_detail_batches_cap_modules_so_graph_detail_output_stays_small():
    modules = [{"id": f"m{index}", "content": "正文" * 100} for index in range(12)]
    batches = _detail_batches(modules)
    assert all(len(batch) <= MAX_GRAPH_DETAIL_MODULES for batch in batches)
    assert len(batches) >= 3


# --------------------------------------------------------------------------
# 宽容解析：模型跑飞时返回散文、单引号字典、中段围栏都要能救回来
# --------------------------------------------------------------------------

def test_extract_json_object_recovers_fenced_json_in_the_middle_of_prose():
    """正文全是散文，中段夹一个 ```json 围栏：旧实现只看开头围栏，会整批判为非法。"""
    content = (
        "我们需要输出一个 JSON 对象，包含 nodes 和 edges。需要为模块 006-010 补全资产节点。\n"
        "已有节点列表给了一些。地点只能是 module_006。\n"
        "```json\n"
        '{"nodes":[{"id":"steward","kind":"npc","title":"乘务员"}],"edges":[]}\n'
        "```\n"
        "以上是最终结果，请确认。"
    )
    parsed = extract_json_object(content)
    assert parsed is not None
    assert parsed["nodes"][0]["id"] == "steward"


def test_extract_json_object_accepts_single_quoted_python_literal():
    """模型夹了 Python repr 片段（单引号字典）时用 literal_eval 兜底。"""
    content = (
        "结果如下：{'nodes': [{'id': 'key', 'kind': 'item', 'title': '铜钥匙'}], "
        "'edges': [{'from': 'car4', 'to': 'key', 'type': 'contains'}]}"
    )
    parsed = extract_json_object(content)
    assert parsed == {
        "nodes": [{"id": "key", "kind": "item", "title": "铜钥匙"}],
        "edges": [{"from": "car4", "to": "key", "type": "contains"}],
    }


def test_extract_json_object_prefers_candidate_carrying_known_keys():
    """多个平衡的 {} 区间时，选含 nodes/edges 的那个，而不是先出现的小对象。"""
    content = (
        '调用参数 {"temperature": 0.2, "top_p": 0.85} 已经设置好。\n'
        '下面是结果：{"nodes":[{"id":"car4","kind":"location","title":"四号车厢"}],"edges":[]}\n'
        '{"note":"草稿"}'
    )
    parsed = extract_json_object(content)
    assert parsed is not None
    assert [node["id"] for node in parsed["nodes"]] == ["car4"]


def test_extract_json_object_skips_braces_and_escaped_quotes_inside_strings():
    """字符串里含 { } 与转义引号时不能把区间切错。"""
    content = (
        '说明：{"nodes":[{"id":"sign","kind":"concept","title":"写着 {不要切错} 的牌子",'
        '"summary":"他说 \\"推不开\\"，门上有 } 记号"}],"edges":[]} 结束'
    )
    parsed = extract_json_object(content)
    assert parsed is not None
    assert parsed["nodes"][0]["title"] == "写着 {不要切错} 的牌子"
    assert parsed["nodes"][0]["summary"] == '他说 "推不开"，门上有 } 记号'


def test_extract_json_object_returns_none_for_pure_prose():
    assert extract_json_object("我们需要输出一个 JSON 对象，这次先解释一下思路，再给结论。") is None
    assert extract_json_object("") is None


# --------------------------------------------------------------------------
# 重试升级：第 3 轮换极简提示词，而不是复读同一份长提示词
# --------------------------------------------------------------------------

def test_request_json_escalates_third_attempt_to_compact_prompt(caplog):
    prompts: list[str] = []

    def request(prompt: str) -> str:
        prompts.append(prompt)
        return "我们需要输出一个 JSON 对象，包含 nodes 和 edges。已有节点列表给了一些。"

    report = AnalysisReport()
    full_prompt = "任务：补全资产节点与关系边。\n" + "正文" * 2000
    compact_prompt = "任务：补全资产节点与关系边（极简模式）。\n模块清单：[{\"id\": \"module_001\"}]"
    with caplog.at_level("INFO", logger="trpg_server.scenario_import_ai"):
        data = _request_json(
            request,
            full_prompt,
            report=report,
            stage="graph_detail",
            attempts=3,
            compact_prompt=compact_prompt,
        )

    assert data is None
    assert len(prompts) == 3
    # 第 1 轮原文；第 2 轮追加纠正后缀；第 3 轮换成极简提示词并点明上一次为什么失败。
    assert prompts[0] == full_prompt
    assert prompts[1].startswith(full_prompt)
    assert prompts[2].startswith("上一次输出全是说明文字。")
    assert compact_prompt in prompts[2]
    assert len(prompts[2]) < len(prompts[0])
    # 报告与日志都要能看出「升级到极简模式」，方便以后按日志排查。
    assert any("compact" in note.message for note in report.notes)
    assert "strategy=compact" in caplog.text
    assert "strategy=full" in caplog.text and "strategy=retry" in caplog.text


def test_request_json_reuses_full_prompt_when_no_compact_prompt_is_available():
    """扫描等阶段没有紧凑版时仍按老办法重试，不会退化。"""
    prompts: list[str] = []

    def request(prompt: str) -> str:
        prompts.append(prompt)
        return "这不是 JSON"

    report = AnalysisReport()
    assert _request_json(request, "prompt", report=report, stage="scan", attempts=3) is None
    assert len(prompts) == 3
    assert all(prompt.startswith("prompt") for prompt in prompts)


def test_request_json_passes_low_temperature_only_when_requester_accepts_it():
    seen: list[float | None] = []

    def flexible(prompt: str, *, temperature: float | None = None) -> str:
        seen.append(temperature)
        return '{"nodes":[],"edges":[]}'

    assert _request_json(flexible, "prompt", report=AnalysisReport(), stage="graph_detail") is not None
    assert seen == [0.1]

    # 单参形态的 requester（既有契约）不能被硬改，也不会因为探测失败而报错。
    assert _request_json(lambda _prompt: "{}", "prompt", report=AnalysisReport(), stage="scan") == {}


# --------------------------------------------------------------------------
# 单批失败不阻断整条链路
# --------------------------------------------------------------------------

def test_graph_detail_returns_empty_structure_instead_of_raising_when_all_attempts_fail():
    report = AnalysisReport()
    detail = _graph_detail(
        "旧宅",
        [{"id": "module_001", "title": "旧宅", "content": "调查员在雨夜抵达旧宅。"}],
        lambda _prompt: "我们需要输出一个 JSON 对象，包含 nodes 和 edges。已有节点列表给了一些。",
        report,
        known_nodes=[{"id": "hall", "kind": "location", "title": "大厅"}],
    )
    assert detail["nodes"] == []
    assert detail["edges"] == []
    assert detail["failed"] is True
    assert any(note.level == "warn" and "未能补全" in note.message for note in report.notes)


def test_build_graph_keeps_location_skeleton_when_every_asset_batch_fails():
    """资产补全整批失败时保留地点骨架继续导入，并留下可读提示。"""
    modules = [{"id": "car4", "title": "四号车厢", "module_type": "scene", "content": "乘务员在四号车厢。"}]

    def request(prompt: str) -> str:
        if "补全资产节点" in prompt:
            return "好的，我先解释一下：我们需要输出 nodes 和 edges，地点只能是 car4。"
        return (
            '{"topology":"linear","start":"car4",'
            '"nodes":[{"id":"car4","kind":"location","title":"四号车厢"}],"edges":[]}'
        )

    report = AnalysisReport()
    graph = build_graph("常暗之厢", modules, "乘务员在四号车厢。", request, report)

    assert [node["id"] for node in graph["nodes"]] == ["car4"]
    messages = " ".join(note.message for note in report.notes)
    assert "未能补全" in messages
    assert "手工补" in messages
    assert report.stages["graph_detail"].endswith("批补全失败")


# --------------------------------------------------------------------------
# 提示词契约：数据在前，契约收尾
# --------------------------------------------------------------------------

def test_every_json_prompt_ends_with_output_contract():
    prompts: list[str] = []

    def request(prompt: str) -> str:
        prompts.append(prompt)
        return _fake_requester(prompt)

    analyze_script(SCRIPT, title="旧宅", request=request, scenario_id="77")

    assert any("补全资产节点" in prompt for prompt in prompts)  # 图谱补全阶段确实被调用
    for prompt in prompts:
        tail = prompt.rstrip()
        assert "只输出一个 JSON 对象" in tail[-600:], tail[-200:]
        assert tail.endswith("}"), tail[-200:]
        # 数据段必须在契约之前，避免模型顺着数据继续往下复述。
        assert tail.index("只输出一个 JSON 对象") > 0


def test_normalize_card_fields_defaults_weapon_damage() -> None:
    """回归：v1.0.5 里 ``_text(entry.get("damage"), "1D3")`` 多传一个参数会 TypeError。

    导入 CoC 剧本时只要某个 NPC 的武器没写 damage，整条导入就会炸在
    ``_normalize_card_fields``。默认值必须由 ``or "1D3"`` 表达，而不是靠
    ``_text`` 的第二个参数。
    """
    from trpg_server.scenario_import_ai import _normalize_card_fields

    card = _normalize_card_fields(
        {
            "name": "邪教徒",
            "weapons": [
                {"name": "匕首"},  # 没有 damage
                {"name": "手枪", "damage": ""},  # 空串
                {"name": "猎枪", "damage": "2D6", "skill": "射击"},
            ],
        }
    )

    weapons = card["weapons"]
    assert [item["damage"] for item in weapons] == ["1D3", "1D3", "2D6"]
    assert weapons[2]["skill"] == "射击"


def test_locate_exclusion_never_deletes_gameplay_lines_on_format_drift():
    """复现《无光的灯塔》误删：模型想删孤立符号/页码却借用相邻检定行作 prefix，绝不能误删正文。"""
    lines = [
        "起点：波浪起伏的水面",
        "守秘人此时应要求知识和侦查的联合检定。",
        "",
        "\uf06c",
        "成功的知识检定会表明，这些废铁可能是一部分船体。",
        "材料：无光3",
        "目录",
        "简介 ............ 5",
    ]
    # 场景 1：line_start=4（孤立符号）却借用了第 2 行的文字当 prefix -> 绝不能跳到第 2 行去删正文。
    assert locate_exclusion(
        lines,
        {"prefix": "守秘人此时应要求知识和侦查的联合检定。", "line_start": 4, "line_end": 4, "category": "format"},
        window_start=1,
        window_end=len(lines),
    ) is None
    # 场景 2：材料引用被错标成 format -> 必须被玩法保护规则拦住。
    assert locate_exclusion(
        lines,
        {"prefix": "材料：无光3", "line_start": 6, "line_end": 6, "category": "format"},
        window_start=1,
        window_end=len(lines),
    ) is None
    # 场景 3：真正的目录页仍能正常剔除。
    toc = locate_exclusion(
        lines,
        {"prefix": "目录", "line_start": 7, "line_end": 8, "category": "toc", "reason": "目录"},
        window_start=1,
        window_end=len(lines),
    )
    assert toc is not None
    assert (toc["line_start"], toc["line_end"]) == (7, 8)


def test_request_json_rejects_mismatched_inner_object_and_salvages_truncated_modules():
    """复现《无光的灯塔》segment 截断：外层 {"modules":[...]} 未闭合时不能误把内层子对象当整批结果返回。"""
    truncated = (
        '{"modules":['
        '{"title":"导入","module_type":"opening","start_line":1,"end_line":3,"summary":"开场读白","visibility":"public"},'
        '{"title":"波浪起伏的水面","module_type":"scene","start_line":4,"end_line":8,"summary":"沙坝废铁","visibility":"public"},'
        '{"title":"熄灭的灯塔","module_type":"scene","start_line":9'
    )
    report = AnalysisReport()
    data = _request_json(lambda _prompt: truncated, "prompt", report=report, stage="segment", attempts=2)
    assert data is not None
    assert data.get("partial") is True
    assert len(data["modules"]) == 2
    assert data["modules"][0]["title"] == "导入"
    assert data["modules"][1]["title"] == "波浪起伏的水面"


def test_segment_fallback_always_populates_content_and_slices_long_detail_batches():
    """回归：兜底切分（TOC/标题/全篇）必须带 content，否则 _detail_batches 为空会直接炸 GraphGenerationError。"""
    from trpg_server.scenario_import_ai import MAX_GRAPH_DETAIL_CHARS, segment_modules

    doc = "\n".join(
        [
            "简介",
            "这是模组简介正文。",
            "导入",
            "向玩家朗读或复述：",
            "现在是1926年4月12日。",
            "起点：波浪起伏的水面",
            "一片漆黑中，调查员的划艇撞到了沙坝上的废铁。",
            "结局",
            "天亮后救援船赶到。",
        ]
    )
    report = AnalysisReport()
    # 模拟 AI 在 segment 阶段完全不可用（抛 EmptyAIResponse），走目录兜底。
    def _always_empty(_prompt: str) -> str:
        raise EmptyAIResponse("completion_tokens=8192")

    modules = segment_modules(
        doc,
        _always_empty,
        report,
        toc_entries=["简介", "导入", "起点：波浪起伏的水面", "结局"],
    )
    assert [m["title"] for m in modules] == ["简介", "导入", "起点：波浪起伏的水面", "结局"]
    assert modules[1]["module_type"] == "opening"
    assert modules[3]["module_type"] == "ending"
    assert all(m.get("content") for m in modules)

    # 即便没有任何目录/标题退到「全篇」，也必须带 content 且能被 _detail_batches 切成多批。
    huge = "守秘人笔记：灯塔看守人卡西迪藏匿了金币。\n" * 400
    whole_modules = segment_modules(huge, _always_empty, AnalysisReport())
    assert len(whole_modules) == 1
    assert whole_modules[0]["content"]
    batches = _detail_batches(whole_modules)
    assert len(batches) >= 2
    assert all(len(item["content"]) <= MAX_GRAPH_DETAIL_CHARS for batch in batches for item in batch)
