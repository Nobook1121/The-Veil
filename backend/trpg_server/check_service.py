"""规则无关的检定调度。

REST 路由、房间控制台与 AI 工具都通过本模块结算检定；具体判定由所选规则集插件
的 ``checks`` 能力提供，本模块只处理输入校验、难度 / 房规阈值与结果格式。
这样换规则集时只需要换插件，不需要再改路由或骰子工具。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from trpg_server.ruleset import CheckRequest, get_plugin
from trpg_server.ruleset.capabilities import check_outcome_of, target_bounds_of


class CheckServiceError(ValueError):
    """检定输入或规则执行失败；消息可直接返回给调用方。"""


def _dice_module():
    from trpg_server.agents.tools import dice

    return dice


def _lookup_target(checks: Any, card: Mapping[str, Any], name: str) -> int | None:
    """目标值查询只走当前规则集的插件，不再回落到默认插件。"""
    lookup = getattr(checks, "lookup_target", None)
    return lookup(card, name) if callable(lookup) else None


def _normalize_difficulty(checks: Any, value: Any) -> str:
    normalize = getattr(checks, "normalize_difficulty", None)
    if callable(normalize):
        return normalize(value)
    text = str(value or "regular").strip().lower()
    return "regular" if text in {"", "regular", "普通"} else ""


def _is_known_check_name(checks: Any, check_name: str) -> bool:
    known = getattr(checks, "is_known_check_name", None)
    return bool(known(check_name)) if callable(known) else False


def _check_message(checks: Any, method: str, check_name: str, fallback: str) -> str:
    message = getattr(checks, method, None)
    return str(message(check_name)) if callable(message) else fallback


def _check_tool_key(plugin: Any, kind: str) -> str:
    tools = getattr(plugin, "tools", None)
    resolver = getattr(tools, "check_tool_key", None)
    if callable(resolver):
        return str(resolver(kind))
    return f"{getattr(plugin, 'id', 'ruleset')}.{kind}"


def _display_name(checks: Any, card: Mapping[str, Any], check_name: str) -> str:
    display = getattr(checks, "display_name", None)
    return str(display(card, check_name)) if callable(display) else str(check_name or "")


def _difficulty_label(checks: Any, difficulty: str) -> str:
    label = getattr(checks, "difficulty_label", None)
    return str(label(difficulty)) if callable(label) else ""


def _level_suffix(checks: Any, level: str) -> str:
    suffix = getattr(checks, "level_suffix", None)
    return str(suffix(level)) if callable(suffix) else ""


def _room_check_summary(
    checks: Any, name: str, difficulty: str, roll: int, threshold: int, success: bool
) -> str:
    formatter = getattr(checks, "format_room_check_summary", None)
    if callable(formatter):
        return str(formatter(name, difficulty, roll, threshold, success))
    return f"{name} d%: [{roll}] = {roll} / {threshold} {'成功' if success else '失败'}"


def run_room_check(
    member: Mapping[str, Any],
    *,
    context: Any = None,
    player_name: str | None = None,
    name: str,
    difficulty: str = "regular",
    adjustment: Any = None,
    bonus: int = 0,
    penalty: int = 0,
    critical_threshold: Any = None,
    fumble_threshold: Any = None,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """结算一次房间检定，返回与旧骰子工具兼容的结果字典。"""
    dice = _dice_module()
    if not isinstance(member, Mapping):
        raise CheckServiceError("player was not found in current room")

    resolved_name = str(player_name or "").strip()
    if not resolved_name:
        card_hint = member.get("character_card")
        card_hint = card_hint if isinstance(card_hint, Mapping) else {}
        resolved_name = str(
            member.get("username") or member.get("character_name") or card_hint.get("name") or ""
        ).strip()
    if not resolved_name:
        raise CheckServiceError("player_name is required")

    check_name = str(name or "").strip()
    if not check_name:
        raise CheckServiceError("name is required")

    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)

    difficulty_key = _normalize_difficulty(checks, difficulty)
    if not difficulty_key:
        raise CheckServiceError("difficulty must be regular, hard, extreme, 普通, 困难, or 极难")

    card = member.get("character_card")
    if not isinstance(card, Mapping):
        raise CheckServiceError(f"player {resolved_name} has no bound character card")

    if checks is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")

    base_target = _lookup_target(checks, card, check_name)
    if base_target is None or base_target < 0:
        if check_name.casefold() in dice._member_names(dict(member)):
            raise CheckServiceError(
                _check_message(
                    checks,
                    "player_name_check_message",
                    check_name,
                    f"“{check_name}”是玩家/角色名，不是检定名。",
                )
            )
        if not _is_known_check_name(checks, check_name):
            raise CheckServiceError(
                _check_message(
                    checks,
                    "unknown_check_message",
                    check_name,
                    f"“{check_name}”不是规则集认可的检定名。",
                )
            )
        raise CheckServiceError(f"{check_name} was not found on player {resolved_name}'s character card")
    # 目标值范围由插件声明（CoC7 为 0–100）；核心不再写死百分制上限。
    lower_bound, upper_bound = target_bounds_of(plugin)
    if lower_bound is not None and base_target < lower_bound:
        raise CheckServiceError(
            f"{check_name} value must be between {lower_bound} and {upper_bound}"
            if upper_bound is not None
            else f"{check_name} value must be at least {lower_bound}"
        )
    if upper_bound is not None and base_target > upper_bound:
        raise CheckServiceError(
            f"{check_name} value must be between {lower_bound if lower_bound is not None else 0} and {upper_bound}"
        )
    bonus_dice = max(0, min(10, int(bonus or 0)))
    penalty_dice = max(0, min(10, int(penalty or 0)))
    # 奖励与惩罚同时存在时互相抵消，只有净额生效（上限 2 颗）。
    bonus_dice, penalty_dice = dice._normalize_bonus_penalty(bonus_dice, penalty_dice)

    if context is not None and hasattr(dice, "_context_thresholds"):
        default_critical, default_fumble = dice._context_thresholds(context, ruleset_id)
    else:
        default_critical, default_fumble = dice._default_thresholds(ruleset_id)
    critical_value = dice._threshold_arg(
        {"critical_threshold": critical_threshold}, "critical_threshold", default_critical
    )
    fumble_value = dice._threshold_arg(
        {"fumble_threshold": fumble_threshold}, "fumble_threshold", default_fumble
    )

    request = CheckRequest(
        kind="skill",
        name=check_name,
        difficulty=difficulty_key,
        bonus=bonus_dice,
        penalty=penalty_dice,
        extra={
            "adjustment": adjustment,
            "faces": faces,
            "critical_threshold": critical_value,
            "fumble_threshold": fumble_value,
        },
    )
    try:
        resolution = checks.roll(card, request, rng or (lambda sides: dice.random.randint(1, sides)))
    except ValueError as exc:
        raise CheckServiceError(str(exc)) from exc

    detail = resolution.detail if isinstance(resolution.detail, dict) else {}
    threshold = int(resolution.target)
    level = str(resolution.level or "failure")
    success = bool(resolution.success)
    display_name = str(detail.get("display_name") or _display_name(checks, card, check_name))
    candidates = [int(value) for value in (detail.get("candidates") or [])]

    summary = _room_check_summary(
        checks, display_name, difficulty_key, int(resolution.roll), threshold, success
    ) + _level_suffix(checks, level)
    modifier = str(adjustment or "").strip()
    if candidates:
        summary += f" {'奖励骰' if bonus_dice else '惩罚骰'}（{', '.join(map(str, candidates))}），取{int(resolution.roll)}。"

    result: dict[str, Any] = {
        "player_name": resolved_name,
        "character_name": card.get("name"),
        "name": display_name,
        "roll": int(resolution.roll),
        "rolls": candidates or [int(resolution.roll)],
        "base_target": int(detail.get("base_target", base_target)),
        "target": threshold,
        "difficulty": difficulty_key,
        "difficulty_label": _difficulty_label(checks, difficulty_key),
        "adjustment": modifier,
        "bonus_dice": bonus_dice,
        "penalty_dice": penalty_dice,
        "success": success,
        "success_level": level if success else "failure",
        "raw_success_level": level,
        "critical": level == "critical",
        "fumble": level == "fumble",
        "critical_threshold": critical_value,
        "fumble_threshold": fumble_value,
        "summary": summary,
    }
    result["visible_message"] = dice._result_message(
        summary,
        "check.roll_room_check",
        check_type="room",
        player_name=resolved_name,
        name=display_name,
        extra_metadata={
            "dice_roll": dice._dice_roll_metadata(
                result,
                mode="percentile",
                check_name=display_name,
                difficulty=difficulty_key,
                target=threshold,
                roller=resolved_name,
            )
        },
    )
    return result


def _resolve_member(member: Mapping[str, Any], player_name: str | None) -> tuple[Mapping[str, Any], str]:
    """校验成员与其角色卡，返回 ``(card, 展示名)``。"""
    if not isinstance(member, Mapping):
        raise CheckServiceError("player was not found in current room")
    card = member.get("character_card")
    if not isinstance(card, Mapping):
        raise CheckServiceError("player has no bound character card")
    name = str(player_name or "").strip()
    if not name:
        name = str(member.get("username") or member.get("character_name") or card.get("name") or "").strip()
    if not name:
        raise CheckServiceError("player_name is required")
    return card, name


def _capability(checks: Any, method: str, plugin: Any) -> Callable[..., Any]:
    fn = getattr(checks, method, None)
    if not callable(fn):
        raise CheckServiceError(f"规则集 {getattr(plugin, 'id', '')} 不支持 {method}")
    return fn


def _rewrite_visible(result: Mapping[str, Any], summary: str) -> None:
    message = result.get("visible_message")
    if isinstance(message, dict):
        message["content"] = summary


def _bonus_terms(dice_faces: list[int], bonus_items: list[Any]) -> list[dict[str, Any]]:
    """``detail["bonus_dice"]`` → 骰桌 ``terms``（d20 组 + 每个可选加值骰一组）。

    没有可选加值时返回空列表：``terms`` 不是必填键，老路径的骰桌照旧按
    ``expression`` + ``rolls`` 渲染，行为逐字节不变。
    """
    rows = [item for item in bonus_items if isinstance(item, Mapping)]
    if not rows:
        return []
    faces = [int(item) for item in dice_faces] or [0]
    terms: list[dict[str, Any]] = [
        {
            "expression": f"{len(faces)}d20",
            "count": len(faces),
            "sides": 20,
            "rolls": faces,
            "total": sum(faces),
        }
    ]
    for item in rows:
        sides = int(item.get("sides") or 0)
        if sides <= 0:
            continue
        value = int(item.get("value") or 0)
        terms.append(
            {
                "expression": f"1d{sides}",
                "count": 1,
                "sides": sides,
                "rolls": [value],
                "total": value,
                # 骰桌上给这一组标出来源（如「神导术」）。
                "label": str(item.get("label") or ""),
            }
        )
    return terms if len(terms) > 1 else []


def _bonus_note(bonus_items: list[Any]) -> str:
    """可选加值的一句话小结：``神导术 +3、祝福 +1``。"""
    parts: list[str] = []
    for item in bonus_items:
        if not isinstance(item, Mapping):
            continue
        value = int(item.get("value") or 0)
        label = str(item.get("label") or item.get("formula") or "可选加值")
        parts.append(f"{label} {'+' if value >= 0 else '-'}{abs(value)}")
    return "、".join(parts)


def run_room_check_outcome(
    member: Mapping[str, Any],
    *,
    player_name: str | None = None,
    name: str,
    kind: str = "check",
    dc: int = 10,
    modifier: int = 0,
    advantage: bool = False,
    disadvantage: bool = False,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """用通用 ``CheckOutcome`` 结算一次规则集检定。

    核心只负责成员定位、DC 透传与结果展示；成功等级、自然 1/20 的含义、
    加值构成全部由插件决定。CoC7 仍走 :func:`run_room_check` 的百分制路径。
    """
    dice = _dice_module()
    card, resolved_name = _resolve_member(member, player_name)
    check_name = str(name or "").strip()
    if not check_name:
        raise CheckServiceError("name is required")

    plugin = get_plugin(ruleset_id)
    if getattr(plugin, "checks", None) is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")
    try:
        target = int(dc)
    except (TypeError, ValueError) as exc:
        raise CheckServiceError("dc must be an integer") from exc

    roller = rng
    if faces is not None:
        face_iter = iter(faces)
        # 客户端只上报计划表达式里的 d20 骰面（1 枚，优势/劣势 2 枚）。玩家选中的
        # 「可选加值骰」（+1d4 之类）不在计划表达式里，由服务端补掷——否则骰面不够
        # 会把整次检定打掉。
        d20_faces = 2 if (advantage or disadvantage) else 1

        def roller(sides: int) -> int:
            nonlocal d20_faces
            if int(sides) == 20 and d20_faces > 0:
                d20_faces -= 1
                try:
                    face = int(next(face_iter))
                except StopIteration as exc:
                    raise ValueError("not enough dice faces for this check") from exc
                if not 1 <= face <= 20:
                    raise ValueError("dice face out of range")
                return face
            return dice.random.randint(1, int(sides))

    payload = dict(extra or {})
    payload.setdefault("advantage", bool(advantage))
    payload.setdefault("disadvantage", bool(disadvantage))
    request = CheckRequest(
        kind=kind,
        name=check_name,
        target=target,
        modifier=int(modifier or 0),
        extra=payload,
    )
    try:
        outcome = check_outcome_of(
            plugin,
            card,
            request,
            roller or (lambda sides: dice.random.randint(1, sides)),
        )
    except (TypeError, ValueError) as exc:
        raise CheckServiceError(str(exc)) from exc

    result = outcome.to_dict()
    presentation = result.get("presentation") if isinstance(result.get("presentation"), Mapping) else {}
    detail = result.get("detail") if isinstance(result.get("detail"), Mapping) else {}
    label = str(presentation.get("label") or check_name)
    summary = str(presentation.get("summary") or "").strip()
    dice_faces = [int(item) for item in (result.get("dice") or [])]
    total = result.get("total")
    target_value = result.get("target")
    degree = str(result.get("degree") or "")
    natural = detail.get("natural")
    success = bool(result.get("success"))
    if not summary:
        summary = f"{label}：d20 {dice_faces} = {total}，DC {target_value}，{degree or '结果未知'}。"
    # 可选加值（神导术 / 祝福）：detail.bonus_dice → 骰桌的额外骰组 + 摘要里的一句话。
    bonus_items = detail.get("bonus_dice") if isinstance(detail.get("bonus_dice"), list) else []
    bonus_terms = _bonus_terms(dice_faces, bonus_items)
    if bonus_terms:
        bonus_note = _bonus_note(bonus_items)
        if bonus_note and not any(str(item.get("label") or "") in summary for item in bonus_items):
            summary = f"{summary}（{bonus_note}）"
    result.update(
        {
            "player_name": resolved_name,
            "character_name": card.get("name"),
            "name": label,
            "expression": "1d20",
            "roll": int(total) if total is not None else (dice_faces[0] if dice_faces else 0),
            "rolls": dice_faces,
            "total": total,
            "base_target": target_value,
            "difficulty": "dc",
            "difficulty_label": f"DC {target_value}" if target_value is not None else "",
            "bonus_dice": 0,
            "penalty_dice": 0,
            "natural": natural,
            "advantage": bool(detail.get("advantage")),
            "disadvantage": bool(detail.get("disadvantage")),
            "success": success,
            "success_level": degree if success else "failure",
            "raw_success_level": degree,
            "critical": natural == 20 or degree == "critical_success",
            "fumble": natural == 1 or degree in {"critical_failure", "auto_failure"},
            "critical_threshold": 20,
            "fumble_threshold": 1,
            "summary": summary,
        }
    )
    if bonus_terms:
        # 骰桌按 ``terms`` 渲染骰组：d20 组 + 每个可选加值骰一组（+1d4 直接可见）。
        result["terms"] = bonus_terms
        result["optional_bonuses"] = [dict(item) for item in bonus_items if isinstance(item, Mapping)]
    plugin_notes = detail.get("bonus_notes")
    if isinstance(plugin_notes, list) and plugin_notes:
        # 被跳过的加值骰式（非法/求值失败/超条数）：如实回给工具层，
        # 别让模型以为那条加值真的生效了。没有加值时这段不会触发。
        result["bonus_notes"] = [str(item) for item in plugin_notes]
    # 卡面字段更新（目前是可选加值的已用次数）：规则集声明「哪个字段变成了什么」，
    # 核心只把它透传给工具层写回房间快照。插件没扣任何东西时这里不出现。
    sheet_updates = detail.get("sheet_updates")
    if isinstance(sheet_updates, Mapping) and sheet_updates:
        result["sheet_updates"] = {
            str(key): dict(value) if isinstance(value, Mapping) else value
            for key, value in sheet_updates.items()
        }
    result["visible_message"] = dice._result_message(
        summary,
        "check.roll_room_check",
        check_type="room",
        player_name=resolved_name,
        name=label,
        extra_metadata={
            "dice_roll": dice._dice_roll_metadata(
                result,
                mode="d20",
                check_name=label,
                target=int(target_value) if target_value is not None else None,
                roller=resolved_name,
            )
        },
    )
    return result


def _room_check_mode(checks: Any) -> str:
    """规则集声明的检定入口：百分制 ``roll`` 优先，其次通用 ``roll_outcome``。"""
    if callable(getattr(checks, "roll", None)):
        return "percentile"
    if callable(getattr(checks, "roll_outcome", None)):
        return "outcome"
    return ""


def run_room_check_entry(
    member: Mapping[str, Any],
    *,
    context: Any = None,
    player_name: str | None = None,
    name: str,
    difficulty: str = "regular",
    adjustment: Any = None,
    bonus: int = 0,
    penalty: int = 0,
    critical_threshold: Any = None,
    fumble_threshold: Any = None,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
    dc: Any = None,
    modifier: int = 0,
    advantage: bool = False,
    disadvantage: bool = False,
    kind: str = "check",
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按规则集声明的入口结算房间检定，返回统一的房间检定结果。

    - 声明了百分制 ``checks.roll`` 的规则集（CoC7）走 :func:`run_room_check`，
      行为与旧路径逐字一致。
    - 声明了通用 ``checks.roll_outcome`` 的规则集（dnd5e）走
      :func:`run_room_check_outcome`，结果补齐日志/骰桌/战斗共用的字段。
    """
    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)
    mode = _room_check_mode(checks)
    if mode == "percentile":
        return run_room_check(
            member,
            context=context,
            player_name=player_name,
            name=name,
            difficulty=difficulty,
            adjustment=adjustment,
            bonus=bonus,
            penalty=penalty,
            critical_threshold=critical_threshold,
            fumble_threshold=fumble_threshold,
            ruleset_id=ruleset_id,
            rng=rng,
            faces=faces,
        )
    if mode == "outcome":
        if dc in (None, ""):
            dc = 10
        return run_room_check_outcome(
            member,
            player_name=player_name,
            name=name,
            kind=kind,
            dc=int(dc),
            modifier=modifier,
            advantage=advantage,
            disadvantage=disadvantage,
            ruleset_id=ruleset_id,
            rng=rng,
            faces=faces,
            extra=extra,
        )
    raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")


