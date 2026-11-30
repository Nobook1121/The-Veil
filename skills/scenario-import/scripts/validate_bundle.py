#!/usr/bin/env python3
"""校验 / 修复《帷幕》剧本包（.veil-scenario.json），只依赖 Python 标准库。

用法：
    python validate_bundle.py bundle.json
    python validate_bundle.py bundle.json --fix -o fixed.json

除了模块/图谱校验，这里还负责：

- 把顶层 ``triggers[]`` 投影到 ``modules[<scene>].triggers[]`` 与
  ``narrative.triggers[]``（规则与站内 ``backend/trpg_server/scenario_triggers.py``
  一致，但本脚本不 import 后端，要能脱离站点独立运行）。少了这步投影，打成 zip 后
  触发器会整份丢失。
- 归一化顶层 ``preset_characters[]``（预设角色卡）：补 ``preset_01`` 这类稳定 id、
  ``name`` 缺失或 ``id`` 重复的坏卡记 ERROR 并丢弃。预设卡不是普通补充材料，不进
  模块/知识块/触发器，规则见 :func:`normalize_preset_characters`。

退出码：0 无 ERROR；1 存在 ERROR；2 文件/JSON 读取失败。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

FORMAT = "the-veil-scenario-bundle"
VERSION = 1

TREE_KINDS = {"act", "area", "location", "ending"}
ASSET_KINDS = {"npc", "item", "clue", "concept", "flag", "clock"}
NODE_KINDS = TREE_KINDS | ASSET_KINDS
EDGE_TYPES = {
    "adjacent", "portal", "next", "leads_to", "requires", "reveals", "knows",
    "inhabits", "uses", "contains", "triggers", "conflicts", "mentions", "alias",
    "relationship",
}
MODULE_TYPES = {"scene", "ending", "background", "npc", "item", "clue", "handout", "custom"}
SCENE_LIKE = {"scene", "ending"}
TRIGGER_CONDITION_KINDS = ("enter", "item", "check", "manual")
TRIGGER_CONTENT_MODES = ("text", "image", "file")
TRIGGER_AUDIENCE_VISIBILITY = {"player": "player_visible", "kp_only": "kp_only"}
TRIGGER_MAX = 200
# 预设角色卡 id 前缀：站内 ``preset_characters.normalize_preset_character`` 按位置补
# ``preset_01``，这里保持一致，脚本补的 id 与站内导入后看到的 id 才会是同一个。
PRESET_ID_PREFIX = "preset_"
PRESET_NAME_MAX = 80
TRIGGER_CHECK_RESULT_LABELS = {
    "success": "成功",
    "fail": "失败",
    "failure": "失败",
    "hard": "困难成功",
    "extreme": "极难成功",
    "regular": "常规成功",
}

KIND_ALIASES = {
    "place": "location", "room": "location", "scene": "location", "map": "location",
    "character": "npc", "person": "npc", "monster": "npc",
    "object": "item", "thing": "item", "prop": "item",
    "evidence": "clue", "handout": "clue", "secret": "clue",
    "cluster": "area", "chapter": "act",
}
EDGE_ALIASES = {
    "connect": "adjacent", "connection": "adjacent", "connected": "adjacent",
    "connected_to": "adjacent", "adjacent_to": "adjacent", "neighbor": "adjacent",
    "neighbour": "adjacent", "door": "adjacent", "exit": "adjacent",
    "leads": "leads_to", "lead_to": "leads_to", "one_way": "leads_to",
    "hidden_passage": "portal", "teleport": "portal",
    "has": "contains", "owns": "contains", "contains_item": "contains",
    "located_in": "contains", "located_at": "contains", "inside": "contains",
    "part_of": "contains", "belongs_to": "contains", "contained_by": "contains",
    "npc_at": "inhabits", "present_at": "inhabits", "lives_in": "inhabits", "stays_at": "inhabits",
    "knows_about": "knows", "aware_of": "knows",
    "use": "uses", "used_at": "uses",
    "hint": "reveals", "clue_for": "reveals",
    "requires_item": "requires", "needs": "requires",
    "related": "relationship", "social": "relationship", "relation": "relationship",
}
REVERSED = {"owned_by", "belongs_to", "located_in", "located_at", "inside", "part_of", "contained_by"}

issues: list[dict[str, str]] = []


def issue(level: str, where: str, message: str) -> None:
    issues.append({"level": level, "where": where, "message": message})


def text(value: Any) -> str:
    return str(value or "").strip()


def slug(value: str, fallback: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "_" for ch in text(value))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or fallback


def unique(base: str, used: set[str], fallback: str) -> str:
    candidate = slug(base, fallback)
    if candidate not in used:
        used.add(candidate)
        return candidate
    index = 2
    while f"{candidate}_{index}" in used:
        index += 1
    candidate = f"{candidate}_{index}"
    used.add(candidate)
    return candidate


def normalize_modules(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("modules") if isinstance(payload.get("modules"), list) else []
    worldbook = payload.get("worldbook") if isinstance(payload.get("worldbook"), list) else []
    raw = list(raw) + [{**item, "module_type": item.get("module_type") or "background"} for item in worldbook if isinstance(item, dict)]
    seen: set[str] = set()
    modules: list[dict[str, Any]] = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            continue
        content = text(item.get("content") or item.get("text") or item.get("body"))
        summary = text(item.get("summary") or item.get("description"))
        if not content and not summary:
            issue("warn", f"modules[{index}]", "没有正文或摘要，已忽略")
            continue
        module_type = text(item.get("module_type") or item.get("card_type") or item.get("type")).lower()
        if module_type not in MODULE_TYPES:
            issue("warn", f"modules[{index}]", f"module_type={module_type or '空'} 无法识别，按 scene 处理")
            module_type = "scene"
        module_id = unique(text(item.get("id") or item.get("scene_id") or item.get("title")), seen, f"module_{index:03d}")
        keywords = [text(word) for word in item.get("keywords") or [] if text(word)]
        if not keywords:
            issue("warn", f"modules[{index}] {module_id}", "没有 keywords，导入后无法按词触发")
        modules.append(
            {
                **item,
                "id": module_id,
                "scene_id": module_id,
                "title": text(item.get("title") or item.get("name")) or f"模块 {index}",
                "module_type": module_type,
                "content": content or summary,
                "summary": summary,
                "keywords": keywords,
            }
        )
    if not modules:
        issue("error", "modules", "剧本包没有任何可用模块")
    return modules


def normalize_narrative(narrative: Any, modules: list[dict[str, Any]]) -> dict[str, Any]:
    source = narrative if isinstance(narrative, dict) else {}
    raw_nodes = source.get("nodes") if isinstance(source.get("nodes"), list) else []
    seen: set[str] = set()
    id_map: dict[str, str] = {}
    nodes: list[dict[str, Any]] = []
    kinds: dict[str, str] = {}
    for index, item in enumerate(raw_nodes, 1):
        if not isinstance(item, dict):
            continue
        raw_id = text(item.get("id") or item.get("node_id"))
        kind = text(item.get("kind") or item.get("type")).lower()
        kind = KIND_ALIASES.get(kind, kind)
        if kind not in NODE_KINDS:
            issue("warn", f"nodes[{index}]", f"kind={kind or '空'} 无法识别，已丢弃")
            continue
        node_id = unique(raw_id or text(item.get("title") or item.get("name")), seen, f"node_{index:03d}")
        if raw_id and raw_id not in id_map:
            id_map[raw_id] = node_id
        kinds[node_id] = kind
        nodes.append(
            {
                **item,
                "id": node_id,
                "kind": kind,
                "title": text(item.get("title") or item.get("name")) or node_id,
                "parent": text(item.get("parent")) or None,
            }
        )

    # 场景/结局模块必须有节点；AI 常漏掉，按模块标题认领或补齐。
    for module in modules:
        if text(module.get("module_type")) not in SCENE_LIKE:
            continue
        wanted = "ending" if module["module_type"] == "ending" else "location"
        target = next((node["id"] for node in nodes if node["id"] == module["id"]), "")
        if not target:
            key = re.sub(r"\W+", "", text(module.get("title")).lower())
            target = next(
                (node["id"] for node in nodes if node["kind"] in TREE_KINDS and re.sub(r"\W+", "", text(node.get("title")).lower()) == key),
                "",
            )
        if not target:
            target = unique(module["id"], seen, f"node_{len(nodes) + 1:03d}")
            kinds[target] = wanted
            nodes.append(
                {
                    "id": target,
                    "kind": wanted,
                    "title": module.get("title"),
                    "summary": module.get("summary"),
                    "keywords": list(module.get("keywords") or []),
                    "parent": None,
                    **({"scene_role": "ending"} if wanted == "ending" else {}),
                }
            )
            issue("warn", f"module {module['id']}", "缺少对应图谱节点，已自动补齐")
        else:
            for node in nodes:
                if node["id"] == target:
                    node["summary"] = node.get("summary") or module.get("summary") or ""
                    if wanted == "ending":
                        node["kind"] = "ending"
                        node["scene_role"] = "ending"
                    kinds[target] = node["kind"]
                    break
        module["scene_id"] = target

    for node in nodes:
        if node.get("parent"):
            node["parent"] = id_map.get(node["parent"], node["parent"])
        parent = node.get("parent")
        if parent and (parent not in kinds or kinds.get(parent) not in TREE_KINDS):
            issue("warn", f"node {node['id']}", f"parent={parent} 不是有效地点，已清空")
            node["parent"] = None

    raw_edges = source.get("edges") if isinstance(source.get("edges"), list) else []
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    linked_assets: set[str] = set()
    for index, item in enumerate(raw_edges, 1):
        if not isinstance(item, dict):
            continue
        from_raw = text(item.get("from") or item.get("from_id") or item.get("source"))
        to_raw = text(item.get("to") or item.get("to_id") or item.get("target"))
        if not from_raw or not to_raw:
            continue
        src, dst = id_map.get(from_raw, from_raw), id_map.get(to_raw, to_raw)
        if src not in kinds or dst not in kinds:
            issue("warn", f"edges[{index}]", f"端点不存在（{from_raw} → {to_raw}），已丢弃")
            continue
        if src == dst:
            issue("warn", f"edges[{index}]", "边指向自身，已丢弃")
            continue
        original = text(item.get("type")).lower().replace(" ", "_").replace("-", "_")
        edge_type = EDGE_ALIASES.get(original, original)
        if edge_type not in EDGE_TYPES:
            issue("warn", f"edges[{index}]", f"type={original or '空'} 无法识别，已丢弃")
            continue
        if original in REVERSED:
            src, dst = dst, src
        if edge_type == "contains" and kinds.get(src) in ASSET_KINDS and kinds.get(dst) in TREE_KINDS:
            src, dst = dst, src
        if edge_type == "relationship" and (kinds.get(src) != "npc" or kinds.get(dst) != "npc"):
            issue("warn", f"edges[{index}]", "relationship 必须连接两个 NPC，已丢弃")
            continue
        key = (src, dst, edge_type)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append({**item, "from": src, "to": dst, "type": edge_type})
        if edge_type == "contains" and kinds.get(src) in TREE_KINDS and kinds.get(dst) in ASSET_KINDS:
            linked_assets.add(dst)
        if edge_type == "inhabits" and kinds.get(src) in ASSET_KINDS and kinds.get(dst) in TREE_KINDS:
            linked_assets.add(src)

    for node in nodes:
        if node["kind"] in ASSET_KINDS and node["id"] in linked_assets:
            for edge in edges:
                if edge["type"] == "contains" and edge["to"] == node["id"]:
                    node["parent"] = edge["from"]
                elif edge["type"] == "inhabits" and edge["from"] == node["id"]:
                    node["parent"] = edge["to"]

    for node in nodes:
        if node["kind"] not in ASSET_KINDS or not node.get("parent"):
            continue
        if node["id"] in linked_assets:
            continue
        key = (node["parent"], node["id"], "contains")
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append({"from": node["parent"], "to": node["id"], "type": "contains", "hard": False, "label": "", "source": "derived"})

    if not any(kind in TREE_KINDS for kind in kinds.values()):
        issue("error", "narrative.nodes", "没有任何地点节点")
    if not any(kind == "ending" for kind in kinds.values()):
        issue("warn", "narrative.nodes", "没有结局节点，剧情可能无法收束")

    start_raw = source.get("start") if isinstance(source.get("start"), dict) else {}
    start_id = text(start_raw.get("location_id") or source.get("start_location"))
    start_id = id_map.get(start_id, start_id)
    if start_id and kinds.get(start_id) not in TREE_KINDS:
        issue("warn", "narrative.start", f"start={start_id} 不是地点节点，已重选")
        start_id = ""
    if not start_id:
        entries = [node["id"] for node in nodes if node["kind"] == "location" and not node.get("parent")]
        entries = entries or [node["id"] for node in nodes if node["kind"] in TREE_KINDS]
        start_id = entries[0] if entries else ""
    start = {"location_id": start_id} if start_id else {}

    topology = text(source.get("topology")).lower()
    if topology not in {"linear", "hub", "sandbox", "hybrid"}:
        topology = "hybrid"
    return {
        "scenario_id": text((source.get("scenario_id"))),
        "scenario_version": text(source.get("scenario_version")) or "1.0.0",
        "schema_version": 2,
        "topology": topology,
        "nodes": nodes,
        "edges": edges,
        "start": start,
        "meta": dict(source.get("meta")) if isinstance(source.get("meta"), dict) else {},
    }


# ---------------------------------------------------------------------------
# 触发器（triggers[]）：归一化后投影到场景模块与图谱
#
# 契约与站内 ``backend/trpg_server/scenario_triggers.py`` 保持一致，但这里**不 import
# 后端**——这个脚本要能脱离站点独立运行（作者在自己的 AI 助手里跑）。两条必须同步的
# 规则：
#
#   1. 运行时触发器目录只遍历 ``module_type == "scene"`` 的模块，
#      所以顶层 ``triggers[]`` 必须投影进 ``modules[<scene>].triggers[]``；
#   2. 自动揭示（进入地点/拿到物品/检定成功）只读 ``narrative.json`` 的
#      ``triggers[]``，纯文本触发器要再投影一份。
#
# 少了这一步，走 zip 打包路径（build_package.py → .veil-scenario.zip）的剧本包
# 导入后触发器全部消失：包里的 scenario.json 只带模块，顶层 triggers 不进包。
# ---------------------------------------------------------------------------


_TRIGGER_ID_CLEAN = re.compile(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+")


def _trigger_slug(value: Any, fallback: str) -> str:
    """触发器 id 归一化，与站内 ``slugify_id`` 一致（保留大小写、``-``/``_`` 与中文）。

    和模块 id 用的 :func:`slug` 故意不同：模块 id 全小写是为了让 scene_id 引用稳定，
    而触发器 id 要与站内投影保持逐字节一致，否则同一份 `.veil-scenario.json` 走直接
    导入时会出现「模块上一条 + 顶层再投影一条」的重复条目。
    """
    cleaned = _TRIGGER_ID_CLEAN.sub("_", text(value)).strip("_")
    return cleaned or fallback


def _module_keys(module: dict[str, Any]) -> list[str]:
    return [key for key in (text(module.get("id")), text(module.get("scene_id"))) if key]


def _scene_modules(modules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """运行时目录只读场景模块，触发器必须落在这些模块上。"""
    return [module for module in modules if text(module.get("module_type")) == "scene"]


def _find_module(modules: list[dict[str, Any]], key: Any) -> dict[str, Any] | None:
    wanted = text(key)
    if not wanted:
        return None
    for module in modules:
        if wanted in _module_keys(module):
            return module
    return None


def _coerce_bool(value: Any, default: bool = True) -> tuple[bool, bool]:
    """返回 ``(布尔值, 输入是否合法)``；无法识别时用默认值，由调用方记 WARN。"""
    if value is None:
        return default, True
    if isinstance(value, bool):
        return value, True
    lowered = text(value).lower()
    if lowered in {"true", "1", "yes", "on"}:
        return True, True
    if lowered in {"false", "0", "no", "off"}:
        return False, True
    return default, False


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _asset_is_unsafe(asset: str) -> bool:
    """只有包内相对路径能被复制进 ``trigger-content/``；绝对路径与 ``..`` 复制不到。"""
    normalized = asset.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return True
    return ".." in normalized.split("/")


def normalize_condition(raw: Any, *, scene_id: str, trigger_id: str, where: str) -> dict[str, Any]:
    """把 ``condition`` 收敛成 ``{"kind": enter|item|check|manual, ...}``。

    抽不准（缺地点/物品/技能）一律降级成 ``manual`` 并把原文写进 ``note``：
    猜错条件会让 KP 在错误的时机揭示线索，比「让 KP 自己判断」更糟。
    """
    if isinstance(raw, dict):
        data = dict(raw)
    elif text(raw):
        data = {"kind": "manual", "note": text(raw)}
    else:
        data = {}

    note = text(data.get("note") or data.get("natural_language") or data.get("description"))
    kind = text(data.get("kind") or data.get("type")).lower()
    if kind and kind not in TRIGGER_CONDITION_KINDS:
        issue(
            "warn",
            where,
            f"condition.kind={kind} 无法识别（只支持 enter/item/check/manual），已按 manual 处理",
        )
        kind = "manual"
    if not kind:
        kind = "manual"

    if kind == "enter":
        location = text(data.get("location") or data.get("location_id") or data.get("scene_id")) or scene_id
        if location:
            condition: dict[str, Any] = {"kind": "enter", "location": location}
            if note:
                condition["note"] = note
            return condition
        issue("warn", where, "condition.kind=enter 但没有地点，已按 manual 处理")

    if kind == "item":
        item = text(data.get("item") or data.get("item_name") or data.get("object"))
        if item:
            condition = {"kind": "item", "item": item}
            if note:
                condition["note"] = note
            return condition
        issue("warn", where, "condition.kind=item 但没有物品名，已按 manual 处理")

    if kind == "check":
        raw_check = data.get("check")
        if isinstance(raw_check, dict):
            skill = text(raw_check.get("skill") or raw_check.get("name"))
            result = text(raw_check.get("result") or raw_check.get("outcome")).lower() or "success"
        else:
            skill = text(raw_check)
            result = text(data.get("result")).lower() or "success"
        if skill:
            condition = {"kind": "check", "check": {"skill": skill, "result": result}}
            if note:
                condition["note"] = note
            return condition
        issue("warn", where, "condition.kind=check 但没有技能名，已按 manual 处理")

    manual: dict[str, Any] = {"kind": "manual"}
    if note:
        manual["note"] = note
    return manual


def describe_condition(condition: dict[str, Any]) -> str:
    """把结构化条件写成给 KP 看的一句话（落进模块触发器的 ``condition`` 字段）。"""
    kind = text(condition.get("kind")) or "manual"
    if kind == "enter":
        return f"进入「{text(condition.get('location')) or '本场景'}」时揭示"
    if kind == "item":
        return f"获得物品「{text(condition.get('item'))}」后揭示"
    if kind == "check":
        check = condition.get("check") if isinstance(condition.get("check"), dict) else {}
        skill = text(check.get("skill")) or "检定"
        result = text(check.get("result")).lower() or "success"
        return f"「{skill}」{TRIGGER_CHECK_RESULT_LABELS.get(result, result)}后揭示"
    return text(condition.get("note")) or "KP 判断条件成立时揭示"


def _trigger_keyword(condition: dict[str, Any], display_name: str) -> str:
    """模块触发器的 ``keyword`` 不能为空（站内 normalize_trigger 会丢弃空 keyword 的条目）。"""
    kind = text(condition.get("kind"))
    if kind == "item":
        return text(condition.get("item")) or display_name
    if kind == "check":
        check = condition.get("check") if isinstance(condition.get("check"), dict) else {}
        return text(check.get("skill")) or display_name
    return display_name


def module_trigger(item: dict[str, Any]) -> dict[str, Any]:
    """``scenario.json`` 里 ``modules[].triggers[]`` 的形状（站内 normalize_trigger 认识它）。"""
    trigger: dict[str, Any] = {
        "id": text(item.get("id")),
        "keyword": text(item.get("keyword")) or text(item.get("display_name")),
        "display_name": text(item.get("display_name")),
        "condition": describe_condition(item.get("condition") if isinstance(item.get("condition"), dict) else {}),
        "content_mode": text(item.get("content_mode")) or "text",
        "visibility": TRIGGER_AUDIENCE_VISIBILITY.get(text(item.get("audience")), "player_visible"),
        "repeatable": not bool(item.get("once", True)),
        "spoiler_level": max(0, min(5, _to_int(item.get("spoiler_level"), 0))),
    }
    if text(item.get("content")):
        trigger["content"] = text(item.get("content"))
    if text(item.get("asset")):
        trigger["asset"] = text(item.get("asset"))
    if text(item.get("template")):
        trigger["template"] = text(item.get("template"))
    return trigger


def narrative_trigger_spec(item: dict[str, Any]) -> dict[str, Any] | None:
    """``narrative.json`` 的触发器规格；只投影纯文本（自动揭示把正文直接发给玩家）。"""
    if text(item.get("content_mode")) != "text":
        return None
    content = text(item.get("content"))
    if not content:
        return None
    condition = item.get("condition") if isinstance(item.get("condition"), dict) else {}
    kind = text(condition.get("kind")) or "manual"
    spec: dict[str, Any] = {
        "id": text(item.get("id")),
        "label": text(item.get("display_name")) or text(item.get("id")),
        "content": content,
        "visibility": TRIGGER_AUDIENCE_VISIBILITY.get(text(item.get("audience")), "player_visible"),
        "once": bool(item.get("once", True)),
        "spoiler_level": max(0, min(5, _to_int(item.get("spoiler_level"), 0))),
    }
    if kind == "enter":
        spec["binding"] = {
            "kind": "enter",
            "location_id": text(condition.get("location")) or text(item.get("scene_id")),
        }
        return spec
    if kind == "item" and text(condition.get("item")):
        spec["binding"] = {"kind": "manual"}
        spec["condition"] = {"item": text(condition.get("item"))}
        return spec
    if kind == "check" and isinstance(condition.get("check"), dict):
        spec["binding"] = {"kind": "manual"}
        spec["condition"] = {"check": dict(condition["check"])}
        return spec
    spec["binding"] = {"kind": "manual"}
    spec["condition"] = {"note": text(condition.get("note")) or text(item.get("display_name"))}
    return spec


def _normalize_trigger(
    raw: dict[str, Any],
    *,
    index: int,
    modules: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    used_ids: set[str],
) -> dict[str, Any] | None:
    display_name = text(raw.get("display_name") or raw.get("name") or raw.get("title"))
    trigger_id = _trigger_slug(text(raw.get("id") or raw.get("trigger_id")) or display_name, f"trg_{index:03d}")
    where = f"triggers[{index}] {trigger_id}"
    if trigger_id in used_ids:
        issue("error", where, f"触发器 id 重复：{trigger_id}；同一 id 只能定义一次，这条已丢弃")
        return None
    if not display_name:
        display_name = trigger_id

    content_mode = text(raw.get("content_mode") or raw.get("mode")).lower()
    content = text(raw.get("content") or raw.get("text") or raw.get("body"))
    asset = text(raw.get("asset") or raw.get("asset_path") or raw.get("file"))
    if not content_mode:
        content_mode = "image" if asset and not content else "text"
    if content_mode not in TRIGGER_CONTENT_MODES:
        issue("error", where, f"content_mode={content_mode} 无效（只支持 text/image/file），这条已丢弃")
        return None
    if content_mode == "text":
        if not content:
            issue(
                "error",
                where,
                "content_mode=text 但没有 content；纯文字线索必须写正文，图片/文件请改 content_mode 并给 asset",
            )
            return None
        if asset:
            issue("warn", where, f"text 模式的 asset={asset} 已忽略（正文里放不下附件）")
            asset = ""
    else:
        if not asset:
            issue(
                "error",
                where,
                f"content_mode={content_mode} 但没有 asset；写包内相对路径（如 assets/letter.png），"
                "并确认该文件在 --assets 目录里",
            )
            return None
        if _asset_is_unsafe(asset):
            issue(
                "error",
                where,
                f"asset={asset} 必须是包内相对路径（不能绝对路径、不能含 ..），"
                "否则发布时复制不进 trigger-content/",
            )
            return None
        content = text(raw.get("content"))

    audience = text(raw.get("audience") or raw.get("visibility")).lower()
    if audience in {"player_visible", "public"}:
        audience = "player"
    elif audience in {"kp", "kp_only", "gm_only"}:
        audience = "kp_only"
    if audience not in TRIGGER_AUDIENCE_VISIBILITY:
        if audience:
            issue("warn", where, f"audience={audience} 无效（只支持 player/kp_only），已按 player 处理")
        audience = "player"

    once, once_ok = _coerce_bool(raw.get("once"), True)
    if not once_ok:
        issue("warn", where, f"once 必须是布尔值（收到 {text(raw.get('once'))}），已按 true 处理")
        once = True

    # 落点：运行时目录按 scene 模块遍历，触发器挂在 clue/handout/item 模块上等于不存在。
    declared = text(raw.get("scene_id") or raw.get("module_id"))
    module = _find_module(scenes, declared)
    if module is None:
        if not declared:
            issue("error", where, "必须声明 scene_id 或 module_id（指向所属的场景模块），这条已丢弃")
            return None
        if not scenes:
            issue(
                "error",
                where,
                "本剧本没有任何场景模块（module_type=scene），触发器无处可挂；"
                "先补一个 scene 模块再写触发器",
            )
            return None
        if _find_module(modules, declared) is None:
            issue(
                "error",
                where,
                f"引用的 scene_id/module_id「{declared}」不存在（这里要填**模块 id**，不是模块的 scene_id 字段），这条已丢弃",
            )
            return None
        raw_condition = raw.get("condition") if isinstance(raw.get("condition"), dict) else {}
        module = (
            _find_module(scenes, raw_condition.get("location") or raw_condition.get("location_id"))
            or scenes[0]
        )
        issue(
            "warn",
            where,
            f"原挂在不参与运行时目录的模块「{declared}」上，已改挂到场景"
            f"「{text(module.get('title')) or module.get('id')}」；"
            "建议把 scene_id 直接写成该线索被发现时所在的场景",
        )

    scene_id = text(module.get("scene_id") or module.get("id"))
    condition = normalize_condition(raw.get("condition"), scene_id=scene_id, trigger_id=trigger_id, where=where)
    keyword = text(raw.get("keyword")) or _trigger_keyword(condition, display_name)
    used_ids.add(trigger_id)
    return {
        "id": trigger_id,
        "module_id": text(module.get("id")),
        "scene_id": scene_id,
        "display_name": display_name[:120],
        "condition": condition,
        "content_mode": content_mode,
        "content": content,
        "asset": asset,
        "audience": audience,
        "once": once,
        "spoiler_level": max(0, min(5, _to_int(raw.get("spoiler_level"), 0))),
        "template": text(raw.get("template"))[:60],
        "keyword": keyword[:60] or display_name[:60],
    }


def normalize_triggers(raw_items: Any, modules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把剧本包顶层 ``triggers[]`` 归一化成「已落在场景模块上」的触发器。

    ``None``/非列表按空数组处理（旧包行为不变）。``level == "error"`` 的那些条目
    会被丢弃并记 ERROR——交付前必须清零，否则站内导入同样会拒绝它们。
    """
    if not isinstance(raw_items, (list, tuple)):
        return []
    scenes = _scene_modules(modules)
    triggers: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    seen_names: dict[str, str] = {}
    for index, raw in enumerate(raw_items, 1):
        where = f"triggers[{index}]"
        if not isinstance(raw, dict):
            issue("warn", where, "不是对象，已忽略")
            continue
        if len(triggers) >= TRIGGER_MAX:
            issue("warn", where, f"触发器超过上限 {TRIGGER_MAX} 条，其余已忽略")
            break
        item = _normalize_trigger(raw, index=index, modules=modules, scenes=scenes, used_ids=used_ids)
        if item is None:
            continue
        # 同一条线索写了两遍（同一封信用不同 id）：保留第一条，避免 KP 目录出现重复条目。
        name_key = text(item["display_name"]).casefold()
        if name_key and name_key in seen_names:
            issue(
                "warn",
                where,
                f"与 {seen_names[name_key]} 同名（{item['display_name']}），已忽略重复项",
            )
            continue
        if name_key:
            seen_names[name_key] = item["id"]
        triggers.append(item)
    return triggers


