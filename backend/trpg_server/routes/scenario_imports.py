from __future__ import annotations
import json
import logging
import time
from pathlib import Path
from flask import Blueprint, Response, current_app, request, session
from trpg_server.logging_config import log_access_denied, log_user_action, user_action_text
from trpg_server.responses import error_response, success_response
from trpg_server.ruleset import RulesetSelectionError, builtin_registry
from trpg_server.preset_characters import PRESET_CHARACTERS_KEY
from trpg_server.scenario_import_jobs import AWAITING_MAIN_STATUS, public_job_payload, submit_import_job
from trpg_server.scenario_documents import validate_scenario_upload, ScenarioDocumentError
from trpg_server.scenario_bundle import BundleError, build_narrative, normalize_bundle, scenario_from_result
from trpg_server.scenario_import_publish import publish_import_job
from trpg_server.scenario_package import (
    RULESET_MISMATCH_CODE,
    PackageError,
    RulesetMismatchError,
    is_scenario_package,
    next_available_script_id,
    parse_scenario_package,
    prepare_package_scenario,
    resolve_import_ruleset,
    scenario_ruleset_id,
    stage_package_assets,
)
from trpg_server.scenario_store import (
    delete_scenario_record,
    find_scenario_descriptor_by_id,
    load_scenario_record,
    scenario_descriptor_paths,
)
from trpg_server.scenario_supplements import (
    ROLE_KP,
    ROLE_PLAYER,
    SupplementError,
    collect_supplement_uploads,
    stage_supplement_sources,
)
from trpg_server.settings import SCENARIOS_DIR
from trpg_server.agents.knowledge_base import (
    KnowledgeBaseService,
    build_knowledge_chunks,
    list_knowledge_sections,
    load_knowledge_index,
    update_knowledge_section,
)

bp = Blueprint("scenario_imports", __name__)
logger = logging.getLogger(__name__)

# 可以「直接删掉」的任务状态：都停在还没提交流水线的位置（素材包解压完等用户选主
# 文档 / 解压或校验失败），删目录不会牵连正在跑的线程。
DELETABLE_JOB_STATUSES = frozenset({AWAITING_MAIN_STATUS, "failed"})

def _store(): return current_app.extensions["scenario_import_store"]
def _job(job_id):
    job = _store().get(job_id)
    if not job or str(job.get("owner_id")) != str(session.get("user_id")): return None
    return job
def _login():
    if not session.get("user_id"): return error_response("Authentication required", 401, "Authentication required")
    return None

def _scenarios_root() -> Path:
    return Path(current_app.config.get("SCENARIOS_DIR", SCENARIOS_DIR))

def _script_descriptor(script_id):
    """按剧本 ID 定位描述符与记录，供知识块读写复用。"""
    root = _scenarios_root()
    for path in scenario_descriptor_paths(root):
        try:
            record = load_scenario_record(path, root)
        except Exception:
            continue
        if str(record.get("id")) == str(script_id):
            return path, record
    return None, None

def _can_edit_script(record) -> bool:
    role = str(session.get("role") or "").upper()
    return role in {"ADMIN", "OWNER"} or str(record.get("owner_id")) == str(session.get("user_id"))

def _script_chunks(descriptor, record):
    """优先读取已落盘的知识索引；缺失（尚未发布向量索引）时按剧本模块即时构建。"""
    version = record.get("scenario_version") or "1.0.0"
    chunks = load_knowledge_index(descriptor, version)
    return version, chunks or build_knowledge_chunks(record)


@bp.get("/api/scenario-import/rulesets")
def list_scenario_import_rulesets():
    """剧本包导入可选的规则集（轻量版，只给 id / 显示名 / 是否可用）。

    角色卡导入另有一套「规则集 + 格式」的声明接口（``/api/character-import/formats``）；
    剧本包本身只关心规则集归属，多一个格式维度只会让弹窗白填两列。
    """
    if (e := _login()): return e
    registry = builtin_registry()
    items = []
    for ruleset_id in registry.ids():
        plugin = registry.get(ruleset_id)
        items.append(
            {
                "id": ruleset_id,
                "label": str(getattr(plugin, "display_name", "") or ruleset_id),
                "available": plugin is not None,
            }
        )
    return success_response(items, "Scenario import rulesets loaded")


