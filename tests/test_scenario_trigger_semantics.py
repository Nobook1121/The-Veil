"""触发器语义：触发器只用来把剧本包自带的**线索素材**交给玩家。

产品规则（本文件的全部用例都钉这一条）：

- 有线索素材（图片、文件）→ 每个素材一条触发器，``content_mode`` 为 image/file；
- 没有线索素材 → 就是没有触发器，这是**正常状态**，报告只写说明、不报警；
- 禁止从剧本文本里推断触发器：纯文字线索由 KP 直接在叙事里讲。

因此这里同时钉住「什么会产生触发器」和「什么不会」：正文、纯文本 handout、
KP 侧材料、缺 asset 的材料都不产生触发器。
"""
from __future__ import annotations

from pathlib import Path

from trpg_server.scenario_bundle import BUNDLE_FORMAT, normalize_bundle
from trpg_server.scenario_import_ai import analyze_script
from trpg_server.scenario_store import iter_scenario_trigger_catalog
from trpg_server.scenario_supplements import (
    SupplementResult,
    supplement_modules,
    supplement_triggers,
)
from trpg_server.scenario_triggers import build_import_report, triggers_from_assets


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _narrative() -> dict:
    return {
        "topology": "linear",
        "start": {"location_id": "cellar"},
        "nodes": [
            {"id": "cellar", "kind": "location", "title": "地窖"},
            {"id": "tower", "kind": "location", "title": "塔顶"},
            {"id": "finale", "kind": "ending", "title": "结局"},
        ],
        "edges": [
            {"from": "cellar", "to": "tower", "type": "adjacent"},
            {"from": "tower", "to": "finale", "type": "adjacent"},
        ],
    }


def _bundle(modules: list[dict], *, triggers: list[dict] | None = None) -> dict:
    payload = {
        "format": BUNDLE_FORMAT,
        "format_version": 1,
        "scenario": {"title": "无光的灯塔", "author": "Tester", "playerCount": 2},
        "modules": modules,
        "narrative": _narrative(),
    }
    if triggers is not None:
        payload["triggers"] = triggers
    return payload