def project_module_triggers(modules: list[dict[str, Any]], triggers: list[dict[str, Any]]) -> int:
    """把触发器按 ``module_id`` 追加进 ``modules[].triggers[]``，返回挂上的条数。

    这一步就是 zip 打包路径的唯一保险：``build_package.py`` 只写模块，不写顶层
    ``triggers``，漏了投影等于交付一个没有触发器的剧本包。
    """
    index: dict[str, dict[str, Any]] = {}
    for module in modules:
        if not isinstance(module, dict):
            continue
        for key in _module_keys(module):
            index.setdefault(key, module)
    attached = 0
    for item in triggers:
        module = index.get(text(item.get("module_id")))
        if module is None:
            continue
        existing = module.get("triggers")
        bucket = existing if isinstance(existing, list) else []
        known = {text(entry.get("id")) for entry in bucket if isinstance(entry, dict)}
        trigger = module_trigger(item)
        if trigger["id"] in known:
            continue
        bucket.append(trigger)
        module["triggers"] = bucket
        attached += 1
    return attached


def project_narrative_triggers(narrative: dict[str, Any], triggers: list[dict[str, Any]]) -> int:
    """把纯文本触发器投影成 ``narrative.json`` 的 ``triggers[]``（自动揭示读这里）。"""
    existing = narrative.get("triggers") if isinstance(narrative.get("triggers"), list) else []
    known = {text(entry.get("id")) for entry in existing if isinstance(entry, dict)}
    projected: list[dict[str, Any]] = []
    for item in triggers:
        spec = narrative_trigger_spec(item)
        if spec is None or text(spec.get("id")) in known:
            continue
        projected.append(spec)
    if projected:
        narrative["triggers"] = list(existing) + projected
    return len(projected)