def _requested_ruleset() -> tuple[str, Response | None]:
    """本次导入选择的规则集 id；空串表示「不指定」。

    表单（multipart 上传）与 JSON body 都接受 ``ruleset``（也兼容 ``ruleset_id``）。
    选择了未注册 / 不可用的规则集直接 400，原因原样返回——不在导入过程中静默换成默认。
    """
    raw = ""
    # 只在真是表单请求时读 form：JSON 请求体要留给后面的 get_json，不必冒险读两次。
    if request.mimetype in {"multipart/form-data", "application/x-www-form-urlencoded"}:
        raw = str(request.form.get("ruleset") or request.form.get("ruleset_id") or "").strip()
    if not raw:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict):
            raw = str(payload.get("ruleset") or payload.get("ruleset_id") or "").strip()
    if not raw:
        return "", None
    try:
        builtin_registry().assert_selectable(raw)
    except RulesetSelectionError as exc:
        return "", error_response(
            exc.message or f"规则集不可用：{raw}",
            400,
            exc.reason_code or "ruleset_unavailable",
        )
    return raw.lower(), None


def _resolve_package_ruleset(packaged: str, selected: str):
    """包内声明 / 用户所选 / 站点默认三者的裁决；失败时返回 ``(None, 错误响应)``。"""
    try:
        return resolve_import_ruleset(packaged, selected), None
    except RulesetMismatchError as exc:
        return None, error_response(str(exc), 400, RULESET_MISMATCH_CODE)
    except RuntimeError as exc:  # 没有任何可用规则集插件：部署问题，给可读 400
        return None, error_response(str(exc), 400, "ruleset_unavailable")

@bp.post("/api/scripts/import")
def create_import():
    if (e := _login()): return e
    # 每个玩家同时只允许一个导入任务：AI/向量化都在后台线程里跑，并发多个大剧本
    # 既会互相抢平台额度，也会让「后台队列」状态变得难以预测。
    active = _store().active_for_owner(str(session["user_id"]))
    if active:
        return error_response(
            "已有剧本正在后台导入，请等待完成或取消后再开始新的导入",
            409,
            "Import already running",
            jobId=active.get("id"),
            scriptId=active.get("script_id"),
            sourceFilename=active.get("source_filename"),
        )
    uploaded = request.files.get("file")
    if not uploaded: return error_response("Please provide a file", 400, "No file")
    raw = uploaded.read()
    try: validate_scenario_upload(uploaded.filename or "script.txt", len(raw), current_app.config["SCENARIO_IMPORT_MAX_BYTES"])
    except ScenarioDocumentError as exc: return error_response(str(exc), 400, "Invalid script")
    filename = Path(uploaded.filename or "script.txt").name
    # 补充材料（可选）：主剧本之外的笔记/时间线/地图照片/玩家 handout。
    # 全部可选：字段缺席时行为与引入本功能之前一字不差。
    try:
        supplements = collect_supplement_uploads(
            request.files.getlist("supplements"),
            request.form.getlist("supplement_roles"),
        )
    except SupplementError as exc:
        return error_response(str(exc), 400, "Invalid supplement")
    mode = (request.form.get("mode") or "direct").strip().lower()
    if mode not in {"direct", "ai"}:
        mode = "direct"
    # 图片识图开关：默认 on（把线索图/地图交给视觉模型写一段概述），只有前端明确传
    # off 时才关掉；只影响本次导入，不写任何全局配置。未知取值按默认 on 处理。
    vision = (request.form.get("vision") or "on").strip().lower()
    if vision not in {"on", "off"}:
        vision = "on"
    metadata = {k: request.form.get(k, "") for k in ("title", "author", "description", "public", "creator", "playerCount")}
    metadata["mode"] = mode
    metadata["autoPublish"] = request.form.get("autoPublish", "")
    metadata["vision"] = vision
    # 规则集：前端导入对话框里选的那一套。缺省即沿用站点默认规则集，
    # 所以老调用方（不传这个字段）的行为完全不变。
    ruleset_id = (request.form.get("ruleset") or "").strip()
    if ruleset_id:
        metadata["ruleset"] = ruleset_id
    job = _store().create(owner_id=str(session["user_id"]), filename=filename, metadata=metadata)
    job_dir = Path(_store().root) / job["id"]
    source = job_dir / "source" / filename; source.parent.mkdir(parents=True, exist_ok=True); source.write_bytes(raw)
    if supplements:
        # 落盘清单同时进 job metadata（预览/重试要能重建补充材料）与 stage_meta（前端提示）。
        entries = stage_supplement_sources(job_dir, supplements)
        metadata["supplements"] = entries
        _store().update(
            job["id"],
            metadata=metadata,
            stage_meta={
                **dict((_store().get(job["id"]) or {}).get("stage_meta") or {}),
                "supplements": len(entries),
                "kp_supplements": sum(1 for item in entries if item.get("role") == ROLE_KP),
                "player_supplements": sum(1 for item in entries if item.get("role") == ROLE_PLAYER),
            },
        )
    submit_import_job(current_app._get_current_object(), job["id"])
    return success_response({"jobId": job["id"], "scriptId": job["script_id"]}, "Import started", 202)

