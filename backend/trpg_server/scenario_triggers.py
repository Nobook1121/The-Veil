"""触发器契约：剧本包的 ``triggers[]`` → 运行时可读的两处落盘位置。

运行时只读两处，本模块**不发明第三种形状**：

1. ``scenario.json`` 的 ``modules[<scene>].triggers[]``：
   :func:`trpg_server.scenario_store.iter_scenario_trigger_catalog` 据此告诉 KP
   「本场景有哪些可交付的线索」，:func:`trpg_server.scenario_store.build_trigger_message`
   据此把正文/插图发给玩家——KP 的 ``trigger.request`` 走的就是这里；
2. ``narrative.json`` 的 ``triggers[]``（``NarrativeBundle.triggers``）：
   ``TriggerResolver`` 据此判定 ``auto_kind``，进入地点 / 拿到物品 / 检定成功时由
   服务端自动揭示，不依赖模型自觉。

同一份 ``triggers[]`` 同时投影到这两处，id 保持一致：目录里叫 ``trg_cellar_letter``
的条目，自动揭示出来的也是它。图片/文件型触发器只投影到目录那一处——自动揭示需要
把正文直接塞进消息，而 asset 的站内 URL 要等 ``load_scenario_record`` 铺完文件才有。

字段契约见 ``skills/scenario-import/references/bundle-schema.md`` 的 ``triggers[]``。
"""
from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
from typing import Any, Iterable, Mapping

from trpg_server.agents.narrative.model import ASSET_KINDS, slugify_id
from trpg_server.security import normalize_filename, safe_join

logger = logging.getLogger(__name__)

# 条件种类：前三类能被服务端事实直接判定（自动揭示），其余一律 manual。
CONDITION_KINDS = ("enter", "item", "check", "manual")
AUTO_KINDS = ("enter", "item", "check")
CONTENT_MODES = ("text", "image", "file")
# audience → 落盘 visibility（``normalize_trigger`` 只认这两个值）。
AUDIENCES = {"player": "player_visible", "kp_only": "kp_only"}

# 图片/文件触发器的附件目录，与 scenario_store.SCENARIO_TRIGGER_DIR_NAME 保持一致。
TRIGGER_CONTENT_DIR = "trigger-content"
# 一个剧本最多保留多少条触发器；超出只截断并记录，避免 AI 刷出几千条把目录撑爆。
MAX_TRIGGERS = 200
# 导入报告里最多带多少条 warning，避免把整份分析备注灌进任务记录。
MAX_REPORT_WARNINGS = 20

_CHECK_RESULT_LABELS = {
    "success": "成功",
    "fail": "失败",
    "failure": "失败",
    "hard": "困难成功",
    "extreme": "极难成功",
    "regular": "常规成功",
}

_NO_TRIGGER_WARNING = "本剧本没有提取到触发器，KP 将无法主动揭示线索"
_TRIGGER_FAILED_WARNING = "触发器提取阶段失败，本次导入未产出触发器；剧本其余内容不受影响"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_bool(value: Any, default: bool = True) -> tuple[bool, bool]:
    """返回 ``(布尔值, 输入是否合法)``；无法识别时用默认值并让调用方记录 warning。"""
    if value is None:
        return default, True
    if isinstance(value, bool):
        return value, True
    text = _text(value).lower()
    if text in {"true", "1", "yes", "on"}:
        return True, True
    if text in {"false", "0", "no", "off"}:
        return False, True
    return default, False


def _issue(code: str, message: str, *, level: str = "warn", target: str = "") -> dict[str, Any]:
    return {"code": code, "level": level, "message": message, "target": target}


# ---------------------------------------------------------------------------
# 条件
# ---------------------------------------------------------------------------