def run_room_social_check(
    member: Mapping[str, Any],
    *,
    context: Any = None,
    player_name: str | None = None,
    name: str,
    target_skill: Any = None,
    target_card: Mapping[str, Any] | None = None,
    attitude: str = "neutral",
    leverage: bool = False,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """5.10 社交检定：先由插件给出难度，再走统一检定入口。"""
    dice = _dice_module()
    card, resolved_name = _resolve_member(member, player_name)
    check_name = str(name or "").strip()
    if not check_name:
        raise CheckServiceError("name is required")

    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)
    if checks is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")
    planner = _capability(checks, "social_difficulty", plugin)
    try:
        plan = planner(
            card,
            target_skill=target_skill,
            target_card=target_card,
            attitude=attitude,
            leverage=leverage,
        )
    except (TypeError, ValueError) as exc:
        raise CheckServiceError(str(exc)) from exc

    if plan.get("auto_success"):
        summary = f"社交检定：{plan.get('reason') or '目标倾向支持，无需检定'}。"
        result: dict[str, Any] = {
            "player_name": resolved_name,
            "character_name": card.get("name"),
            "name": check_name,
            "auto_success": True,
            "success": True,
            "success_level": "success",
            "raw_success_level": "success",
            "roll": None,
            "social": plan,
            "summary": summary,
        }
        result["visible_message"] = dice._result_message(
            summary,
            _check_tool_key(plugin, "social"),
            check_type="social",
            player_name=resolved_name,
            name=check_name,
        )
        return result

    result = run_room_check(
        member,
        context=context,
        player_name=resolved_name,
        name=check_name,
        difficulty=plan["difficulty"],
        ruleset_id=ruleset_id,
        rng=rng,
        faces=faces,
    )
    result["social"] = plan
    summary = f"社交检定（目标技能 {plan['target_skill']}）：{result['summary']}"
    result["summary"] = summary
    _rewrite_visible(result, summary)
    return result