@bp.get("/api/scripts/import/jobs")
def list_imports():
    """当前用户的导入任务列表（含一次都没打开过的后台任务）。

    列表每 4 秒被前端轮询一次，因此不带 ``preview``：审核时再按需拉取完整任务。
    """
    if (e := _login()): return e
    jobs = []
    for job in _store().list_by_owner(str(session["user_id"])):
        payload = public_job_payload(job)
        payload.pop("preview", None)
        jobs.append(payload)
    return success_response(jobs)

def _import_scenario_package(raw: bytes, filename: str, selected_ruleset: str = ""):
    """导入 ``.veil-scenario.zip`` 剧本包：还原剧本/图谱/资产，不调用 AI。

    与普通导入一样落成一个「已完成」的导入任务，再由现有的发布接口落盘；
    这样前端不需要为剧本包单独实现一条发布链路。

    ``selected_ruleset`` 是前端先选好的规则集：包内声明的规则集与它冲突时直接
    400（不静默覆盖），包内没声明时用它写入，两边都没有才落到站点默认规则集。

    包内 ``scenario.preset_characters[]``（预设角色卡）原样还原：它们进剧本记录的
    独立字段，由房间开房时深拷贝成本房间副本，**不进**模块 / 知识块 / 触发器。
    """
    try:
        package = parse_scenario_package(raw)
    except PackageError as exc:
        return error_response(str(exc), 400, "Invalid scenario package")
    decision, ruleset_error = _resolve_package_ruleset(
        scenario_ruleset_id(package.scenario),
        selected_ruleset,
    )
    if ruleset_error is not None:
        return ruleset_error
    root = _scenarios_root()
    script_id = next_available_script_id(root, int(time.time() * 1000))
    scenario, narrative = prepare_package_scenario(
        package,
        script_id=script_id,
        username=str(session.get("username") or ""),
        owner_id=session.get("user_id"),
        ruleset_id=decision.ruleset_id,
    )
    # 剧本包分支以前不生成导入报告，用户看不到「这次导入了什么」；这里与其它导入
    # 通道共用同一份报告，并把规则集的来源写进去（含落到默认规则集时的说明）。
    from trpg_server.scenario_triggers import build_import_report

    import_report = build_import_report(scenario, narrative=narrative)
    if decision.note:
        import_report["notes"] = [*import_report["notes"], decision.note]
    import_report["ruleset"] = decision.to_dict()
    # 包内自带的预设角色卡单独计数：它们只进 ``scenario.preset_characters``（房间开局
    # 的取值来源），不进模块 / 知识块 / 触发器，所以报告的其它计数不会包含它们。
    preset_cards = [card for card in scenario.get(PRESET_CHARACTERS_KEY) or [] if isinstance(card, dict)]
    import_report["preset_characters"] = len(preset_cards)
    raw_presets = package.scenario.get(PRESET_CHARACTERS_KEY)
    dropped_presets = (len(raw_presets) if isinstance(raw_presets, list) else 0) - len(preset_cards)
    if dropped_presets > 0:
        # 归一化会丢掉没有 name 的卡（选卡列表按 name 显示，无名卡永远选不到）。丢掉可以，
        # 静默不行：报告里点名，用户才知道包里那几张人物卡没进来。
        import_report["warnings"] = [
            *import_report["warnings"],
            f"有 {dropped_presets} 张预设角色卡缺少 name，已丢弃；"
            "请回到素材里补上卡名（或重新解析人物卡）后再打包",
        ]
    unparsed_presets = [card for card in preset_cards if card.get("unparsed")]
    if unparsed_presets:
        # 只有名字、没有卡面的卡（打包环境没有 xlsx 解析器时 Skill 会这样交付）能用但
        # 不好用：明确列出来，让用户去站内补，而不是把这批卡当成「已导入」。
        names = "、".join(str(card.get("name") or "") for card in unparsed_presets[:5])
        import_report["warnings"] = [
            *import_report["warnings"],
            f"有 {len(unparsed_presets)} 张预设角色卡只有文件名（{names}），没有卡面数据；"
            "请在站内「角色卡 → 导入」里补上这些卡",
        ]
    scenario["import_report"] = import_report
    store = _store()
    metadata = {
        "title": str(scenario.get("title") or Path(filename).stem),
        "author": str(scenario.get("author") or ""),
        "creator": str(session.get("username") or ""),
        "playerCount": str(scenario.get("playerCount") or 1),
        "description": str(scenario.get("notes") or scenario.get("description") or ""),
        "mode": "package",
        "ruleset_id": decision.ruleset_id,
    }
    job = store.create(owner_id=str(session["user_id"]), filename=filename, metadata=metadata)
    store.update(
        job["id"],
        script_id=script_id,
        status="done",
        current_stage="done",
        progress=100,
        stage_progress=100,
        import_report=import_report,
        stage_meta={
            "mode": "package",
            "package_version": package.manifest.get("version"),
            "asset_count": len(package.assets),
            "preset_characters": len(preset_cards),
            "ruleset_id": decision.ruleset_id,
            "ruleset_source": decision.source,
        },
    )
    # 预览就是发布时的输入；预设角色卡在 prepare_package_scenario 里已经过了与
    # ``save_scenario_record → normalize_scenario_payload`` 同一套归一化，所以发布时
    # 再归一化一次不会改 id，也不会掉卡。
    store.save_intermediate(job["id"], "preview", scenario)
    if narrative is not None:
        store.save_intermediate(job["id"], "narrative", narrative)
    stage_package_assets(store, job["id"], package.assets)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "导入了剧本包 zip"),
        用户ID=session.get("user_id"),
        剧本ID=script_id,
        资产数=len(package.assets),
        预设角色卡=len(preset_cards),
        规则集=decision.ruleset_id,
    )
    return success_response(
        {"jobId": job["id"], "scriptId": script_id, "preview": scenario},
        "Scenario package imported",
        201,
    )