def apply_triggers(
    bundle: dict[str, Any],
    modules: list[dict[str, Any]],
    narrative: dict[str, Any],
) -> list[dict[str, Any]]:
    """归一化顶层 ``triggers[]`` 并投影到场景模块与图谱，返回归一化后的触发器列表。

    必须在 ``normalize_narrative`` 之后调用：场景模块的 ``scene_id`` 到那时才被
    改写成真实的地点节点 id，``enter`` 条件的默认地点要跟着它走。
    """
    triggers = normalize_triggers(bundle.get("triggers"), modules)
    if not triggers:
        return triggers
    attached = project_module_triggers(modules, triggers)
    if attached < len(triggers):
        issue("error", "triggers", f"{len(triggers) - attached} 条触发器没能挂到任何场景模块，导入后会丢")
    project_narrative_triggers(narrative, triggers)
    return triggers


# ---------------------------------------------------------------------------
# 预设角色卡（preset_characters[]）
#
# Excel 人物卡（.xlsx/.xlsm）不是普通补充材料：它们解析出来是**站内角色卡**，随
# ``scenario.json`` 的 ``preset_characters[]`` 进包，成为房间开局的待选卡。既不进
# 模块、不进知识块、也不生成触发器——一旦混进正文，AI KP 就能在任何检索路径上看到
# 玩家的角色卡，剧透与数值污染都从这里开始。
#
# 字段口径与站内 ``backend/trpg_server/ruleset/coc7/xlsx_import.py::parse_coc7_xlsx``
# 一致（见 references/bundle-schema.md 的「preset_characters」表）；打包环境没有
# xlsx 解析能力时，用 ``{"name": "<文件名>", "unparsed": true}`` 占位，由站内再解析，
# **不要静默丢掉这份材料**。
# ---------------------------------------------------------------------------


