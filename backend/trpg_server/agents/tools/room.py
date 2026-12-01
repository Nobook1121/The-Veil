import difflib
import json
import re
from typing import Any

from trpg_server.agents.kp_narration import (
    SCENE_CONTENT_HEAD,
    SCENE_CONTENT_LIMIT,
    scene_content_truncation_note,
)
from trpg_server.agents.memory import read_room_memory, remember_room_fact
from trpg_server.agents.narrative.redaction import (
    public_trigger_item,
    redact_map_text,
    scenario_has_map_layer,
    strip_map_fields,
    strip_trigger_asset_fields,
)
from trpg_server.agents.room_state import load_room_state, save_room_state
from trpg_server.agents.tools.base import AgentTool
from trpg_server.scenario_store import build_trigger_message, iter_scenario_trigger_catalog, load_scenario_by_id


def _find_scenario(scenarios_dir, scenario_id, scenario_version=None):
    if not scenarios_dir or scenario_id is None or not scenarios_dir.exists():
        return None
    _, scenario = load_scenario_by_id(scenarios_dir, scenario_id, scenario_version=scenario_version)
    return scenario


def _matches_query(value: Any, query: str) -> bool:
    if not query:
        return True
    # 序列化为 JSON 后统一大小写匹配，可覆盖嵌套字段中的文本检索。
    return query.casefold() in json.dumps(value, ensure_ascii=False).casefold()


def _module_type(module: dict[str, Any]) -> str:
    return str(module.get("module_type") or module.get("type") or "").strip().lower()