def _bundle_asset_references(bundle: dict) -> int:
    """数一遍这份纯 JSON 剧本包里有几处 `asset` 引用。

    `.veil-scenario.json` 只能带路径、带不了文件本身；如果它引用了素材却没有随包的
    zip，触发器附件会在发布时丢失。数出来是为了在导入时明确提醒改用 zip。
    """
    def _count(value):
        if isinstance(value, dict):
            return (1 if value.get("asset") else 0) + sum(_count(item) for item in value.values())
        if isinstance(value, list):
            return sum(_count(item) for item in value)
        return 0

    total = 0
    for module in bundle.get("modules") or []:
        total += _count(module)
    total += _count(bundle.get("triggers") or [])
    return total


@bp.post("/api/scripts/import/bundle")
def import_bundle():
    """导入 Skill / 外部 AI 生成的剧本包。

    支持两种上传物：

    - ``.veil-scenario.zip`` 剧本包（含 manifest/scenario/narrative/assets）：
      走「包导入」分支，不经过 AI，只做校验、id 分配与资产还原；
    - ``.veil-scenario.json`` 剧本包 JSON：不重新调用 AI，只做校验与修复。

    可选字段 ``ruleset``（规则集 id，缺省表示不指定）：包内 ``scenario.ruleset_id``
    与它冲突时返回 400 并说明双方；包内缺失时用它写入；两边都没有才用站点默认
    规则集，并在导入报告里留一条 note。
    """
    if (e := _login()): return e
    selected_ruleset, ruleset_error = _requested_ruleset()
    if ruleset_error is not None: return ruleset_error
    uploaded = request.files.get("file")
    payload = request.get_json(silent=True)
    if uploaded:
        raw = uploaded.read()
        if len(raw) > int(current_app.config["SCENARIO_IMPORT_MAX_BYTES"]):
            return error_response("剧本包过大", 413, "Bundle too large")
        filename = Path(uploaded.filename or "scenario.veil-scenario.zip").name
        # 剧本包 zip 走独立分支：包内已有完整剧本与图谱，再喂给 AI 分析纯属白烧 token。
        # 以 PK 魔数判断（而不是只看扩展名）：不是剧本包的 zip 也要给出「缺 manifest」
        # 这类可读错误，而不是含糊的 JSON 解析失败。
        if is_scenario_package(raw) or raw.startswith(b"PK"):
            return _import_scenario_package(raw, filename, selected_ruleset)
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return error_response("剧本包不是合法 JSON 或剧本包 zip", 400, "Invalid bundle")
    if not isinstance(payload, dict):
        return error_response("请提供剧本包 JSON", 400, "Missing bundle")
    bundle = payload.get("bundle") if isinstance(payload.get("bundle"), dict) else payload
    filename = Path(getattr(uploaded, "filename", "") or "scenario-bundle.json").name
    title = str((bundle.get("scenario") or {}).get("title") or "").strip() if isinstance(bundle.get("scenario"), dict) else ""
    result = normalize_bundle(
        bundle,
        fallback_title=Path(filename).stem,
        default_scenario_id="",
        default_version="1.0.0",
    )
    narrative, repair, validation = build_narrative(result) if result.ok else (None, None, None)
    if result.errors:
        return error_response(
            "剧本包校验失败",
            400,
            "；".join(str(item.get("message")) for item in result.errors[:5]),
        )
    if narrative is None or not narrative.nodes:
        return error_response("剧本包没有任何图谱节点", 400, "Empty nodes")
    # 归一化会重建 scenario 字段，包里的 ruleset_id 在 result.data 里已经没了，
    # 必须从原始 bundle 读，才能和包内声明的规则集做一致性校验。
    bundle_scenario = bundle.get("scenario") if isinstance(bundle.get("scenario"), dict) else {}
    decision, ruleset_error = _resolve_package_ruleset(scenario_ruleset_id(bundle_scenario), selected_ruleset)
    if ruleset_error is not None:
        return ruleset_error
    metadata = {
        "title": title or result.data["scenario"].get("title") or Path(filename).stem,
        "author": str(result.data["scenario"].get("author") or ""),
        "creator": session.get("username", ""),
        "playerCount": str(result.data["scenario"].get("playerCount") or 1),
        "description": str(result.data["scenario"].get("notes") or ""),
        "mode": "bundle",
        "ruleset_id": decision.ruleset_id,
    }
    job = _store().create(owner_id=str(session["user_id"]), filename=filename, metadata=metadata)
    scenario = scenario_from_result(result)
    scenario["id"] = job["script_id"]
    scenario["scenario_version"] = "1.0.0"
    scenario["import_mode"] = "ai"
    # 与包导入同一条规则：包内声明 > 用户所选 > 站点默认。归一化会把 ruleset_id
    # 从 scenario 里丢掉，所以最终值在这里显式写回。
    scenario.pop("rulesetId", None)
    scenario["ruleset_id"] = decision.ruleset_id
    scenario["import_exclusions"] = result.data.get("exclusions") or []
    scenario["conversion"] = {
        "version": 5,
        "source_preserved": True,
        "document_import": True,
        "bundle_import": True,
        "warnings": [
            *result.warnings,
            *(
                [f"这份 JSON 剧本包引用了 {_bundle_asset_references(bundle)} 处素材文件，"
                 "但 JSON 带不了文件本身，触发器附件会在发布时缺失；请改用 .veil-scenario.zip 交付。"]
                if _bundle_asset_references(bundle)
                else []
            ),
        ],
        "repair": repair.to_dict() if repair else {},
        "stages": ["bundle", "triggers", "normalize", "graph", "embed"],
    }
    scenario["narrative_summary"] = {
        "nodes": len(narrative.nodes),
        "edges": len(narrative.edges),
        "locations": len(narrative.location_nodes),
        "endings": len(narrative.ending_nodes),
        "repair_count": len(repair.applied) if repair else 0,
        "error_count": validation.to_dict().get("error_count", 0) if validation else 0,
        "warning_count": validation.to_dict().get("warning_count", 0) if validation else 0,
    }
    narrative.scenario_id = str(job["script_id"])
    narrative.meta = {
        **dict(narrative.meta or {}),
        "generator": "bundle_import",
        "bundle_format": result.data.get("format"),
        "exclusions": result.data.get("exclusions") or [],
    }
    # 与 AI 全链路导入共用同一份「这次导入产出了什么」清单：剧本包带 triggers 时
    # 逐条计数，不带时 triggers 为 0 并带一条 warning。
    from trpg_server.scenario_triggers import build_import_report

    import_report = build_import_report(
        scenario,
        narrative=narrative.to_dict(),
        triggers_failed=bool(result.data.get("triggers_failed")),
        warnings=result.warnings,
    )
    if decision.note:
        import_report["notes"] = [*import_report["notes"], decision.note]
    import_report["ruleset"] = decision.to_dict()
    scenario["import_report"] = import_report
    _store().save_intermediate(job["id"], "bundle", result.payload())
    _store().save_intermediate(job["id"], "narrative", narrative.to_dict())
    _store().save_intermediate(job["id"], "preview", scenario)
    _store().update(
        job["id"],
        status="done",
        current_stage="done",
        progress=100,
        stage_progress=100,
        preview=scenario,
        import_report=import_report,
        stage_meta={"mode": "bundle", "ruleset_id": decision.ruleset_id, "ruleset_source": decision.source},
    )
    log_user_action(
        logger,
        user_action_text(session.get("username"), "导入了剧本包"),
        用户ID=session.get("user_id"),
        剧本ID=job["script_id"],
        规则集=decision.ruleset_id,
    )
    return success_response({"jobId": job["id"], "scriptId": job["script_id"], "preview": scenario}, "Bundle imported", 201)