def normalize_condition(raw: Any, *, scene_id: str, trigger_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把 ``condition`` 收敛成 ``{"kind": enter|item|check|manual, ...}``。

    抽不准（缺地点/物品/技能）一律降级成 ``manual`` 并把原文写进 ``note``：
    猜错条件会让 KP 在错误的时机揭示线索，比「让 KP 自己判断」更糟。
    """
    issues: list[dict[str, Any]] = []
    if isinstance(raw, Mapping):
        data = dict(raw)
    elif _text(raw):
        data = {"kind": "manual", "note": _text(raw)}
    else:
        data = {}

    note = _text(data.get("note") or data.get("natural_language") or data.get("description"))
    kind = _text(data.get("kind") or data.get("type")).lower()
    if kind and kind not in CONDITION_KINDS:
        issues.append(
            _issue(
                "trigger.condition_kind",
                f"触发器 {trigger_id} 的 condition.kind={kind} 无法识别（只支持 enter/item/check/manual），已按 manual 处理。",
                target=trigger_id,
            )
        )
        kind = "manual"
    if not kind:
        kind = "manual"

    if kind == "enter":
        location = _text(data.get("location") or data.get("location_id") or data.get("scene_id")) or scene_id
        if not location:
            issues.append(
                _issue(
                    "trigger.condition_enter",
                    f"触发器 {trigger_id} 声明 enter 条件但没有地点，已按 manual 处理。",
                    target=trigger_id,
                )
            )
        else:
            condition: dict[str, Any] = {"kind": "enter", "location": location}
            if note:
                condition["note"] = note
            return condition, issues

    if kind == "item":
        item = _text(data.get("item") or data.get("item_name") or data.get("object"))
        if not item:
            issues.append(
                _issue(
                    "trigger.condition_item",
                    f"触发器 {trigger_id} 声明 item 条件但没有物品名，已按 manual 处理。",
                    target=trigger_id,
                )
            )
        else:
            condition = {"kind": "item", "item": item}
            if note:
                condition["note"] = note
            return condition, issues

    if kind == "check":
        raw_check = data.get("check")
        if isinstance(raw_check, Mapping):
            skill = _text(raw_check.get("skill") or raw_check.get("name"))
            result = _text(raw_check.get("result") or raw_check.get("outcome")).lower() or "success"
        else:
            skill = _text(raw_check)
            result = _text(data.get("result")).lower() or "success"
        if not skill:
            issues.append(
                _issue(
                    "trigger.condition_check",
                    f"触发器 {trigger_id} 声明 check 条件但没有技能名，已按 manual 处理。",
                    target=trigger_id,
                )
            )
        else:
            condition = {"kind": "check", "check": {"skill": skill, "result": result}}
            if note:
                condition["note"] = note
            return condition, issues

    manual: dict[str, Any] = {"kind": "manual"}
    if note:
        manual["note"] = note
    return manual, issues


def describe_condition(condition: Mapping[str, Any] | None) -> str:
    """把结构化条件写成给 KP 看的一句话（落进 ``triggers[].condition``）。"""
    data = condition if isinstance(condition, Mapping) else {}
    kind = _text(data.get("kind")) or "manual"
    if kind == "enter":
        return f"进入「{_text(data.get('location')) or '本场景'}」时揭示"
    if kind == "item":
        return f"获得物品「{_text(data.get('item'))}」后揭示"
    if kind == "check":
        check = data.get("check") if isinstance(data.get("check"), Mapping) else {}
        skill = _text(check.get("skill")) or "检定"
        result = _text(check.get("result")).lower() or "success"
        return f"「{skill}」{_CHECK_RESULT_LABELS.get(result, result)}后揭示"
    return _text(data.get("note")) or "KP 判断条件成立时揭示"


def _keyword_for(condition: Mapping[str, Any], display_name: str) -> str:
    """``normalize_trigger`` 要求 keyword 非空；用条件里最像「触发词」的东西。"""
    kind = _text(condition.get("kind"))
    if kind == "item":
        return _text(condition.get("item")) or display_name
    if kind == "check":
        check = condition.get("check") if isinstance(condition.get("check"), Mapping) else {}
        return _text(check.get("skill")) or display_name
    return display_name


# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------


def _scene_modules(modules: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """运行时目录只读 ``module_type == "scene"`` 的模块，触发器必须落在这些模块上。"""
    return [
        module
        for module in modules
        if isinstance(module, Mapping) and _text(module.get("module_type")) == "scene"
    ]


def _module_keys(module: Mapping[str, Any]) -> set[str]:
    return {key for key in (_text(module.get("id")), _text(module.get("scene_id"))) if key}


def _find_scene(modules: Iterable[Mapping[str, Any]], key: str) -> Mapping[str, Any] | None:
    wanted = _text(key)
    if not wanted:
        return None
    for module in modules:
        if wanted in _module_keys(module):
            return module
    return None


def _normalize_one(
    raw: Mapping[str, Any],
    *,
    index: int,
    modules: list[Mapping[str, Any]],
    scene_modules: list[Mapping[str, Any]],
    used_ids: set[str],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    issues: list[dict[str, Any]] = []
    display_name = _text(raw.get("display_name") or raw.get("name") or raw.get("title"))
    raw_id = _text(raw.get("id") or raw.get("trigger_id"))
    trigger_id = slugify_id(raw_id or display_name, prefix=f"trg_{index:03d}")
    if trigger_id in used_ids:
        issues.append(
            _issue(
                "trigger.duplicate_id",
                f"触发器 id 重复：{trigger_id}；同一 id 只能定义一次。",
                level="error",
                target=trigger_id,
            )
        )
        return None, issues
    if not display_name:
        display_name = trigger_id

    content_mode = _text(raw.get("content_mode") or raw.get("mode")).lower()
    content = _text(raw.get("content") or raw.get("text") or raw.get("body"))
    asset = _text(raw.get("asset") or raw.get("asset_path") or raw.get("file"))
    if not content_mode:
        content_mode = "image" if asset and not content else "text"
    if content_mode not in CONTENT_MODES:
        issues.append(
            _issue(
                "trigger.content_mode",
                f"触发器 {trigger_id} 的 content_mode={content_mode} 无效（只支持 text/image/file）。",
                level="error",
                target=trigger_id,
            )
        )
        return None, issues
    if content_mode == "text":
        if not content:
            issues.append(
                _issue(
                    "trigger.content_missing",
                    f"触发器 {trigger_id} 的 content_mode=text，但没有 content；"
                    "纯文字的线索必须写正文，图片/文件请改 content_mode 并给 asset。",
                    level="error",
                    target=trigger_id,
                )
            )
            return None, issues
        if asset:
            issues.append(
                _issue(
                    "trigger.asset_ignored",
                    f"触发器 {trigger_id} 是 text 模式，asset={asset} 已忽略。",
                    target=trigger_id,
                )
            )
            asset = ""
    else:
        if not asset:
            issues.append(
                _issue(
                    "trigger.asset_missing",
                    f"触发器 {trigger_id} 的 content_mode={content_mode}，但没有 asset；"
                    "图片/文件必须给包内相对路径（如 assets/letter.png）。",
                    level="error",
                    target=trigger_id,
                )
            )
            return None, issues
        content = _text(raw.get("content"))

    audience = _text(raw.get("audience") or raw.get("visibility")).lower()
    if audience in {"player_visible", "public"}:
        audience = "player"
    elif audience in {"kp", "kp_only", "gm_only"}:
        audience = "kp_only"
    if audience not in AUDIENCES:
        if audience:
            issues.append(
                _issue(
                    "trigger.audience",
                    f"触发器 {trigger_id} 的 audience={audience} 无效（只支持 player/kp_only），已按 player 处理。",
                    target=trigger_id,
                )
            )
        audience = "player"

    once, once_ok = _coerce_bool(raw.get("once"), True)
    if not once_ok:
        issues.append(
            _issue(
                "trigger.once",
                f"触发器 {trigger_id} 的 once 必须是布尔值（收到 {_text(raw.get('once'))}），已按 true 处理。",
                target=trigger_id,
            )
        )
        once = True

    # 落点：运行时目录按 scene 模块遍历，触发器挂到 clue/handout 模块上等于不存在。
    declared = _text(raw.get("scene_id") or raw.get("module_id"))
    module = _find_scene(scene_modules, declared)
    if module is None:
        if not declared:
            issues.append(
                _issue(
                    "trigger.no_target",
                    f"触发器 {trigger_id} 必须声明 scene_id 或 module_id（指向所属场景模块）。",
                    level="error",
                    target=trigger_id,
                )
            )
            return None, issues
        raw_condition = raw.get("condition") if isinstance(raw.get("condition"), Mapping) else {}
        non_scene_modules = [
            candidate
            for candidate in modules
            if isinstance(candidate, Mapping) and _text(candidate.get("module_type")) != "scene"
        ]
        if _find_scene(non_scene_modules, declared) is None:
            issues.append(
                _issue(
                    "trigger.unknown_module",
                    f"触发器 {trigger_id} 引用的 scene_id/module_id「{declared}」不存在（剧本里没有这个模块）。",
                    level="error",
                    target=declared,
                )
            )
            return None, issues
        if not scene_modules:
            issues.append(
                _issue(
                    "trigger.non_scene_module",
                    f"触发器 {trigger_id} 只能挂在场景模块上，但本剧本没有任何场景模块；"
                    "KP 的触发器目录按场景组织，没有场景就无处可挂。",
                    level="error",
                    target=declared,
                )
            )
            return None, issues
        # 挂在 clue/handout/item 模块上：运行时目录按 scene 模块遍历，读不到它。
        # 先看条件里的地点，再退回第一个场景——丢了这条线索代价更大，改挂至少还能取到。
        module = (
            _find_scene(scene_modules, raw_condition.get("location") or raw_condition.get("location_id"))
            or scene_modules[0]
        )
        issues.append(
            _issue(
                "trigger.moved_to_scene",
                f"触发器 {trigger_id} 原挂在不参与运行时目录的模块「{declared}」上，"
                f"已改挂到场景「{_text(module.get('title')) or _text(module.get('id'))}」；"
                "建议把 scene_id 直接写成该线索被发现时所在的场景。",
                target=trigger_id,
            )
        )

    scene_id = _text(module.get("scene_id") or module.get("id"))
    condition, condition_issues = normalize_condition(raw.get("condition"), scene_id=scene_id, trigger_id=trigger_id)
    issues.extend(condition_issues)

    keyword = _text(raw.get("keyword")) or _keyword_for(condition, display_name)
    item = {
        "id": trigger_id,
        "module_id": _text(module.get("id")),
        "scene_id": scene_id,
        "display_name": display_name[:120],
        "condition": condition,
        "content_mode": content_mode,
        "content": content,
        "asset": asset,
        "audience": audience,
        "once": once,
        "spoiler_level": max(0, min(5, _int(raw.get("spoiler_level"), 0))),
        "template": _text(raw.get("template"))[:60],
        "keyword": keyword[:60] or display_name[:60],
    }
    used_ids.add(trigger_id)
    return item, issues


def normalize_triggers(
    raw_items: Any,
    *,
    modules: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把剧本包的 ``triggers[]`` 归一化成「已落在场景模块上」的触发器。

    Args:
        raw_items: 剧本包顶层 ``triggers``；``None``/非列表按空数组处理（旧包行为不变）。
        modules: 已归一化的模块（含 ``id`` / ``scene_id`` / ``module_type``）。

    Returns:
        ``(triggers, issues)``；``issues`` 里 ``level == "error"`` 表示这条触发器被
        丢弃（调用方决定是整体报错还是降级成 warning）。
    """
    if not isinstance(raw_items, (list, tuple)):
        return [], []
    module_list = [item for item in modules if isinstance(item, Mapping)]
    scene_modules = _scene_modules(module_list)
    triggers: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    seen_names: dict[str, str] = {}
    for index, raw in enumerate(raw_items, 1):
        if not isinstance(raw, Mapping):
            issues.append(
                _issue("trigger.invalid", f"第 {index} 条触发器不是对象，已忽略。", target=str(index))
            )
            continue
        if len(triggers) >= MAX_TRIGGERS:
            issues.append(
                _issue(
                    "trigger.truncated",
                    f"触发器超过上限 {MAX_TRIGGERS} 条，其余已忽略。",
                    target=str(index),
                )
            )
            break
        item, item_issues = _normalize_one(
            raw,
            index=index,
            modules=module_list,
            scene_modules=scene_modules,
            used_ids=used_ids,
        )
        issues.extend(item_issues)
        if item is None:
            continue
        # 同一条线索被写了两遍（同一封信用不同 id）：保留第一条，避免 KP 目录里出现重复条目。
        name_key = _text(item["display_name"]).casefold()
        if name_key and name_key in seen_names:
            issues.append(
                _issue(
                    "trigger.duplicate_name",
                    f"触发器 {item['id']} 与 {seen_names[name_key]} 同名（{item['display_name']}），已忽略重复项。",
                    target=item["id"],
                )
            )
            continue
        if name_key:
            seen_names[name_key] = item["id"]
        triggers.append(item)
    return triggers, issues


# ---------------------------------------------------------------------------
# 投影：落盘的两种形状
# ---------------------------------------------------------------------------


def module_trigger(item: Mapping[str, Any]) -> dict[str, Any]:
    """``scenario.json`` 里 ``modules[].triggers[]`` 的形状（``normalize_trigger`` 认识它）。"""
    trigger: dict[str, Any] = {
        "id": _text(item.get("id")),
        "keyword": _text(item.get("keyword")) or _text(item.get("display_name")),
        "display_name": _text(item.get("display_name")),
        "condition": describe_condition(item.get("condition")),
        "content_mode": _text(item.get("content_mode")) or "text",
        "visibility": AUDIENCES.get(_text(item.get("audience")), "player_visible"),
        "repeatable": not bool(item.get("once", True)),
        "spoiler_level": max(0, min(5, _int(item.get("spoiler_level"), 0))),
    }
    if _text(item.get("content")):
        trigger["content"] = _text(item.get("content"))
    if _text(item.get("asset")):
        trigger["asset"] = _text(item.get("asset"))
    if _text(item.get("template")):
        trigger["template"] = _text(item.get("template"))
    return trigger


def narrative_trigger_spec(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """``narrative.json`` 的触发器规格；只投影纯文本（自动揭示把正文直接发给玩家）。"""
    if _text(item.get("content_mode")) != "text":
        return None
    content = _text(item.get("content"))
    if not content:
        return None
    condition = item.get("condition") if isinstance(item.get("condition"), Mapping) else {}
    kind = _text(condition.get("kind")) or "manual"
    spec: dict[str, Any] = {
        "id": _text(item.get("id")),
        "label": _text(item.get("display_name")) or _text(item.get("id")),
        "content": content,
        "visibility": AUDIENCES.get(_text(item.get("audience")), "player_visible"),
        "once": bool(item.get("once", True)),
        "spoiler_level": max(0, min(5, _int(item.get("spoiler_level"), 0))),
    }
    if kind == "enter":
        spec["binding"] = {
            "kind": "enter",
            "location_id": _text(condition.get("location")) or _text(item.get("scene_id")),
        }
        return spec
    if kind == "item" and _text(condition.get("item")):
        spec["binding"] = {"kind": "manual"}
        spec["condition"] = {"item": _text(condition.get("item"))}
        return spec
    if kind == "check" and isinstance(condition.get("check"), Mapping):
        spec["binding"] = {"kind": "manual"}
        spec["condition"] = {"check": dict(condition["check"])}
        return spec
    spec["binding"] = {"kind": "manual"}
    spec["condition"] = {"note": _text(condition.get("note")) or _text(item.get("display_name"))}
    return spec


def apply_module_triggers(modules: list[dict[str, Any]], triggers: Iterable[Mapping[str, Any]]) -> int:
    """把触发器按 ``module_id`` 追加到模块的 ``triggers[]``，返回挂上的条数。"""
    index: dict[str, dict[str, Any]] = {}
    for module in modules:
        if not isinstance(module, dict):
            continue
        for key in _module_keys(module):
            index.setdefault(key, module)
    attached = 0
    for item in triggers:
        module = index.get(_text(item.get("module_id")))
        if module is None:
            continue
        existing = module.get("triggers")
        bucket = existing if isinstance(existing, list) else []
        known = {_text(entry.get("id")) for entry in bucket if isinstance(entry, Mapping)}
        trigger = module_trigger(item)
        if trigger["id"] in known:
            continue
        bucket.append(trigger)
        module["triggers"] = bucket
        attached += 1
    return attached


def build_narrative_triggers(triggers: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """投影成 ``narrative.json`` 的触发器列表（自动揭示只认这一处）。"""
    result: list[dict[str, Any]] = []
    for item in triggers:
        spec = narrative_trigger_spec(item)
        if spec is not None:
            result.append(spec)
    return result


# ---------------------------------------------------------------------------
# 图片/文件触发器：把包内资产复制进 trigger-content/
# ---------------------------------------------------------------------------


def _package_relative_asset(root: Path, value: str) -> str:
    """把触发器声明的资源路径还原成剧本目录内的相对路径。

    导入包时 ``rewrite_inbound_assets`` 会把包内相对路径重写成站内地址
    （``/assets/scenarios/<storage>/assets/x.png``），而导出/再导入时也可能
    直接带站内前缀。这里两种都还原回 ``assets/x.png``，其余绝对路径一律视为
    不安全（返回空串），交给调用方记入 ``missing``。

    Args:
        root: 剧本目录（``scenarios/scenario-<id>``）。
        value: 触发器里的 ``asset`` 声明。

    Returns:
        可安全 join 的相对路径；无法还原时返回空串。
    """
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    storage = root.name
    for prefix in (
        f"/assets/scenarios/{storage}/",
        f"assets/scenarios/{storage}/",
        "/assets/scenarios/",
        "assets/scenarios/",
    ):
        if text.startswith(prefix):
            text = text[len(prefix):]
            if prefix in ("/assets/scenarios/", "assets/scenarios/"):
                # 没有 storage 段时，丢掉下一段（可能是别的剧本 id）
                head, sep, rest = text.partition("/")
                text = rest if sep else ""
            break
    text = text.lstrip("/")
    if not text or text.startswith("../") or "/../" in text:
        return ""
    return text

def prepare_trigger_assets(
    storage_dir: Path | str,
    scenario: Mapping[str, Any],
) -> dict[str, Any]:
    """把触发器声明的包内资产复制进 ``trigger-content/`` 并写 ``asset_path``。

    剧本包里的 ``asset`` 是**包内相对路径**（如 ``assets/letter.png``），发布时包内
    资产已被铺到剧本目录，这里再复制一份到 ``trigger-content/``：触发器附件独立于
    其它插图，删改插图时不会把触发器附件一起删掉。

    Args:
        storage_dir: 剧本目录（发布后即 ``scenarios/scenario-<id>``）。
        scenario: 待落盘的剧本记录（就地修改模块里的触发器）。

    Returns:
        ``{"copied": n, "missing": [相对路径...]}``；缺文件只记录，不抛异常。
    """
    root = Path(storage_dir)
    target_dir = root / TRIGGER_CONTENT_DIR
    copied = 0
    missing: list[str] = []
    for module in scenario.get("modules", []) if isinstance(scenario.get("modules"), list) else []:
        if not isinstance(module, dict):
            continue
        triggers = module.get("triggers")
        if not isinstance(triggers, list):
            continue
        for trigger in triggers:
            if not isinstance(trigger, dict):
                continue
            declared = _text(trigger.pop("asset", ""))
            if not declared:
                continue
            relative = _package_relative_asset(root, declared)
            if not relative:
                missing.append(declared)
                continue
            try:
                source = safe_join(root, relative)
            except ValueError:
                missing.append(relative)
                continue
            if not source.is_file():
                missing.append(relative)
                continue
            name = normalize_filename(f"{_text(trigger.get('id')) or 'trigger'}-{source.name}")
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / name
            target.write_bytes(source.read_bytes())
            trigger["asset_name"] = source.name
            trigger["asset_path"] = f"{TRIGGER_CONTENT_DIR}/{name}"
            trigger["asset_size"] = target.stat().st_size
            trigger["asset_mime"] = mimetypes.guess_type(source.name)[0] or ""
            copied += 1
    if missing:
        logger.warning("scenario_trigger.assets_missing dir=%s paths=%s", root, missing)
    return {"copied": copied, "missing": missing}


# ---------------------------------------------------------------------------
# 导入报告
# ---------------------------------------------------------------------------


def _module_type(module: Mapping[str, Any]) -> str:
    return _text(module.get("module_type") or module.get("card_type") or module.get("type")).lower()


def build_import_report(
    scenario: Mapping[str, Any],
    *,
    narrative: Mapping[str, Any] | None = None,
    triggers_failed: bool = False,
    warnings: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """汇总「这次导入产出了什么」，给用户一份可核对清单。

    ``triggers == 0`` 时必定带一条 warning：没有触发器意味着 KP 只能靠对话硬答，
    主动揭示线索这条路是断的——这件事必须让用户看见，而不是埋在 JSON 里。

    Args:
        scenario: 落盘前的剧本记录（``modules`` 里含已挂好的触发器）。
        narrative: narrative 数据（``nodes`` / ``triggers``），用于统计资产与触发器。
        triggers_failed: 触发器阶段是否失败。
        warnings: 额外 warning，元素可以是字符串或 ``{"message": ...}`` 形式的 issue。

    Returns:
        ``{"scenes", "endings", "modules_total", "triggers", "kp_only_modules",
        "handout_modules", "assets", "triggers_failed", "warnings"}``。
    """
    modules = [
        module
        for module in (scenario.get("modules") if isinstance(scenario.get("modules"), list) else [])
        if isinstance(module, Mapping)
    ]
    module_triggers = 0
    for module in modules:
        triggers = module.get("triggers")
        if isinstance(triggers, list):
            module_triggers += sum(1 for item in triggers if isinstance(item, Mapping))
    narrative_data = narrative if isinstance(narrative, Mapping) else {}
    narrative_triggers = narrative_data.get("triggers")
    trigger_count = module_triggers or (
        sum(1 for item in narrative_triggers if isinstance(item, Mapping))
        if isinstance(narrative_triggers, list)
        else 0
    )
    nodes = narrative_data.get("nodes")
    assets = (
        sum(1 for node in nodes if isinstance(node, Mapping) and _text(node.get("kind")) in ASSET_KINDS)
        if isinstance(nodes, list)
        else 0
    )

    messages: list[str] = []
    for item in warnings or ():
        if isinstance(item, Mapping):
            message = _text(item.get("message"))
        else:
            message = _text(item)
        if message and message not in messages:
            messages.append(message)
        if len(messages) >= MAX_REPORT_WARNINGS:
            break
    if trigger_count == 0 and not triggers_failed and _NO_TRIGGER_WARNING not in messages:
        messages.append(_NO_TRIGGER_WARNING)
    if triggers_failed and _TRIGGER_FAILED_WARNING not in messages:
        messages.insert(0, _TRIGGER_FAILED_WARNING)

    return {
        "scenes": sum(1 for module in modules if _module_type(module) == "scene"),
        "endings": sum(1 for module in modules if _module_type(module) == "ending"),
        "modules_total": len(modules),
        "triggers": trigger_count,
        "kp_only_modules": sum(
            1 for module in modules if _text(module.get("visibility")).lower() in {"kp", "kp_only"}
        ),
        "handout_modules": sum(1 for module in modules if _module_type(module) in {"handout", "clue"}),
        "assets": assets,
        "triggers_failed": bool(triggers_failed),
        "warnings": messages,
    }


__all__ = [
    "AUDIENCES",
    "AUTO_KINDS",
    "CONDITION_KINDS",
    "CONTENT_MODES",
    "MAX_TRIGGERS",
    "TRIGGER_CONTENT_DIR",
    "apply_module_triggers",
    "build_import_report",
    "build_narrative_triggers",
    "describe_condition",
    "module_trigger",
    "narrative_trigger_spec",
    "normalize_condition",
    "normalize_triggers",
    "prepare_trigger_assets",
]
