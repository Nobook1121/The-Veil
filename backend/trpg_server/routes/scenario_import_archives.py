"""「导入素材包」：压缩包（zip/7z）→ 主剧本文档 + 补充材料 → 既有导入流水线。

用户拿到手的一手模组往往是压缩包（主剧本 PDF + 附件图片 + 预设人物卡 Excel），而
「导入剧本文档」只收单份文档。这条入口把包解开、让用户确认哪份是主剧本、把其余文件
按扩展名归成补充材料，然后交给
:class:`trpg_server.scenario_import_pipeline.ScenarioImportPipeline`，**不另造**一条
导入 / 审核 / 发布链路。

与 ``POST /api/scripts/import`` 的差别只有「素材从哪来」：

- 解压复用 :mod:`trpg_server.scenario_archive`：绝对路径、``..``、符号链接、数量与
  体积上限都在那里拦；
- 主文档字节直接落进任务的 ``source/``，之后的解析、切块、向量化、建图、发布完全一致；
- 其余文件走既有的 ``stage_supplement_sources`` 落盘，清单写进 job metadata 的
  ``supplements``，由 ``prepare_supplements`` 在流水线里解析（图片 OCR/识图、xlsx 人物卡）。

**多候选不瞎猜**：包里有多份 PDF/DOCX 时，第一次调用只解压并回传候选（``needsMain``），
前端让用户选完，带上 ``main`` 与 ``job`` 再调一次——同一个 job、同一份已解压的文件。
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from flask import Blueprint, current_app, request, session

from trpg_server.logging_config import log_user_action, user_action_text
from trpg_server.responses import error_response, success_response
from trpg_server.ruleset import RulesetSelectionError, builtin_registry
from trpg_server.security import safe_join
from trpg_server.scenario_archive import (
    ArchiveError,
    SEVEN_ZIP_UNAVAILABLE,
    extract_archive,
    is_archive,
    is_junk_path,
    list_extracted,
    main_document_payload,
    seven_zip_backend,
)
from trpg_server.scenario_documents import ScenarioDocumentError, validate_scenario_upload
from trpg_server.scenario_import_jobs import submit_import_job
from trpg_server.scenario_supplements import (
    CHARACTER_CARD_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    IMAGE_EXTENSIONS,
    ROLE_KP,
    ROLE_PLAYER,
    TEXT_EXTENSIONS,
    SupplementUpload,
    infer_supplement_role,
    parse_supplement_roles,
    stage_supplement_sources,
)

bp = Blueprint("scenario_import_archives", __name__)
logger = logging.getLogger(__name__)

# 「已解压、等用户选主文档」的任务状态（与 scenario_import_jobs.AWAITING_INPUT 同名）。
AWAITING_MAIN_STATUS = "needs_main"
# 与普通导入共用的基础信息字段；续传时只覆盖非空值，避免第二次请求把用户填过的清空。
_METADATA_FIELDS = ("title", "author", "description", "public", "creator", "playerCount")
# 表单里表示「本次导入不启用识图」的取值（与 scenario_import_pipeline.vision_enabled 同口径）。
_VISION_OFF_VALUES = frozenset({"off", "false", "no", "none", "0", "disabled"})


def _store():
    return current_app.extensions["scenario_import_store"]


def _job(job_id: str):
    job = _store().get(job_id)
    if not job or str(job.get("owner_id")) != str(session.get("user_id")):
        return None
    return job


def _login():
    if not session.get("user_id"):
        return error_response("Authentication required", 401, "Authentication required")
    return None


# ---------------------------------------------------------------------------
# 表单解析（纯函数，便于单测）
# ---------------------------------------------------------------------------


def _merge_metadata(existing: Mapping[str, Any] | None, form: Mapping[str, Any]) -> dict[str, Any]:
    """把表单值并进任务 metadata：空值不覆盖已有值，模式/识图开关始终以本次请求为准。"""
    merged: dict[str, Any] = dict(existing or {})
    for key in _METADATA_FIELDS:
        if key not in form:
            continue
        value = str(form.get(key) or "").strip()
        if value:
            merged[key] = value
        elif key not in merged:
            merged[key] = ""
    mode = str(form.get("mode") or merged.get("mode") or "direct").strip().lower()
    merged["mode"] = mode if mode in {"direct", "ai"} else "direct"
    vision = str(form.get("vision") or merged.get("vision") or "on").strip().lower()
    merged["vision"] = "off" if vision in _VISION_OFF_VALUES else "on"
    merged["autoPublish"] = str(form.get("autoPublish", merged.get("autoPublish") or ""))
    merged["archive"] = True
    return merged


def _form_paths(values: Sequence[str] | None) -> list[str]:
    """把 ``supplements`` 字段摊平成包内相对路径列表。

    支持两种写法：JSON 数组（前端用，能可靠表达顺序）与重复表单字段。空数组是
    「显式说了不要补充材料」，字段缺席才是「默认全要」——两者必须区分开。
    """
    items: list[str] = []
    for raw in values or ():
        text = str(raw or "").strip()
        if not text:
            continue
        if text.startswith("["):
            try:
                parsed: Any = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                items.extend(str(item).strip() for item in parsed if str(item).strip())
                continue
        items.append(text)
    return items


def archive_entry_kind(path: str) -> str:
    """包内文件的归类标签：``image`` / ``character_card`` / ``text`` / ``document`` / ``other``。

    「其它」（视频等）仍然会作为补充材料上传，只是会在导入报告里变成一条 warning。
    """
    suffix = Path(str(path or "")).suffix.casefold()
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in CHARACTER_CARD_EXTENSIONS:
        return "character_card"
    if suffix in TEXT_EXTENSIONS:
        return "text"
    if suffix in DOCUMENT_EXTENSIONS:
        return "document"
    return "other"


def _archive_sizes(root: Path, paths: Iterable[str]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for rel in paths:
        try:
            sizes[rel] = (root / rel).stat().st_size
        except OSError:
            sizes[rel] = 0
    return sizes


def _file_payload(
    paths: Sequence[str],
    *,
    sizes: Mapping[str, int],
    exclude: str = "",
) -> list[dict[str, Any]]:
    """给前端的包内文件清单：路径、文件名、体积、归类、默认角色。"""
    payload: list[dict[str, Any]] = []
    for rel in paths:
        if rel == exclude or is_junk_path(rel):
            continue
        name = Path(rel).name
        payload.append(
            {
                "path": rel,
                "name": name,
                "size": int(sizes.get(rel) or 0),
                "kind": archive_entry_kind(rel),
                "role": infer_supplement_role(name),
            }
        )
    return payload


def _bail(store, job: Mapping[str, Any], created: bool, message: str, status: int = 400, error: str | None = None):
    """解压/校验阶段就失败时的统一出口：本次新建的任务连目录一起丢掉，不留半成品。

    留着它有两个坏处：任务目录（可能几百 MB 的解压结果）没人清理，而且它会被
    ``active_for_owner`` 当成「正在导入」，把该用户后续的导入全挡在门外。
    """
    if created and isinstance(job, Mapping) and job.get("id"):
        store.discard(str(job["id"]))
    return error_response(message, status, error)


def _selected_ruleset() -> tuple[str, Any]:
    """本次导入选中的规则集 id；空串表示「不指定」，由流水线落到默认规则集。"""
    raw = str(request.form.get("ruleset") or request.form.get("ruleset_id") or "").strip()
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


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@bp.post("/api/scripts/import/archive")
def import_archive():
    """导入素材包（``.zip`` / ``.7z``）：解压 → 认主剧本 → 其余文件转补充材料。

    字段：``file``（压缩包）、``main``（主文档相对路径）、``select``（只解压不导入）、
    ``job``（续传的任务 id）、``ruleset``、``mode``、``vision``、``supplements``（要作为
    补充材料的相对路径 JSON 数组，缺席=全要）、``supplement_roles``（与之一一对应的
    ``kp``/``player``），以及普通导入的
    ``title``/``author``/``creator``/``playerCount``/``description``/``autoPublish``。

    第一次调用（没给 ``main``，且给 ``select=1`` 或候选多于 1 份）不建流水线任务，只回
    ``needsMain`` 与候选清单；带 ``job`` 与 ``main`` 再调一次即续上同一个任务。
    """
    if (e := _login()):
        return e
    store = _store()
    uploaded = request.files.get("file")
    resume_id = str(request.form.get("job") or request.form.get("jobId") or "").strip()
    job = _job(resume_id) if resume_id else None
    if resume_id and not job:
        return error_response("导入任务不存在或不属于当前用户", 404, "Not found")

    created = job is None
    if created:
        # 上一次「等你选主文档」的任务留着只会堆任务目录：先清掉再新建。
        for stale in store.list_by_owner(str(session["user_id"])):
            if str(stale.get("status")) == AWAITING_MAIN_STATUS:
                store.discard(str(stale.get("id")))
        active = store.active_for_owner(str(session["user_id"]))
        if active:
            return error_response(
                "已有剧本正在后台导入，请等待完成或取消后再开始新的导入",
                409,
                "Import already running",
                jobId=active.get("id"),
                scriptId=active.get("script_id"),
                sourceFilename=active.get("source_filename"),
            )
        if uploaded is None:
            return error_response("请提供压缩包", 400, "No file")

    ruleset, ruleset_error = _selected_ruleset()
    if ruleset_error is not None:
        return ruleset_error

    filename = ""
    raw = b""
    if uploaded is not None:
        filename = Path(uploaded.filename or "archive.zip").name
        if not is_archive(filename):
            return error_response(
                "素材包仅支持 .zip 与 .7z；单份文档请用「导入剧本文档」",
                400,
                "Unsupported archive",
            )
        raw = uploaded.read()
        if not raw:
            return error_response("压缩包是空文件", 400, "Empty archive")
        max_bytes = int(
            current_app.config.get("SCENARIO_ARCHIVE_MAX_BYTES")
            or current_app.config["SCENARIO_IMPORT_MAX_BYTES"]
        )
        if len(raw) > max_bytes:
            return error_response(
                f"压缩包超过 {max_bytes // 1024 // 1024} MiB 上限",
                413,
                "Archive too large",
            )
        # 先探能力再解压：这台机器没有 py7zr 也没有 7z 时，直接告诉用户改打 zip。
        if filename.casefold().endswith(".7z") and not seven_zip_backend():
            return error_response(SEVEN_ZIP_UNAVAILABLE, 400, "7z unsupported")

    metadata = _merge_metadata(job.get("metadata") if job else {}, request.form)
    if ruleset:
        metadata["ruleset"] = ruleset
    if created:
        job = store.create(owner_id=str(session["user_id"]), filename=filename, metadata=metadata)
    else:
        job = store.update(job["id"], metadata=metadata)
    job_dir = Path(store.root) / job["id"]
    extraction_dir = job_dir / "archive"

    if uploaded is not None:
        if not created:
            # 续传时换了新包：先清掉旧解压结果，免得新旧文件混在一起。
            shutil.rmtree(extraction_dir, ignore_errors=True)
        try:
            paths = extract_archive(raw, filename, extraction_dir)
        except ArchiveError as exc:
            return _bail(store, job, created, str(exc), 400, "Invalid archive")
        metadata["archive_filename"] = filename
    else:
        paths = list_extracted(extraction_dir)
        if not paths:
            return error_response("这个导入任务里没有已解压的素材，请重新上传压缩包", 409, "Archive missing")

    sizes = _archive_sizes(extraction_dir, paths)
    candidates = main_document_payload(paths, sizes)
    if not candidates:
        return _bail(
            store,
            job,
            created,
            "压缩包里没有找到主剧本文档（支持 PDF / DOCX / DOC / Markdown / TXT）",
            400,
            "No main document",
        )

    # ``select=1``：只解压并回候选，不开始导入。前端的两步流程靠它把「单候选」也走成
    # 「先确认、再提交」——否则一份候选的包会在用户选模式、填剧本信息之前就开跑。
    select_only = str(request.form.get("select") or "").strip().lower() in {"1", "true", "yes", "on"}
    main_rel = str(request.form.get("main") or "").strip().replace("\\", "/")
    if not main_rel:
        if select_only or len(candidates) > 1:
            # 多候选：不替用户猜，回候选清单让前端弹选择列表（同一个 job 可续）。
            store.update(
                job["id"],
                status=AWAITING_MAIN_STATUS,
                current_stage=AWAITING_MAIN_STATUS,
                progress=0,
                stage_progress=0,
                metadata=metadata,
                stage_meta={
                    "message": "请选择主剧本文档",
                    "candidates": [item["path"] for item in candidates],
                    "archive_files": len(paths),
                },
            )
            return success_response(
                {
                    "jobId": job["id"],
                    "scriptId": job["script_id"],
                    "needsMain": True,
                    "candidates": candidates,
                    "files": _file_payload(paths, sizes=sizes),
                },
                "Multiple main documents found",
            )
        main_rel = str(candidates[0]["path"])
    if main_rel not in {str(item["path"]) for item in candidates}:
        return _bail(
            store,
            job,
            created,
            f"指定的主文档不在素材包里，或不是受支持的文档：{main_rel}",
            400,
            "Invalid main document",
        )

    try:
        main_raw = safe_join(extraction_dir, *main_rel.split("/")).read_bytes()
    except (OSError, ValueError) as exc:
        return _bail(store, job, created, f"读取主文档失败：{exc}", 400, "Unreadable main document")
    try:
        validate_scenario_upload(
            Path(main_rel).name,
            len(main_raw),
            int(current_app.config["SCENARIO_IMPORT_MAX_BYTES"]),
        )
    except ScenarioDocumentError as exc:
        return _bail(store, job, created, str(exc), 400, "Invalid script")

    source_name = Path(main_rel).name
    source_dir = job_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    # 续传/重导时常量：source/ 下只留本次的主文档，避免流水线读到上一版。
    for stale in source_dir.iterdir():
        if stale.is_file() and stale.name != source_name:
            stale.unlink(missing_ok=True)
    (source_dir / source_name).write_bytes(main_raw)

    remaining = [rel for rel in paths if rel != main_rel and not is_junk_path(rel)]
    raw_selection = request.form.getlist("supplements")
    if raw_selection:
        selected = _form_paths(raw_selection)
        known = set(remaining)
        chosen = [rel for rel in selected if rel in known]
        unknown = [rel for rel in selected if rel not in set(paths)]
        if unknown:
            return _bail(
                store,
                job,
                created,
                f"补充材料里有不在素材包内的路径：{unknown[0]}",
                400,
                "Invalid supplement",
            )
    else:
        chosen = remaining
    roles = parse_supplement_roles(
        request.form.getlist("supplement_roles"),
        [Path(rel).name for rel in chosen],
    )
    uploads: list[SupplementUpload] = []
    for rel, role in zip(chosen, roles):
        try:
            data = (extraction_dir / rel).read_bytes()
        except (OSError, ValueError) as exc:
            return _bail(store, job, created, f"读取素材「{rel}」失败：{exc}", 400, "Unreadable supplement")
        uploads.append(SupplementUpload(filename=Path(rel).name, role=role, raw=data))
    # 复用普通导入的落盘函数：任务目录、metadata 清单、发布链路都不另造。
    entries = stage_supplement_sources(job_dir, uploads) if uploads else []
    metadata["supplements"] = entries
    metadata["archive_main"] = main_rel
    store.update(
        job["id"],
        source_filename=source_name,
        metadata=metadata,
        status="pending",
        current_stage="pending",
        progress=0,
        stage_progress=0,
        error=None,
        cancel_requested=False,
        failed_stage=None,
        stage_meta={
            "mode": metadata.get("mode"),
            "archive_files": len(paths),
            "archive_main": main_rel,
            "supplements": len(entries),
            "kp_supplements": sum(1 for item in entries if item.get("role") == ROLE_KP),
            "player_supplements": sum(1 for item in entries if item.get("role") == ROLE_PLAYER),
        },
    )
    submit_import_job(current_app._get_current_object(), job["id"])
    log_user_action(
        logger,
        user_action_text(session.get("username"), "导入了一个素材包"),
        用户ID=session.get("user_id"),
        剧本ID=job["script_id"],
        主文档=main_rel,
        补充材料=len(entries),
    )
    return success_response(
        {
            "jobId": job["id"],
            "scriptId": job["script_id"],
            "needsMain": False,
            "main": main_rel,
            "sourceFilename": source_name,
            "supplements": entries,
            "files": _file_payload(paths, sizes=sizes, exclude=main_rel),
        },
        "Import started",
        202,
    )