@bp.get("/api/scripts/import/<job_id>")
def get_import(job_id):
    if (e := _login()): return e
    job = _job(job_id)
    return success_response(public_job_payload(job)) if job else error_response("Import job not found", 404, "Not found")

@bp.get("/api/scripts/import/<job_id>/stream")
def stream_import(job_id):
    if (e := _login()): return e
    if not _job(job_id): return error_response("Import job not found", 404, "Not found")
    def events():
        last = None
        while True:
            job = _job(job_id)
            if not job: break
            marker = job.get("updated_at")
            if marker != last:
                last = marker; yield f"event: progress\ndata: {json.dumps(public_job_payload(job), ensure_ascii=False)}\n\n"
            if job.get("status") in {"done", "failed", "cancelled", "published"}: break
            time.sleep(1)
    return Response(events(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@bp.post("/api/scripts/import/<job_id>/cancel")
def cancel_import(job_id):
    if (e := _login()): return e
    if not _job(job_id): return error_response("Import job not found", 404, "Not found")
    return success_response(public_job_payload(_store().request_cancel(job_id)), "Cancellation requested")

def _discard_import_job(job):
    """删除一次导入留下的全部痕迹：任务目录、已写入的向量与知识索引、半成品剧本。

    「放弃失败的任务」与「删掉还没开始的任务」共用这一份清理：直接导入会在向量化
    阶段边算边写，单纯删任务目录会把向量条目留在全局向量库里。
    """
    job_id = str(job.get("id"))
    script_id = job.get("script_id")
    root = _scenarios_root()
    deleted_vectors = 0
    try:
        from trpg_server.scenario_admin import remove_knowledge
        removed = remove_knowledge(root, script_id, current_app.extensions.get("vector_store"))
        deleted_vectors = int(removed.get("deleted_vectors", 0))
    except Exception:  # noqa: BLE001 - 清理失败不应阻止任务目录删除
        logger.exception("scenario_import.abandon_knowledge_failed job=%s", job_id)
    # 正常流程只有发布时才写剧本记录；这里兜底清理「发布中途失败」留下的半成品。
    descriptor = find_scenario_descriptor_by_id(root, script_id)
    if descriptor is not None:
        try:
            delete_scenario_record(descriptor)
        except Exception:  # noqa: BLE001
            logger.exception("scenario_import.abandon_record_failed job=%s", job_id)
    _store().discard(job_id)
    return {"jobId": job_id, "scriptId": script_id, "deletedVectors": deleted_vectors}


@bp.delete("/api/scripts/import/<job_id>")
def abandon_import(job_id):
    """放弃一次失败/已取消的导入：删除任务目录、已写入的向量与知识索引、半成品剧本。

    直接导入会在向量化阶段边算边写，失败后向量条目会留在全局向量库中；单纯删除
    任务文件不足以清理，必须按 scenario_id 显式删除。
    """
    if (e := _login()): return e
    job = _job(job_id)
    if not job: return error_response("Import job not found", 404, "Not found")
    if job.get("status") not in {"failed", "cancelled"}:
        return error_response("只能放弃失败或已取消的导入；进行中的任务请先取消", 409, "Import still running")
    payload = _discard_import_job(job)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "放弃了一次剧本导入"),
        用户ID=session.get("user_id"),
        剧本ID=payload["scriptId"],
        清理向量=payload["deletedVectors"],
    )
    return success_response(payload, "Import abandoned")


