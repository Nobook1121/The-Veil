"""剧本触发器契约：剧本包 / AI 全链路导入都要产出 KP 能用的触发器。

前提：触发器只用来把剧本包自带的**线索素材**（图片、文件）交给玩家，站内导入
不会从正文推断触发器（见 ``test_scenario_trigger_semantics.py``）。

钉住四件事：

1. **落盘位置就是运行时读的那一处**：``scenario.json`` 的
   ``modules[<scene>].triggers[]``（``iter_scenario_trigger_catalog`` / ``build_trigger_message``），
   同一份触发器还投影成 ``narrative.json`` 的 ``triggers[]``（自动揭示）。
2. **旧包零改动**：没有 ``triggers`` 字段时模块上不会多出空数组，目录仍为空。
3. **非法触发器不静默丢**：id 重复 / scene_id 不存在 / content_mode 与内容不匹配
   都给出可读错误（外部剧本包直接拒绝，AI 导入降级成 warning）。
4. **图片触发器**的包内 asset 复制进 ``trigger-content/`` 并写 ``asset_path``。
"""
from __future__ import annotations

from pathlib import Path

from trpg_server.scenario_bundle import BUNDLE_FORMAT, build_narrative, normalize_bundle
from trpg_server.scenario_store import (
    iter_scenario_trigger_catalog,
    load_scenario_record,
    save_scenario_record,
)
from trpg_server.scenario_triggers import (
    build_import_report,
    normalize_triggers,
    prepare_trigger_assets,
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _bundle(triggers=None, *, modules=None, nodes=None, edges=None) -> dict:
    payload = {
        "format": BUNDLE_FORMAT,
        "format_version": 1,
        "scenario": {"title": "无光的灯塔", "author": "Tester", "playerCount": 2},
        "modules": modules
        or [
            {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。", "summary": "地窖"},
            {"id": "tower", "title": "塔顶", "module_type": "scene", "content": "塔顶有一盏熄灭的灯。", "summary": "塔顶"},
            {"id": "letter", "title": "船长的信", "module_type": "handout", "content": "信里写着航向。", "summary": "信"},
            {"id": "finale", "title": "结局", "module_type": "ending", "content": "灯塔重新亮起。", "summary": "结局"},
        ],
        "narrative": {
            "topology": "linear",
            "start": {"location_id": "cellar"},
            "nodes": nodes
            or [
                {"id": "cellar", "kind": "location", "title": "地窖"},
                {"id": "tower", "kind": "location", "title": "塔顶"},
                {"id": "finale", "kind": "ending", "title": "结局"},
                {"id": "key", "kind": "item", "title": "铜钥匙"},
            ],
            "edges": edges
            or [
                {"from": "cellar", "to": "tower", "type": "adjacent"},
                {"from": "tower", "to": "finale", "type": "adjacent"},
            ],
        },
    }
    if triggers is not None:
        payload["triggers"] = triggers
    return payload


def _triggers() -> list[dict]:
    return [
        {
            "id": "trg_cellar_letter",
            "scene_id": "cellar",
            "display_name": "地窖里的信",
            "condition": {"kind": "enter", "location": "cellar"},
            "content_mode": "text",
            "content": "信中写着：灯灭之后不要回头。",
            "audience": "player",
            "once": True,
            "spoiler_level": 0,
        },
        {
            "id": "trg_key_hint",
            # 挂在 handout 模块上：运行时目录只读 scene 模块，必须改挂到 condition.location
            "module_id": "letter",
            "display_name": "钥匙的用法",
            "condition": {"kind": "item", "item": "铜钥匙"},
            "content_mode": "text",
            "content": "钥匙可以打开塔顶的铁门。",
            "audience": "player",
            "once": True,
        },
        {
            "id": "trg_spot",
            "scene_id": "tower",
            "display_name": "侦查卡片",
            "condition": {"kind": "check", "check": {"skill": "侦查", "result": "success"}},
            "content_mode": "text",
            "content": "你注意到灯座上的划痕。",
            "audience": "player",
            "once": True,
        },
        {
            "id": "trg_kp_truth",
            "scene_id": "tower",
            "display_name": "灯塔真相",
            "condition": {"kind": "manual", "note": "玩家追问守塔人的下落"},
            "content_mode": "text",
            "content": "守塔人已经在灯室里死去十年。",
            "audience": "kp_only",
            "once": True,
            "spoiler_level": 2,
        },
        {
            "id": "trg_picture",
            "scene_id": "cellar",
            "display_name": "地窖插图",
            "condition": {"kind": "enter", "location": "cellar"},
            "content_mode": "image",
            "asset": "assets/cellar.png",
            "audience": "player",
            "once": True,
        },
    ]


def _scene_id_of(scenario: dict, module_id: str):
    """取落盘后某个场景模块的场景号（``normalize_module`` 会把它归一化成数字）。"""
    module = next(item for item in scenario["modules"] if item.get("id") == module_id)
    return module.get("scene_id") or module.get("id")


def _save(result, tmp_path: Path):
    """把归一化结果落盘并回读，模拟「预览 → 发布」之后的真实剧本记录。"""
    scenarios = tmp_path / "scenarios"
    scenario = dict(result.data["scenario"])
    scenario["id"] = 9001
    scenario["scenario_version"] = "1.0.0"
    descriptor = save_scenario_record(scenarios, scenario)
    return load_scenario_record(descriptor, scenarios)


# ---------------------------------------------------------------------------
# 1. 带触发器 → 落盘后目录能读出，字段完整
# ---------------------------------------------------------------------------


def test_bundle_triggers_land_in_scene_modules_and_catalog_reads_them(tmp_path):
    result = normalize_bundle(_bundle(_triggers()), default_scenario_id="9001")
    assert result.ok, result.errors

    stored = _save(result, tmp_path)
    catalog = iter_scenario_trigger_catalog(stored)
    by_id = {item["id"]: item for item in catalog}
    assert set(by_id) == {"trg_cellar_letter", "trg_key_hint", "trg_spot", "trg_kp_truth", "trg_picture"}

    letter = by_id["trg_cellar_letter"]
    # scene_id 在落盘时按模块归一化成剧本内部的场景号，稳定的是 module_id。
    assert letter["module_id"] == "cellar"
    assert letter["scene_id"] == _scene_id_of(stored, "cellar")
    assert letter["display_name"] == "地窖里的信"
    assert letter["content_mode"] == "text"
    assert "进入" in letter["condition"]
    assert letter["keyword"] == "地窖里的信"

    # 挂在 handout 模块上的条目被改挂到场景，并留下可读 warning。
    hint = by_id["trg_key_hint"]
    assert hint["module_id"] == "cellar"
    assert hint["keyword"] == "铜钥匙"
    assert "获得物品" in hint["condition"]
    assert any(item["code"] == "trigger.moved_to_scene" for item in result.warnings)

    # 场景过滤：塔顶的触发器不会出现在地窖的目录里。
    tower_only = iter_scenario_trigger_catalog(stored, scene_id=_scene_id_of(stored, "tower"))
    assert {item["id"] for item in tower_only} == {"trg_spot", "trg_kp_truth"}
    assert tower_only[0]["module_id"] == "tower"


def test_bundle_triggers_project_into_narrative_for_auto_reveal(tmp_path):
    result = normalize_bundle(_bundle(_triggers()), default_scenario_id="9001")
    assert result.ok, result.errors

    narrative, _repair, validation = build_narrative(result)
    specs = {str(item.get("id")): item for item in narrative.triggers}
    assert {"trg_cellar_letter", "trg_key_hint", "trg_spot", "trg_kp_truth"} <= set(specs)
    # 图片触发器只走目录 + trigger.request（自动揭示需要现成的正文/附件 URL）。
    assert "trg_picture" not in specs
    assert specs["trg_cellar_letter"]["binding"] == {"kind": "enter", "location_id": "cellar"}
    assert specs["trg_key_hint"]["condition"] == {"item": "铜钥匙"}
    assert specs["trg_spot"]["condition"] == {"check": {"skill": "侦查", "result": "success"}}
    assert validation.to_dict().get("error_count") == 0, validation.to_dict()

    # auto_kind 由 narrative/triggers.py 判定：enter/item/check 才是硬条件。
    from trpg_server.agents.narrative.triggers import normalize_trigger_spec

    auto = {
        key: normalize_trigger_spec(value)["auto_kind"] for key, value in specs.items()
    }
    assert auto == {
        "trg_cellar_letter": "enter",
        "trg_key_hint": "item",
        "trg_spot": "check",
        "trg_kp_truth": None,
    }


# ---------------------------------------------------------------------------
# 2. 不带触发器 → 与改前等价
# ---------------------------------------------------------------------------


def test_bundle_without_triggers_is_unchanged(tmp_path):
    result = normalize_bundle(_bundle(), default_scenario_id="9001")
    assert result.ok, result.errors
    assert result.data["triggers"] == []
    assert result.data["triggers_failed"] is False
    # 模块上不能凭空多出空 triggers 数组（旧包落盘结果逐字不变）。
    assert all("triggers" not in module for module in result.data["modules"])
    assert "triggers" not in result.data["narrative"]

    stored = _save(result, tmp_path)
    assert iter_scenario_trigger_catalog(stored) == []
    # save_scenario_record 一直会给场景模块写空的 triggers 数组（改前行为），
    # 这里断言的是「没有任何一条触发器」，而不是字段存不存在。
    assert all(not module.get("triggers") for module in stored["modules"])


# ---------------------------------------------------------------------------
# 3. 非法触发器 → 明确报错，不静默丢
# ---------------------------------------------------------------------------


def test_duplicate_trigger_id_is_explicit_error():
    payload = _bundle(
        [
            {"id": "trg_x", "scene_id": "cellar", "display_name": "一", "condition": {"kind": "manual", "note": "a"}, "content_mode": "text", "content": "A"},
            {"id": "trg_x", "scene_id": "tower", "display_name": "二", "condition": {"kind": "manual", "note": "b"}, "content_mode": "text", "content": "B"},
        ]
    )
    result = normalize_bundle(payload)
    assert result.ok is False
    codes = {item["code"] for item in result.errors}
    assert "trigger.duplicate_id" in codes
    message = next(item["message"] for item in result.errors if item["code"] == "trigger.duplicate_id")
    assert "trg_x" in message
    # 第一条仍然保留，第二条被拒——不是整批静默丢。
    assert [item["id"] for item in result.data["triggers"]] == ["trg_x"]


def test_unknown_scene_id_is_explicit_error():
    payload = _bundle(
        [
            {
                "id": "trg_ghost",
                "scene_id": "nowhere",
                "display_name": "不存在的场景",
                "condition": {"kind": "manual", "note": "x"},
                "content_mode": "text",
                "content": "X",
            }
        ]
    )
    result = normalize_bundle(payload)
    assert result.ok is False
    assert any(item["code"] == "trigger.unknown_module" for item in result.errors)
    assert result.data["triggers"] == []


def test_content_mode_mismatch_is_explicit_error():
    payload = _bundle(
        [
            {"id": "trg_no_content", "scene_id": "cellar", "display_name": "空正文", "content_mode": "text", "content": ""},
            {"id": "trg_no_asset", "scene_id": "cellar", "display_name": "无图", "content_mode": "image", "content": "文字代替图片"},
            {"id": "trg_bad_mode", "scene_id": "cellar", "display_name": "怪模式", "content_mode": "video", "content": "x"},
        ]
    )
    result = normalize_bundle(payload)
    assert result.ok is False
    codes = [item["code"] for item in result.errors]
    assert "trigger.content_missing" in codes
    assert "trigger.asset_missing" in codes
    assert "trigger.content_mode" in codes
    assert result.data["triggers"] == []


def test_ai_style_lenient_mode_downgrades_trigger_errors_to_warnings():
    """AI 导入那条链路用 strict_triggers=False：坏触发器只丢自己，剧本照常导入。"""
    payload = _bundle(
        [
            {"id": "trg_ok", "scene_id": "cellar", "display_name": "好条目", "condition": {"kind": "enter", "location": "cellar"}, "content_mode": "text", "content": "正文"},
            {"id": "trg_bad", "scene_id": "nowhere", "display_name": "坏条目", "content_mode": "text", "content": "正文"},
        ]
    )
    result = normalize_bundle(payload, strict_triggers=False)
    assert result.ok is True, result.errors
    assert [item["id"] for item in result.data["triggers"]] == ["trg_ok"]
    downgraded = [item for item in result.warnings if item["code"] == "trigger.unknown_module"]
    assert downgraded and downgraded[0]["level"] == "warn"
    assert "已丢弃" in downgraded[0]["message"]


# ---------------------------------------------------------------------------
# 4. 图片触发器：asset 复制进 trigger-content/ 并写 asset_path
# ---------------------------------------------------------------------------


def test_image_trigger_asset_is_copied_into_trigger_content(tmp_path):
    storage_dir = tmp_path / "scenario-9001"
    (storage_dir / "assets").mkdir(parents=True)
    source = storage_dir / "assets" / "cellar.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    result = normalize_bundle(_bundle(_triggers()), default_scenario_id="9001")
    assert result.ok, result.errors
    scenario = dict(result.data["scenario"])
    staging = prepare_trigger_assets(storage_dir, scenario)
    assert staging["copied"] == 1
    assert staging["missing"] == []

    picture = next(
        trigger
        for module in scenario["modules"]
        for trigger in module.get("triggers", [])
        if trigger["id"] == "trg_picture"
    )
    assert picture["asset_path"].startswith("trigger-content/")
    assert picture["asset_name"] == "cellar.png"
    assert picture["asset_mime"] == "image/png"
    assert picture["asset_size"] == len(b"\x89PNG\r\n\x1a\nfake")
    assert (storage_dir / picture["asset_path"]).is_file()
    # asset（包内相对路径）已被消化成 asset_path，落盘不会带出裸路径。
    assert "asset" not in picture


def test_image_trigger_asset_missing_is_reported_not_fatal(tmp_path):
    result = normalize_bundle(_bundle(_triggers()), default_scenario_id="9001")
    scenario = dict(result.data["scenario"])
    staging = prepare_trigger_assets(tmp_path / "scenario-9001", scenario)
    assert staging["copied"] == 0
    assert staging["missing"] == ["assets/cellar.png"]


# ---------------------------------------------------------------------------
# 5. AI 阶段：**不再**从正文推断触发器（触发器的唯一来源是线索素材）
# ---------------------------------------------------------------------------

_AI_SCRIPT = "\n".join(
    [
        "# 地窖",
        "地窖里躺着一封信，写着灯灭之后不要回头。",
        "",
        "# 塔顶",
        "塔顶有一盏熄灭的灯，侦查成功能看到灯座上的划痕。",
        "",
        "# 结局",
        "灯塔重新亮起。",
    ]
)


def _ai_requester(prompt: str) -> str:
    if "无关的文字" in prompt:
        return '{"exclusions":[]}'
    if "划分成可独立检索的模块" in prompt:
        return (
            '{"modules":['
            '{"title":"地窖","module_type":"scene","start_line":1,"end_line":2,"summary":"地窖里有封信。"},'
            '{"title":"塔顶","module_type":"scene","start_line":3,"end_line":4,"summary":"塔顶有一盏熄灯。"},'
            '{"title":"结局","module_type":"ending","start_line":5,"end_line":6,"summary":"灯塔亮起。"}]}'
        )
    if "世界书" in prompt:
        return '{"modules":[{"id":"module_001","keywords":["地窖","信"]},{"id":"module_002","keywords":["塔顶","灯"]},{"id":"module_003","keywords":["结局"]}]}'
    if "生成世界树图谱" in prompt:
        return (
            '{"topology":"linear","start":"module_001",'
            '"nodes":[{"id":"module_001","kind":"location","title":"地窖"},'
            '{"id":"module_002","kind":"location","title":"塔顶"},'
            '{"id":"module_003","kind":"ending","title":"结局"}],'
            '"edges":[{"from":"module_001","to":"module_002","type":"adjacent"},'
            '{"from":"module_002","to":"module_003","type":"adjacent"}]}'
        )
    if "补全资产节点" in prompt:
        return '{"nodes":[{"id":"letter","kind":"clue","title":"船长的信"}],"edges":[{"from":"module_001","to":"letter","type":"contains"}]}'
    if "交付给玩家的线索" in prompt:
        return (
            '{"triggers":['
            '{"id":"trg_letter","scene_id":"module_001","display_name":"地窖里的信",'
            '"condition":{"kind":"enter","location":"module_001"},"content_mode":"text",'
            '"content":"信中写着：灯灭之后不要回头。","audience":"player","once":true},'
            '{"id":"trg_scratch","scene_id":"module_002","display_name":"灯座划痕",'
            '"condition":{"kind":"check","check":{"skill":"侦查","result":"success"}},'
            '"content_mode":"text","content":"灯座上有十道划痕。","audience":"player"},'
            '{"id":"trg_ask","scene_id":"module_001","display_name":"守塔人的下落",'
            '"condition":{"kind":"manual","note":"玩家主动追问守塔人"},'
            '"content_mode":"text","content":"守塔人十年前就死了。","audience":"kp_only"}]}'
        )
    return "{}"


def test_ai_stage_no_longer_derives_triggers_from_text(tmp_path):
    """产品规则：触发器只交付「线索素材」，禁止从正文推断。

    旧版第五阶段会拿模块正文去问模型要触发器；现在这一步被拆掉，因此即使剧本里
    写着信用检定、写着真相，也一条触发器都不产出。
    """
    from trpg_server.scenario_import_ai import analyze_script

    prompts: list[str] = []

    def requester(prompt: str) -> str:
        prompts.append(prompt)
        return _ai_requester(prompt)

    bundle = analyze_script(_AI_SCRIPT, title="无光的灯塔", request=requester, scenario_id="9002")
    # 不再请求「提取线索」这类提示词：这条链路已经不存在。
    assert not any("交付给玩家的线索" in prompt for prompt in prompts)
    assert bundle["triggers"] == []
    assert bundle["triggers_failed"] is False
    assert "0 条" in bundle["analysis"]["stages"]["triggers"]

    result = normalize_bundle(bundle, default_scenario_id="9002", strict_triggers=False)
    assert result.ok, result.errors
    assert result.errors == []
    assert result.data["triggers"] == []

    scenarios = tmp_path / "scenarios"
    scenario = dict(result.data["scenario"])
    scenario["id"] = 9002
    descriptor = save_scenario_record(scenarios, scenario)
    stored = load_scenario_record(descriptor, scenarios)
    assert iter_scenario_trigger_catalog(stored) == []

    narrative, _repair, validation = build_narrative(result)
    assert validation.to_dict().get("error_count") == 0, validation.to_dict()
    assert narrative.triggers == []


def test_ai_stage_without_material_reports_normal_state():
    """没有素材 = 没有触发器 = 正常；报告不得因此报警。"""
    from trpg_server.scenario_import_ai import analyze_script

    def requester(prompt: str) -> str:
        # 旧触发器阶段即使平台故障，也不该再影响导入：它已经不会被调用。
        if "交付给玩家的线索" in prompt:
            raise RuntimeError("触发器阶段的平台故障")
        return _ai_requester(prompt)

    bundle = analyze_script(_AI_SCRIPT, title="无光的灯塔", request=requester, scenario_id="9003")
    assert bundle["triggers_failed"] is False
    assert bundle["triggers"] == []
    # 剧本本体照常产出：模块、图谱都在。
    assert len(bundle["modules"]) == 3
    assert bundle["narrative"]["nodes"]

    result = normalize_bundle(bundle, default_scenario_id="9003", strict_triggers=False)
    assert result.ok, result.errors
    report = build_import_report(
        result.data["scenario"],
        narrative=result.data["narrative"],
        triggers_failed=bool(result.data.get("triggers_failed")),
        warnings=result.warnings,
    )
    assert report["triggers"] == 0
    assert report["triggers_failed"] is False
    assert report["asset_materials"] == 0
    assert report["warnings"] == []
    assert any("正常" in note for note in report["notes"])


# ---------------------------------------------------------------------------
# 6. 导入报告
# ---------------------------------------------------------------------------


def test_import_report_counts():
    payload = _bundle(
        _triggers(),
        modules=[
            {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。"},
            {"id": "tower", "title": "塔顶", "module_type": "scene", "content": "塔顶有一盏灯。", "visibility": "kp_only"},
            {"id": "letter", "title": "船长的信", "module_type": "handout", "content": "信里写着航向。"},
            {"id": "ledger", "title": "航海日志", "module_type": "clue", "content": "日志记录潮汐。"},
            {"id": "stock", "title": "库存", "module_type": "item", "content": "库存清单。"},
            {"id": "finale", "title": "结局", "module_type": "ending", "content": "灯塔重新亮起。"},
        ],
    )
    result = normalize_bundle(payload, default_scenario_id="9001")
    assert result.ok, result.errors
    report = build_import_report(
        result.data["scenario"],
        narrative=result.data["narrative"],
        warnings=result.warnings,
    )
    assert report["scenes"] == 2
    assert report["endings"] == 1
    assert report["modules_total"] == 6
    assert report["triggers"] == 5
    assert report["kp_only_modules"] == 1
    # handout 与 clue 都算「可交付线索」模块。
    assert report["handout_modules"] == 2
    assert report["assets"] == 1  # narrative 里的 item 节点
    assert report["triggers_failed"] is False
    assert report["warnings"]


def test_import_report_without_material_assets_does_not_warn():
    """没有线索素材 → 没有触发器是正常状态，报告写说明而不是报警。"""
    result = normalize_bundle(_bundle(), default_scenario_id="9001")
    report = build_import_report(result.data["scenario"], narrative=result.data["narrative"])
    assert report["triggers"] == 0
    assert report["asset_materials"] == 0
    assert report["warnings"] == []
    assert any("正常" in note for note in report["notes"])


def test_import_report_is_persisted_into_job_json(tmp_path):
    from trpg_server.scenario_import_jobs import ImportJobStore, public_job_payload

    store = ImportJobStore(tmp_path / "jobs")
    job = store.create(owner_id="1", filename="x.md", metadata={"title": "x"})
    report = {
        "scenes": 1,
        "endings": 0,
        "modules_total": 1,
        "triggers": 0,
        "kp_only_modules": 0,
        "handout_modules": 0,
        "assets": 0,
        "triggers_failed": False,
        "warnings": [],
        "notes": ["本剧本没有提供线索素材，因此没有触发器（正常）"],
    }
    store.update(job["id"], status="done", import_report=report)

    on_disk = store.get(job["id"])
    assert on_disk["import_report"] == report
    # 任务查询接口返回的是 public_job_payload：必须把报告带给前端。
    assert public_job_payload(on_disk)["import_report"] == report


def test_ai_import_job_persists_import_report(tmp_path, monkeypatch):
    """AI 全链路导入跑完后，job.json 里的 import_report 要能被任务查询读到。"""
    from trpg_server import scenario_import_ai
    from trpg_server.scenario_import_jobs import ImportJobStore, public_job_payload
    from trpg_server.scenario_import_pipeline import ScenarioImportPipeline

    monkeypatch.setattr(scenario_import_ai, "build_ai_requester", lambda: _ai_requester)

    store = ImportJobStore(tmp_path / "jobs")
    job = store.create(owner_id="1", filename="lighthouse.md", metadata={"title": "无光的灯塔", "mode": "ai"})
    source = Path(store.root) / job["id"] / "source" / "lighthouse.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(_AI_SCRIPT, encoding="utf-8")

    from trpg_server.agents.vector_store import EmbeddedVectorStore

    result = ScenarioImportPipeline(
        store,
        {
            "OCR_ENABLED": False,
            "EMBEDDING_PROVIDER": _FakeEmbedding(),
            "VECTOR_STORE": EmbeddedVectorStore(tmp_path / "vectors"),
        },
    ).run(job["id"])
    assert result["status"] == "done", result

    report = result["import_report"]
    # 剧本正文里明明写着信与划痕，但没有任何素材文件 → 一条触发器都不该产出。
    assert report["triggers"] == 0
    assert report["triggers_failed"] is False
    assert report["asset_materials"] == 0
    assert report["warnings"] == []
    assert any("正常" in note for note in report["notes"])
    assert report["scenes"] == 2
    assert report["endings"] == 1
    assert report["modules_total"] == 3
    # job.json 里也有一份，任务列表/详情接口据此展示。
    assert store.get(job["id"])["import_report"] == report
    assert public_job_payload(store.get(job["id"]))["import_report"] == report
    # 预览剧本同样带上报告，审核页不必再算一遍。
    assert result["preview"]["import_report"] == report


# ---------------------------------------------------------------------------
# 7. 剧本包导入接口：带 triggers 走同一套校验与落盘
# ---------------------------------------------------------------------------


class _FakeManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "tester", "role": "ADMIN"}


class _FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


def _app(tmp_path):
    from trpg_server.app_factory import create_app

    return create_app(
        {
            "TESTING": True,
            "USER_MANAGER": _FakeManager(),
            "CONFIG_DIR": tmp_path / "config",
            "KNOWLEDGE_BASES_DIR": tmp_path / "kb",
            "ROOMS_DIR": tmp_path / "rooms",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "SCENARIO_IMPORTS_DIR": tmp_path / "imports",
            "VECTOR_BACKEND": "embedded",
            "VECTOR_BACKEND_EXPLICIT": True,
            "EMBEDDED_VECTOR_DB_PATH": tmp_path / "vectors",
            "EMBEDDING_PROVIDER": _FakeEmbedding(),
        }
    )


def _import_bundle(client, bundle):
    return client.post(
        "/api/scripts/import/bundle",
        json=bundle,
        headers={"X-CSRF-Token": "csrf"},
    )


def test_bundle_route_imports_and_publishes_triggers(tmp_path):
    app = _app(tmp_path)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")

    imported = _import_bundle(client, _bundle(_triggers()))
    assert imported.status_code == 201, imported.get_json()
    data = imported.get_json()["data"]
    assert data["preview"]["import_report"]["triggers"] == 5

    # 任务查询接口把 import_report 一起返回（前端据此显示「这次产出了什么」）。
    queried = client.get(f"/api/scripts/import/{data['jobId']}")
    assert queried.status_code == 200, queried.get_json()
    assert queried.get_json()["data"]["import_report"]["triggers"] == 5

    published = client.post(
        f"/api/scripts/{data['scriptId']}/publish",
        json={"jobId": data["jobId"]},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert published.status_code == 201, published.get_json()
    record = published.get_json()["data"]
    catalog = {item["id"]: item for item in iter_scenario_trigger_catalog(record)}
    assert {"trg_cellar_letter", "trg_key_hint", "trg_spot", "trg_kp_truth"} <= set(catalog)
    assert catalog["trg_kp_truth"]["keyword"] == "灯塔真相"


def test_bundle_route_without_triggers_keeps_old_behaviour(tmp_path):
    app = _app(tmp_path)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")

    imported = _import_bundle(client, _bundle())
    assert imported.status_code == 201, imported.get_json()
    data = imported.get_json()["data"]
    report = data["preview"]["import_report"]
    assert report["triggers"] == 0
    # 剧本包没带触发器、也没有带 asset 的 handout → 正常状态，不报警。
    assert report["warnings"] == []
    assert any("正常" in note for note in report["notes"])

    published = client.post(
        f"/api/scripts/{data['scriptId']}/publish",
        json={"jobId": data["jobId"]},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert published.status_code == 201, published.get_json()
    assert iter_scenario_trigger_catalog(published.get_json()["data"]) == []


def test_bundle_route_rejects_invalid_triggers(tmp_path):
    app = _app(tmp_path)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=1, username="tester", role="ADMIN", session_token="token", csrf_token="csrf")

    broken = _bundle(
        [
            {"id": "trg_ghost", "scene_id": "nowhere", "display_name": "缺席场景", "content_mode": "text", "content": "x"},
        ]
    )
    rejected = _import_bundle(client, broken)
    assert rejected.status_code == 400
    body = rejected.get_json()
    assert "nowhere" in str(body)


# ---------------------------------------------------------------------------
# 8. 条件归一化：抽不准就降级成 manual，绝不猜
# ---------------------------------------------------------------------------


def test_condition_without_hard_facts_degrades_to_manual():
    modules = [
        {"id": "cellar", "scene_id": "cellar", "module_type": "scene", "title": "地窖"},
    ]
    triggers, issues = normalize_triggers(
        [
            {"id": "t1", "scene_id": "cellar", "display_name": "无物品", "condition": {"kind": "item"}, "content_mode": "text", "content": "x"},
            {"id": "t2", "scene_id": "cellar", "display_name": "无技能", "condition": {"kind": "check"}, "content_mode": "text", "content": "y"},
            {"id": "t3", "scene_id": "cellar", "display_name": "怪种类", "condition": {"kind": "vibes"}, "content_mode": "text", "content": "z"},
        ],
        modules=modules,
    )
    assert [item["condition"]["kind"] for item in triggers] == ["manual", "manual", "manual"]
    codes = {item["code"] for item in issues}
    assert {"trigger.condition_item", "trigger.condition_check", "trigger.condition_kind"} <= codes
    # 没有场景模块时触发器无处可挂：不静默接受。
    _, no_scene_issues = normalize_triggers(
        [{"id": "t4", "scene_id": "cellar", "display_name": "x", "content_mode": "text", "content": "x"}],
        modules=[{"id": "cellar", "scene_id": "cellar", "module_type": "handout", "title": "信"}],
    )
    assert any(item["code"] == "trigger.non_scene_module" for item in no_scene_issues)

def test_prepare_trigger_assets_restores_rewritten_site_prefix(tmp_path):
    """导入包时 asset 会被改写成站内地址；发布阶段必须能还原回来。

    这是站内「导出 → 再导入」带图片触发器时直接崩掉的根因：
    ``rewrite_inbound_assets`` 把 ``assets/x.png`` 变成
    ``/assets/scenarios/<storage>/assets/x.png``，而 ``safe_join`` 拒绝绝对路径。
    """
    storage_dir = tmp_path / "scenario-7"
    (storage_dir / "assets").mkdir(parents=True)
    (storage_dir / "assets" / "sign.png").write_bytes(b"PNGDATA-rewritten")
    scenario = {
        "modules": [
            {
                "id": "hall",
                "module_type": "scene",
                "triggers": [
                    {
                        "id": "trg_sign",
                        "display_name": "门上的告示",
                        "content_mode": "image",
                        "asset": f"/assets/scenarios/{storage_dir.name}/assets/sign.png",
                    }
                ],
            }
        ]
    }

    staging = prepare_trigger_assets(storage_dir, scenario)

    assert staging["copied"] == 1
    assert staging["missing"] == []
    trigger = scenario["modules"][0]["triggers"][0]
    assert trigger["asset_name"] == "sign.png"
    assert (storage_dir / trigger["asset_path"]).is_file()


def test_prepare_trigger_assets_rejects_escaping_paths(tmp_path):
    """``..`` 与站外绝对路径必须记进 missing，不能读到剧本目录之外。"""
    storage_dir = tmp_path / "scenario-7"
    storage_dir.mkdir()
    (tmp_path / "secret.png").write_bytes(b"nope")
    scenario = {
        "modules": [
            {
                "id": "hall",
                "module_type": "scene",
                "triggers": [
                    {"id": "a", "content_mode": "image", "asset": "../secret.png"},
                    {"id": "b", "content_mode": "image", "asset": "/etc/passwd"},
                ],
            }
        ]
    }

    staging = prepare_trigger_assets(storage_dir, scenario)

    assert staging["copied"] == 0
    assert len(staging["missing"]) == 2