def run_room_combined_check(
    member: Mapping[str, Any],
    *,
    player_name: str | None = None,
    names: list[str] | tuple[str, ...] | None,
    mode: str = "all",
    difficulty: str = "regular",
    bonus: int = 0,
    penalty: int = 0,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """5.9 组合检定：只掷一次，插件负责与多个技能比较。"""
    dice = _dice_module()
    card, resolved_name = _resolve_member(member, player_name)
    skill_names = [str(item or "").strip() for item in (names or []) if str(item or "").strip()]
    if not skill_names:
        raise CheckServiceError("at least one skill is required")

    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)
    difficulty_key = _normalize_difficulty(checks, difficulty)
    if not difficulty_key:
        raise CheckServiceError("difficulty must be regular, hard, extreme, 普通, 困难, or 极难")
    if checks is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")
    resolver = _capability(checks, "combined_check", plugin)
    try:
        resolution = resolver(
            card,
            skill_names,
            mode=mode,
            difficulty=difficulty_key,
            bonus=bonus,
            penalty=penalty,
            rng=rng,
            faces=faces,
        )
    except (TypeError, ValueError) as exc:
        raise CheckServiceError(str(exc)) from exc

    rows = []
    for row in resolution.get("skills") or []:
        display = _display_name(checks, card, str(row.get("name") or ""))
        rows.append({**row, "display_name": display})
    labels = "、".join(
        f"{row['display_name']}{'成功' if row.get('success') else '失败'}" for row in rows
    )
    mode_label = "全部成功" if resolution.get("mode") == "all" else "任一成功"
    summary = f"组合检定（{mode_label}）：掷出 {int(resolution['roll'])}；{labels}。"
    success = bool(resolution.get("success"))
    result: dict[str, Any] = {
        "player_name": resolved_name,
        "character_name": card.get("name"),
        "name": "组合检定",
        "roll": int(resolution["roll"]),
        "rolls": [int(value) for value in (resolution.get("candidates") or [int(resolution["roll"])])],
        "target": None,
        "difficulty": difficulty_key,
        "difficulty_label": _difficulty_label(checks, difficulty_key),
        "bonus_dice": int(resolution.get("bonus_dice") or 0),
        "penalty_dice": int(resolution.get("penalty_dice") or 0),
        "success": success,
        "success_level": "success" if success else "failure",
        "raw_success_level": "success" if success else "failure",
        "critical": False,
        "fumble": False,
        "mode": resolution.get("mode"),
        "skills": rows,
        "summary": summary,
    }
    result["visible_message"] = dice._result_message(
        summary,
        _check_tool_key(plugin, "combined"),
        check_type="combined",
        player_name=resolved_name,
        name="组合检定",
        extra_metadata={
            "dice_roll": dice._dice_roll_metadata(
                result,
                mode="percentile",
                check_name="组合检定",
                difficulty=difficulty_key,
                roller=resolved_name,
            )
        },
    )
    return result