@bp.delete("/api/scripts/import/jobs/<job_id>")
def delete_import_job(job_id):
    """删除一条**还没正式开始**的导入任务（``needs_main`` / ``failed``）。

    素材包里等着选主文档的任务（``needs_main``）不占后台线程、也不会推进：用户改主意
    后任务卡片上那条 0% 的「请选择主剧本文档」必须能删掉，否则它会一直挂着、点开也
    只是重新问一遍。进行中的任务（pending / 各阶段）必须先取消——它们正在写，直接删
    目录会让流水线读不到检查点。
    """
    if (e := _login()): return e
    job = _store().get(job_id)
    if not job: return error_response("Import job not found", 404, "Not found")
    if str(job.get("owner_id")) != str(session.get("user_id")):
        log_access_denied(
            logger,
            user_action_text(session.get("username"), "删除剧本导入任务被拒绝"),
            用户ID=session.get("user_id"),
            任务ID=job_id,
        )
        return error_response("只能删除自己的导入任务", 403, "Forbidden")
    if job.get("status") not in DELETABLE_JOB_STATUSES:
        return error_response(
            "这个导入任务正在进行，不能直接删除；请先取消，或等它结束",
            409,
            "Import still running",
            jobId=job_id,
            jobStatus=job.get("status"),
        )
    payload = _discard_import_job(job)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "删除了一条未开始的剧本导入任务"),
        用户ID=session.get("user_id"),
        剧本ID=payload["scriptId"],
        任务状态=job.get("status"),
    )
    return success_response(payload, "Import job deleted")

