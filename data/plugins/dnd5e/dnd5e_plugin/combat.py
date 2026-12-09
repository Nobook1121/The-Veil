"""D&D 5e（SRD 5.1）战斗结算。

本模块只放 5e 的规则数学：先攻、攻击 vs AC、伤害骰与加值、暴击、抗性/易伤/
免疫、临时 HP、死亡豁免与行动经济。核心只通过 ``CombatRuleset`` 的可选钩子
调用这里，不解释命中、AC 或伤害类型。

武器、护甲、怪物数据全部来自 ``dnd5e-srd`` 数据包；插件不另存一份数值。
"""

from __future__ import annotations

import hashlib
import logging
import random
import re
from typing import Any, Callable, Mapping

from dnd5e_plugin.effect_changes import effective_sheet, weapon_row as merge_weapon_row
from dnd5e_plugin.effects import (
    attack_modifiers,
    consume_attack_stances,
    effect_ac_bonus,
    effective_speed,
    flags_of,
)
from dnd5e_plugin.rules import (
    ability_modifier,
    ability_score,
    proficiency_bonus,
    sheet_of,
)
from trpg_server.combat.contracts import DamageOutcome, RoundEndOutcome
from trpg_server.ruleset.effects import add_effect, effects_of, remove_effect
from trpg_server.ruleset.resources import ResourceDelta, apply_delta

logger = logging.getLogger(__name__)

DEFAULT_UNARMED = {
    "id": "unarmed",
    "name": "徒手",
    "kind": "melee",
    "damage_dice": "1",
    "damage_type": "bludgeoning",
    "properties": [],
    "attack_bonus": 0,
    "damage_bonus": 0,
}

_DICE_RE = re.compile(r"^\s*(\d*)d(\d+)\s*([+-]\s*\d+)?\s*$", re.IGNORECASE)
_FLAT_RE = re.compile(r"^\s*([+-]?\d+)\s*$")
_COMBATANT_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
MAX_DICE_COUNT = 30
MAX_DIE_SIDES = 100
MAX_DICE_FIXED = 100


def combatant_id_for(name: Any) -> str:
    """战斗者的稳定 id：纯 ASCII 名字归一化，含中文等非 ASCII 时用短哈希兜底。"""
    text = _text(name)
    slug = _COMBATANT_ID_UNSAFE.sub("-", text).strip("-").lower()[:40]
    if slug and text.isascii():
        return slug
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
    return f"npc-{digest}"


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _text(value: Any) -> str:
    return str(value or "").strip()


def house_rule(settings: Any, key: str, default: Any) -> Any:
    """读取房间房规里的 5e 字段。

    核心只把房规原文挂在 ``settings.house_rules``，不解释任何键；字段名、
    取值与默认值都属于插件。
    """
    raw = getattr(settings, "house_rules", None)
    if isinstance(raw, Mapping) and key in raw:
        value = raw.get(key)
        if value not in (None, ""):
            return value
    return default