def run_room_group_luck(
    members: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    *,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """5.6 团体幸运：由在场最低幸运者代掷一次。"""
    dice = _dice_module()
    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)
    if checks is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")
    resolver = _capability(checks, "group_luck", plugin)
    try:
        resolution = resolver(list(members or []), rng=rng, faces=faces)
    except (TypeError, ValueError) as exc:
        raise CheckServiceError(str(exc)) from exc

    luck = int(resolution.get("luck") or 0)
    roll = int(resolution["roll"])
    level = str(resolution.get("level") or "failure")
    success = bool(resolution.get("success"))
    summary = (
        f"团体幸运检定：由 {resolution.get('player_name') or '未知成员'}（幸运 {luck}）代掷 {roll}，"
        f"{'成功' if success else '失败'}{_level_suffix(checks, level)}。"
    )
    result: dict[str, Any] = {
        "player_name": str(resolution.get("player_name") or ""),
        "character_name": resolution.get("character_name"),
        "name": "团体幸运",
        "roll": roll,
        "rolls": [roll],
        "target": luck,
        "success": success,
        "success_level": level if success else "failure",
        "raw_success_level": level,
        "critical": level == "critical",
        "fumble": level == "fumble",
        "luck": luck,
        "summary": summary,
    }
    result["visible_message"] = dice._result_message(
        summary,
        _check_tool_key(plugin, "group_luck"),
        check_type="group_luck",
        player_name=result["player_name"],
        name="团体幸运",
        extra_metadata={
            "dice_roll": dice._dice_roll_metadata(
                result,
                mode="percentile",
                check_name="团体幸运",
                target=luck,
                roller=result["player_name"],
            )
        },
    )
    return result