@bp.post("/api/scripts/import/<job_id>/retry")
def retry_import(job_id):
    if (e := _login()): return e
    job = _job(job_id)
    if not job: return error_response("Import job not found", 404, "Not found")
    active = _store().active_for_owner(str(session["user_id"]))
    if active and str(active.get("id")) != str(job_id):
        return error_response("已有剧本正在后台导入，请等待完成或取消后再重试", 409, "Import already running", jobId=active.get("id"))
    stage = (request.get_json(silent=True) or {}).get("stage") or job.get("failed_stage") or "parsing"
    # 允许同一用户重试：守卫只拦「新建导入」，重试会复用已完成检查点继续跑。
    _store().update(
        job_id,
        status="pending",
        retry_count=int(job.get("retry_count", 0)) + 1,
        error=None,
        cancel_requested=False,
    )
    submit_import_job(current_app._get_current_object(), job_id, start_stage=stage)
    return success_response(public_job_payload(_store().get(job_id)), "Retry started")

@bp.put("/api/scripts/import/<job_id>/preview")
def save_preview(job_id):
    if (e := _login()): return e
    if not _job(job_id): return error_response("Import job not found", 404, "Not found")
    payload = request.get_json(silent=True) or {}; _store().save_intermediate(job_id, "preview", payload); _store().update(job_id, preview=payload)
    return success_response(payload, "Preview saved")