def _rule_flag(settings: Any, key: str, default: bool = False) -> bool:
    value = house_rule(settings, key, default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _roll_die(rng: Any, sides: int) -> int:
    """兼容 ``Callable[[sides], int]`` 与 ``random`` 模块两种随机源。"""
    sides = max(1, int(sides))
    if callable(rng):
        try:
            return max(1, min(sides, int(rng(sides))))
        except TypeError:
            pass
    randint = getattr(rng, "randint", None)
    if callable(randint):
        return max(1, min(sides, int(randint(1, sides))))
    return random.randint(1, sides)


def _normalized_set(value: Any) -> set[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {_text(item).casefold() for item in value if _text(item)}


def _display_name(entry: Mapping[str, Any]) -> str:
    locales = entry.get("locales")
    if isinstance(locales, Mapping):
        for key in ("zh-CN", "zh", "en-US", "en"):
            value = locales.get(key)
            if isinstance(value, Mapping) and _text(value.get("name")):
                return _text(value.get("name"))
    return _text(entry.get("name"))


def _library() -> Any:
    from trpg_server.plugins import runtime

    return runtime.content_packs_for("dnd5e")


def _pack_entries(type_name: str) -> list[dict[str, Any]]:
    try:
        return list(_library().entries("dnd5e", type_name) or [])
    except Exception:  # noqa: BLE001 - 数据包未启用时返回空目录
        return []


def _pack_entry(type_name: str, identifier: Any) -> dict[str, Any] | None:
    key = _text(identifier).casefold()
    if not key:
        return None
    try:
        found = _library().get("dnd5e", type_name, key)
        if isinstance(found, dict):
            return found
    except Exception:  # noqa: BLE001
        pass
    for entry in _pack_entries(type_name):
        names = {
            _text(entry.get("id")).casefold(),
            _text(entry.get("name")).casefold(),
            _display_name(entry).casefold(),
        }
        if key in names:
            return entry
    return None


def _parse_damage(expression: Any) -> tuple[list[tuple[int, int]], int]:
    """把 ``1d8`` / ``2d6+3`` / ``1`` 解析成受限的 ``([(count, sides)], fixed)``。"""
    text = _text(expression)
    if not text:
        return [(1, 4)], 0
    flat = _FLAT_RE.match(text)
    if flat:
        return [], max(0, min(MAX_DICE_FIXED, int(flat.group(1))))
    match = _DICE_RE.match(text)
    if not match:
        return [(1, 4)], 0
    count = max(0, min(MAX_DICE_COUNT, int(match.group(1) or 1)))
    sides = max(1, min(MAX_DIE_SIDES, int(match.group(2) or 4)))
    fixed = max(-MAX_DICE_FIXED, min(MAX_DICE_FIXED, int((match.group(3) or "0").replace(" ", ""))))
    return [(count, sides)], fixed


def _roll_terms(
    terms: list[tuple[int, int]],
    fixed: int,
    rng: Any,
    *,
    critical: bool = False,
    critical_mode: str = "double_dice",
) -> tuple[int, list[dict[str, Any]]]:
    """掷伤害骰（受最大骰数与面数护栏保护）。

    ``critical_mode`` 决定暴击时的骰子处理：``double_dice``（默认，骰数翻倍）
    或 ``max_dice``（骰数不变、每颗取最大值）。非暴击时两者一致。
    """
    total = max(0, min(MAX_DICE_FIXED, int(fixed)))
    detail: list[dict[str, Any]] = []
    for count, sides in terms:
        safe_sides = max(1, min(MAX_DIE_SIDES, int(sides)))
        base = max(0, min(MAX_DICE_COUNT, int(count)))
        if critical and critical_mode == "max_dice":
            actual = base
            rolls = [safe_sides for _ in range(actual)]
        else:
            actual = base * (2 if critical else 1)
            rolls = [_roll_die(rng, safe_sides) for _ in range(actual)]
        subtotal = sum(rolls)
        total += subtotal
        detail.append({"count": actual, "sides": safe_sides, "rolls": rolls, "total": subtotal})
    return total, detail


def _equipment_items(sheet: Mapping[str, Any]) -> list[tuple[str, bool]]:
    raw = sheet.get("equipment")
    if isinstance(raw, Mapping):
        raw = raw.get("items")
    items: list[tuple[str, bool]] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            items.append((item, True))
        elif isinstance(item, Mapping):
            identifier = _text(item.get("id") or item.get("item_id") or item.get("name"))
            equipped = item.get("equipped", item.get("worn", item.get("equip", True)))
            if identifier:
                items.append((identifier, bool(equipped)))
    return items


def _equipment_rows(sheet: Mapping[str, Any], category: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for identifier, equipped in _equipment_items(sheet):
        if not equipped:
            continue
        row = _pack_entry("equipment", identifier)
        if row is None:
            continue
        if category and _text(row.get("category")).casefold() != category:
            continue
        rows.append(row)
    return rows


def _carried_weight_lb(sheet: Mapping[str, Any]) -> float:
    """按装备条目累计负重；数据包未声明重量的条目按 0 计。"""
    total = 0.0
    for identifier, _equipped in _equipment_items(sheet):
        row = _pack_entry("equipment", identifier)
        if row is None:
            continue
        try:
            total += max(0.0, float(row.get("weight_lb") or 0))
        except (TypeError, ValueError):
            continue
    return round(total, 2)


def encumbrance_level(strength: int, weight_lb: float) -> str:
    """变体负重分级：``heavy``（重载）、``light``（负重）、空串（正常）。

    阈值来自 SRD：超过力量 ×5 为负重，超过力量 ×10 为重载。
    """
    score = max(1, int(strength))
    weight = max(0.0, float(weight_lb))
    if weight > score * 10:
        return "heavy"
    if weight > score * 5:
        return "light"
    return ""


def armor_strength_requirement(sheet: Mapping[str, Any]) -> int:
    """已装备护甲里最高的力量需求；盾牌不设需求。"""
    requirement = 0
    for row in _equipment_rows(sheet, "armor"):
        if _text(row.get("armor_category")).casefold() == "shield":
            continue
        requirement = max(requirement, _as_int(row.get("strength_min"), 0))
    return requirement


def armor_class_from_equipment(sheet: Mapping[str, Any]) -> int:
    """按已装备的护甲/盾牌计算 AC；没有护甲条目时退回卡面显式 AC。

    卡面 ``acFormula`` 能求值时**先返回公式结果**，装备推算整段让位：公式通常
    已经自己写进护甲/盾牌（``@abilities.dex.mod + 13``），再叠一遍装备就是
    双算。这也让战斗 AC 与卡面徽章（``schema`` 同一条公式结论）逐位一致。

    公式缺席 / 含骰式 / 写错时行为与加这条之前完全相同——导入器的卡不写
    ``acFormula``，走原来的装备推算。
    """
    from dnd5e_plugin.schema import _ac_formula  # 局部导入：schema 反向依赖 combat 层面的数据包查找

    formula = _ac_formula(sheet)
    if formula["value"] is not None:
        return max(0, _as_int(formula["value"], 10))
    dex_mod = ability_modifier(ability_score(sheet, "dex"))
    armors = _equipment_rows(sheet, "armor")
    body: dict[str, Any] | None = None
    shields = 0
    for row in armors:
        if _text(row.get("armor_category")).casefold() == "shield":
            shields += max(0, _as_int(row.get("ac_bonus"), 0))
            continue
        if body is None or _as_int(row.get("base_ac"), 0) > _as_int(body.get("base_ac"), 0):
            body = row
    if body is None:
        explicit = sheet.get("armorClass")
        if explicit not in (None, ""):
            return max(0, _as_int(explicit, 10) + shields)
        return max(0, 10 + dex_mod + shields)
    base = _as_int(body.get("base_ac"), 10)
    if bool(body.get("dex_bonus", True)):
        cap = body.get("max_dex_bonus")
        dex_part = dex_mod if cap is None else min(dex_mod, _as_int(cap, dex_mod))
        base += dex_part
    base += max(0, _as_int(body.get("ac_bonus"), 0))
    return max(0, base + shields)


def _proficient_with_weapon(sheet: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    profs = sheet.get("proficiencies")
    profs = profs if isinstance(profs, Mapping) else {}
    declared = _normalized_set(profs.get("weapons"))
    if not declared:
        # 卡面没有声明武器熟练时按“已熟练”处理，避免简化卡永远 +0。
        return True
    candidates = {
        _text(row.get("id")).casefold(),
        _text(row.get("name")).casefold(),
        _display_name(row).casefold(),
        _text(row.get("weapon_category")).casefold(),
        _text(row.get("category")).casefold(),
        "simple" if _text(row.get("weapon_category")).casefold() == "simple" else "",
        "martial" if _text(row.get("weapon_category")).casefold() == "martial" else "",
    }
    return bool(declared & {item for item in candidates if item})


# ---------------------------------------------------------------------------
# 声明式 workflow 钩子（effect_runtime DSL）：命中/未命中后执行白名单动作
# ---------------------------------------------------------------------------

def _combat_hooks(
    attacker_card: Mapping[str, Any] | None,
    attack: Mapping[str, Any],
    attacker: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """收集可执行的钩子：卡级 + 武器行，只跑 ``converted`` 的 DSL。

    ``attacker_card`` 缺席时（AI 直接使用已准备战斗者）回落到准备阶段
    写进战斗者的 ``workflow_hooks``，两条入口同一口径。
    """
    hooks: list[dict[str, Any]] = []
    sources: list[Any] = []
    if isinstance(attacker_card, Mapping):
        sources.append(sheet_of(attacker_card).get("workflow_hooks"))
    if isinstance(attacker, Mapping):
        sources.append(attacker.get("workflow_hooks"))
    for bucket in sources:
        for raw in bucket or []:
            if isinstance(raw, Mapping) and raw.get("status") == "converted" and isinstance(raw.get("dsl"), Mapping):
                hooks.append(dict(raw["dsl"]))
    row_hooks = attack.get("workflow_hooks") if isinstance(attack.get("workflow_hooks"), list) else []
    for raw in row_hooks:
        if isinstance(raw, Mapping) and raw.get("status") == "converted" and isinstance(raw.get("dsl"), Mapping):
            hooks.append(dict(raw["dsl"]))
    return hooks


def _apply_workflow_actions(
    rules: Any,
    attacker: dict[str, Any],
    target: dict[str, Any],
    attack: Mapping[str, Any],
    actions: list[Mapping[str, Any]],
    *,
    rng: Any,
    combat: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """执行 effect_runtime 产出的动作；只做战斗内安全变更，不改文档。"""
    applied: list[dict[str, Any]] = []
    for action in actions:
        kind = _text(action.get("type")).lower()
        if kind == "damage.add":
            dice = _text(action.get("dice") or action.get("amount") or "1d4")
            terms, fixed = _parse_damage(dice)
            rolled, _detail = _roll_terms(terms, fixed, rng, critical=False)
            amount = max(0, int(rolled))
            damage_type = _text(action.get("damage_type") or attack.get("damage_type") or "untyped")
            result = rules._apply_damage(target, amount, damage_type, combat=combat, rng=rng)
            applied.append(
                {
                    "type": kind,
                    "amount": amount,
                    "damage_type": damage_type,
                    "effective": result.get("effective"),
                }
            )
        elif kind == "heal":
            amount = max(0, _as_int(action.get("amount"), 0))
            before = max(0, _as_int(attacker.get("hp"), 0))
            max_hp = max(1, _as_int(attacker.get("max_hp"), 1))
            attacker["hp"] = min(max_hp, before + amount)
            applied.append({"type": kind, "amount": attacker["hp"] - before})
        elif kind == "temp_hp":
            amount = max(0, _as_int(action.get("amount"), 0))
            attacker["temp_hp"] = max(_as_int(attacker.get("temp_hp"), 0), amount)
            applied.append({"type": kind, "amount": amount})
        elif kind == "condition.add":
            condition = _text(action.get("condition"))
            if condition:
                effects_engine = getattr(rules, "effects", None)
                routed = False
                if effects_engine is not None and callable(getattr(effects_engine, "apply", None)):
                    res = effects_engine.apply(
                        target,
                        {
                            "condition": condition,
                            "source": _text(attack.get("name")) or "workflow",
                        },
                        combat=combat,
                    )
                    if not res.get("error"):
                        routed = True
                        if res.get("immune"):
                            applied.append({"type": kind, "condition": condition, "target": "target", "immune": True})
                        else:
                            applied.append({"type": kind, "condition": condition, "target": "target"})
                if not routed:
                    bucket = target.setdefault("conditions", [])
                    if isinstance(bucket, list) and condition not in bucket:
                        bucket.append(condition)
                    applied.append({"type": kind, "condition": condition, "target": "target"})
        elif kind == "condition.remove":
            condition = _text(action.get("condition"))
            if condition:
                effects_engine = getattr(rules, "effects", None)
                if effects_engine is not None and callable(getattr(effects_engine, "remove", None)):
                    effects_engine.remove(target, condition)
                bucket = target.get("conditions")
                if isinstance(bucket, list) and condition in bucket:
                    bucket.remove(condition)
                applied.append({"type": kind, "condition": condition, "target": "target"})
        elif kind == "damage.reduce":
            amount = max(0, _as_int(action.get("amount"), 0))
            applied.append({"type": kind, "amount": amount})
        elif kind == "resource.spend":
            uses = attack.get("uses") if isinstance(attack.get("uses"), Mapping) else None
            if uses is not None:
                uses = dict(uses)
                uses["value"] = max(
                    0, _as_int(uses.get("value"), 0) - max(0, _as_int(action.get("amount"), 1))
                )
                attack["uses"] = uses
                applied.append({"type": kind, "value": uses["value"]})
        else:
            # attack.advantage / save.* 属于掷骰前决策，这里只记录不执行。
            applied.append({"type": kind, "skipped": "pre-roll"})
    return applied



def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def _grants_attack_modes(effects: Any) -> dict[str, Any]:
    """``flags.midi-qol.grants.{advantage,disadvantage}.attack.all`` → 战斗者字段。

    值可以是 ``true``（所有攻击者）或类型列表（Protection from Evil and Good
    只对异怪/天界/元素/妖精/邪魔/亡灵生效）。
    """
    modes: dict[str, Any] = {}
    for kind, key in (
        ("advantage", "flags.midi-qol.grants.advantage.attack.all"),
        ("disadvantage", "flags.midi-qol.grants.disadvantage.attack.all"),
    ):
        value = effects.value(key)
        if isinstance(value, (list, tuple, set)):
            types = [str(item).casefold() for item in value if str(item).strip()]
            if types:
                modes[kind] = types
        elif value is not None and _truthy(value):
            modes[kind] = True
    return modes

def _run_named_hooks(
    trigger: str,
    context: Mapping[str, Any],
    hooks: list[dict[str, Any]],
    *,
    rng: Any,
) -> dict[str, Any] | None:
    if not hooks:
        return None
    try:
        from dnd5e_plugin import effect_runtime as runtime
    except Exception:  # noqa: BLE001 - 模块缺席时静默跳过
        return None

    def hook_rng() -> float:
        """运行时求值器要 ``[0,1)`` 均匀随机；战斗引擎的 rng 是 ``rng(sides)``。"""
        try:
            roll = int(rng(20))
        except Exception:  # noqa: BLE001 - 不可用的 rng 退化为中值
            return 0.5
        return max(0.0, min(0.9999, (roll - 1) / 20.0))

    return runtime.run(trigger, dict(context), hooks, rng=hook_rng)


def _run_workflow_hooks(
    rules: Any,
    attacker: dict[str, Any],
    target: dict[str, Any],
    attack: Mapping[str, Any],
    *,
    attacker_card: Mapping[str, Any] | None,
    hit: bool,
    rng: Any,
    combat: Mapping[str, Any] | None,
    trigger: str | None = None,
) -> dict[str, Any] | None:
    hooks = _combat_hooks(attacker_card, attack, attacker)
    if not hooks:
        return None
    actual_trigger = trigger or ("onHit" if hit else "onMiss")
    context = {"self": attacker, "target": target, "weapon": dict(attack), "hit": bool(hit)}
    outcome = _run_named_hooks(actual_trigger, context, hooks, rng=rng)
    if not isinstance(outcome, Mapping):
        return None
    actions = [item for item in outcome.get("actions") or [] if isinstance(item, Mapping)]
    applied = _apply_workflow_actions(
        rules, attacker, target, attack, actions, rng=rng, combat=combat
    )
    return {
        "trigger": actual_trigger,
        "hooks": len(hooks),
        "actions": applied,
        "notes": list(outcome.get("notes") or []),
    }


def _spellcasting_ability(sheet: Mapping[str, Any]) -> str:
    """卡面施法属性（``activities[attack].attack.ability = spellcasting`` 用）。"""
    casting = sheet.get("spellcasting")
    casting = casting if isinstance(casting, Mapping) else {}
    ability = _text(casting.get("ability")).casefold()
    return ability if ability in {"str", "dex", "con", "int", "wis", "cha"} else "int"


def _effective_proficiency(sheet: Mapping[str, Any], level: Any) -> int:
    """熟练加值：卡面派生值（效果引擎 ``attributes.prof`` 已并入）优先。"""
    explicit = sheet.get("proficiency_bonus")
    if explicit not in (None, ""):
        return _as_int(explicit, proficiency_bonus(level))
    return proficiency_bonus(level)


def _row_item_system(row: Mapping[str, Any]) -> dict[str, Any]:
    """行上规范化物品文档的 ``system``（``row["item"]``）；没有给 ``{}``。"""
    document = row.get("item")
    if not isinstance(document, Mapping):
        return {}
    system = document.get("system")
    return dict(system) if isinstance(system, Mapping) else {}


def _document_dice(base: Mapping[str, Any]) -> str:
    """``system.damage.base.{number,denomination}`` → ``"1d8"``（缺一半给空串）。"""
    number = _as_int(base.get("number"), 0)
    denomination = _as_int(base.get("denomination"), 0)
    if number and denomination:
        return f"{number}d{denomination}"
    return ""


def _document_damage_type(base: Mapping[str, Any]) -> str:
    types = base.get("types")
    if isinstance(types, (list, tuple)) and types:
        return _text(types[0]).casefold()
    return ""


def _document_uses(row: Mapping[str, Any], system: Mapping[str, Any]) -> dict[str, Any] | None:
    """行上 ``uses``（导入器写的）优先，其次读文档 ``system.uses`` / ``system.charges``。

    只做透传展示，**不消耗**：战斗结算不扣次数，卡面「物品」页签读同一个字段。
    """
    row_uses = row.get("uses")
    if isinstance(row_uses, Mapping) and row_uses:
        return dict(row_uses)
    for key in ("uses", "charges"):
        raw = system.get(key)
        if isinstance(raw, Mapping):
            if not (_text(raw.get("max")) or _text(raw.get("value")) or _text(raw.get("spent"))):
                continue
            maximum = _as_int(raw.get("max"), 0)
            current = raw.get("value")
            value = _as_int(current, 0) if _text(current) else max(0, maximum - _as_int(raw.get("spent"), 0))
            return {"value": max(0, value), "max": maximum, "recovery": [], "source": f"document.{key}"}
        number = _as_int(raw, 0) if _text(raw) else 0
        if _text(raw):
            return {"value": max(0, number), "max": max(0, number), "recovery": [], "source": f"document.{key}"}
    return None


def _weapon_attack(row: Mapping[str, Any], sheet: Mapping[str, Any]) -> dict[str, Any]:
    properties = [_text(item).casefold() for item in row.get("properties") or []]
    # 文档兜底：行上没投影到 ``properties`` 时（手工粘贴/旧导入的行），
    # 按物品文档的 ``system.properties`` 补一遍（文档 > 扁平字段）。
    system = _row_item_system(row)
    raw_props = system.get("properties")
    for prop in raw_props if isinstance(raw_props, (list, tuple)) else []:
        text = _text(prop).casefold()
        if text and text not in properties:
            properties.append(text)
    kind = _text(row.get("kind")).casefold() or ("ranged" if "ammunition" in properties else "melee")
    # 物品活动可显式指定攻击属性（``activities[…].attack.ability``）：
    # ``spellcasting`` 解析成卡面施法属性，其余按属性键直取。
    override = _text(row.get("attack_ability")).casefold()
    if override == "spellcasting":
        ability = _spellcasting_ability(sheet)
    elif override in {"finesse", "best"}:
        # FVTT ``attack.ability = finesse``：力/敏取高。
        ability = (
            "dex"
            if ability_score(sheet, "dex") >= ability_score(sheet, "str")
            else "str"
        )
    elif override in {"str", "dex", "con", "int", "wis", "cha"}:
        ability = override
    else:
        if "finesse" in properties:
            ability = (
                "dex"
                if ability_score(sheet, "dex") >= ability_score(sheet, "str")
                else "str"
            )
        else:
            ability = "dex" if kind == "ranged" else "str"
    modifier = ability_modifier(ability_score(sheet, ability))
    level = sheet.get("level", 1)
    bonus = modifier + (_effective_proficiency(sheet, level) if _proficient_with_weapon(sheet, row) else 0)
    # ``activities[…].attack.bonus`` 这类物品活动覆盖值是「攻击检定加值」，叠加在
    # 属性+熟练之上（FVTT 语义：进攻击骰公式的额外项）。
    bonus += _as_int(row.get("attack_bonus"), 0)
    damage = row.get("damage") if isinstance(row.get("damage"), Mapping) else {}
    # 伤害骰 / 伤害类型 / 双手骰：行的扁平字段 → 物品文档 → 兜底（``1d4`` / 钝击）。
    doc_damage = system.get("damage") if isinstance(system.get("damage"), Mapping) else {}
    doc_base = doc_damage.get("base") if isinstance(doc_damage.get("base"), Mapping) else {}
    doc_versatile = (
        doc_damage.get("versatile") if isinstance(doc_damage.get("versatile"), Mapping) else {}
    )
    damage_dice = _text(damage.get("dice")) or _document_dice(doc_base) or "1d4"
    damage_type = _text(damage.get("type")) or _document_damage_type(doc_base) or "bludgeoning"
    versatile_dice = _text(row.get("versatile_damage")) or _document_dice(doc_versatile)
    attack = {
        "id": _text(row.get("id")),
        "name": _display_name(row) or _text(row.get("name")),
        "kind": kind,
        "ability": ability,
        "attack_bonus": bonus,
        "damage_bonus": modifier,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        "versatile_dice": versatile_dice,
        "properties": properties,
    }
    uses = _document_uses(row, system)
    if uses is not None:
        # 消耗品/有限次数物品：只透传展示（不消耗），战斗 UI 与卡面读同一份。
        attack["uses"] = uses
    range_override = row.get("range_override") or (
        row.get("range") if isinstance(row.get("range"), Mapping) else None
    )
    if isinstance(range_override, Mapping) and range_override:
        attack["range"] = dict(range_override)
    elif isinstance(system.get("range"), Mapping) and system.get("range"):
        # 文档射程（``system.range.{value,long,units}``）：行上没有射程时才用。
        doc_range = system.get("range") or {}
        normal = _as_int(doc_range.get("value"), 0)
        long_range = _as_int(doc_range.get("long"), 0)
        if normal or long_range:
            attack["range"] = {
                "normal_ft": max(0, normal),
                "long_ft": max(0, long_range),
                "units": _text(doc_range.get("units")) or "ft",
            }
    return attack


def _sheet_item_documents(sheet: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """``sheet.equipment[].item`` 按 id / item_id / 名字（大小写归一）索引。

    战斗行来自 ``dnd5e-srd`` 库（按 id/名字查表），卡面自带的规范化文档要
    按同一套键挂回去，``_weapon_attack`` 才能读到文档字段。
    """
    raw = sheet.get("equipment")
    docs: dict[str, dict[str, Any]] = {}
    for row in raw if isinstance(raw, list) else []:
        if not isinstance(row, Mapping):
            continue
        document = row.get("item")
        if not isinstance(document, Mapping) or not document:
            continue
        keys = [
            _text(row.get("id")),
            _text(row.get("item_id")),
            _text(row.get("name")),
            _text(document.get("id")),
            _text(document.get("name")),
        ]
        for key in keys:
            if key:
                docs.setdefault(key.casefold(), dict(document))
    return docs


def _player_attacks(sheet: Mapping[str, Any], effects: Any = None) -> list[dict[str, Any]]:
    """装备行 → 攻击表。

    顺序：库行 → 挂上卡面物品文档（``equipment[].item``）→ 叠加物品作用域效果
    （``weapon_row``）→ 按扁平字段算攻击属性与伤害骰。没有文档且没有效果时
    逐字节同旧实现。
    """
    rows = [row for row in _equipment_rows(sheet, "weapon") if row.get("category") == "weapon"]
    documents = _sheet_item_documents(sheet)
    if documents:
        attached: list[dict[str, Any]] = []
        for row in rows:
            keys = [
                _text(row.get("id")).casefold(),
                _text(row.get("name")).casefold(),
                _display_name(row).casefold(),
            ]
            document = next((documents[key] for key in keys if key and key in documents), None)
            if document is not None:
                row = {**row, "item": document}
            attached.append(row)
        rows = attached
    has_effects = effects is not None and not effects.empty and getattr(effects, "items", None)
    if has_effects or documents:
        rows = [merge_weapon_row(row, effects if has_effects else None) for row in rows]
    attacks = [_weapon_attack(row, sheet) for row in rows]
    return attacks or [dict(DEFAULT_UNARMED)]


def _monster_attacks(monster: Mapping[str, Any]) -> list[dict[str, Any]]:
    from dnd5e_plugin.combat_actions import parse_rider_save

    attacks: list[dict[str, Any]] = []
    for action in monster.get("actions") or []:
        if not isinstance(action, Mapping):
            continue
        action_type = _text(action.get("type")).casefold()
        if "weapon" not in action_type and action_type not in {"melee", "ranged"}:
            continue
        damage_rows = [
            item for item in (action.get("damage") if isinstance(action.get("damage"), list) else [])
            if isinstance(item, Mapping)
        ]
        damage = damage_rows[0] if damage_rows else {}
        extra_damage = [
            {
                "dice": _text(row.get("dice")),
                "type": _text(row.get("type") or "untyped"),
            }
            for row in damage_rows[1:]
            if _text(row.get("dice"))
        ]
        row_out: dict[str, Any] = {
            "id": _text(action.get("name")),
            "name": _text(action.get("name")),
            "kind": "ranged" if "ranged" in action_type and "melee" not in action_type else "melee",
            "attack_bonus": _as_int(action.get("attack_bonus"), 0),
            "damage_bonus": 0,
            "damage_dice": _text(damage.get("dice") or "1d4"),
            "damage_type": _text(damage.get("type") or "bludgeoning"),
            "versatile_dice": "",
            "properties": [],
        }
        if _as_int(action.get("reach_ft"), 0) > 0:
            row_out["reach_ft"] = _as_int(action.get("reach_ft"), 5)
        if isinstance(action.get("range"), Mapping) and action.get("range"):
            row_out["range"] = dict(action["range"])
        if extra_damage:
            row_out["extra_damage"] = extra_damage
        rider = parse_rider_save(action)
        if rider is not None:
            row_out["rider_save"] = rider
        if _text(action.get("text")):
            row_out["text"] = _text(action.get("text"))
        attacks.append(row_out)
    return attacks


class Dnd5eCombatRules:
    """5e 战斗实现；核心按 ``attack_mode="d20"`` 委托整次攻击。"""

    ruleset_id = "dnd5e"
    display_name = "D&D 5e（SRD 5.1）"
    attack_mode = "d20"

    # -- 先攻与行动经济 ---------------------------------------------------
    def roll_initiative(self, combatant: Mapping[str, Any], rng: Any, settings: Any) -> int:
        mode = _text(house_rule(settings, "dnd5e_initiative_mode", "roll")).lower()
        dex = self._dex_mod(combatant)
        if mode == "fixed":
            return 10 + dex
        if mode == "advantage":
            return max(_roll_die(rng, 20), _roll_die(rng, 20)) + dex
        if combatant.get("surprised") and _text(
            house_rule(settings, "dnd5e_surprise_rule", "standard")
        ).lower() == "initiative_disadvantage":
            return min(_roll_die(rng, 20), _roll_die(rng, 20)) + dex
        return _roll_die(rng, 20) + dex

    def initiative_tiebreak(self, combatant: Mapping[str, Any]) -> int:
        return self._dex_mod(combatant)

    def actions_per_round(self, combatant: Mapping[str, Any], settings: Any) -> int:
        return 1

    def reaction_limit(self, combatant: Mapping[str, Any], settings: Any) -> int:
        return 1

    def action_budget(self, combatant: Mapping[str, Any], settings: Any) -> dict[str, int]:
        speed = effective_speed(combatant, _as_int(combatant.get("speed_ft"), 30))
        # 变体负重的分级在开战准备时按房间开关写入，这里只消费结果。
        encumbrance = _text(combatant.get("encumbrance")).lower()
        if encumbrance == "heavy":
            speed = max(0, speed - 20)
        elif encumbrance == "light":
            speed = max(0, speed - 10)
        return {
            "action": 1,
            "bonus_action": 1,
            "reaction": 1,
            "movement": speed,
        }

    def is_incapacitated(self, combatant: Mapping[str, Any]) -> bool:
        if combatant.get("dead"):
            return True
        if combatant.get("dying"):
            # 0 HP 未稳定者仍要在自己回合开始掷死亡豁免，不能跳过。
            return False
        return _text(combatant.get("status")).casefold() in {"unconscious", "stable"}

    # -- 开战准备 ---------------------------------------------------------
    def prepare_combatant(
        self,
        combatant: dict[str, Any],
        *,
        card: Mapping[str, Any] | None = None,
        settings: Any = None,
    ) -> None:
        if combatant.get("is_player"):
            self._prepare_player(combatant, card, settings)
            return
        monster_id = _text(combatant.get("monster_id"))
        if monster_id:
            monster = _pack_entry("monster", monster_id)
            if monster is None:
                raise ValueError(f"数据包 dnd5e-srd 中没有怪物“{monster_id}”")
            self._apply_monster(combatant, monster)
            combatant.setdefault("combatant_id", combatant_id_for(combatant.get("name")))
            return
        combatant.setdefault("abilities", self._ability_scores_from_flat(combatant))
        combatant.setdefault("armorClass", _as_int(combatant.get("ac"), 10 + self._dex_mod(combatant)))
        combatant.setdefault("attacks", [dict(DEFAULT_UNARMED)])
        combatant.setdefault("speed_ft", 30)
        combatant.setdefault("temp_hp", 0)
        combatant.setdefault("combatant_id", combatant_id_for(combatant.get("name")))

    def prepare_combatant_from_module(
        self,
        combatant: dict[str, Any],
        module: Mapping[str, Any],
        *,
        settings: Any = None,
    ) -> None:
        """把剧本 NPC 模块映射成 5e 战斗者；核心只负责转交模块原文。"""
        from dnd5e_plugin.statblock import combatant_from_module

        spec = combatant_from_module(module)
        name = _text(combatant.get("name")) or spec["name"]
        side = _text(combatant.get("side")) or spec.get("side") or "enemy"
        abilities = dict(spec["abilities"])
        combatant.update(
            {
                "is_player": False,
                "is_npc": True,
                "side": side,
                "combatant_id": combatant_id_for(name),
                "module_id": spec.get("module_id") or _text(module.get("id")),
                "monster_id": spec.get("monster_id") or "",
                "monster_name": spec.get("monster_name") or spec.get("display_name") or name,
                "display_name": spec.get("display_name") or name,
                "abilities": abilities,
                "dex": abilities.get("dex", 10),
                "str": abilities.get("str", 10),
                "con": abilities.get("con", 10),
                "armorClass": _as_int(spec.get("armorClass"), 10),
                "max_hp": max(1, _as_int(spec.get("max_hp"), 1)),
                "hp": max(0, _as_int(spec.get("hp"), 1)),
                "temp_hp": max(0, _as_int(spec.get("temp_hp"), 0)),
                "speed_ft": max(0, _as_int(spec.get("speed_ft"), 30)),
                "attacks": [dict(row) for row in spec.get("attacks") or []],
                "creature_type": _text(spec.get("creature_type")).casefold() or "humanoid",
                "size": _text(spec.get("size")),
                "cr": spec.get("cr") or "",
                "xp": _as_int(spec.get("xp"), 0),
                "damage_resistances": list(spec.get("damage_resistances") or []),
                "damage_vulnerabilities": list(spec.get("damage_vulnerabilities") or []),
                "damage_immunities": list(spec.get("damage_immunities") or []),
                "statblock_source": spec.get("source") or "",
            }
        )
        # statblock 把 ``attributes.ac.cover`` 并进了 ``armorClass``（与
        # :meth:`_prepare_player` 同口径）：这里一并透给战斗者，攻击结算只补差额。
        if _as_int(spec.get("ac_cover"), 0) > 0:
            combatant["ac_cover"] = _as_int(spec.get("ac_cover"), 0)
        # 施法透传：模块 statblock 自带的施法档案/法术位/法术清单落到战斗者上，
        # 核心法术管线（spells.py）按 spellcasting.spellSaveDC、spell_slots、
        # spells_known/spells_prepared 消费，反制与升环判定无需再查卡面。
        spell_profile = spec.get("spellcasting")
        if isinstance(spell_profile, Mapping):
            combatant["spellcasting"] = dict(spell_profile)
        slot_rows = spec.get("spell_slots")
        if isinstance(slot_rows, Mapping) and slot_rows:
            combatant["spell_slots"] = {
                str(key): dict(row) for key, row in slot_rows.items() if isinstance(row, Mapping)
            }
        known = spec.get("spells_known")
        if known:
            combatant["spells_known"] = list(known)
        prepared = spec.get("spells_prepared")
        if prepared:
            combatant["spells_prepared"] = list(prepared)
        if combatant["hp"] > combatant["max_hp"]:
            combatant["hp"] = combatant["max_hp"]

    def _prepare_player(
        self,
        combatant: dict[str, Any],
        card: Any,
        settings: Any = None,
    ) -> None:
        sheet = sheet_of(card) if isinstance(card, Mapping) else {}
        # 效果引擎统一视图：空视图时下面所有分支都不改一个数（回归铁律）。
        effects = effective_sheet(sheet)
        ability_source = sheet.get("abilities") or sheet.get("attributes")
        if not effects.empty:
            # ``system.abilities.*.value``：先合并底层属性值，再走派生。
            ability_source = effects.merged_abilities(ability_source)
        abilities = self._normalize_abilities(ability_source)
        combatant["abilities"] = abilities
        combatant["level"] = max(1, min(20, _as_int(sheet.get("level"), 1)))
        profs = sheet.get("proficiencies")
        combatant["proficiencies"] = dict(profs) if isinstance(profs, Mapping) else {}
        # 钩子随战斗者带上：AI/无卡的攻击路径也能跑同一批钩子（与效果是否为空无关）。
        if isinstance(sheet.get("workflow_hooks"), list):
            combatant["workflow_hooks"] = list(sheet["workflow_hooks"])
        combatant["dex"] = abilities["dex"]
        combatant["str"] = abilities["str"]
        combatant["con"] = abilities["con"]

        hp = sheet.get("hp") if isinstance(sheet.get("hp"), Mapping) else {}
        max_hp = max(
            1,
            _as_int(hp.get("max"), _as_int(sheet.get("maxHp"), _as_int(combatant.get("max_hp"), 1))),
        )
        if not effects.empty:
            # ``system.attributes.hp.bonus`` / ``hp.max``：效果级生命上限。
            max_hp = effects.max_hp(max_hp)
        card_current = card.get("currentHp") if isinstance(card, Mapping) else None
        if card_current in (None, ""):
            card_current = hp.get("current")
        # 先算效果后的上限，再夹当前 HP（顺序反了会把 30/24 的组合提前压到 24）。
        current = max(0, min(max_hp, _as_int(card_current, _as_int(combatant.get("hp"), max_hp))))
        combatant["max_hp"] = max_hp
        combatant["hp"] = current
        combatant["temp_hp"] = max(0, _as_int(hp.get("temp"), 0))
        combatant["armorClass"] = armor_class_from_equipment(sheet)
        if not effects.empty:
            combatant["armorClass"] = effects.armor_class(
                _as_int(combatant["armorClass"], 10),
                explicit=sheet.get("armorClass") not in (None, ""),
                dex_mod=ability_modifier(abilities.get("dex", 10)),
            )
            # ``attributes.ac.cover`` 已经含在上面的 AC 里：记下它，攻击结算
            # 才能「只补差额」，同一个掩蔽不会加两次。
            cover = effects.ac_cover
            if cover:
                combatant["ac_cover"] = cover
        # 卡面 ``base_speed`` 是效果前原始速度（pack 写入）；没有时用 speed。
        base_speed = max(0, _as_int(sheet.get("base_speed"), _as_int(sheet.get("speed"), 30)))
        # ``system.attributes.movement.*`` → 分速模型；walk 继续落 ``speed_ft``，
        # fly/swim/climb/burrow/jump 只在有值时写进 ``speeds``（卡面只显示有值的）。
        if effects.empty:
            combatant["speed_ft"] = base_speed
        else:
            speeds = effects.speeds(base_speed, 30, sheet.get("base_speeds"))
            combatant["speed_ft"] = int(speeds.get("walk", base_speed))
            extra = {key: value for key, value in speeds.items() if key != "walk" and value}
            if extra:
                combatant["speeds"] = speeds
        if not effects.empty:
            # ``attributes.prof``：熟练加值覆盖/加值，战斗者带一份供攻击与豁免读取。
            combatant["proficiency_bonus"] = effects.proficiency_bonus(
                max(1, min(20, _as_int(sheet.get("level"), 1)))
            )
            dm_row = effects.damage_reduction_row()
            if dm_row:
                # ``traits.dm``：减伤在抗性/易伤之后、吸收临时生命之前结算。
                combatant["damage_reduction"] = dm_row
            grants = _grants_attack_modes(effects)
            if grants:
                # 目标侧：攻击者对「我」的掷骰优势/劣势（combat 结算时读）。
                combatant["grants_attack"] = grants
            if _truthy(effects.value("flags.dnd5e.halflingLucky")):
                combatant["halfling_lucky"] = True
            combatant["effect_attack_roll_mode"] = {
                "mwak": effects.attack_roll_mode("mwak"),
                "rwak": effects.attack_roll_mode("rwak"),
            }
            combatant["effect_critical_threshold"] = {
                "mwak": effects.critical_threshold("mwak"),
                "rwak": effects.critical_threshold("rwak"),
            }
        requirement = armor_strength_requirement(sheet)
        if requirement and abilities.get("str", 10) < requirement:
            # 力量不满足护甲需求：速度 -10 英尺（SRD 护甲表）。
            combatant["armor_strength_penalty"] = requirement
            combatant["speed_ft"] = max(0, combatant["speed_ft"] - 10)
        attacks = _player_attacks(effects.merged_sheet(sheet) if not effects.empty else sheet, effects)
        combatant["attacks"] = attacks if effects.empty else effects.apply_attacks(attacks)
        combatant["carried_weight_lb"] = _carried_weight_lb(sheet)
        # 变体负重是房间开关；关闭时不写任何标记，行动经济按原速度结算。
        level = ""
        if _rule_flag(settings, "dnd5e_variant_encumbrance"):
            level = encumbrance_level(abilities.get("str", 10), combatant["carried_weight_lb"])
        if level:
            combatant["encumbrance"] = level
        # 玩家默认 humanoid；角色卡显式声明时以卡为准。
        combatant.setdefault(
            "creature_type",
            _text(sheet.get("creature_type")).casefold() or "humanoid",
        )
        combatant["damage_resistances"] = list(sheet.get("damage_resistances") or [])
        combatant["damage_vulnerabilities"] = list(sheet.get("damage_vulnerabilities") or [])
        combatant["damage_immunities"] = list(sheet.get("damage_immunities") or [])
        if not effects.empty:
            # 抗性/免疫/易伤：工程里 traits.dr/dv/di 走同一份战斗者字段。
            combatant["damage_resistances"] = effects.extend_traits(
                combatant["damage_resistances"], "dr"
            )
            combatant["damage_vulnerabilities"] = effects.extend_traits(
                combatant["damage_vulnerabilities"], "dv"
            )
            combatant["damage_immunities"] = effects.extend_traits(
                combatant["damage_immunities"], "di"
            )
            # traits.ci.value：免疫的条件不会被 effects.apply 施加。
            combatant["condition_immunities"] = effects.extend_traits(
                combatant.get("condition_immunities"), "ci"
            )
        from dnd5e_plugin.spells import prepare_spellcasting

        prepare_spellcasting(combatant, sheet)
        from dnd5e_plugin.combat_actions import (
            class_id_of,
            ensure_feature_uses,
            extra_attacks_count,
        )

        cid = class_id_of(combatant, card)
        if cid:
            combatant["class_id"] = cid
        if isinstance(sheet.get("features"), list) and sheet.get("features"):
            combatant["features"] = list(sheet["features"])
        extra_atk = extra_attacks_count(combatant, card)
        if extra_atk > 1:
            combatant["extra_attacks"] = extra_atk
        ensure_feature_uses(combatant, card)
        if not effects.empty:
            profile = combatant.get("spellcasting")
            delta = effects.spell_attack_bonus()
            if isinstance(profile, dict) and delta:
                profile["spellAttackBonus"] = _as_int(profile.get("spellAttackBonus"), 0) + delta
        if current <= 0:
            combatant["dying"] = True
            combatant["unconscious"] = True
            combatant["status"] = "dying"
            combatant.setdefault("death_saves", {"successes": 0, "failures": 0, "stable": False})

    def _apply_monster(self, combatant: dict[str, Any], monster: Mapping[str, Any]) -> None:
        ac_rows = monster.get("ac") if isinstance(monster.get("ac"), list) else []
        ac = _as_int(ac_rows[0].get("value"), 10) if ac_rows and isinstance(ac_rows[0], Mapping) else 10
        hp = monster.get("hp") if isinstance(monster.get("hp"), Mapping) else {}
        max_hp = max(1, _as_int(hp.get("average"), 1))
        combatant["armorClass"] = ac
        combatant["max_hp"] = max_hp
        combatant["hp"] = max_hp
        combatant["temp_hp"] = 0
        abilities = self._normalize_abilities(monster.get("abilities"))
        combatant["abilities"] = abilities
        combatant["dex"] = abilities["dex"]
        combatant["str"] = abilities["str"]
        combatant["con"] = abilities["con"]
        speed = monster.get("speed") if isinstance(monster.get("speed"), Mapping) else {}
        combatant["speed_ft"] = max(0, _as_int(speed.get("walk"), 30))
        combatant["attacks"] = _monster_attacks(monster)
        combatant["monster_name"] = _display_name(monster)
        # 目标限制（如只有 humanoid 生效）需要生物类型；SRD 的 type 是权威来源。
        creature_type = _text(monster.get("type")).casefold()
        if creature_type:
            combatant["creature_type"] = creature_type
        combatant["damage_resistances"] = list(monster.get("damage_resistances") or [])
        combatant["damage_vulnerabilities"] = list(monster.get("damage_vulnerabilities") or [])
        combatant["damage_immunities"] = list(monster.get("damage_immunities") or [])
        if isinstance(monster.get("traits"), list) and monster.get("traits"):
            combatant["traits"] = [dict(t) if isinstance(t, Mapping) else {"name": str(t)} for t in monster["traits"]]
        if isinstance(monster.get("reactions"), list) and monster.get("reactions"):
            combatant["reactions"] = [dict(r) if isinstance(r, Mapping) else {"name": str(r)} for r in monster["reactions"]]
        if isinstance(monster.get("legendary_actions"), list) and monster.get("legendary_actions"):
            combatant["legendary_actions"] = [
                dict(la) if isinstance(la, Mapping) else {"name": str(la)} for la in monster["legendary_actions"]
            ]
        if isinstance(monster.get("senses"), Mapping) and monster.get("senses"):
            combatant["senses"] = dict(monster["senses"])
        if isinstance(monster.get("skills"), Mapping) and monster.get("skills"):
            combatant["skills"] = dict(monster["skills"])
        from dnd5e_plugin.combat_actions import parse_monster_multiattack

        multi = parse_monster_multiattack(monster)
        if multi > 1:
            combatant["multiattack"] = multi
            combatant["extra_attacks"] = multi

    # -- 攻击结算 ---------------------------------------------------------
    def reaction_candidates_for_attack(
        self,
        attacker: Mapping[str, Any],
        target: Mapping[str, Any],
        action: Mapping[str, Any],
        plan: Mapping[str, Any],
        *,
        attacker_card: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """返回命中后目标可用的全部 5e 反应选项（护盾/直觉闪避/吸收元素/招架）。"""
        from dnd5e_plugin.combat_actions import reaction_candidates_for_attack as _candidates

        attack = self._select_attack(attacker, action.get("weapon"), attacker_card)
        return _candidates(target, attacker, attack, plan)

    def resolve_attack_action(
        self,
        attacker: dict[str, Any],
        target: dict[str, Any],
        action: Mapping[str, Any],
        *,
        attacker_card: Mapping[str, Any] | None = None,
        target_card: Mapping[str, Any] | None = None,
        rng: Callable[[int], int] | None = None,
        settings: Any = None,
        combat: Mapping[str, Any] | None = None,
        ac_bonus: int = 0,
        damage_multiplier: float = 1.0,
        temp_resist_type: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        slot = _text(action.get("slot") or action.get("action_slot") or "action").lower()
        if slot not in {"action", "bonus_action", "reaction"}:
            return {"error": f"d20 攻击不支持行动槽“{slot}”"}
        attack = self._select_attack(attacker, action.get("weapon"), attacker_card)
        if attack is None:
            return {"error": f"{attacker.get('name')} 没有可用的攻击"}

        is_ranged = _text(attack.get("kind")).casefold() == "ranged"
        attack_ability = _text(attack.get("ability")).casefold() or ("dex" if is_ranged else "str")
        # 射程判定（传入 range_distance_ft 时生效：超远射程拒绝，普通~远射程劣势）
        range_disadv = False
        range_note = ""
        dist_raw = action.get("range_distance_ft")
        if is_ranged and dist_raw not in (None, ""):
            dist_ft = _as_int(dist_raw, 0)
            rng_info = attack.get("range") if isinstance(attack.get("range"), Mapping) else {}
            normal_ft = _as_int(rng_info.get("normal_ft", rng_info.get("value")), 0)
            long_ft = _as_int(rng_info.get("long_ft", rng_info.get("long")), 0)
            if long_ft > 0 and dist_ft > long_ft:
                return {"error": f"目标距离 {dist_ft} ft，超出{attack.get('name')}最大射程 {long_ft} ft。"}
            if normal_ft > 0 and dist_ft > normal_ft:
                range_disadv = True
                range_note = f"远射程劣势（{dist_ft} ft > {normal_ft} ft）"

        # 消耗品/有限次数武器（显式 consume_use=True 且非 dry_run 时扣减）
        if action.get("consume_use") and not dry_run:
            for orig in attacker.get("attacks") or []:
                if isinstance(orig, dict) and _text(orig.get("name")).casefold() == _text(attack.get("name")).casefold():
                    uses_row = orig.get("uses")
                    if isinstance(uses_row, dict) and _as_int(uses_row.get("max"), 0) > 0:
                        cur_u = _as_int(uses_row.get("value"), 0)
                        if cur_u <= 0:
                            return {"error": f"{attack.get('name')} 的可用次数已耗尽。"}
                        uses_row["value"] = cur_u - 1
                        attack = {**attack, "uses": dict(uses_row)}
                    break

        # 效果引擎（midi-qol 子集）：攻击 d20 模式与暴击阈值。卡面没效果时零影响。
        effect_roll_mode = 0
        crit_threshold = 20
        card_effects = None
        attack_kind = "rwak" if is_ranged else "mwak"
        if isinstance(attacker_card, Mapping):
            card_effects = effective_sheet(sheet_of(attacker_card))
            if not card_effects.empty:
                effect_roll_mode = card_effects.attack_roll_mode(attack_kind)
                crit_threshold = card_effects.critical_threshold(attack_kind)
        if card_effects is None or card_effects.empty:
            modes = attacker.get("effect_attack_roll_mode")
            if isinstance(modes, Mapping):
                effect_roll_mode = _as_int(modes.get(attack_kind), 0)
            thresholds = attacker.get("effect_critical_threshold")
            if isinstance(thresholds, Mapping):
                crit_threshold = max(2, min(20, _as_int(thresholds.get(attack_kind), 20)))

        # onUse 掷骰前工作流钩子（只读 pre-roll 优劣势，dry_run 安全）
        on_use_adv = False
        on_use_dis = False
        all_hooks = _combat_hooks(attacker_card, attack, attacker)
        if all_hooks:
            pre_outcome = _run_named_hooks(
                "onUse",
                {"self": attacker, "target": target, "weapon": dict(attack), "hit": False},
                all_hooks,
                rng=rng,
            )
            for act in (pre_outcome or {}).get("actions") or []:
                if not isinstance(act, Mapping):
                    continue
                atype = _text(act.get("type")).lower()
                if atype == "attack.advantage":
                    on_use_adv = True
                elif atype == "attack.disadvantage":
                    on_use_dis = True

        # 鲁莽攻击开关：内联开启时立刻挂上鲁莽姿态（非 dry_run）
        flavor_tags: list[str] = []
        a_flags = flags_of(attacker)
        reckless_used = bool(action.get("reckless")) and not is_ranged and attack_ability == "str"
        if reckless_used and not dry_run:
            remove_effect(attacker, kind="feature", source="reckless_attack")
            add_effect(
                attacker,
                {
                    "kind": "feature",
                    "label": "鲁莽攻击",
                    "source": "reckless_attack",
                    "duration": {"unit": "turn", "remaining": 1, "timing": "turn_start"},
                    "detail": {
                        "feature": "reckless_attack",
                        "effects": {
                            "melee_str_attack_advantage": True,
                            "attacks_against_advantage": True,
                        },
                    },
                },
            )
            flavor_tags.append("reckless_attack")

        condition_mods = attack_modifiers(
            attacker,
            target,
            ranged=is_ranged,
        )
        preset_rolls = action.get("attack_rolls")
        if isinstance(preset_rolls, list) and preset_rolls:
            rolls = [max(1, min(20, _as_int(item, 10))) for item in preset_rolls[:2]]
            natural = _as_int(action.get("attack_roll"), rolls[0])
            natural = max(1, min(20, natural)) if natural else rolls[0]
        else:
            attack_roll = action.get("attack_roll")
            rolls = []
            if attack_roll not in (None, ""):
                natural = max(1, min(20, _as_int(attack_roll, 10)))
                rolls = [natural]
            else:
                natural = _roll_die(rng, 20)
                rolls = [natural]
        advantage = (
            bool(action.get("advantage") or action.get("adv"))
            or condition_mods["advantage"]
            or on_use_adv
            or reckless_used
            or (bool(a_flags.get("melee_str_attack_advantage")) and not is_ranged and attack_ability == "str")
        )
        disadvantage = (
            bool(action.get("disadvantage") or action.get("dis"))
            or condition_mods["disadvantage"]
            or on_use_dis
            or range_disadv
            or (is_ranged and bool(action.get("ranged_in_melee")))
        )
        if effect_roll_mode > 0:
            advantage = True
        elif effect_roll_mode < 0:
            disadvantage = True
        if (
            _rule_flag(settings, "dnd5e_flanking")
            and (action.get("flanking") or action.get("flank"))
            and not is_ranged
        ):
            advantage = True
            flavor_tags.append("flanking")
        if _text(attacker.get("encumbrance")).lower() == "heavy":
            disadvantage = True
        granted = target.get("grants_attack") if isinstance(target, Mapping) else None
        if isinstance(granted, Mapping):
            attacker_type = _text(attacker.get("creature_type")).casefold()
            for kind, value in granted.items():
                matched = (
                    attacker_type in {str(item).casefold() for item in value}
                    if isinstance(value, (list, tuple, set))
                    else bool(value)
                )
                if matched and kind == "advantage":
                    advantage = True
                elif matched and kind == "disadvantage":
                    disadvantage = True
        if advantage and disadvantage:
            advantage = disadvantage = False
        if not isinstance(preset_rolls, list) or not preset_rolls:
            if advantage or disadvantage:
                second = _roll_die(rng, 20)
                rolls.append(second)
                natural = max(rolls) if advantage else min(rolls)

        # 半身人幸运：d20 掷出 1 时重掷一次（本作按「每次攻击一次」实现）。
        if natural == 1 and attacker.get("halfling_lucky"):
            rerolled = _roll_die(rng, 20)
            rolls.append(rerolled)
            natural = rerolled

        # 一次性姿态（隐匿/协助/被牵制）：掷骰后消耗（dry_run 不消耗）
        if not dry_run:
            consume_attack_stances(attacker, target)

        target_ac = _as_int(target.get("armorClass") or target.get("ac"), 10)
        # 生效中的临时 AC 效果（如护盾术 +5 持续至下回合开始、虔诚护盾 +2）
        target_ac += effect_ac_bonus(target)
        baked_cover = max(0, _as_int(target.get("ac_cover"), 0))
        cover = _text(action.get("cover")).lower()
        cover_enabled = _text(house_rule(settings, "dnd5e_cover_rule", "standard")).lower() != "none"
        action_cover = 0
        if cover_enabled and cover in {"half", "半", "half_cover"}:
            action_cover = 2
        elif cover_enabled and cover in {"three_quarters", "3/4", "四分之三"}:
            action_cover = 5
        elif cover_enabled and cover in {"full", "全", "full_cover"}:
            return self._attack_result(
                attacker,
                target,
                attack,
                natural,
                rolls,
                0,
                target_ac,
                False,
                False,
                None,
                "目标处于全掩体，不能被直接攻击。",
                advantage=advantage,
                disadvantage=disadvantage,
            )
        if cover_enabled:
            target_ac += max(0, action_cover - baked_cover)
        else:
            target_ac = max(0, target_ac - baked_cover)
        target_ac += max(0, _as_int(ac_bonus, 0))

        # 额外攻击加值骰（如祝福术 1d4 / 诗人激励）与固定修正；忽略整数 0（CoC 奖励骰字段）
        attack_bonus = _as_int(attack.get("attack_bonus"), 0) + _as_int(action.get("attack_bonus_extra"), 0)
        bonus_die_note = ""
        frozen_bonus_rolled: int | None = None
        raw_bonus_dice = action.get("bonus_dice_formula")
        if raw_bonus_dice is None and isinstance(action.get("bonus_dice"), str):
            raw_bonus_dice = action.get("bonus_dice")
        bonus_dice_expr = _text(raw_bonus_dice)
        if action.get("bonus_dice_rolled") not in (None, ""):
            frozen_bonus_rolled = _as_int(action.get("bonus_dice_rolled"), 0)
            attack_bonus += frozen_bonus_rolled
            bonus_die_note = _text(action.get("bonus_dice_note")) or (
                f"加值骰 {bonus_dice_expr}={frozen_bonus_rolled}" if bonus_dice_expr else f"加值骰={frozen_bonus_rolled}"
            )
            if not dry_run and action.get("consume_inspiration"):
                remove_effect(attacker, kind="feature", source="bardic_inspiration")
        elif bonus_dice_expr and bonus_dice_expr != "0":
            b_terms, b_fixed = _parse_damage(bonus_dice_expr)
            b_rolled, _b_det = _roll_terms(b_terms, b_fixed, rng, critical=False)
            frozen_bonus_rolled = b_rolled
            attack_bonus += b_rolled
            bonus_die_note = f"加值骰 {bonus_dice_expr}={b_rolled}"
            if not dry_run and action.get("consume_inspiration"):
                remove_effect(attacker, kind="feature", source="bardic_inspiration")
        total = natural + attack_bonus
        critical_candidate = natural >= crit_threshold
        hit = natural >= 20 or (natural != 1 and total >= target_ac)
        auto_crit_triggered = bool(hit and condition_mods["auto_crit"] and not critical_candidate)
        critical = bool(hit and (critical_candidate or condition_mods["auto_crit"]))
        critical_mode = "double_dice"
        critical_rule = _text(house_rule(settings, "dnd5e_critical_rule", "standard")).lower()
        frozen_confirm_roll: int | None = None
        if critical_rule == "none":
            critical = False
            auto_crit_triggered = False
        elif critical and critical_rule == "confirm":
            if action.get("confirm_roll") not in (None, ""):
                confirm = max(1, min(20, _as_int(action.get("confirm_roll"), 10)))
            else:
                confirm = _roll_die(rng, 20)
            frozen_confirm_roll = confirm
            if confirm + attack_bonus < target_ac:
                critical = False
                auto_crit_triggered = False
        elif critical and critical_rule == "max_dice":
            critical_mode = "max_dice"

        extra_notes: list[str] = []
        if range_note:
            extra_notes.append(range_note)
        if bonus_die_note:
            extra_notes.append(bonus_die_note)
        if is_ranged and action.get("ranged_in_melee"):
            extra_notes.append("近战威胁内远程射击劣势")

        damage_result = None
        if hit and not dry_run:
            from dnd5e_plugin.combat_actions import class_id_of, level_of, sneak_attack_dice

            terms, fixed = _parse_damage(attack.get("damage_dice"))
            if action.get("two_handed") and attack.get("versatile_dice"):
                terms, fixed = _parse_damage(attack.get("versatile_dice"))
                flavor_tags.append("two_handed")
            rolled, detail = _roll_terms(
                terms,
                fixed,
                rng,
                critical=critical,
                critical_mode=critical_mode,
            )
            dmg_mod = _as_int(attack.get("damage_bonus"), 0)
            if action.get("offhand") and not action.get("twf_style") and dmg_mod > 0:
                dmg_mod = 0
                extra_notes.append("副手攻击（不加正属性调整值）")
                flavor_tags.append("offhand")
            # 狂暴近战力量加伤
            if not is_ranged and attack_ability == "str":
                for eff in effects_of(attacker, kind="feature"):
                    det = eff.get("detail") if isinstance(eff.get("detail"), Mapping) else {}
                    if det.get("feature") == "rage":
                        r_bonus = _as_int(det.get("rage_damage"), 2)
                        dmg_mod += r_bonus
                        extra_notes.append(f"狂暴 +{r_bonus}")
                        flavor_tags.append("rage")
                        break
            # 偷袭额外骰（每回合限一次，暴击翻倍）
            if action.get("sneak_attack") and not attacker.get("sneak_attack_used_turn"):
                props = {_text(p).casefold() for p in (attack.get("properties") or [])}
                sa_dice = sneak_attack_dice(attacker, attacker_card)
                if sa_dice and (is_ranged or "finesse" in props):
                    sa_terms, sa_fixed = _parse_damage(sa_dice)
                    sa_rolled, sa_det = _roll_terms(
                        sa_terms, sa_fixed, rng, critical=critical, critical_mode=critical_mode
                    )
                    rolled += sa_rolled
                    detail.extend(sa_det)
                    attacker["sneak_attack_used_turn"] = True
                    extra_notes.append(f"偷袭 +{sa_rolled}（{sa_dice}）")
                    flavor_tags.append("sneak_attack")
            # 可选附加伤害骰（如猎人印记 1d6 / 额外伤害）
            extra_dice_expr = _text(action.get("extra_damage_dice"))
            if extra_dice_expr:
                ed_terms, ed_fixed = _parse_damage(extra_dice_expr)
                ed_rolled, ed_det = _roll_terms(
                    ed_terms, ed_fixed, rng, critical=critical, critical_mode=critical_mode
                )
                rolled += ed_rolled
                detail.extend(ed_det)
                extra_notes.append(f"附加伤害 +{ed_rolled}（{extra_dice_expr}）")
            amount = max(0, rolled + dmg_mod)
            detail_parts = [f"{item['count']}d{item['sides']}={item['rolls']}" for item in detail]

            # 汇总本次命中的所有伤害段（同一次命中合并做 DR/HP/死亡豁免与单次专注检定）
            damage_segments: list[dict[str, Any]] = [
                {"amount": amount, "damage_type": _text(attack.get("damage_type")), "kind": "weapon"}
            ]

            # 圣武士至圣斩（需圣武士 Lv2+ 且近战命中消耗 1..9 环法术位）
            smite_slot = _as_int(action.get("smite_slot"), 0)
            is_paladin_smite = (
                class_id_of(attacker, attacker_card) == "paladin"
                and level_of(attacker, attacker_card) >= 2
            )
            if 1 <= smite_slot <= 9 and not is_ranged and is_paladin_smite:
                slots = attacker.get("spell_slots") if isinstance(attacker.get("spell_slots"), dict) else {}
                s_row = slots.get(str(smite_slot)) if isinstance(slots.get(str(smite_slot)), dict) else None
                if s_row and _as_int(s_row.get("max"), 0) - _as_int(s_row.get("used"), 0) > 0:
                    s_row["used"] = _as_int(s_row.get("used"), 0) + 1
                    dice_cnt = min(5, smite_slot + 1)
                    if _text(target.get("creature_type")).casefold() in {"undead", "fiend"}:
                        dice_cnt += 1
                    sm_rolled, sm_det = _roll_terms(
                        [(dice_cnt, 8)], 0, rng, critical=critical, critical_mode=critical_mode
                    )
                    damage_segments.append(
                        {"amount": sm_rolled, "damage_type": "radiant", "kind": "divine_smite", "slot": smite_slot}
                    )
                    detail_parts.extend(f"{it['count']}d{it['sides']}={it['rolls']}(光耀)" for it in sm_det)
                    flavor_tags.append("divine_smite")

            # 吸收元素充能释放（下次近战命中 +Nd6）
            if not is_ranged:
                for eff in list(effects_of(attacker, kind="spell_effect")):
                    det = eff.get("detail") if isinstance(eff.get("detail"), Mapping) else {}
                    if det.get("absorb_elements_dice"):
                        ae_dice = _text(det.get("absorb_elements_dice"))
                        ae_type = _text(det.get("absorb_elements_type") or "fire")
                        ae_terms, ae_fixed = _parse_damage(ae_dice)
                        ae_rolled, ae_det = _roll_terms(ae_terms, ae_fixed, rng, critical=critical, critical_mode=critical_mode)
                        damage_segments.append(
                            {"amount": ae_rolled, "damage_type": ae_type, "kind": "absorb_elements"}
                        )
                        detail_parts.extend(f"{it['count']}d{it['sides']}={it['rolls']}" for it in ae_det)
                        remove_effect(attacker, effect_id=_text(eff.get("id")))
                        break

            # 怪物/魔法武器的次级伤害段（如巨蛛毒素、火焰附魔）
            for sec in attack.get("extra_damage") or []:
                if not isinstance(sec, Mapping) or not _text(sec.get("dice")):
                    continue
                s_terms, s_fixed = _parse_damage(sec.get("dice"))
                s_rolled, s_det = _roll_terms(s_terms, s_fixed, rng, critical=critical, critical_mode=critical_mode)
                s_type = _text(sec.get("type") or "untyped")
                damage_segments.append({"amount": s_rolled, "damage_type": s_type, "kind": "extra_damage"})
                detail_parts.extend(f"{it['count']}d{it['sides']}={it['rolls']}" for it in s_det)

            damage_result = self._apply_damage_segments(
                target,
                damage_segments,
                critical=critical,
                combat=combat,
                rng=rng,
                damage_multiplier=damage_multiplier,
                temp_resist_type=temp_resist_type,
            )
            for seg_out in damage_result.pop("_segment_details", []):
                skind = seg_out.get("kind")
                if skind == "divine_smite":
                    extra_notes.append(f"至圣斩({seg_out.get('slot', 1)}环) +{seg_out.get('effective', 0)} 光耀")
                elif skind == "absorb_elements":
                    extra_notes.append(f"吸收元素释放 +{seg_out.get('effective', 0)} {seg_out.get('damage_type')}")
                elif skind == "extra_damage":
                    extra_notes.append(f"附伤 +{seg_out.get('effective', 0)} {seg_out.get('damage_type')}")

            # 命中附带豁免（如狼啃咬 DC 11 力量豁免否则倒地）
            rider = attack.get("rider_save")
            if isinstance(rider, Mapping) and not target.get("dead"):
                r_dc = _as_int(rider.get("dc"), 0)
                r_ab = _text(rider.get("ability")) or "str"
                r_cond = _text(rider.get("condition")).casefold()
                r_dice = _text(rider.get("damage_dice"))
                r_dtype = _text(rider.get("damage_type") or "poison")
                r_half = bool(rider.get("half_on_success"))
                if r_dc > 0 and (r_cond or r_dice):
                    from dnd5e_plugin.checks import Dnd5eChecks
                    from dnd5e_plugin.effects import card_of, save_advantage, save_modifiers
                    from trpg_server.ruleset.contracts import CheckRequest

                    auto_f, s_dis = save_modifiers(target, r_ab)
                    s_adv = save_advantage(target, r_ab)
                    t_card = target_card
                    if not isinstance(t_card, Mapping):
                        t_card = card_of(target)
                        if isinstance(target.get("saving_throws"), Mapping) and isinstance(t_card.get("sheet"), dict):
                            t_card["sheet"]["saving_throws"] = dict(target["saving_throws"])
                    s_out = Dnd5eChecks().roll_outcome(
                        t_card,
                        CheckRequest(kind="save", name=f"{r_ab}豁免", target=r_dc, extra={"ability": r_ab, "auto_fail": auto_f, "advantage": s_adv, "disadvantage": s_dis}),
                        rng,
                    )
                    if r_dice and (not s_out.success or r_half):
                        r_terms, r_fixed = _parse_damage(r_dice)
                        r_amt, _r_det = _roll_terms(r_terms, r_fixed, rng, critical=False)
                        if s_out.success and r_half:
                            r_amt //= 2
                        if r_amt > 0:
                            r_dmg = self._apply_damage(
                                target,
                                r_amt,
                                r_dtype,
                                critical=False,
                                combat=combat,
                                rng=rng,
                                damage_multiplier=damage_multiplier,
                                temp_resist_type=temp_resist_type,
                            )
                            damage_result["damage"] = _as_int(damage_result.get("damage"), 0) + r_amt
                            damage_result["effective"] = _as_int(damage_result.get("effective"), 0) + _as_int(r_dmg.get("effective"), 0)
                            damage_result["hp_after"] = r_dmg.get("hp_after", damage_result.get("hp_after"))
                            damage_result["dead"] = bool(r_dmg.get("dead"))
                            damage_result["dying"] = bool(r_dmg.get("dying"))
                            damage_result["unconscious"] = bool(r_dmg.get("unconscious"))
                            extra_notes.append(f"附带豁免伤害 +{r_dmg.get('effective', 0)} {r_dtype}")
                    if s_out.success:
                        extra_notes.append(f"{r_ab.upper()} 豁免通过（{s_out.total} vs DC {r_dc}）")
                    else:
                        if r_cond:
                            effects_eng = getattr(self, "effects", None)
                            if effects_eng is not None and callable(getattr(effects_eng, "apply", None)):
                                effects_eng.apply(target, {"condition": r_cond, "source": _text(attack.get("name"))}, combat=combat)
                            extra_notes.append(f"{r_ab.upper()} 豁免失败（{s_out.total} vs DC {r_dc}），陷入「{r_cond}」")
                            flavor_tags.append(f"condition_{r_cond}")
                        else:
                            extra_notes.append(f"{r_ab.upper()} 豁免失败（{s_out.total} vs DC {r_dc}）")

            damage_result["damage_detail"] = "，".join(detail_parts)
            if extra_notes:
                damage_result["notes"] = [*(damage_result.get("notes") or []), *extra_notes]

        # 声明式 workflow 钩子：dry_run（护盾术预判阶段）绝不能提前触发副作用！
        workflow = (
            None
            if dry_run
            else _run_workflow_hooks(
                self,
                attacker,
                target,
                attack,
                attacker_card=attacker_card,
                hit=hit,
                rng=rng,
                combat=combat,
            )
        )
        summary = self._summary(
            attacker,
            target,
            attack,
            natural,
            rolls,
            attack_bonus,
            total,
            target_ac,
            hit,
            critical,
            damage_result,
            crit_threshold=crit_threshold,
            auto_crit=auto_crit_triggered,
            extra_notes=extra_notes if not damage_result else None,
        )
        from dnd5e_plugin.combat_actions import build_narrative_cues

        conc_broken = any(
            "中断" in str(n) or "结束" in str(n)
            for n in ((damage_result or {}).get("concentration") or [])
        )
        cues = build_narrative_cues(
            kind="attack",
            hit=hit,
            critical=critical,
            fumble=(natural == 1 and not hit),
            damage=_as_int((damage_result or {}).get("effective"), 0),
            damage_type=_text(attack.get("damage_type")),
            target_hp_before=(damage_result or {}).get("hp_before"),
            target_hp_after=(damage_result or {}).get("hp_after"),
            target_max_hp=_as_int(target.get("max_hp"), 1),
            target_dead=bool((damage_result or {}).get("dead")),
            target_dying=bool((damage_result or {}).get("dying")),
            shield_blocked=(not hit and ac_bonus > 0 and (total >= target_ac - ac_bonus)),
            resistance=bool((damage_result or {}).get("resistance")),
            vulnerability=bool((damage_result or {}).get("vulnerability")),
            immunity=bool((damage_result or {}).get("immunity")),
            concentration_broken=conc_broken,
            extra_tags=flavor_tags,
        )
        out_res = self._attack_result(
            attacker,
            target,
            attack,
            natural,
            rolls,
            attack_bonus,
            target_ac,
            hit,
            critical,
            damage_result,
            summary,
            advantage=advantage,
            disadvantage=disadvantage,
            ac_bonus=ac_bonus,
            workflow=workflow,
            cues=cues,
        )
        if frozen_bonus_rolled is not None:
            out_res["bonus_dice_rolled"] = frozen_bonus_rolled
            out_res["bonus_dice_note"] = bonus_die_note
        if frozen_confirm_roll is not None:
            out_res["confirm_roll"] = frozen_confirm_roll
        return out_res

    def plan_attack_action(
        self,
        attacker: dict[str, Any],
        target: dict[str, Any],
        action: Mapping[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """只做命中判定、不落伤害，供核心在伤害前插入反应窗口。"""
        return self.resolve_attack_action(
            attacker, target, action, dry_run=True, **kwargs
        )

    def _select_attack(
        self,
        attacker: Mapping[str, Any],
        weapon: Any,
        card: Mapping[str, Any] | None,
    ) -> dict[str, Any] | None:
        attacks = attacker.get("attacks") if isinstance(attacker.get("attacks"), list) else []
        if not attacks and attacker.get("is_player") and isinstance(card, Mapping):
            sheet = sheet_of(card)
            effects = effective_sheet(sheet)
            attacks = _player_attacks(effects.merged_sheet(sheet) if not effects.empty else sheet, effects)
            if not effects.empty:
                # 卡面没预置攻击时现算：同样要带上效果引擎的攻击/伤害加值。
                attacks = effects.apply_attacks(attacks)
        if not attacks:
            return None
        key = _text(weapon).casefold()
        if not key:
            return attacks[0]
        for attack in attacks:
            if isinstance(attack, Mapping) and key in {
                _text(attack.get("id")).casefold(),
                _text(attack.get("name")).casefold(),
            }:
                return dict(attack)
        for attack in attacks:
            if isinstance(attack, Mapping) and key in _text(attack.get("name")).casefold():
                return dict(attack)
        return None

    def _apply_damage_segments(
        self,
        target: dict[str, Any],
        segments: list[Mapping[str, Any]],
        *,
        critical: bool = False,
        combat: Mapping[str, Any] | None = None,
        rng: Any = None,
        damage_multiplier: float = 1.0,
        temp_resist_type: str = "",
    ) -> dict[str, Any]:
        """按分伤属性各自计算免疫/抗性/易伤与倍伤，再合并扣减 HP 与做一次专注检定。"""
        t_flags = flags_of(target)
        imm_set = _normalized_set(target.get("damage_immunities"))
        vul_set = _normalized_set(target.get("damage_vulnerabilities"))
        res_set = _normalized_set(target.get("damage_resistances"))
        temp_res = _text(temp_resist_type).casefold()

        total_amount = 0
        total_effective = 0
        primary_type = ""
        any_imm = True
        any_res = False
        any_vul = False
        seg_details: list[dict[str, Any]] = []

        for idx, seg in enumerate(segments):
            amt = max(0, _as_int(seg.get("amount"), 0))
            dtype = _text(seg.get("damage_type")).casefold()
            if idx == 0:
                primary_type = dtype
            immune = dtype in imm_set or (
                dtype == "poison" and bool(t_flags.get("immunity_poison_disease"))
            )
            vulnerable = dtype in vul_set
            resistant = (
                dtype in res_set
                or bool(t_flags.get("resistance_all_damage"))
                or (bool(t_flags.get("resistance_bps")) and dtype in {"bludgeoning", "piercing", "slashing"})
                or (bool(temp_res) and temp_res == dtype)
            )
            if immune:
                seg_eff = 0
            elif vulnerable and resistant:
                seg_eff = (amt // 2) * 2
            elif vulnerable:
                seg_eff = amt * 2
            elif resistant:
                seg_eff = amt // 2
            else:
                seg_eff = amt
            if damage_multiplier != 1.0 and seg_eff > 0:
                seg_eff = max(0, int(seg_eff * float(damage_multiplier)))
            if not immune:
                any_imm = False
            if resistant and not immune:
                any_res = True
            if vulnerable and not immune:
                any_vul = True
            total_amount += amt
            total_effective += seg_eff
            seg_details.append(
                {
                    "kind": seg.get("kind"),
                    "slot": seg.get("slot"),
                    "damage_type": dtype or "untyped",
                    "amount": amt,
                    "effective": seg_eff,
                }
            )

        effective = total_effective
        # onDamaged 工作流钩子（支持 damage.reduce 减伤）
        target_hooks = _combat_hooks(None, {}, target)
        if target_hooks and effective > 0:
            dmg_out = _run_named_hooks(
                "onDamaged",
                {"self": target, "target": target, "damage": effective, "damage_type": primary_type},
                target_hooks,
                rng=rng,
            )
            for act in (dmg_out or {}).get("actions") or []:
                if isinstance(act, Mapping) and _text(act.get("type")).lower() == "damage.reduce":
                    effective = max(0, effective - max(0, _as_int(act.get("amount"), 0)))

        # ``system.traits.dm``：伤害减免。顺序 = 免疫 → 易伤/抗性 → 减伤，
        # 减伤不会把伤害压到负数（SRD：先算抗性倍率再扣固定减免）。
        reduction_row = target.get("damage_reduction")
        reduction = 0
        if isinstance(reduction_row, Mapping):
            declared = _text(reduction_row.get("type")).casefold()
            if not declared or declared in {"all", "any", "所有"} or declared == primary_type:
                reduction = max(0, min(effective, _as_int(reduction_row.get("amount"), 0)))
                effective -= reduction

        before = max(0, _as_int(target.get("hp"), 0))
        max_hp = max(1, _as_int(target.get("max_hp"), 1))
        temp = max(0, _as_int(target.get("temp_hp"), 0))
        absorbed = min(temp, effective)
        target["temp_hp"] = temp - absorbed
        remaining = max(0, effective - absorbed)
        # 阈值跨越交给 E0 资源壳：HP 归零事件由核心计算，插件只消费事件。
        slot = {
            "kind": "hp",
            "cap_min": 0,
            "cap_max": max_hp,
            "thresholds": [{"at": 0, "when": "below", "event": "zero_hp"}],
        }
        change = apply_delta(slot, before, ResourceDelta(kind="hp", delta=-remaining, reason="damage"))
        after = change.after
        zero_crossed = any(event.event == "zero_hp" for event in change.events)
        target["hp"] = after
        first_res = any_res if len(segments) <= 1 else (seg_details[0]["effective"] < seg_details[0]["amount"] and not any_imm)
        first_vul = any_vul if len(segments) <= 1 else (seg_details[0]["effective"] > seg_details[0]["amount"])
        result: dict[str, Any] = {
            "damage": total_amount,
            "effective": effective,
            "hp_before": before,
            "hp_after": after,
            "temp_hp_absorbed": absorbed,
            "resistance": bool(first_res) if len(segments) == 1 else any_res,
            "vulnerability": bool(first_vul) if len(segments) == 1 else any_vul,
            "immunity": bool(any_imm and segments),
            "damage_reduction": reduction,
            "damage_type": primary_type,
            "dead": False,
            "dying": bool(target.get("dying")),
            "unconscious": bool(target.get("unconscious")),
            "death_saves": target.get("death_saves"),
            "threshold_events": [event.to_dict() for event in change.events],
            "note": "",
            "_segment_details": seg_details,
        }
        if target.get("dead"):
            target["hp"] = 0
            result.update(hp_after=0, dead=True, note="目标已经死亡，伤害不再改变状态")
            return result

        if before > 0 and zero_crossed:
            overflow = max(0, remaining - before)
            if overflow >= max_hp:
                target.update({"hp": 0, "dead": True, "dying": False, "unconscious": True, "status": "dead"})
                result.update(dead=True, dying=False, unconscious=True, note="溢出伤害达到生命上限，目标立即死亡")
            else:
                saves = target.get("death_saves")
                if not isinstance(saves, Mapping):
                    saves = {"successes": 0, "failures": 0, "stable": False}
                target["death_saves"] = dict(saves)
                target.update({"dying": True, "unconscious": True, "status": "dying"})
                result.update(dying=True, unconscious=True, death_saves=dict(saves))
        elif before == 0 and remaining > 0:
            failures = 2 if critical else 1
            if target.get("dying") or target.get("stable"):
                saves = target.get("death_saves")
                if not isinstance(saves, Mapping):
                    saves = {"successes": 0, "failures": 0, "stable": False}
                saves = dict(saves)
                saves["failures"] = _as_int(saves.get("failures"), 0) + failures
                saves["stable"] = False
                target["death_saves"] = saves
                target["dying"] = True
                target["stable"] = False
                target["unconscious"] = True
                target["status"] = "dying"
                if saves["failures"] >= 3:
                    target.update({"dead": True, "dying": False, "status": "dead"})
                result.update(
                    dying=not target.get("dead"),
                    unconscious=True,
                    dead=bool(target.get("dead")),
                    death_saves=dict(saves),
                    note="0 HP 时受伤，死亡豁免失败次数增加",
                )
        elif after > 0:
            target["dying"] = False
            target["unconscious"] = False
            if _text(target.get("status")).casefold() in {"dying", "unconscious", "stable"}:
                target["status"] = "active"
        result.update(
            dead=bool(target.get("dead")),
            dying=bool(target.get("dying")),
            unconscious=bool(target.get("unconscious")),
            death_saves=target.get("death_saves"),
        )
        if rng is not None and result.get("effective", 0) > 0:
            result["concentration"] = self._concentration_check(
                target, result["effective"], combat=combat, rng=rng
            )
        elif isinstance(target.get("concentration"), Mapping) and (
            target.get("dead") or target.get("unconscious")
        ):
            # 即使没有随机源（例如固定伤害/脚本结算），死亡与失能也必须打断专注。
            result["concentration"] = self._concentration_check(
                target, 0, combat=combat, rng=None
            )
        return result

    def _apply_damage(
        self,
        target: dict[str, Any],
        amount: int,
        damage_type: str,
        *,
        critical: bool = False,
        combat: Mapping[str, Any] | None = None,
        rng: Any = None,
        damage_multiplier: float = 1.0,
        temp_resist_type: str = "",
    ) -> dict[str, Any]:
        result = self._apply_damage_segments(
            target,
            [{"amount": amount, "damage_type": damage_type, "kind": "single"}],
            critical=critical,
            combat=combat,
            rng=rng,
            damage_multiplier=damage_multiplier,
            temp_resist_type=temp_resist_type,
        )
        result.pop("_segment_details", None)
        return result

    # -- 专注 -------------------------------------------------------------
    def _spells_engine(self) -> Any:
        engine = getattr(self, "spells", None)
        if engine is None:
            from dnd5e_plugin.spells import Dnd5eSpells

            engine = Dnd5eSpells(combat=self)
            self.spells = engine
        return engine

    def _concentration_check(
        self,
        combatant: dict[str, Any],
        damage: int,
        *,
        combat: Mapping[str, Any] | None = None,
        rng: Callable[[int], int] | None = None,
    ) -> list[str]:
        return self._spells_engine().concentration_check(
            combatant, damage, combat=combat, rng=rng
        )

    def end_concentration(
        self,
        combatant: dict[str, Any],
        *,
        combat: Mapping[str, Any] | None = None,
        reason: str = "",
    ) -> list[str]:
        return self._spells_engine().end_concentration(combatant, combat=combat, reason=reason)

    def on_damage_taken(
        self,
        combatant: dict[str, Any],
        outcome: Any,
        *,
        rng: Callable[[int], int] | None = None,
        settings: Any = None,
        combat: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """核心伤害工具受伤后的钩子：专注检定与打断。"""
        notes: list[str] = []
        effective = _as_int(getattr(outcome, "effective", 0), 0)
        if effective > 0:
            notes.extend(self._concentration_check(combatant, effective, combat=combat, rng=rng))
        if (combatant.get("dead") or combatant.get("unconscious")) and isinstance(
            combatant.get("concentration"), Mapping
        ):
            notes.extend(
                self.end_concentration(combatant, combat=combat, reason="失去意识")
            )
        return notes

    def _summary(
        self,
        attacker: Mapping[str, Any],
        target: Mapping[str, Any],
        attack: Mapping[str, Any],
        natural: int,
        rolls: list[int],
        attack_bonus: int,
        total: int,
        target_ac: int,
        hit: bool,
        critical: bool,
        damage: Mapping[str, Any] | None,
        *,
        crit_threshold: int = 20,
        auto_crit: bool = False,
        extra_notes: list[str] | None = None,
    ) -> str:
        parts = [
            f"{attacker.get('name')} 使用{attack.get('name')}攻击 {target.get('name')}",
            f"d20 [{', '.join(str(item) for item in rolls)}] {'+' if attack_bonus >= 0 else '-'} {abs(attack_bonus)} = {total} vs AC {target_ac}",
        ]
        if critical:
            if natural >= 20:
                parts.append("自然 20，暴击")
            elif auto_crit:
                parts.append("命中失能目标，自动暴击")
            else:
                parts.append(f"暴击（骰值 {natural} ≥ 阈值 {crit_threshold}）")
        elif natural == 1:
            parts.append("自然 1，必定失手")
        elif hit:
            parts.append("命中")
        else:
            parts.append("未命中")
        if extra_notes:
            parts.extend(str(n) for n in extra_notes if str(n).strip())
        if damage:
            text = (
                f"伤害 {damage.get('effective', 0)}（原伤害 {damage.get('damage', 0)}，{damage.get('damage_type') or '无类型'}）"
                f"，HP {damage.get('hp_before')}→{damage.get('hp_after')}"
            )
            if damage.get("temp_hp_absorbed"):
                text += f"，临时 HP 吸收 {damage['temp_hp_absorbed']}"
            if damage.get("vulnerability"):
                text += "，易伤翻倍"
            elif damage.get("resistance"):
                text += "，抗性减半"
            elif damage.get("immunity"):
                text += "，免疫"
            parts.append(text)
            if damage.get("dead"):
                parts.append("目标死亡")
            elif damage.get("dying"):
                parts.append("目标陷入濒死")
            elif damage.get("unconscious"):
                parts.append("目标昏迷")
            if damage.get("note"):
                parts.append(str(damage["note"]))
            for note in damage.get("notes") or []:
                if str(note).strip():
                    parts.append(str(note))
            for note in damage.get("concentration") or []:
                parts.append(str(note))
        return "；".join(parts) + "。"

    def _attack_result(
        self,
        attacker: Mapping[str, Any],
        target: Mapping[str, Any],
        attack: Mapping[str, Any],
        natural: int,
        rolls: list[int],
        attack_bonus: int,
        target_ac: int,
        hit: bool,
        critical: bool,
        damage: Mapping[str, Any] | None,
        summary: str,
        *,
        advantage: bool = False,
        disadvantage: bool = False,
        ac_bonus: int = 0,
        workflow: Mapping[str, Any] | None = None,
        cues: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = {
            "attack_mode": "d20",
            "attacker": attacker.get("name"),
            "target": target.get("name"),
            "weapon": attack.get("name"),
            "attack_bonus": attack_bonus,
            "expression": "1d20",
            "roll": natural,
            "rolls": list(rolls),
            "natural": natural,
            "advantage": bool(advantage),
            "disadvantage": bool(disadvantage),
            "total": natural + attack_bonus,
            "target_ac": target_ac,
            "ac_bonus": int(ac_bonus),
            "success": bool(hit),
            "success_level": "critical" if critical else ("hit" if hit else "miss"),
            "critical": bool(critical),
            "damage": dict(damage) if isinstance(damage, Mapping) else None,
            "summary": summary,
        }
        if workflow:
            result["workflow"] = dict(workflow)
        if cues:
            result["cues"] = dict(cues)
        return result

    # -- 直接伤害 / 轮末 / 资源 ------------------------------------------
    def resolve_damage(
        self,
        combatant: dict[str, Any],
        amount: int,
        *,
        armor: int,
        ignore_armor: bool,
        roll_d100: Any,
        thresholds: tuple[int, int],
        settings: Any,
    ) -> DamageOutcome:
        result = self._apply_damage(combatant, int(amount), _text(combatant.get("damage_type")))
        return DamageOutcome(
            damage=result["damage"],
            armor=0,
            effective=result["effective"],
            hp_before=result["hp_before"],
            hp_after=result["hp_after"],
            major_wound=False,
            dying=bool(result.get("dying")),
            unconscious=bool(result.get("unconscious")),
            dead=bool(result.get("dead")),
            note=str(result.get("note") or ""),
            extra={
                "temp_hp": combatant.get("temp_hp"),
                "death_saves": combatant.get("death_saves"),
                "damage_type": result.get("damage_type"),
            },
        )

    def on_round_end(
        self,
        combatant: dict[str, Any],
        *,
        roll_d100: Any,
        thresholds: tuple[int, int],
        settings: Any,
    ) -> RoundEndOutcome:
        return RoundEndOutcome()

    def start_turn(
        self,
        combatant: dict[str, Any],
        *,
        combat: Mapping[str, Any] | None = None,
        settings: Any = None,
        rng: Any = None,
    ) -> list[str]:
        notes: list[str] = []
        if isinstance(combat, dict):
            combat.pop("pending_opportunity_attacks", None)
        combatant["attacks_remaining_in_action"] = 0
        combatant["sneak_attack_used_turn"] = False
        combatant["disengaged"] = False
        combatant["used_dodge"] = False
        combatant.pop("ready_state", None)
        budget = combatant.get("budget")
        if isinstance(budget, dict) and "reaction" in budget:
            budget["reaction"] = 1
        # onTurnStart 工作流钩子
        turn_hooks = _combat_hooks(None, {}, combatant)
        if turn_hooks:
            hook_out = _run_workflow_hooks(
                self, combatant, combatant, {}, attacker_card=None, hit=False, rng=rng, combat=combat, trigger="onTurnStart"
            )
            for h_note in (hook_out or {}).get("notes") or []:
                if _text(h_note):
                    notes.append(_text(h_note))
        if isinstance(combat, Mapping) and _as_int(combat.get("round"), 1) == 1:
            surprised = {_text(item).casefold() for item in combat.get("surprised") or []}
            names = {_text(combatant.get("name")).casefold()}
            names.update(_text(item).casefold() for item in combatant.get("aliases") or [])
            rule = _text(house_rule(settings, "dnd5e_surprise_rule", "standard")).lower()
            if names & surprised and rule == "standard":
                if isinstance(budget, dict):
                    for key in ("action", "bonus_action", "movement"):
                        if key in budget:
                            budget[key] = 0
                    if "reaction" in budget:
                        budget["reaction"] = 0
                notes.append(f"{combatant.get('name')} 被突袭，首个回合无法行动或移动。")
        if combatant.get("dying") and _as_int(combatant.get("hp"), 0) <= 0:
            roll = _roll_die(rng, 20)
            saves = combatant.get("death_saves")
            if not isinstance(saves, Mapping):
                saves = {"successes": 0, "failures": 0, "stable": False}
            saves = dict(saves)
            if roll == 20:
                combatant.update(
                    {
                        "hp": 1,
                        "dying": False,
                        "unconscious": False,
                        "stable": False,
                        "status": "active",
                    }
                )
                saves.update(successes=0, failures=0, stable=False)
                notes.append(f"{combatant.get('name')} 死亡豁免自然 20，恢复 1 HP。")
            elif roll == 1:
                saves["failures"] = _as_int(saves.get("failures"), 0) + 2
                notes.append(f"{combatant.get('name')} 死亡豁免自然 1，记两次失败。")
            elif roll >= 10:
                saves["successes"] = _as_int(saves.get("successes"), 0) + 1
                notes.append(f"{combatant.get('name')} 死亡豁免成功（d20={roll}）。")
            else:
                saves["failures"] = _as_int(saves.get("failures"), 0) + 1
                notes.append(f"{combatant.get('name')} 死亡豁免失败（d20={roll}）。")
            if saves.get("successes", 0) >= 3:
                saves["stable"] = True
                combatant.update({"dying": False, "unconscious": True, "status": "unconscious"})
                notes.append(f"{combatant.get('name')} 稳定下来，停止死亡豁免。")
            elif saves.get("failures", 0) >= 3:
                combatant.update({"dead": True, "dying": False, "unconscious": True, "status": "dead"})
                notes.append(f"{combatant.get('name')} 死亡豁免失败三次，死亡。")
            combatant["death_saves"] = saves
        if (combatant.get("dead") or combatant.get("unconscious")) and isinstance(
            combatant.get("concentration"), Mapping
        ):
            notes.extend(self.end_concentration(combatant, combat=combat, reason="失去意识"))
        return notes

    def end_turn(
        self,
        combatant: dict[str, Any],
        *,
        combat: Mapping[str, Any] | None = None,
        settings: Any = None,
        rng: Any = None,
    ) -> list[str]:
        combatant["attacks_remaining_in_action"] = 0
        notes: list[str] = []
        # RAW 5e：被突袭者在首个回合结束时脱离突袭状态，此后可正常使用反应。
        if isinstance(combat, Mapping) and _as_int(combat.get("round"), 1) == 1:
            surprised = {_text(item).casefold() for item in combat.get("surprised") or []}
            names = {_text(combatant.get("name")).casefold()}
            names.update(_text(item).casefold() for item in combatant.get("aliases") or [])
            rule = _text(house_rule(settings, "dnd5e_surprise_rule", "standard")).lower()
            if names & surprised and rule == "standard":
                budget = combatant.get("budget")
                if isinstance(budget, dict) and "reaction" in budget and _as_int(budget.get("reaction"), 0) <= 0:
                    budget["reaction"] = 1
                    notes.append(f"{combatant.get('name')} 的突袭状态在回合结束时解除，反应已恢复。")
        return notes

    # -- 其它协议方法 -----------------------------------------------------
    def resolve_melee(self, attack_level: str, defense_level: str, defense_kind: str) -> str:
        # d20 规则集不使用百分制对抗；保留中性实现满足协议。
        return "miss"

    def spell_timing(self, cast_time: str, dex: int) -> dict[str, int]:
        return {"round_offset": 0, "initiative_bonus": 0, "dex": dex}

    def spend_resource(
        self,
        combatant: dict[str, Any],
        resource: str,
        amount: int,
        *,
        roll_d100: Any = None,
    ) -> dict[str, int]:
        key = _text(resource).lower()
        current = max(0, _as_int(combatant.get(key), 0))
        spent = min(current, max(0, int(amount)))
        combatant[key] = current - spent
        return {"spent": spent, "overflow": max(0, int(amount)) - spent}

    @staticmethod
    def _available_slot_level(combatant: Mapping[str, Any], minimum: int = 1) -> int:
        slots = combatant.get("spell_slots")
        if not isinstance(slots, Mapping):
            return 0
        for level in range(max(1, int(minimum or 1)), 10):
            row = slots.get(str(level))
            if isinstance(row, Mapping) and _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0) > 0:
                return level
        return 0

    @staticmethod
    def _consume_slot(combatant: dict[str, Any], level: int) -> None:
        slots = combatant.setdefault("spell_slots", {})
        if not isinstance(slots, dict):
            return
        row = slots.get(str(level))
        if not isinstance(row, dict):
            row = {"max": 1, "used": 0}
            slots[str(level)] = row
        row["used"] = _as_int(row.get("used"), 0) + 1

    def apply_attack_reaction(
        self,
        target: dict[str, Any],
        chosen_reaction: str,
        *,
        metadata: Mapping[str, Any] | None = None,
        matched_option: Mapping[str, Any] | None = None,
        slot_override: int = 0,
        scheduler: Any = None,
    ) -> dict[str, Any]:
        """结算 D&D 5e 攻击反应（护盾术 / 直觉闪避 / 吸收元素 / 招架）。

        核心战斗工具仅通过本钩子委派，不包含任何 5e 反应分支，保证拔出
        ``dnd5e`` 插件后核心零残留。
        """
        meta = metadata if isinstance(metadata, Mapping) else {}
        opt = matched_option if isinstance(matched_option, Mapping) else {}
        target_name = _text(target.get("name"))
        budget = target.get("budget") if isinstance(target.get("budget"), Mapping) else {}
        has_react = _as_int(budget.get("reaction"), 0) > 0
        key = _text(chosen_reaction).lower()

        raw_options = meta.get("reaction_options")
        if isinstance(raw_options, list) and raw_options:
            found_opt = next(
                (
                    item
                    for item in raw_options
                    if isinstance(item, Mapping)
                    and _text(item.get("id") or item.get("reaction") or item.get("key")).lower() == key
                ),
                None,
            )
            if found_opt is None:
                return {"applied": False, "log": f"{target_name} 无法使用该反应：{chosen_reaction} 不在可用反应列表中。"}
            if not opt:
                opt = found_opt
        elif meta.get("reaction") not in (None, ""):
            expected_react = _text(meta.get("reaction")).lower()
            if key != expected_react:
                return {"applied": False, "log": f"{target_name} 无法使用该反应：{chosen_reaction} 不在可用反应列表中。"}

        def _spend_reaction() -> None:
            if scheduler is not None and getattr(scheduler, "budget_of", None):
                if scheduler.budget_of(target):
                    scheduler.spend_budget(target, "reaction", 1)
                    return
            if isinstance(target.get("budget"), dict):
                target["budget"]["reaction"] = max(0, _as_int(target["budget"].get("reaction"), 0) - 1)

        if key == "shield":
            min_lv = int(slot_override or 0) or _as_int(meta.get("reaction_slot_level"), 1) or 1
            level = self._available_slot_level(target, min_lv)
            if has_react and level > 0:
                _spend_reaction()
                self._consume_slot(target, level)
                return {
                    "applied": True,
                    "reaction_used": "shield",
                    "shield_used": True,
                    "ac_bonus": 5,
                    "slot_level": level,
                    "damage_multiplier": 1.0,
                    "temp_resist_type": "",
                    "post_effect": "shield_spell",
                    "log": f"{target_name} 使用护盾术，AC +5（消耗 {level} 环法术位与反应，持续至下回合开始）。",
                }
            return {"applied": False, "log": f"{target_name} 的护盾术未能生效：反应或法术位已不可用。"}

        if key == "uncanny_dodge":
            if has_react:
                _spend_reaction()
                return {
                    "applied": True,
                    "reaction_used": "uncanny_dodge",
                    "shield_used": False,
                    "ac_bonus": 0,
                    "slot_level": 0,
                    "damage_multiplier": 0.5,
                    "temp_resist_type": "",
                    "log": f"{target_name} 使用【直觉闪避】，本次攻击伤害减半（消耗反应）。",
                }
            return {"applied": False, "log": f"{target_name} 的直觉闪避未能生效：反应已不可用。"}

        if key == "absorb_elements":
            min_lv = int(slot_override or 0) or _as_int(opt.get("slot_level"), 1) or 1
            level = self._available_slot_level(target, min_lv)
            dtype = _text(opt.get("damage_type") or meta.get("damage_type") or "fire").lower()
            if has_react and level > 0:
                _spend_reaction()
                self._consume_slot(target, level)
                add_effect(
                    target,
                    {
                        "kind": "spell_effect",
                        "label": f"吸收元素 (+{level}d6 {dtype})",
                        "source": "absorb_elements",
                        "duration": {"unit": "turn", "remaining": 1, "timing": "turn_end"},
                        "detail": {
                            "absorb_elements_dice": f"{level}d6",
                            "absorb_elements_type": dtype,
                            "effects": {},
                        },
                    },
                )
                return {
                    "applied": True,
                    "reaction_used": "absorb_elements",
                    "shield_used": False,
                    "ac_bonus": 0,
                    "slot_level": level,
                    "damage_multiplier": 1.0,
                    "temp_resist_type": dtype,
                    "log": f"{target_name} 使用【吸收元素】（{level} 环），获得本次 {dtype} 抗性且下次近战 +{level}d6。",
                }
            return {"applied": False, "log": f"{target_name} 的吸收元素未能生效：反应或法术位已不可用。"}

        if key == "parry":
            bonus_val = max(1, _as_int(opt.get("ac_bonus"), 2))
            if has_react:
                _spend_reaction()
                return {
                    "applied": True,
                    "reaction_used": "parry",
                    "shield_used": False,
                    "ac_bonus": bonus_val,
                    "slot_level": 0,
                    "damage_multiplier": 1.0,
                    "temp_resist_type": "",
                    "log": f"{target_name} 使用【招架】，对本次近战攻击 AC +{bonus_val}（消耗反应）。",
                }
            return {"applied": False, "log": f"{target_name} 的招架未能生效：反应已不可用。"}

        return {"applied": False}

    def after_attack_reaction_resolved(
        self,
        target: dict[str, Any],
        reaction_state: Mapping[str, Any],
        *,
        outcome: Mapping[str, Any] | None = None,
    ) -> None:
        """本次攻击重算完毕后挂载护盾术持续效果，避免同一次攻击双算 +5 AC。"""
        if not isinstance(reaction_state, Mapping):
            return
        if reaction_state.get("post_effect") == "shield_spell" and reaction_state.get("applied"):
            remove_effect(target, kind="spell_effect", source="shield_spell")
            add_effect(
                target,
                {
                    "kind": "spell_effect",
                    "label": "护盾术 (+5 AC)",
                    "source": "shield_spell",
                    "duration": {"unit": "turn", "remaining": 1, "timing": "turn_start"},
                    "detail": {"ac_bonus": 5, "effects": {"ac_bonus": 5}},
                },
            )

    def distance_feet(
        self,
        from_cell: tuple[int, int],
        to_cell: tuple[int, int],
        *,
        feet_per_cell: int = 5,
        settings: Any = None,
        room_info: Mapping[str, Any] | None = None,
    ) -> int:
        """规则无关测距钩子：按房间房规 ``dnd5e_diagonal_rule`` 计算 5-5-5 或 5-10-5 距离。"""
        from dnd5e_plugin.combat_actions import cell_distance_ft, diagonal_rule_of

        rule = diagonal_rule_of(settings=settings, room_info=room_info)
        return cell_distance_ft(from_cell, to_cell, feet_per_cell=feet_per_cell, diagonal_rule=rule)

    def on_combatant_moved(
        self,
        combat: dict[str, Any],
        mover_name: str,
        from_cell: tuple[int, int],
        to_cell: tuple[int, int],
        token_positions: Mapping[str, tuple[int, int]],
        *,
        feet_per_cell: int = 5,
        settings: Any = None,
        room_info: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """棋子移动后检测借机攻击触发并挂入 ``combat['pending_opportunity_attacks']``。"""
        from dnd5e_plugin.combat_actions import detect_opportunity_attacks, diagonal_rule_of

        rule = diagonal_rule_of(settings=settings, room_info=room_info)
        triggers = detect_opportunity_attacks(
            combat,
            mover_name,
            from_cell,
            to_cell,
            token_positions,
            feet_per_cell=feet_per_cell,
            diagonal_rule=rule,
        )
        if triggers:
            combat["pending_opportunity_attacks"] = triggers
            log = combat.setdefault("log", [])
            if isinstance(log, list):
                import time as _t

                names = "、".join(str(item.get("attacker") or "") for item in triggers)
                log.append(
                    {
                        "time": _t.strftime("%Y-%m-%d %H:%M:%S"),
                        "text": f"⚠ {mover_name} 未撤离便离开威胁范围，触发借机攻击机会：{names}。",
                    }
                )
                del log[:-20]
        return triggers

    def persist_combatant(self, combatant: Mapping[str, Any], card: dict[str, Any]) -> None:
        sheet = card.get("sheet") if isinstance(card.get("sheet"), Mapping) else {}
        sheet = dict(sheet)
        hp = sheet.get("hp") if isinstance(sheet.get("hp"), Mapping) else {}
        hp = dict(hp)
        hp["current"] = max(0, _as_int(combatant.get("hp"), 0))
        hp["max"] = max(1, _as_int(combatant.get("max_hp"), 1))
        hp["temp"] = max(0, _as_int(combatant.get("temp_hp"), 0))
        sheet["hp"] = hp
        if isinstance(combatant.get("feature_uses"), Mapping) and combatant.get("feature_uses"):
            sheet["feature_uses"] = {
                str(k): dict(v) for k, v in combatant["feature_uses"].items() if isinstance(v, Mapping)
            }
        card["sheet"] = sheet
        card["currentHp"] = hp["current"]
        card["maxHp"] = hp["max"]
        card["tempHp"] = hp["temp"]
        if combatant.get("armorClass") not in (None, ""):
            card["armorClass"] = _as_int(combatant.get("armorClass"), 10)
        from dnd5e_plugin.spells import persist_spellcasting

        persist_spellcasting(card, combatant)

    def on_combat_saved(self, combat: Mapping[str, Any], *, context: Any = None) -> None:
        """战斗状态每次落盘后同步地图棋子与效果光源；地图不可用时静默降级。

        光源同步顺带在这里做（而不是只在施法时做一次）：战斗里效果会到期、
        被驱散、被专注打断，那些路径拿不到房间上下文；每回合落盘时按「当前
        效果集合」重算一次，光源最迟在下一次战斗落盘时跟上。

        可选加值的「每回合 / 每轮恢复一次」也在这里清（:mod:`dnd5e_plugin.bonus_sync`）：
        这是唯一同时拿得到推进结果（``combat`` 的 ``round`` / ``turn``）和房间上下文
        （能读/写角色卡）的既有钩子。``skip_combat_map_sync`` 的调用方（地图移动）
        正在持锁，钩子里再写房间文件会撞锁，所以这种情况整段跳过——那种落盘也不
        推进回合，下一次正常落盘补上就好。
        """
        if context is None or getattr(context, "skip_combat_map_sync", False):
            return
        from dnd5e_plugin import bonus_sync

        try:
            bonus_sync.reset_for_advance(context, combat)
        except Exception:  # noqa: BLE001 - 次数恢复失败不能影响战斗落盘与棋子同步
            logger.warning("dnd5e optional bonus reset failed", exc_info=True)
        from dnd5e_plugin.map_link import sync_combat_effect_lights, sync_combat_tokens

        if isinstance(combat, dict) and combat.get("id"):
            sync_combat_tokens(context, combat)
        sync_combat_effect_lights(context, combat)

    # -- 内部工具 ---------------------------------------------------------
    def _dex_mod(self, combatant: Mapping[str, Any]) -> int:
        abilities = combatant.get("abilities")
        if isinstance(abilities, Mapping):
            return ability_modifier(ability_score({"abilities": abilities}, "dex"))
        return ability_modifier(_as_int(combatant.get("dex"), 10))

    def _normalize_abilities(self, value: Any) -> dict[str, int]:
        source = value if isinstance(value, Mapping) else {}
        result: dict[str, int] = {}
        for key in ("str", "dex", "con", "int", "wis", "cha"):
            result[key] = max(1, min(30, _as_int(source.get(key), 10)))
        return result

    def _ability_scores_from_flat(self, combatant: Mapping[str, Any]) -> dict[str, int]:
        return {
            key: max(1, min(30, _as_int(combatant.get(key), 10)))
            for key in ("str", "dex", "con", "int", "wis", "cha")
        }