def run_room_contact_check(
    member: Mapping[str, Any],
    *,
    context: Any = None,
    player_name: str | None = None,
    name: str,
    in_hometown: bool = False,
    remote: bool = False,
    same_profession: bool = False,
    base_difficulty: str = "regular",
    pushed: bool = False,
    ruleset_id: str | None = None,
    rng: Callable[[int], int] | None = None,
    faces: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """5.13 建立熟人：插件给出难度，统一检定入口掷骰，再映射后果提示。"""
    card, resolved_name = _resolve_member(member, player_name)
    check_name = str(name or "").strip()
    if not check_name:
        raise CheckServiceError("name is required")

    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)
    if checks is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持检定")
    planner = _capability(checks, "contact_plan", plugin)
    try:
        plan = planner(
            card,
            check_name,
            in_hometown=in_hometown,
            remote=remote,
            same_profession=same_profession,
            base_difficulty=base_difficulty,
        )
    except (TypeError, ValueError) as exc:
        raise CheckServiceError(str(exc)) from exc

    result = run_room_check(
        member,
        context=context,
        player_name=resolved_name,
        name=check_name,
        difficulty=plan["difficulty"],
        ruleset_id=ruleset_id,
        rng=rng,
        faces=faces,
    )
    outcome_fn = getattr(checks, "contact_outcome", None)
    outcome = outcome_fn(bool(result["success"]), pushed=pushed) if callable(outcome_fn) else {}
    result["contact"] = {**plan, **outcome}
    hint = str(outcome.get("hint") or "").strip()
    summary = f"建立熟人检定：{result['summary']}{(' ' + hint) if hint else ''}"
    result["summary"] = summary
    _rewrite_visible(result, summary)
    return result