def _text_modules() -> list[dict]:
    """纯文本剧本：有场景、有 handout/clue，但**一个素材文件都没有**。"""
    return [
        {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信，写着灯灭之后不要回头。"},
        {"id": "tower", "title": "塔顶", "module_type": "scene", "content": "塔顶有一盏熄灭的灯。"},
        {"id": "letter", "title": "船长的信", "module_type": "handout", "content": "信里写着航向。"},
        {"id": "ledger", "title": "航海日志", "module_type": "clue", "content": "日志记录潮汐。"},
        {"id": "finale", "title": "结局", "module_type": "ending", "content": "灯塔重新亮起。"},
    ]


def _report(scenario: dict, narrative: dict | None = None) -> dict:
    return build_import_report(scenario, narrative=narrative)


def _supplement(filename: str, *, role: str, kind: str, asset: str = "", content: str = "") -> SupplementResult:
    return SupplementResult(
        filename=filename,
        display_name=Path(filename).stem,
        role=role,
        kind=kind,
        content=content,
        asset=asset,
    )


# ---------------------------------------------------------------------------
# 1. 纯文本剧本 → 没有触发器，报告不报警
# ---------------------------------------------------------------------------


def test_text_only_script_produces_no_triggers_and_no_warning():
    modules = _text_modules()
    # 生成器只看 asset：正文里写着信、写着日志，也一条都不生成。
    assert triggers_from_assets(modules) == []

    result = normalize_bundle(_bundle(modules), default_scenario_id="9101")
    assert result.ok, result.errors
    assert result.data["triggers"] == []
    assert result.data["triggers_failed"] is False
    assert iter_scenario_trigger_catalog(result.data["scenario"]) == []

    report = _report(result.data["scenario"], result.data["narrative"])
    assert report["triggers"] == 0
    assert report["asset_materials"] == 0
    assert report["warnings"] == []
    assert any("正常" in note for note in report["notes"])


# ---------------------------------------------------------------------------
# 2. 一个带 png 的 handout 模块 → 一条 image 触发器
# ---------------------------------------------------------------------------


def test_handout_module_with_png_asset_becomes_image_trigger():
    modules = [
        {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。"},
        {"id": "tower", "title": "塔顶", "module_type": "scene", "content": "塔顶有一盏熄灭的灯。"},
        {
            "id": "handout_letter",
            "title": "染血的便条",
            "module_type": "handout",
            "content": "（玩家用图：assets/note.png）",
            "metadata": {"asset": "assets/note.png"},
        },
        {"id": "finale", "title": "结局", "module_type": "ending", "content": "灯塔重新亮起。"},
    ]
    generated = triggers_from_assets(modules)
    assert len(generated) == 1
    trigger = generated[0]
    assert trigger["content_mode"] == "image"
    assert trigger["asset"] == "assets/note.png"
    assert trigger["audience"] == "player"
    assert trigger["once"] is True
    assert trigger["condition"]["kind"] == "manual"
    assert trigger["display_name"] == "染血的便条"
    # 没有场景线索可循时挂到第一个场景，至少玩家还能取到。
    assert trigger["scene_id"] == "cellar"

    result = normalize_bundle(_bundle(modules, triggers=generated), default_scenario_id="9102")
    assert result.ok, result.errors
    catalog = iter_scenario_trigger_catalog(result.data["scenario"])
    assert len(catalog) == 1
    assert catalog[0]["display_name"] == "染血的便条"
    assert catalog[0]["content_mode"] == "image"
    assert catalog[0]["module_id"] == "cellar"

    report = _report(result.data["scenario"], result.data["narrative"])
    assert report["triggers"] == 1
    assert report["asset_materials"] == 1
    assert report["warnings"] == []


def test_handout_asset_matches_scene_by_title():
    modules = [
        {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。"},
        {"id": "tower", "title": "塔顶", "module_type": "scene", "content": "塔顶有一盏灯。"},
        {
            "id": "handout_tower",
            "title": "塔顶的勘测图",
            "module_type": "clue",
            "content": "（玩家用图：assets/tower.png）",
            "metadata": {"asset": "assets/tower.png"},
        },
    ]
    # 标题里含场景名 → 挂到「塔顶」，而不是无脑挂第一个场景。
    assert triggers_from_assets(modules)[0]["scene_id"] == "tower"


def test_pdf_asset_becomes_file_trigger():
    modules = [
        {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。"},
        {
            "id": "dossier",
            "title": "警局卷宗",
            "module_type": "handout",
            "content": "（玩家用材料：assets/dossier.pdf）",
            "metadata": {"asset": "assets/dossier.pdf"},
        },
    ]
    trigger = triggers_from_assets(modules)[0]
    assert trigger["content_mode"] == "file"
    assert trigger["asset"] == "assets/dossier.pdf"


# ---------------------------------------------------------------------------
# 3. 补充材料：玩家侧出触发器，KP 侧绝不出
# ---------------------------------------------------------------------------


def test_player_supplement_image_becomes_trigger_kp_side_does_not():
    results = [
        _supplement("玩家线索-海报.png", role="player", kind="image", asset="assets/poster.png"),
        _supplement("KP地图.png", role="kp", kind="image", asset="assets/kp-map.png"),
        _supplement("玩家来信.txt", role="player", kind="text", content="亲爱的调查员……"),
    ]

    triggers = supplement_triggers(results, scene_id="cellar")
    assert len(triggers) == 1
    trigger = triggers[0]
    assert trigger["asset"] == "assets/poster.png"
    assert trigger["content_mode"] == "image"
    assert trigger["audience"] == "player"
    assert trigger["once"] is True
    assert trigger["condition"]["kind"] == "manual"
    assert trigger["scene_id"] == "cellar"

    # 没有场景卡（直接导入）时留模块坐标，让调用方把触发器挂到这份材料上。
    orphan = supplement_triggers(results)
    assert "scene_id" not in orphan[0]
    assert orphan[0]["module_id"] == "supp_01_玩家线索-海报"

    # 模块那条路同样不给 KP 侧材料生成触发器（KP 材料落成 background + kp_only）。
    modules = supplement_modules(results)
    assert [item["module_type"] for item in modules] == ["handout", "background", "handout"]
    combined = [{"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖。"}, *modules]
    generated = triggers_from_assets(combined)
    assert [item["asset"] for item in generated] == ["assets/poster.png"]


# ---------------------------------------------------------------------------
# 4. 有素材但缺 asset → 不生成触发器，报告给真警告
# ---------------------------------------------------------------------------


def test_material_without_asset_warns():
    modules = [
        {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。"},
        {
            "id": "handout_sketch",
            "title": "手绘平面图",
            "module_type": "handout",
            "content": "KP 上传了图，但没有给包内路径。",
            "metadata": {"content_mode": "image"},
        },
    ]
    assert triggers_from_assets(modules) == []

    result = normalize_bundle(_bundle(modules), default_scenario_id="9103")
    assert result.ok, result.errors
    report = _report(result.data["scenario"], result.data["narrative"])
    assert report["triggers"] == 0
    assert report["asset_materials"] == 0
    assert report["asset_materials_missing"] == 1
    # 有素材却没有触发器 → 这才是真警告（不是「正常」说明）。
    assert report["warnings"]
    assert any("素材" in warning for warning in report["warnings"])
    assert report["notes"] == []


def test_bundle_triggers_from_material_count_in_report():
    """报告口径：素材数量与「一条触发器都没有的场景」都能看出来。"""
    modules = [
        {"id": "cellar", "title": "地窖", "module_type": "scene", "content": "地窖里有封信。"},
        {"id": "tower", "title": "塔顶", "module_type": "scene", "content": "塔顶有一盏灯。"},
        {
            "id": "handout_note",
            "title": "染血的便条",
            "module_type": "handout",
            "content": "（玩家用图：assets/note.png）",
            "metadata": {"asset": "assets/note.png"},
        },
    ]
    result = normalize_bundle(
        _bundle(modules, triggers=triggers_from_assets(modules)),
        default_scenario_id="9104",
    )
    assert result.ok, result.errors
    report = _report(result.data["scenario"], result.data["narrative"])
    assert report["asset_materials"] == 1
    assert report["triggers"] == 1
    # 两个场景里只有地窖挂了素材触发器（title 对不上任何场景 → 挂第一个）。
    assert report["scenes_without_triggers"] == 1


# ---------------------------------------------------------------------------
# 5. 直接导入：补充材料的素材同样登记成触发器
# ---------------------------------------------------------------------------


class _Upload:
    def __init__(self, filename: str, payload: bytes) -> None:
        self.filename = filename
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class _FakeEmbedding:
    dimensions = 2

    def embed(self, texts):
        return [[float(len(text)), 1.0] for text in texts]


def _direct_job(tmp_path):
    from trpg_server.scenario_import_jobs import ImportJobStore
    from trpg_server.scenario_supplements import collect_supplement_uploads, stage_supplement_sources

    store = ImportJobStore(tmp_path / "jobs")
    uploads = collect_supplement_uploads(
        [
            _Upload("玩家线索-海报.png", b"PNGDATA-poster"),
            _Upload("KP地图.png", b"PNGDATA-kp-map"),
        ],
        ['["player","kp"]'],
    )
    entries = stage_supplement_sources(Path(store.root) / "placeholder", uploads)
    job = store.create(
        owner_id="1",
        filename="lighthouse.md",
        metadata={"title": "无光的灯塔", "mode": "direct", "supplements": entries},
    )
    # 材料的落盘目录按 job id 走，创建 job 之后再把原文写进去。
    stage_supplement_sources(Path(store.root) / job["id"], uploads)
    source = Path(store.root) / job["id"] / "source" / "lighthouse.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# 灯塔\n\n调查员抵达灯塔。\n", encoding="utf-8")
    return store, job


def test_direct_import_registers_player_material_trigger(tmp_path):
    from trpg_server.agents.vector_store import EmbeddedVectorStore
    from trpg_server.scenario_import_pipeline import ScenarioImportPipeline

    store, job = _direct_job(tmp_path)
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
    # 玩家侧图片 1 张 → 1 条触发器；KP 侧地图不生成。
    assert report["triggers"] == 1
    assert report["asset_materials"] == 1
    # 没有「素材没登记成触发器」这类 warning（OCR 未启用的提示是另一回事）。
    assert not any("触发器" in warning for warning in report["warnings"])
    assert all("识图" in warning for warning in report["warnings"])

    modules = result["preview"]["modules"]
    handout = next(module for module in modules if module["module_type"] == "handout")
    triggers = handout["triggers"]
    assert len(triggers) == 1
    assert triggers[0]["content_mode"] == "image"
    assert triggers[0]["asset"].startswith("assets/")
    assert triggers[0]["visibility"] == "player_visible"
    kp_module = next(module for module in modules if module["module_type"] == "background")
    assert not kp_module.get("triggers")


def test_direct_import_without_materials_does_not_warn(tmp_path):
    from trpg_server.agents.vector_store import EmbeddedVectorStore
    from trpg_server.scenario_import_jobs import ImportJobStore
    from trpg_server.scenario_import_pipeline import ScenarioImportPipeline

    store = ImportJobStore(tmp_path / "jobs")
    job = store.create(owner_id="1", filename="plain.md", metadata={"title": "纯文字", "mode": "direct"})
    source = Path(store.root) / job["id"] / "source" / "plain.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# 灯塔\n\n调查员抵达灯塔。\n", encoding="utf-8")

    result = ScenarioImportPipeline(
        store,
        {
            "OCR_ENABLED": False,
            "EMBEDDING_PROVIDER": _FakeEmbedding(),
            "VECTOR_STORE": EmbeddedVectorStore(tmp_path / "vectors"),
        },
    ).run(job["id"])
    assert result["status"] == "done", result
    assert result["import_report"]["triggers"] == 0
    assert result["import_report"]["warnings"] == []
    assert any("正常" in note for note in result["import_report"]["notes"])


# ---------------------------------------------------------------------------
# 6. AI 阶段：正文再「像线索」也不产生触发器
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
    # 万一旧版触发器提示词还在，就返回一批「看起来很像」的触发器——它必须被忽略。
    if "触发器" in prompt or "线索" in prompt:
        return (
            '{"triggers":[{"id":"trg_fake","scene_id":"module_001","display_name":"地窖里的信",'
            '"condition":{"kind":"enter","location":"module_001"},"content_mode":"text",'
            '"content":"信中写着：灯灭之后不要回头。","audience":"player","once":true}]}'
        )
    return "{}"


def test_analyze_script_never_derives_triggers_from_text():
    prompts: list[str] = []

    def requester(prompt: str) -> str:
        prompts.append(prompt)
        return _ai_requester(prompt)

    bundle = analyze_script(_AI_SCRIPT, title="无光的灯塔", request=requester, scenario_id="9105")

    # 不再有「从正文提取触发器」的请求；触发器的唯一来源是素材。
    assert not any("交付给玩家的线索" in prompt for prompt in prompts)
    assert bundle["triggers"] == []
    assert bundle["triggers_failed"] is False

    result = normalize_bundle(bundle, default_scenario_id="9105", strict_triggers=False)
    assert result.ok, result.errors
    assert result.data["triggers"] == []
    report = _report(result.data["scenario"], result.data["narrative"])
    assert report["triggers"] == 0
    assert report["warnings"] == []
    assert any("正常" in note for note in report["notes"])