def normalize_preset_characters(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    """归一化顶层 ``preset_characters[]``，返回可直接写进 ``scenario.json`` 的卡列表。

    规则（与站内 ``normalize_preset_characters`` 同口径，但这里**会记 issue**）：

    - 卡必须是对象且有非空 ``name``：没有名字的卡在选卡列表里无法显示，记 **ERROR**
      并丢弃——不能让一张人物卡悄无声息地消失；
    - 缺 ``id`` 时按位置补 ``preset_01`` 这样的稳定 id（记 WARN）：同一份包每次读出的
      id 必须一样，房间侧的绑定就靠它；
    - ``id`` 重复记 **ERROR** 并丢弃后出现的那张：房间按 id 绑定，两张同号卡会混成
      一张，与其让它们互相覆盖，不如交回作者改个 id 再交付。

    ``scenario.preset_characters`` 也认（有人把卡写进 scenario 子对象里），顶层优先；
    两者都没有时返回空列表，旧包行为不变。
    """
    raw = bundle.get("preset_characters")
    if raw is None:
        scenario = bundle.get("scenario") if isinstance(bundle.get("scenario"), dict) else {}
        raw = scenario.get("preset_characters")
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        issue(
            "error",
            "preset_characters",
            f"必须是数组（每个元素是一张角色卡对象），收到 {type(raw).__name__}，已忽略整块",
        )
        return []

    cards: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, item in enumerate(raw, 1):
        where = f"preset_characters[{index}]"
        if not isinstance(item, dict):
            issue("error", where, "不是对象，已丢弃（每张卡是一个角色卡 JSON 对象）")
            continue
        name = text(item.get("name"))[:PRESET_NAME_MAX]
        if not name:
            issue(
                "error",
                where,
                "缺少 name，已丢弃：站内选卡列表按 name 显示，无名卡导入后也无法使用",
            )
            continue
        card = dict(item)
        card["name"] = name
        card_id = text(item.get("id"))
        if not card_id:
            card_id = f"{PRESET_ID_PREFIX}{index:02d}"
            issue(
                "warn",
                where,
                f"缺少 id，已按位置补成 {card_id}（房间按这个 id 绑定预设卡；"
                "想固定下来就把 id 写进卡里）",
            )
        if card_id in used:
            issue(
                "error",
                where,
                f"id 与前面的卡重复（{card_id}），已丢弃这张：房间按 id 绑定，"
                "两张同号卡会混成一张",
            )
            continue
        used.add(card_id)
        card["id"] = card_id
        if card.get("unparsed"):
            issue(
                "warn",
                where,
                f"「{name}」只有文件名、没有卡面数据（unparsed）：站内导入后需要人工补，"
                "有 xlsx 解析环境时应解析成完整角色卡",
            )
        cards.append(card)
    return cards


def trigger_stats(modules: list[dict[str, Any]]) -> dict[str, int]:
    """交付报告用的计数：场景 / 触发器 / KP 资料 / 玩家 handout。"""
    triggers = sum(
        len(module.get("triggers") or [])
        for module in modules
        if isinstance(module.get("triggers"), list)
    )
    return {
        "modules": len(modules),
        "scenes": sum(1 for module in modules if text(module.get("module_type")) == "scene"),
        "triggers": triggers,
        "kp_only_modules": sum(
            1 for module in modules if text(module.get("visibility")).lower() in {"kp", "kp_only"}
        ),
        "handout_modules": sum(
            1 for module in modules if text(module.get("module_type")) in {"handout", "clue"}
        ),
    }


def quality_checks(bundle: dict[str, Any]) -> None:
    narrative = bundle.get("narrative") or {}
    nodes = narrative.get("nodes") or []
    edges = narrative.get("edges") or []
    tree_ids = {node["id"] for node in nodes if node["kind"] in TREE_KINDS}
    asset_ids = {node["id"] for node in nodes if node["kind"] in ASSET_KINDS}

    # 地点孤岛：地点之间没有任何 adjacent/portal/leads_to/next。
    connected: set[str] = set()
    for edge in edges:
        if edge.get("type") in {"adjacent", "portal", "leads_to", "next"} and edge.get("from") in tree_ids and edge.get("to") in tree_ids:
            connected.add(edge["from"])
            connected.add(edge["to"])
    isolated = sorted(tree_ids - connected)
    if len(tree_ids) > 1 and isolated:
        issue("warn", "narrative.edges", f"这些地点没有任何地点间连接：{', '.join(isolated[:8])}")

    # 资产没有所属地点：物品在哪个地点这一点缺失后，KP 无法判断能否取用。
    orphans = sorted(asset_id for asset_id in asset_ids if not any(
        (edge.get("type") == "contains" and edge.get("to") == asset_id)
        or (edge.get("type") == "inhabits" and edge.get("from") == asset_id)
        for edge in edges
    ))
    if orphans:
        issue("warn", "narrative.edges", f"这些物品/NPC 没有所属地点或驻留关系：{', '.join(orphans[:8])}")

    scenes = [module for module in bundle.get("modules") or [] if text(module.get("module_type")).lower() in {"scene", "ending"}]
    story_assets = {node["id"] for node in nodes if node["kind"] in {"npc", "item", "clue"}}
    if scenes and not story_assets:
        issue("warn", "narrative.nodes", "整份剧本没有 npc/item/clue 节点，图谱只剩地点；请补出场景里的 NPC、物品与线索。")

    generic = {"调查", "房间", "地点", "玩家", "游戏", "剧本", "故事", "场景", "之后", "然后", "这里"}
    for module in bundle.get("modules") or []:
        words = [text(word) for word in module.get("keywords") or []]
        hits = [word for word in words if word in generic]
        if hits:
            issue("warn", f"module {module.get('id')}", f"关键词含通用词：{', '.join(hits)}")

    # 模块里直接写的触发器（不经顶层 triggers[]）也必须能过站内 normalize_trigger：
    # 缺 id 或缺 keyword 的条目会被静默丢弃，导入后 KP 就少一条线索。
    for module in bundle.get("modules") or []:
        raw_triggers = module.get("triggers")
        if not isinstance(raw_triggers, list):
            continue
        for index, trigger in enumerate(raw_triggers, 1):
            if not isinstance(trigger, dict):
                issue("warn", f"module {module.get('id')} triggers[{index}]", "不是对象，站内导入会丢弃")
            elif not text(trigger.get("id")) or not text(trigger.get("keyword")):
                issue(
                    "warn",
                    f"module {module.get('id')} triggers[{index}]",
                    "缺 id 或 keyword，站内 normalize_trigger 会静默丢弃这条触发器",
                )

    # 触发器为空时主动提示：没有触发器，KP 只能靠对话硬答，主动揭示这条路是断的。
    if (bundle.get("modules") or []) and not trigger_stats(bundle.get("modules") or [])["triggers"]:
        issue("warn", "triggers", "剧本没有任何触发器，KP 无法按线索主动揭示 handout 与真相")


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 / 修复剧本包")
    parser.add_argument("bundle", help="剧本包 JSON 路径")
    parser.add_argument("--fix", action="store_true", help="写出归一化后的剧本包")
    parser.add_argument("-o", "--output", help="--fix 的输出路径")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出检查结果")
    args = parser.parse_args()

    path = Path(args.bundle)
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        print(f"读取失败：{exc}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}", file=sys.stderr)
        return 2
    if not isinstance(payload, dict):
        print("剧本包必须是一个 JSON 对象", file=sys.stderr)
        return 2
    bundle = payload.get("bundle") if isinstance(payload.get("bundle"), dict) else payload
    if text(bundle.get("format")) not in {"", FORMAT}:
        issue("warn", "format", f"format={bundle.get('format')} 不是 {FORMAT}")

    scenario = dict(bundle.get("scenario")) if isinstance(bundle.get("scenario"), dict) else {}
    if not text(scenario.get("title")):
        issue("error", "scenario.title", "缺少剧本标题")
    modules = normalize_modules(bundle)
    narrative = normalize_narrative(bundle.get("narrative"), modules)
    triggers = apply_triggers(bundle, modules, narrative)
    preset_characters = normalize_preset_characters(bundle)
    result = {
        "format": FORMAT,
        "format_version": VERSION,
        "scenario": {
            **scenario,
            "modules": modules,
            # 预设角色卡随 scenario 一起写成 zip 包里的 scenario.json（顶层字段留作
            # 中间产物，方便阅读与二次打包）。
            **({"preset_characters": preset_characters} if preset_characters else {}),
        },
        "modules": modules,
        "narrative": narrative,
        "preset_characters": preset_characters,
        # 顶层 triggers 保留在修复结果里：站内 .veil-scenario.json 直接导入路径也读它，
        # 模块上的投影由 apply_module_triggers 按 id 去重，不会变成两份。
        "triggers": triggers,
        "exclusions": [item for item in bundle.get("exclusions") or [] if isinstance(item, dict)],
        "analysis": dict(bundle.get("analysis")) if isinstance(bundle.get("analysis"), dict) else {},
    }
    quality_checks(result)

    errors = [item for item in issues if item["level"] == "error"]
    warns = [item for item in issues if item["level"] == "warn"]
    stats = {
        **trigger_stats(modules),
        "nodes": len(narrative["nodes"]),
        "edges": len(narrative["edges"]),
        "preset_characters": len(preset_characters),
    }
    if args.json:
        print(json.dumps({"errors": errors, "warnings": warns, "stats": stats}, ensure_ascii=False, indent=2))
    else:
        print(
            f"模块 {stats['modules']}（场景 {stats['scenes']}），节点 {stats['nodes']}，"
            f"边 {stats['edges']}，触发器 {stats['triggers']}，"
            f"预设角色卡 {stats['preset_characters']}"
        )
        for item in errors + warns:
            print(f"[{item['level'].upper():5}] {item['where']}: {item['message']}")
        print(f"ERROR {len(errors)} / WARN {len(warns)}")

    if args.fix:
        output = Path(args.output) if args.output else path.with_name(f"{path.stem}.fixed.json")
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写出：{output}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