def run_room_economy(
    member: Mapping[str, Any],
    *,
    player_name: str | None = None,
    amount: Any = None,
    era: str = "1920s",
    assets: Any = None,
    ruleset_id: str | None = None,
) -> dict[str, Any]:
    """5.12 信用技能与开支计算（只读，不写回角色卡）。"""
    card, resolved_name = _resolve_member(member, player_name)

    plugin = get_plugin(ruleset_id)
    checks = getattr(plugin, "checks", None)
    if checks is None:
        raise CheckServiceError(f"规则集 {plugin.id} 不支持经济规则")
    profile_fn = _capability(checks, "economy_profile", plugin)

    credit_skill = str(getattr(checks, "credit_skill_name", "") or "").strip()
    credit = _lookup_target(checks, card, credit_skill) if credit_skill else None
    if credit is None:
        credit = card.get("creditRating")
    if credit is None:
        card_assets = card.get("assets")
        credit = card_assets.get("spendingLevel") if isinstance(card_assets, Mapping) else None
    credit_label = credit_skill or "信用"
    try:
        credit = max(0, min(99, int(credit or 0)))
        profile = profile_fn(credit, era)
    except (TypeError, ValueError) as exc:
        raise CheckServiceError(str(exc)) from exc

    result: dict[str, Any] = {
        "player_name": resolved_name,
        "character_name": card.get("name"),
        "credit": credit,
        "era": profile.get("era", era),
        "profile": profile,
        "summary": (
            f"{card.get('name') or resolved_name} {credit_label} {credit}（{profile.get('label')}）："
            f"现金 {profile.get('cash')} / 其他资产 {profile.get('assets')} / 每日消费水平 {profile.get('spending')}。"
        ),
    }
    if amount is not None:
        expense_fn = _capability(checks, "economy_expense", plugin)
        card_assets = card.get("assets") if isinstance(card.get("assets"), Mapping) else {}
        cash = card_assets.get("cash") or 0
        asset_value = assets if assets is not None else 0
        try:
            expense = expense_fn(
                cash=cash,
                assets=asset_value,
                amount=amount,
                cr=credit,
                era=profile.get("era", era),
            )
        except (TypeError, ValueError) as exc:
            raise CheckServiceError(str(exc)) from exc
        result["expense"] = expense
        if expense.get("within_standard"):
            result["summary"] += f" 本次开支 {amount} 在消费水平内，不动用现金。"
        else:
            result["summary"] += (
                f" 本次开支 {amount}：现金 → {expense.get('cash')}，"
                f"其他资产 → {expense.get('assets')}。"
            )
            if float(expense.get("uncovered") or 0) > 0:
                result["summary"] += f" 仍有 {expense['uncovered']} 未覆盖，需借款或变卖。"
    return result