@bp.post("/api/scripts/<int:script_id>/publish")
def publish_import(script_id):
    if (e := _login()): return e
    payload = request.get_json(silent=True) or {}; job = _job(str(payload.get("jobId", "")))
    if not job or int(job.get("script_id", 0)) != script_id: return error_response("Import job not found", 404, "Not found")
    stored = publish_import_job(
        _store(),
        current_app.config,
        job,
        root=_scenarios_root(),
        username=session.get("username", ""),
        user_id=session.get("user_id"),
    )
    return success_response(stored, "Published", 201)

@bp.get("/api/scripts/<int:script_id>/versions")
def versions(script_id):
    root = _scenarios_root()
    descriptor = next((p for p in scenario_descriptor_paths(root) if str(load_scenario_record(p, root).get("id")) == str(script_id)), None)
    if not descriptor: return error_response("Scenario not found", 404, "Not found")
    values = []
    for p in sorted((descriptor.parent / "versions").glob("*.json")):
        data = load_scenario_record(p, root); values.append({"version": p.stem, "created_at": data.get("updatedAt") or data.get("createdAt"), "card_count": len(data.get("modules", []))})
    return success_response(values)

@bp.post("/api/scripts/<int:script_id>/search")
def script_search(script_id):
    if (e := _login()): return e
    data = request.get_json(silent=True) or {}; return success_response(KnowledgeBaseService(rooms_dir=current_app.config.get("ROOMS_DIR"), scenarios_dir=_scenarios_root(), vector_store=current_app.extensions.get("vector_store"), embedding_provider=current_app.extensions.get("embedding_provider")).search(str(data.get("roomId", "")), str(data.get("query", "")), top_k=data.get("topK", 5)))

@bp.get("/api/scripts/<int:script_id>/knowledge")
def list_knowledge(script_id):
    """列出剧本各章节的世界书字段（触发词/常驻/分层等），供管理端编辑。"""
    if (e := _login()): return e
    descriptor, record = _script_descriptor(script_id)
    if not descriptor: return error_response("Scenario not found", 404, "Not found")
    if not _can_edit_script(record):
        log_access_denied(logger, user_action_text(session.get("username"), "访问剧本知识块被拒绝"), 用户ID=session.get("user_id"), 剧本ID=script_id)
        return error_response("Permission denied", 403, "Forbidden")
    _version, chunks = _script_chunks(descriptor, record)
    return success_response(list_knowledge_sections(chunks))

@bp.put("/api/scripts/<int:script_id>/knowledge")
def update_knowledge(script_id):
    """按章节更新世界书字段并落盘到知识索引（不影响已生成的向量，仅改写元数据）。"""
    if (e := _login()): return e
    descriptor, record = _script_descriptor(script_id)
    if not descriptor: return error_response("Scenario not found", 404, "Not found")
    if not _can_edit_script(record):
        log_access_denied(logger, user_action_text(session.get("username"), "修改剧本知识块被拒绝"), 用户ID=session.get("user_id"), 剧本ID=script_id)
        return error_response("Permission denied", 403, "Forbidden")
    payload = request.get_json(silent=True) or {}
    section_key = str(payload.get("sectionKey") or "").strip()
    values = payload.get("fields")
    if not section_key or not isinstance(values, dict):
        return error_response("sectionKey and fields are required", 400, "Invalid payload")
    version, chunks = _script_chunks(descriptor, record)
    if not chunks: return error_response("Knowledge base is empty", 404, "Not found")
    chunks, count = update_knowledge_section(chunks, section_key, values)
    if not count: return error_response("Knowledge section not found", 404, "Not found")
    write_knowledge_index(descriptor, version, chunks)
    log_user_action(logger, user_action_text(session.get("username"), "更新了剧本世界书字段"), 用户ID=session.get("user_id"), 剧本ID=script_id, 章节=section_key)
    return success_response(list_knowledge_sections(chunks), "Knowledge updated")