def _scenario_modules(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    modules = scenario.get("modules")
    if isinstance(modules, list):
        return [module for module in modules if isinstance(module, dict)]
    return []


def _summarize_module(module: dict[str, Any], include_content: bool = False) -> dict[str, Any]:
    summary = {
        "id": module.get("id"),
        "module_type": _module_type(module),
        "title": module.get("title"),
        "summary": module.get("summary") or module.get("marker"),
        "visibility": module.get("visibility"),
        "send_to_ai": module.get("send_to_ai"),
    }
    if module.get("code"):
        summary["code"] = module.get("code")
    if module.get("open_ending") is not None:
        summary["open_ending"] = module.get("open_ending")
    if _module_type(module) == "opening":
        summary["fixed_opening"] = bool(module.get("fixed_opening", False))
    if include_content and module.get("content"):
        summary["content"] = module.get("content")
    if _module_type(module) == "scene" and isinstance(module.get("triggers"), list):
        summary["trigger_count"] = len(module["triggers"])
    if _module_type(module) == "custom" and isinstance(module.get("inputs"), list):
        summary["input_count"] = len(module["inputs"])
    return summary


def _collect_available_sections(scenario: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for module in _scenario_modules(scenario):
        module_type = _module_type(module)
        counts[module_type] = counts.get(module_type, 0) + 1
    if counts:
        if counts.get("scene"):
            counts["scenes"] = counts["scene"]
        if counts.get("ending"):
            counts["endings"] = counts["ending"]
        return counts
    return counts


def _scene_manifest(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a small deterministic index; full text is never included here."""
    manifest = []
    for order, module in enumerate(_scenario_modules(scenario), 1):
        if _module_type(module) not in {"scene", "ending"}:
            continue
        summary = str(module.get("summary") or module.get("marker") or "").strip()
        manifest.append({
            "id": str(module.get("scene_id") or module.get("id")),
            "module_id": str(module.get("id")),
            "type": _module_type(module),
            "title": str(module.get("title") or ""),
            "summary": summary[:120],
            "order": module.get("source_order", order),
        })
    return manifest


def _global_manifest(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Compact immutable facts sent with the room index."""
    result = []
    for module in _scenario_modules(scenario):
        module_type = _module_type(module)
        if module_type not in {"opening", "background", "public_info", "timeline"}:
            continue
        result.append({
            "id": str(module.get("id")),
            "type": module_type,
            "title": str(module.get("title") or ""),
            "summary": str(module.get("summary") or module.get("marker") or "")[:180],
        })
    return result


def _has_combat_stats(module: dict[str, Any]) -> bool:
    for key in ("battle", "attributes"):
        value = module.get(key)
        if isinstance(value, dict) and value:
            return True
    for key in ("skills", "weapons"):
        value = module.get(key)
        if isinstance(value, list) and value:
            return True
    return False


def _entity_manifest(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for module in _scenario_modules(scenario):
        module_type = _module_type(module)
        if module_type not in {"npc", "custom", "monster", "item", "clue", "scene", "ending"}:
            continue
        identifier = module.get("id") or module.get("code")
        if identifier in (None, ""):
            continue
        result.append({
            "id": str(identifier),
            "type": str(module.get("card_type") or module_type),
            "title": str(module.get("title") or ""),
            "scene_id": str(module.get("scene_id") or "") or None,
            "has_stats": _has_combat_stats(module),
        })
    return result


def _find_module(scenario: dict[str, Any], module_id: str | None = None, module_type: str | None = None, scene_id: str | None = None) -> dict[str, Any] | None:
    for module in _scenario_modules(scenario):
        if module_id and str(module.get("id")) == module_id:
            return module
        if scene_id and str(module.get("scene_id") or module.get("id")) == scene_id:
            return module
        if module_type and _module_type(module) == module_type:
            return module
    return None


# ---------------------------------------------------------------------------
# 场景静态层：把「玩家现在站的地方」解析成剧本原文
# ---------------------------------------------------------------------------
#
# 图谱剧本（``narrative.json``）里的地点节点经常只有名字和几个字的摘要，正文
# ``body`` 是空字符串（《无光的灯塔》实测：``north_dock`` / ``body=""`` /
# ``summary="登陆点"``），而房间运行态就把玩家放在这个节点上。如果只按
# 「节点 id → scene_manifest」精确匹配，KP 手里一行原文都没有，只能自己编。
# 因此解析按固定顺序兜底，每一步都在 ``source`` / ``reason`` 里留痕：
#
#   1. 节点 ``body`` 非空            → 直接用节点正文（作者按地点切好的切片，最准）
#   2. ``body_ref`` 里的模块指针      → 节点显式指向的模块
#   3. ``node.scene_id`` / ``node.id`` / 调用方 ``scene_id`` → 模块的 ``scene_id`` 或 ``id``
#   4. 标题相似度                     → 节点标题/摘要/别名 与 模块标题/摘要/正文开头比对
#   5. ``background`` 类模块           → 「模组概述」「背景」「起点」这类全局模块一并注入
#
# 宁可 ``source="background"`` 并写明原因，也不要返回空正文让模型用氛围填空。
# 标题相似度的及格线。中文里一个显著名词（2 字）命中就足以说明是同一处地方：
# 「灯塔场院 / 灯塔塔顶」与「熄灭的灯塔」实测得分 0.44，抬高到 0.5 就会把它们丢进
# 背景模块兜底，而这三个地点节点本来就该读同一段场景原文。
SCENE_TITLE_MATCH_MIN = 0.4
SCENE_BACKGROUND_MAX_MODULES = 2
SCENE_MATCH_CONTENT_HEAD = 800
# 「模组概述 / 背景 / 起点」这类模块不是当前地点专属，但包含整个模组的硬设定，
# 找不到地点对应模块时按下面的顺序一并注入（越靠前越优先）。
_BACKGROUND_TITLE_HINTS = (
    "模组概述", "概述", "概要", "简介", "梗概", "背景", "世界观", "设定",
    "前言", "序幕", "导入", "起点", "剧情",
)
# 这些标题不是剧情设定（致谢 / 目录 / 版权 / 图片素材），退回背景模块时要排除。
_BACKGROUND_TITLE_EXCLUDE = (
    "致辞", "致谢", "谢辞", "鸣谢", "目录", "版权", "译者", "译注", "附录", "索引",
    "地图", "图片", "插图", "素材", "图例", "怪物", "档案", "参考",
)


def _normalize_match_text(value: Any) -> str:
    """归一到「只留字」的形式，标题比对因此不受标点与空格影响。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value or "").casefold())


def _text_match(needle: Any, haystack: Any) -> float:
    """一个短说法在长文本里被覆盖的程度（0~1）。

    中文没有词边界，因此用 2-gram 覆盖率而不是整串包含：节点标题「北码头」在
    模块摘要「航标岛的北岸有个小码头」里命中「码头」，覆盖率为 0.5。长度接近时
    再叠一层序列相似度，兜住「废弃教堂 / 废弃的教堂」这种只差虚词的写法。
    """
    a = _normalize_match_text(needle)
    b = _normalize_match_text(haystack)
    if len(a) < 2 or not b:
        return 0.0
    if a in b:
        return 1.0
    grams = [a[index : index + 2] for index in range(len(a) - 1)]
    coverage = sum(1 for gram in grams if gram in b) / len(grams) if grams else 0.0
    if len(a) <= 24 and len(b) <= 64:
        coverage = max(coverage, difflib.SequenceMatcher(None, a, b).ratio())
    return coverage


def _node_match_fields(node: dict[str, Any]) -> list[tuple[str, float]]:
    """节点上可用于比对的「说法」及其权重（标题最权威，别名次之）。"""
    fields: list[tuple[str, float]] = []
    title = str(node.get("title") or "").strip()
    summary = str(node.get("summary") or "").strip()
    if title:
        fields.append((title, 1.0))
    if summary and summary != title:
        fields.append((summary, 0.75))
    aliases = node.get("aliases")
    if isinstance(aliases, list):
        for alias in aliases[:6]:
            text = str(alias or "").strip()
            if text and all(text != existing for existing, _ in fields):
                fields.append((text, 0.9))
    return fields


def _module_match_score(fields: list[tuple[str, float]], module: dict[str, Any]) -> float:
    """节点说法与一个模块的相关度；标题命中权重 1.0，摘要 0.85，正文开头 0.7。"""
    title = str(module.get("title") or "")
    summary = str(module.get("summary") or module.get("marker") or "")
    content = str(module.get("content") or "")[:SCENE_MATCH_CONTENT_HEAD]
    best = 0.0
    for needle, weight in fields:
        best = max(
            best,
            weight * _text_match(needle, title),
            0.85 * weight * _text_match(needle, summary),
            0.7 * weight * _text_match(needle, content),
        )
    return best


def _scenario_storage_dir(scenarios_dir: Any, scenario_id: Any, scenario_version: Any) -> Any:
    """剧本目录（``scenario.json`` 所在目录）；图谱写在同一目录下。"""
    if not scenarios_dir or scenario_id in (None, ""):
        return None
    try:
        descriptor_path, _ = load_scenario_by_id(scenarios_dir, scenario_id, scenario_version=scenario_version)
    except (OSError, ValueError):
        return None
    return descriptor_path.parent if descriptor_path else None


def _narrative_node(scenarios_dir: Any, scenario_id: Any, scenario_version: Any, node_id: str) -> dict[str, Any] | None:
    """按 id 取图谱节点（``narrative.json``）；没有图谱或没有该节点时返回 ``None``。"""
    if not node_id:
        return None
    scenario_dir = _scenario_storage_dir(scenarios_dir, scenario_id, scenario_version)
    if scenario_dir is None:
        return None
    try:
        from trpg_server.agents.narrative.store import NarrativeStoreError, load_bundle

        bundle = load_bundle(scenario_dir)
    except (NarrativeStoreError, OSError, ValueError, ImportError):
        return None
    if bundle is None:
        return None
    for node in getattr(bundle, "nodes", []) or []:
        if str(getattr(node, "id", "")) != node_id:
            continue
        to_dict = getattr(node, "to_dict", None)
        return to_dict() if callable(to_dict) else None
    return None


def _scene_truncation_hint(module_id: str) -> str:
    """截断说明必须点名模块 id，模型才知道下一步该读哪一个。"""
    ids = [item for item in str(module_id or "").split(",") if item.strip()]
    if not ids:
        return "（已截断：需要完整内容请用 room.get_scenario_module 按模块 id 读取）"
    return f"（已截断：本次只注入前 {SCENE_CONTENT_HEAD} 字，需要完整内容请读模块 {'、'.join(ids)}）"


def _build_scene_payload(
    *,
    scene_ref: str,
    content: str,
    source: str,
    reason: str,
    module_id: str = "",
    module_type: str = "scene",
    title: str = "",
    summary: str = "",
    order: int = 0,
) -> dict[str, Any]:
    """组装静态卡：正文受 ``SCENE_CONTENT_LIMIT`` 约束，并带上来源与判定原因。"""
    text = str(content or "").strip()
    total_chars = len(text)
    truncated = total_chars > SCENE_CONTENT_LIMIT
    if truncated:
        text = "\n".join(
            [
                text[:SCENE_CONTENT_HEAD],
                scene_content_truncation_note(total_chars),
                _scene_truncation_hint(module_id),
            ]
        )
    return {
        "id": scene_ref,
        "module_id": module_id,
        "module_ids": [item for item in str(module_id).split(",") if item],
        "type": module_type,
        "title": title,
        "summary": summary[:120],
        "order": order,
        "content": text,
        "content_length": total_chars,
        "content_truncated": truncated,
        # 兜底链的留痕：node（节点正文）/ module（模块原文）/ background（背景类模块）
        "source": source,
        "reason": reason,
    }


def _resolve_scene_module(
    scenario: dict[str, Any],
    node: dict[str, Any],
    scene_ref: str,
) -> tuple[dict[str, Any] | None, int, str]:
    """兜底链第 2、3 步：按节点指针 / scene_id / 模块 id 精确匹配模块。"""
    keys: list[str] = []
    body_ref = node.get("body_ref") if isinstance(node.get("body_ref"), dict) else {}
    for key in ("module_id", "module_ids", "module"):
        value = body_ref.get(key)
        for item in value if isinstance(value, list) else [value]:
            text = str(item or "").strip()
            if text and text not in keys:
                keys.append(text)
    for candidate in (node.get("scene_id"), node.get("id"), scene_ref):
        text = str(candidate or "").strip()
        if text and text not in keys:
            keys.append(text)

    orders: dict[int, int] = {}
    order = 0
    for candidate in _scenario_modules(scenario):
        if _module_type(candidate) not in {"scene", "ending"}:
            continue
        order += 1
        orders[id(candidate)] = candidate.get("source_order", order)
    for key in keys:
        module = _find_module(scenario, module_id=key) or _find_module(scenario, scene_id=key)
        if module is not None and str(module.get("content") or "").strip():
            return module, int(orders.get(id(module), 0) or 0), f"按节点指针/id 命中模块 {module.get('id')}（key={key}）"
    return None, 0, ""


def _resolve_scene_module_by_title(
    scenario: dict[str, Any],
    fields: list[tuple[str, float]],
) -> tuple[dict[str, Any] | None, int, str]:
    """兜底链第 4 步：标题相似度（例如「北码头」↔ 摘要里写着「小码头」的模块）。"""
    if not fields:
        return None, 0, ""
    best_module = None
    best_score = 0.0
    best_order = 0
    order = 0
    for candidate in _scenario_modules(scenario):
        if _module_type(candidate) not in {"scene", "ending"}:
            continue
        order += 1
        if not str(candidate.get("content") or "").strip():
            continue
        score = _module_match_score(fields, candidate)
        if score > best_score + 1e-9:
            best_module, best_score, best_order = candidate, score, order
    if best_module is None or best_score < SCENE_TITLE_MATCH_MIN:
        return None, 0, ""
    node_title = fields[0][0] if fields else ""
    reason = (
        f"按标题相似度匹配：「{node_title}」↔ 模块「{best_module.get('title')}」"
        f"（得分 {best_score:.2f}，阈值 {SCENE_TITLE_MATCH_MIN}）"
    )
    return best_module, int(best_module.get("source_order", best_order) or best_order), reason


def _background_fallback_modules(
    scenario: dict[str, Any],
    fields: list[tuple[str, float]],
) -> list[dict[str, Any]]:
    """兜底链第 5 步：与当前地点相关的「模组概述 / 背景 / 起点」类模块。"""
    related: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
    for index, module in enumerate(_scenario_modules(scenario)):
        if _module_type(module) != "background":
            continue
        content = str(module.get("content") or "").strip()
        if not content:
            continue
        title = str(module.get("title") or "").strip()
        if any(token in title for token in _BACKGROUND_TITLE_EXCLUDE):
            continue
        score = _module_match_score(fields, module) if fields else 0.0
        hint_index = next(
            (position for position, token in enumerate(_BACKGROUND_TITLE_HINTS) if token in title),
            len(_BACKGROUND_TITLE_HINTS),
        )
        # 先按「与当前地点的相关度」分档，再按标题命中顺序，最后按剧本里的顺序。
        rank = (0 if score >= SCENE_TITLE_MATCH_MIN else 1, hint_index, index)
        related.append((rank, module))
    related.sort(key=lambda item: item[0])
    return [module for _, module in related[:SCENE_BACKGROUND_MAX_MODULES]]


def scene_static_payload(
    scenarios_dir: Any,
    scenario_id: Any,
    scenario_version: Any = None,
    scene_id: Any = None,
    node: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """读取当前场景的静态层内容（摘要 + 原文），供 KP 提示词的静态前缀使用。

    房间快照里的 ``scene_manifest`` 只有 id/type/title/summary/order，没有正文；
    KP 要按剧本叙事就必须拿到原文。这里返回的字段与
    ``agents/prompt_builder.py::_scene_static_content`` 对齐，因此调用方直接把
    结果塞进 ``build_prompt_layers(scene=...)`` 就能带出正文。

    图谱剧本里地点节点常常 ``body=""``（只有名字和几个字的摘要），因此正文按
    ``node.body → 节点指针/scene_id/id → 标题相似度 → background 类模块`` 的顺序
    兜底，并在返回值里用 ``source`` / ``reason`` / ``module_id`` 标明来源，方便排查
    「这段正文到底是从哪来的」。

    正文超过 ``SCENE_CONTENT_LIMIT`` 时只保留前 ``SCENE_CONTENT_HEAD`` 字，并附两行
    说明：一行指向 ``room.get_scenario_module``，一行点名被截断的模块 id。

    Args:
        scenarios_dir: 剧本根目录；为空时直接返回 ``None``。
        scenario_id: 房间绑定的剧本 id。
        scenario_version: 剧本版本；为空时读取当前版本。
        scene_id: 当前场景 id（``scene_manifest`` 里那一项或图谱节点 id）；为空时返回 ``None``。
        node: 图谱地点节点（``id/title/summary/body/aliases/body_ref``）；为空时按
            ``scene_id`` 自己从 ``narrative.json`` 里读。显式传入可以省掉一次文件读，
            也让调用方能在节点不存在时提供兜底描述。

    Returns:
        形如 ``{id, module_id, type, title, summary, order, content, source, reason}``
        的字典；剧本或正文都找不到时返回 ``None``（调用方静默退回摘要，不抛异常）。
    """
    if not scenarios_dir or scenario_id in (None, "") or scene_id in (None, ""):
        return None
    try:
        scenario = _find_scenario(scenarios_dir, scenario_id, scenario_version)
    except (OSError, ValueError):
        return None
    if not scenario:
        return None

    scene_ref = str(scene_id)
    resolved_node = node if isinstance(node, dict) else None
    if resolved_node is None:
        resolved_node = _narrative_node(scenarios_dir, scenario_id, scenario_version, scene_ref) or {"id": scene_ref}

    # 地图剧本的正文里可能带底图/触发图语法：与 room.get_scenario_module 一样先脱敏，
    # 只把图片换成占位文本，正文不动。
    map_layer = scenario_has_map_layer(scenarios_dir, scenario_id, scenario_version)

    def _scene_text(value: Any) -> str:
        text = str(value or "").strip()
        return str(redact_map_text(text)) if map_layer else text

    # 1) 节点自带正文：作者已经按地点切好了，直接用，不再猜。
    body = _scene_text(resolved_node.get("body"))
    if body:
        module, module_order, _reason = _resolve_scene_module(scenario, resolved_node, scene_ref)
        if module is None:
            # 正文已经够用，但仍然尽量给出一个可读模块 id（截断提示、追读原文都要用）。
            module, module_order, _reason = _resolve_scene_module_by_title(
                scenario, _node_match_fields(resolved_node)
            )
        return _build_scene_payload(
            scene_ref=scene_ref,
            content=body,
            source="node",
            reason="使用图谱节点自带正文" + (f"；同时可读模块 {module.get('id')}" if module else ""),
            module_id=str((module or {}).get("id") or ""),
            module_type=str(resolved_node.get("kind") or "scene"),
            title=str(resolved_node.get("title") or (module or {}).get("title") or ""),
            summary=str(resolved_node.get("summary") or ""),
            order=module_order,
        )

    # 2) 节点指针 / scene_id / 模块 id 精确命中。
    module, module_order, reason = _resolve_scene_module(scenario, resolved_node, scene_ref)
    if module is None:
        # 3) 标题相似度；4) background 类模块。
        fields = _node_match_fields(resolved_node)
        module, module_order, reason = _resolve_scene_module_by_title(scenario, fields)
        if module is None:
            backgrounds = _background_fallback_modules(scenario, fields)
            if not backgrounds:
                return None
            content = "\n\n".join(
                f"【模块 {item.get('id')}·{item.get('title')}】\n{_scene_text(item.get('content'))}"
                for item in backgrounds
            )
            titles = "、".join(f"{item.get('id')}·{item.get('title')}" for item in backgrounds)
            return _build_scene_payload(
                scene_ref=scene_ref,
                content=content,
                source="background",
                reason=(
                    f"场景「{resolved_node.get('title') or scene_ref}」没有对应场景模块"
                    f"（{scene_ref}、标题相似度均无命中），退回背景类模块：{titles}"
                ),
                module_id=",".join(str(item.get("id") or "") for item in backgrounds),
                module_type="background",
                title=str(resolved_node.get("title") or ""),
                summary=str(resolved_node.get("summary") or ""),
                order=module_order,
            )

    return _build_scene_payload(
        scene_ref=scene_ref,
        content=_scene_text(module.get("content")),
        source="module",
        reason=reason,
        module_id=str(module.get("id") or ""),
        module_type=_module_type(module),
        title=str(module.get("title") or resolved_node.get("title") or ""),
        summary=str(module.get("summary") or module.get("marker") or resolved_node.get("summary") or ""),
        order=module_order,
    )


def get_room_scenario_context(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    info = context.room_info()
    scenario = _find_scenario(context.scenarios_dir, info.get("scenario_id"), info.get("scenario_version"))
    if not scenario:
        return {"scenario": None, "matches": [], "message": "current room scenario was not found"}

    query = str(arguments.get("query") or "").strip()
    scene_id = str(arguments.get("scene_id") or "").strip()
    module_type = str(arguments.get("module_type") or "").strip().lower()
    max_items = max(1, min(20, int(arguments.get("max_items") or 5)))
    map_layer = scenario_has_map_layer(
        context.scenarios_dir, info.get("scenario_id"), info.get("scenario_version")
    )

    candidates = []
    for module in _scenario_modules(scenario):
        if scene_id and str(module.get("scene_id") or module.get("id")) != scene_id:
            continue
        if module_type and _module_type(module) != module_type:
            continue
        if _matches_query(
            {
                "title": module.get("title"),
                "summary": module.get("summary") or module.get("marker"),
                "content": module.get("content"),
                "code": module.get("code"),
                "module_type": module.get("module_type"),
            },
            query,
        ):
            candidates.append(_summarize_module(module, include_content=False))

    return {
        "scenario": {
            "id": scenario.get("id"),
            "title": scenario.get("title"),
            "description": scenario.get("description") or scenario.get("notes"),
            "allow_open_ending": scenario.get("allow_open_ending", False),
            "module_count": len(_scenario_modules(scenario)),
            "available_sections": _collect_available_sections(scenario),
            "active_scene_id": info.get("active_scene_id"),
            "scene_manifest": _scene_manifest(scenario),
            "global_manifest": _global_manifest(scenario),
            "entity_manifest": _entity_manifest(scenario),
        },
        "matches": candidates[:max_items],
        "triggers": [
            public_trigger_item(item) if map_layer else item
            for item in iter_scenario_trigger_catalog(scenario, scene_id=scene_id or None)
            if isinstance(item, dict)
        ],
    }


def get_room_scenario_module(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    info = context.room_info()
    scenario = _find_scenario(context.scenarios_dir, info.get("scenario_id"), info.get("scenario_version"))
    if not scenario:
        return {"error": "current room scenario was not found"}

    module_id = str(arguments.get("module_id") or arguments.get("id") or "").strip()
    module_type = str(arguments.get("module_type") or "").strip().lower() or None
    scene_id = str(arguments.get("scene_id") or "").strip() or None
    module = _find_module(scenario, module_id=module_id or None, module_type=module_type, scene_id=scene_id)
    if not module:
        return {"error": "scenario module was not found"}

    # A source module can be tens of thousands of characters. Returning it in
    # one tool result makes every later tool round resend that entire text.
    # Provide a bounded, pageable excerpt while retaining all structured fields.
    offset = max(0, int(arguments.get("offset") or 0))
    max_chars = max(1000, min(8000, int(arguments.get("max_chars") or 5000)))
    map_layer = scenario_has_map_layer(
        context.scenarios_dir, info.get("scenario_id"), info.get("scenario_version")
    )
    content = redact_map_text(str(module.get("content") or "")) if map_layer else str(module.get("content") or "")
    payload_source = {key: value for key, value in module.items() if key != "content"}
    if map_layer:
        payload_source = strip_trigger_asset_fields(strip_map_fields(payload_source))
    module_payload = payload_source
    module_payload["content"] = content[offset : offset + max_chars]
    module_payload["content_offset"] = offset
    module_payload["content_length"] = len(content)
    module_payload["content_truncated"] = offset + max_chars < len(content)
    if module_payload["content_truncated"]:
        module_payload["next_offset"] = offset + max_chars

    return {
        "scenario": {
            "id": scenario.get("id"),
            "title": scenario.get("title"),
        },
        "module": module_payload,
    }


def activate_scenario_scene(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """Persist the active scene after an explicit player/KP transition.

    The scene must exist in the bound scenario. This gives the model a stable
    pointer between turns and makes it impossible to silently switch to an
    invented location.
    """
    if not context.room_dir:
        return {"error": "room context is required"}
    info = context.room_info()
    scenario = _find_scenario(context.scenarios_dir, info.get("scenario_id"), info.get("scenario_version"))
    if not scenario:
        return {"error": "current room scenario was not found"}
    scene_id = str(arguments.get("scene_id") or arguments.get("module_id") or "").strip()
    if not scene_id:
        return {"error": "scene_id is required"}
    # Direct tool users (e.g. administrators/tests) may omit request_content;
    # model calls from chat must be backed by an explicit transition request.
    if getattr(context, "request_content", "") and not getattr(context, "tool_state", {}).get("allow_scene_transition"):
        return {"error": "scene transition requires an explicit player transition"}
    if getattr(context, "request_content", "") and getattr(context, "tool_state", {}).get("allow_scene_transition"):
        context.tool_state["scene_transition_verified"] = True
    module = _find_module(scenario, scene_id=scene_id, module_id=scene_id)
    if not module or _module_type(module) not in {"scene", "ending"}:
        return {"error": "scene_id is not present in the bound scenario", "scene_id": scene_id}
    info["active_scene_id"] = str(module.get("scene_id") or module.get("id"))
    info["active_scene_title"] = module.get("title")
    from trpg_server import room_rules

    room_rules.save_room_info(context.room_dir, info)
    # Retrieval (KnowledgeBaseService._room_info) and the runtime snapshot both
    # prefer state.json.active_scene_id, so a stale value there would override
    # the scene this tool just persisted. Mirror the pointer into state.json.
    state = load_room_state(context.room_dir)
    if str(state.get("active_scene_id") or "") != info["active_scene_id"]:
        state["active_scene_id"] = info["active_scene_id"]
        save_room_state(context.room_dir, state)
    context.tool_state["active_scene_id"] = info["active_scene_id"]
    return {"activated": True, "active_scene_id": info["active_scene_id"],
            "module": _summarize_module(module, include_content=False)}


def get_room_character_cards(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    include_inactive = bool(arguments.get("include_inactive", False))
    members = []
    for member in context.room_info().get("members", []):
        active = member.get("is_active", True) is not False and member.get("status", "active") != "removed"
        if not include_inactive and not active:
            continue
        members.append(
            {
                "user_id": member.get("user_id"),
                "username": member.get("username"),
                "active": active,
                "character_card": member.get("character_card"),
                "character_state": member.get("character_state"),
            }
        )
    return {"members": members}


def _summarize_scenario(scenario: dict[str, Any] | None, room_info: dict[str, Any]) -> dict[str, Any] | None:
    if not scenario:
        scenario_id = room_info.get("scenario_id")
        if scenario_id is None:
            return None
        return {
            "id": scenario_id,
            "title": room_info.get("scenario_title"),
            "scenario_version": room_info.get("scenario_version") or "1",
            "found": False,
            "available_sections": {},
        }

    return {
        "id": scenario.get("id"),
        "title": scenario.get("title"),
        "scenario_version": scenario.get("scenario_version") or scenario.get("version") or "1",
        "description": scenario.get("description") or scenario.get("notes"),
        # 「剧本静态核心」的取值来源：core 由 scenario_store 用规则从剧本显式字段
        # 提炼（见 derive_scenario_core）。global_summary 同时暴露给提示词当作摘要
        # 兜底——description/notes 是译注之类的备注，不能当剧情摘要。
        "core": scenario.get("core") if isinstance(scenario.get("core"), dict) else {},
        "global_summary": scenario.get("global_summary"),
        "found": True,
        "import_mode": scenario.get("import_mode"),
        "available_sections": _collect_available_sections(scenario),
        "allow_open_ending": scenario.get("allow_open_ending", False),
        "module_count": len(_scenario_modules(scenario)),
        "trigger_count": len(iter_scenario_trigger_catalog(scenario)),
        "active_scene_id": room_info.get("active_scene_id"),
        "scene_manifest": _scene_manifest(scenario),
        "global_manifest": _global_manifest(scenario),
        "entity_manifest": _entity_manifest(scenario),
    }


def _summarize_character_card(character_card: Any) -> dict[str, Any] | None:
    if not isinstance(character_card, dict):
        return None

    summary = {}
    for key in ("id", "name", "occupation", "age", "gender", "sex", "build", "damageBonus"):
        value = character_card.get(key)
        if value not in (None, ""):
            summary[key] = value
    return summary or None


def _summarize_character_state(character_state: Any) -> dict[str, Any] | None:
    if not isinstance(character_state, dict):
        return None

    summary = {}
    for key in ("max_hp", "current_hp", "max_san", "current_san", "major_wound", "unconscious", "dying", "dead", "armor"):
        value = character_state.get(key)
        if value not in (None, ""):
            summary[key] = value
    return summary or None


def _summarize_members(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summarized = []
    for member in members:
        summary = {
            "user_id": member.get("user_id"),
            "username": member.get("username"),
            "active": member.get("active"),
        }
        character = _summarize_character_card(member.get("character_card"))
        if character:
            summary["character"] = character
        character_state = _summarize_character_state(member.get("character_state"))
        if character_state:
            summary["character_state"] = character_state
        summarized.append(summary)
    return summarized


def _active_combat_snapshot(context: Any) -> dict[str, Any] | None:
    """当前战斗轮摘要；没有战斗时返回 None，避免快照体积无谓增大。"""
    try:
        from trpg_server.agents.tools.combat import _combat_summary_state, _load_combat

        combat = _load_combat(context)
        return _combat_summary_state(combat) if combat else None
    except Exception:  # 战斗模块缺失或状态损坏时不影响快照
        return None


def _active_chase_snapshot(context: Any) -> dict[str, Any] | None:
    """当前追逐摘要；没有追逐时返回 None。"""
    try:
        from trpg_server import room_chase

        return room_chase.chase_snapshot(room_chase.get_chase(context.room_info()))
    except Exception:  # 追逐模块缺失或状态损坏时不影响快照
        return None


def get_room_snapshot(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    info = context.room_info()
    scenario = _find_scenario(context.scenarios_dir, info.get("scenario_id"), info.get("scenario_version"))
    characters = get_room_character_cards(
        {"include_inactive": bool(arguments.get("include_inactive", False))},
        context,
    )
    return {
        "room": {
            "id": info.get("id") or context.room_id,
            "name": info.get("name"),
            "scenario_id": info.get("scenario_id"),
            "scenario_version": info.get("scenario_version") or (scenario or {}).get("scenario_version") or (scenario or {}).get("version") or "1",
            "scenario_title": info.get("scenario_title"),
            "active_scene_id": info.get("active_scene_id"),
            "active_scene_title": info.get("active_scene_title"),
        },
        "scenario": _summarize_scenario(scenario, info),
        "members": _summarize_members(characters["members"]),
        "combat": _active_combat_snapshot(context),
        "chase": _active_chase_snapshot(context),
        "memory": read_room_memory({"limit": int(arguments.get("memory_limit") or 20)}, context),
        # Trigger metadata is loaded only when the model asks for scenario context.
        # Keeping it out of every snapshot reduces prompt size and prevents unrelated
        # scene triggers from being treated as current actions.
        "triggers": [],
    }


GET_ROOM_SNAPSHOT_TOOL = AgentTool(
    name="room.get_room_snapshot",
    description=(
        "Load a compact current-room snapshot with bound scenario identity, member names, "
        "character identities, HP/SAN state, and memory. Use room.get_character_cards for full stats."
    ),
    parameters={
        "type": "object",
        "properties": {
            "include_inactive": {"type": "boolean"},
            "memory_limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
    },
    handler=get_room_snapshot,
)


GET_SCENARIO_CONTEXT_TOOL = AgentTool(
    name="room.get_scenario_context",
    description="Load scenario module summaries for the current room, including scenes, endings, NPCs, monsters, and custom modules.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "scene_id": {"type": "string"},
            "module_type": {"type": "string"},
            "max_items": {"type": "integer", "minimum": 1, "maximum": 20},
        },
    },
    handler=get_room_scenario_context,
)


GET_SCENARIO_MODULE_TOOL = AgentTool(
    name="room.get_scenario_module",
    description="Load one bounded scenario-module excerpt by id/type/scene. Use offset only when the first excerpt is insufficient; do not load every page preemptively.",
    parameters={
        "type": "object",
        "properties": {
            "module_id": {"type": "string"},
            "module_type": {"type": "string"},
            "scene_id": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "max_chars": {"type": "integer", "minimum": 1000, "maximum": 8000},
        },
    },
    handler=get_room_scenario_module,
)


ACTIVATE_SCENARIO_SCENE_TOOL = AgentTool(
    name="room.activate_scenario_scene",
    description=(
        "Persist the current scene/ending by an id from scene_manifest. Use only when the player "
        "explicitly enters, leaves, or transitions to that scene; never invent an id."
    ),
    parameters={
        "type": "object",
        "properties": {"scene_id": {"type": "string"}, "module_id": {"type": "string"}},
        "required": ["scene_id"],
    },
    handler=activate_scenario_scene,
)


GET_CHARACTER_CARDS_TOOL = AgentTool(
    name="room.get_character_cards",
    description="Load character cards and HP/SAN state for current room members.",
    parameters={"type": "object", "properties": {"include_inactive": {"type": "boolean"}}},
    handler=get_room_character_cards,
)


GET_MEMORY_TOOL = AgentTool(
    name="room.get_memory",
    description="Read remembered facts for the current room.",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
    },
    handler=read_room_memory,
)


REMEMBER_FACT_TOOL = AgentTool(
    name="room.remember_fact",
    description="Persist an important room fact for future KP continuity.",
    parameters={
        "type": "object",
        "properties": {
            "kind": {"type": "string"},
            "content": {"type": "string"},
            "importance": {"type": "integer", "minimum": 1, "maximum": 5},
        },
        "required": ["content"],
    },
    handler=remember_room_fact,
)
