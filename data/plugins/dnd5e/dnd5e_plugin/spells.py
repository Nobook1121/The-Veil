"""D&D 5e（SRD 5.1）法术：法术位、已知/准备、升环、攻击/豁免与专注。

法术事实优先来自 ``dnd5e-srd`` 的 ``spell`` / ``class`` 条目：环阶、施法时间、
豁免属性、伤害/治疗骰、升环方式、专注与施加的条件。伤害与治疗复用 E4 的
``_apply_damage`` 管线；攻击与豁免通过 ``Dnd5eChecks.roll_outcome`` 走 E0 判定壳。

世界包导入的法术（FVTT 世界包）不在 ``dnd5e-srd`` 里，它们的条目文档随卡面存
在 ``sheet.item_documents``。``spell.cast`` 在数据包查不到时回落到那份文档，
由 :func:`_spell_document_entry` 翻译成同一套字段后走**完全相同**的结算路径；
翻译不出来的字段写进返回的 ``notes``，绝不静默补数。
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping
from uuid import uuid4

from dnd5e_plugin import spell_schema
from dnd5e_plugin.combat import (
    _as_int,
    _display_name,
    _pack_entries,
    _pack_entry,
    _parse_damage,
    _roll_terms,
    _text,
    house_rule,
)
from dnd5e_plugin.effects import (
    Dnd5eEffects,
    attack_modifiers,
    build_condition,
    card_of,
    consume_attack_stances,
    effect_ac_bonus,
    save_advantage,
    save_modifiers,
)
from dnd5e_plugin.rules import ability_modifier, ability_score, proficiency_bonus, sheet_of
from trpg_server.ruleset.contracts import CheckRequest
from trpg_server.ruleset.effects import add_effect, remove_effect

CASTING_SLOT_BY_TIME = {
    "bonus action": "bonus_action",
    "1 bonus action": "bonus_action",
    "reaction": "reaction",
    "1 reaction": "reaction",
    "action": "action",
    "1 action": "action",
}

# SRD 变体「法术点」：按环阶消耗点数，1~9 环依次如下。
SPELL_POINT_COST = {1: 2, 2: 3, 3: 5, 4: 6, 5: 7, 6: 9, 7: 10, 8: 11, 9: 13}


def spell_points_from_slots(slots: Mapping[str, Any]) -> dict[str, int]:
    """把法术位表换算成法术点总量；``used`` 按已消耗法术位折算。"""
    maximum = 0
    used = 0
    for key, row in slots.items():
        if not isinstance(row, Mapping):
            continue
        cost = SPELL_POINT_COST.get(_as_int(key, 0), 0)
        maximum += max(0, _as_int(row.get("max"), 0)) * cost
        used += max(0, _as_int(row.get("used"), 0)) * cost
    return {"max": maximum, "used": min(maximum, used)}


def _spell_points_state(caster: Mapping[str, Any]) -> dict[str, int]:
    stored = caster.get("spell_points")
    if isinstance(stored, Mapping) and stored.get("max") is not None:
        maximum = max(0, _as_int(stored.get("max"), 0))
        return {"max": maximum, "used": max(0, min(maximum, _as_int(stored.get("used"), 0)))}
    slots = caster.get("spell_slots")
    return spell_points_from_slots(slots if isinstance(slots, Mapping) else {})


def _spell_label(entry: Mapping[str, Any]) -> str:
    locales = entry.get("locales")
    if isinstance(locales, Mapping):
        for key in ("zh-CN", "zh", "en-US", "en"):
            value = locales.get(key)
            if isinstance(value, Mapping) and _text(value.get("name")):
                return _text(value.get("name"))
    return _text(entry.get("name")) or _text(entry.get("id"))


def _class_entry(sheet: Mapping[str, Any]) -> dict[str, Any] | None:
    declared = sheet.get("class") or sheet.get("classId") or sheet.get("class_id")
    raw_spellcasting = sheet.get("spellcasting")
    if not declared and isinstance(raw_spellcasting, Mapping):
        declared = raw_spellcasting.get("class")
    key = _text(declared).casefold()
    if not key:
        return None
    for entry in _pack_entries("class"):
        names = {
            _text(entry.get("id")).casefold(),
            _text(entry.get("name")).casefold(),
            _display_name(entry).casefold(),
        }
        if key in names:
            return entry
    return None


def _spellcasting_raw(sheet: Mapping[str, Any]) -> dict[str, Any]:
    raw = sheet.get("spellcasting")
    return dict(raw) if isinstance(raw, Mapping) else {}


def spellcasting_profile(sheet: Mapping[str, Any]) -> dict[str, Any] | None:
    """返回 ``{ability, spellSaveDC, spellAttackBonus, class}``；非施法者返回 ``None``。"""
    raw = _spellcasting_raw(sheet)
    entry = _class_entry(sheet)
    class_spellcasting = entry.get("spellcasting") if entry else None
    class_spellcasting = class_spellcasting if isinstance(class_spellcasting, Mapping) else {}
    ability = _text(raw.get("ability") or class_spellcasting.get("ability")).casefold()
    if not ability:
        return None
    bonus = proficiency_bonus(sheet.get("level", 1)) + ability_modifier(ability_score(sheet, ability))
    return {
        "ability": ability,
        "spellSaveDC": 8 + bonus,
        "spellAttackBonus": bonus,
        "class": _text(entry.get("id")) if entry else _text(raw.get("class")),
    }


def _slot_table_row(sheet: Mapping[str, Any]) -> list[int]:
    entry = _class_entry(sheet)
    spellcasting = entry.get("spellcasting") if entry else None
    table = spellcasting.get("slot_table") if isinstance(spellcasting, Mapping) else None
    if not isinstance(table, list) or not table:
        return []
    level = max(1, min(20, _as_int(sheet.get("level"), 1)))
    row = table[level - 1] if level - 1 < len(table) else table[-1]
    if not isinstance(row, list):
        return []
    return [_as_int(item, 0) for item in row]


def spell_slots_from_sheet(sheet: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """按职业表生成 ``{"1": {"max", "used"}}``；卡面显式 ``slots`` 优先。"""
    raw = _spellcasting_raw(sheet)
    saved = raw.get("slots")
    saved = saved if isinstance(saved, Mapping) else {}
    table = _slot_table_row(sheet)
    slots: dict[str, dict[str, int]] = {}
    for index in range(9):
        key = str(index + 1)
        declared = saved.get(key) if isinstance(saved.get(key), Mapping) else {}
        maximum = _as_int(declared.get("max"), table[index] if index < len(table) else 0)
        if maximum <= 0:
            continue
        used = max(0, min(maximum, _as_int(declared.get("used"), 0)))
        slots[key] = {"max": maximum, "used": used}
    return slots


def _name_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return []
    return [_text(item) for item in value if _text(item)]


def _spell_lists(combatant: Mapping[str, Any], card: Mapping[str, Any] | None) -> tuple[list[str], list[str]]:
    sheet = sheet_of(card) if isinstance(card, Mapping) else {}
    raw = _spellcasting_raw(sheet)
    known = _name_list(
        combatant.get("spells_known")
        or raw.get("known")
        or raw.get("spells_known")
        or sheet.get("spellsKnown")
    )
    prepared = _name_list(
        combatant.get("spells_prepared")
        or raw.get("prepared")
        or raw.get("spells_prepared")
    )
    return known, prepared


def _card_item_documents(card: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """卡面上的「导入条目文档」：``item_documents``（非装备）+ 装备行 ``item``。

    FVTT 世界包导入的法术/物品把 AE 留在自己的条目文档上；数据包
    （dnd5e-srd）那一份是干净的 SRD 事实。两份都读，条目文档优先。
    """
    sheet = sheet_of(card) if isinstance(card, Mapping) else {}
    rows: list[dict[str, Any]] = []
    documents = sheet.get("item_documents")
    if isinstance(documents, Mapping):
        rows.extend(dict(value) for value in documents.values() if isinstance(value, Mapping) and value)
    equipment = sheet.get("equipment")
    for row in equipment if isinstance(equipment, list) else []:
        document = row.get("item") if isinstance(row, Mapping) else None
        if isinstance(document, Mapping) and document:
            rows.append(dict(document))
    return rows


def _imported_effect_fields(
    card: Mapping[str, Any] | None,
    entry: Mapping[str, Any],
    spell: Any = "",
) -> dict[str, Any]:
    """把卡面条目上的 ``active_effects`` / ``repeat_save`` 取回来（没有返回空）。

    对回本次施放的法术按 id / 名字（大小写归一）匹配——导入条目的 id 是 FVTT
    的物品 id，名字是包里的英文原名，所以两个键都试。对不上就走原路径。
    """
    wanted = {
        _text(entry.get("id")).casefold(),
        _text(entry.get("name")).casefold(),
        _text(spell).casefold(),
    }
    wanted = {key for key in wanted if key}
    if not wanted:
        return {}
    for document in _card_item_documents(card):
        keys = {
            _text(document.get("id")).casefold(),
            _text(document.get("name")).casefold(),
        }
        if not (keys & wanted):
            continue
        fields: dict[str, Any] = {}
        active = document.get("active_effects")
        if isinstance(active, list) and active:
            fields["active_effects"] = [dict(row) for row in active if isinstance(row, Mapping)]
        repeat = document.get("repeat_save")
        if isinstance(repeat, Mapping) and repeat:
            fields["repeat_save"] = dict(repeat)
        if fields:
            return fields
    return {}


def _matches(entries: list[str], entry: Mapping[str, Any]) -> bool:
    names = {
        _text(entry.get("id")).casefold(),
        _text(entry.get("name")).casefold(),
        _spell_label(entry).casefold(),
    }
    return bool({item.casefold() for item in entries} & {item for item in names if item})


# ---------------------------------------------------------------------------
# 卡面条目文档 → 法术条目（世界包导入的法术不在 dnd5e-srd 里）
# ---------------------------------------------------------------------------
#
# 导入器（fvtt_world_import.convert_actors）把每条非装备物品原样存进
# ``sheet.item_documents``：``{id, name, type, system, effects, activities, …}``。
# 其中 ``system`` 是 FVTT dnd5e 的原始文档（4.x 的机制字段在 ``activities``
# 里，3.x 的在 ``system.damage`` / ``system.save`` 上），而 ``dnd5e-srd`` 的
# spell 条目是另一套扁平字段。这里做的是**形状翻译**，不是重新实现规则：
# 输出对齐 SRD spell 条目的字段名，让 ``spell_schema`` 的
# ``activation_spec`` / ``range_spec`` / ``duration_spec`` / ``target_spec`` /
# ``area_spec`` / ``resolution_spec`` / ``upcast_rules`` / ``apply_upcast``
# 直接吃（它们的兜底与护栏全部照旧）。
#
# 两条硬规矩：
# - **只翻译文档真实声明过的字段**。读不出来的一律留空并进一条可读 note，
#   绝不填一个「看起来合理」的数值（伤害、豁免、升环尤其如此）。
# - 文档里的 ``active_effects`` / ``repeat_save`` 仍由
#   :func:`_imported_effect_fields` 合并，本函数不碰。

#: FVTT 学派代码 → dnd5e-srd 的 ``spell.school`` 口径（英文全称）。
SPELL_SCHOOLS = {
    "abj": "abjuration",
    "con": "conjuration",
    "div": "divination",
    "enc": "enchantment",
    "evo": "evocation",
    "ill": "illusion",
    "nec": "necromancy",
    "trs": "transmutation",
}

#: FVTT 物品 ``activation.type`` → 引擎的 ``activation.type``。
SPELL_ACTIVATIONS = {
    "action": "action",
    "bonus": "bonus_action",
    "reaction": "reaction",
    "legendary": "legendary",
    "mythic": "legendary",
    "lair": "legendary",
    "crew": "special",
    "special": "special",
}

#: ``activation.type`` → 旧字段 ``casting_time`` 的人读文案
#: （``required_slot`` 与 ``activation_spec`` 都读这一份）。
SPELL_ACTIVATION_TEXT = {
    "action": "1 action",
    "bonus_action": "1 bonus action",
    "reaction": "1 reaction",
    "legendary": "legendary action",
    "special": "special",
}

#: FVTT ``duration.units`` → 引擎的 ``duration_spec.unit``。
SPELL_DURATION_UNITS = {
    "inst": "instant",
    "instant": "instant",
    "instantaneous": "instant",
    "round": "round",
    "rounds": "round",
    "minute": "minute",
    "minutes": "minute",
    "hour": "hour",
    "hours": "hour",
    "day": "day",
    "days": "day",
    "perm": "permanent",
    "permanent": "permanent",
    "spec": "special",
    "special": "special",
}

#: FVTT ``target.affects.type`` → 引擎的 ``target_spec.type``。
#: ``space`` 是「一块空地」（区域法术的落点），不是生物——按 ``any`` 放行。
SPELL_TARGET_TYPES = {
    "creature": "creature",
    "object": "object",
    "self": "self",
    "any": "any",
    "space": "any",
    "": "any",
}

#: FVTT ``target.template.type`` → 核心区域形状（``workflows.areas.SHAPES``）。
SPELL_AREA_SHAPES = {
    "radius": "sphere",
    "sphere": "sphere",
    "circle": "sphere",
    "cube": "cube",
    "cone": "cone",
    "line": "line",
    "square": "square",
    "rect": "square",
    "cylinder": "cylinder",
}

#: 有结算含义的活动类型（其余 utility/summon/enchant 只带效果与时长）。
SPELL_RESOLUTION_ACTIVITIES = ("attack", "save", "damage", "heal")

#: 3.x 的 ``system.actionType`` → 本引擎的结算口径。
SPELL_ACTION_TYPES = {
    "mwak": "melee",
    "rwak": "ranged",
    "msak": "ranged",
    "rsak": "ranged",
    "save": "save",
    "heal": "heal",
    "damage": "damage",
}

#: 双语名主名：剥掉尾部 ASCII 段（「妖火 Faerie Fire」→「妖火」）。
_BILINGUAL_SUFFIX_RE = re.compile(r"\s+[A-Za-z][A-Za-z0-9 ,.'’/()&+:-]*$")
#: 纯数字加值（``"1"`` / ``"+2"``）：能拼进骰式；其余（``"@mod"``）当公式。
_NUMERIC_BONUS_RE = re.compile(r"^[+-]?\d+$")


def _main_name(value: Any) -> str:
    """双语名的主名；纯 ASCII 名原样返回（不去猜它的「主名」）。"""
    text = _text(value)
    stripped = _BILINGUAL_SUFFIX_RE.sub("", text).strip()
    if not stripped or stripped.isascii():
        return text
    return stripped


def _name_keys(value: Any) -> set[str]:
    """一个名字的匹配键集合（大小写归一 / 双语主名 / 连字符与空格互通）。

    导入卡的法术名是 ``<中文> <英文>``，条目文档里存的是 ``_main_name`` 之后
    的主名（``妖火 Faerie Fire`` → ``妖火``），而 ``spellcasting.known`` 保留
    原始全名。两边都要能对上，所以键里既有全名也有主名。
    """
    text = _text(value)
    if not text:
        return set()
    forms = {text.casefold(), _main_name(text).casefold()}
    keys: set[str] = set()
    for form in forms:
        if not form:
            continue
        keys.add(form)
        keys.add(re.sub(r"[-_]+", " ", form).strip())
    return {key for key in keys if key}


def _spell_activities(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """物品文档的活动清单（规范位置 ``document["activities"]`` 优先）。"""
    raw = document.get("activities")
    if not isinstance(raw, Mapping) or not raw:
        system = document.get("system")
        raw = system.get("activities") if isinstance(system, Mapping) else None
    if not isinstance(raw, Mapping):
        return []
    return [dict(row) for row in raw.values() if isinstance(row, Mapping)]


def _activity_kind(activity: Mapping[str, Any]) -> str:
    return _text(activity.get("type")).casefold()


def _translate_resolution_activity(
    activity: Mapping[str, Any],
    *,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """把一条 FVTT 次级结算活动（如冰刃的二次爆炸豁免）翻译为引擎子条目。"""
    local_notes: list[str] = notes if notes is not None else []
    kind = _activity_kind(activity)
    label = _text(activity.get("name")) or kind or "secondary"
    save: dict[str, Any] | None = None
    attack: dict[str, Any] | None = None
    automatic = False

    raw_save = activity.get("save") if isinstance(activity.get("save"), Mapping) else {}
    ability = raw_save.get("ability")
    if isinstance(ability, (list, tuple)):
        ability = ability[0] if ability else ""
    ability = _text(ability).casefold()
    if ability:
        raw_damage_doc = activity.get("damage") if isinstance(activity.get("damage"), Mapping) else {}
        save = {
            "ability": ability,
            "half_on_success": _text(raw_damage_doc.get("onSave")).casefold() == "half",
        }

    raw_attack = activity.get("attack") if isinstance(activity.get("attack"), Mapping) else {}
    attack_type_raw = raw_attack.get("type")
    if isinstance(attack_type_raw, Mapping):
        attack_type_raw = attack_type_raw.get("value")
    attack_text = _text(attack_type_raw).casefold()
    if attack_text or kind == "attack":
        attack = {"type": "melee" if "melee" in attack_text else "ranged"}

    damage_rows, upcast_rules, _ = _damage_translation(activity.get("damage"), notes=local_notes)
    healing, healing_rules = _healing_translation(activity.get("healing"), notes=local_notes)
    if healing is not None:
        damage_rows = []
    if not save and not attack and damage_rows:
        automatic = True
    rules = healing_rules if healing is not None else upcast_rules
    raw_target = activity.get("target") if isinstance(activity.get("target"), Mapping) else {}
    _tspec, area_spec = _target_translation(raw_target, notes=local_notes) if raw_target else (None, None)

    sub: dict[str, Any] = {
        "id": _text(activity.get("_id") or activity.get("id") or kind),
        "name": label,
        "kind": kind or ("save" if save else ("attack" if attack else ("heal" if healing else "damage"))),
        "save": save,
        "attack": attack,
        "damage": damage_rows,
        "upcast": {"rules": rules},
    }
    if healing is not None:
        sub["healing"] = healing
    if automatic:
        sub["automatic_damage"] = True
    if area_spec is not None:
        sub["area_spec"] = area_spec
        sub["area"] = {"shape": area_spec["shape"], "radius_ft": area_spec["size_ft"]}
    return sub


def _primary_activity(
    activities: list[dict[str, Any]],
    notes: list[str],
) -> dict[str, Any] | None:
    """挑第一个「有结算含义」的活动当主活动；其余次级活动记入摘要供联动结算。

    例如 *Ice Knife*（冰刃）：主活动为远程法术攻击 `1d10 piercing`，次级活动为
    爆炸敏捷豁免 `2d6 cold`。次级活动会在 :func:`_spell_document_entry` 中翻译进
    ``entry["secondary_activities"]``，施法时自动依次结算（无论主攻击是否命中）。
    """
    if not activities:
        return None
    primary = next(
        (row for row in activities if _activity_kind(row) in SPELL_RESOLUTION_ACTIVITIES),
        activities[0],
    )
    secondary = [
        row
        for row in activities
        if row is not primary and _activity_kind(row) in SPELL_RESOLUTION_ACTIVITIES
    ]
    for row in secondary:
        detail = _activity_damage_summary(row)
        label = _text(row.get("name")) or _activity_kind(row) or "activity"
        notes.append(
            f"源条目另有次级活动「{label}」{detail}，施法时将自动联动结算。"
        )
    return primary


def _activity_damage_summary(activity: Mapping[str, Any]) -> str:
    """活动伤害的可读摘要（``（1d6 cold）``）；没有伤害时是空串。"""
    parts, _rules, _notes = _damage_translation(activity.get("damage"), notes=None)
    if not parts:
        return ""
    return "（" + "、".join(
        f"{row.get('dice') or '?'} {row.get('type') or '?'}" for row in parts
    ) + "）"


def _damage_translation(
    raw_damage: Any,
    *,
    notes: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """``damage`` 文档 → ``(entry["damage"], 升环规则, notes)``。

    认两种形态：dnd5e 4.x 的 ``{parts: [{number, denomination, bonus, custom,
    scaling, types}]}`` 与 3.x 的 ``{parts: [["1d6", "fire"]]}``。升环只在
    **单段伤害 + 单条规则** 时输出——``apply_upcast`` 会把同一份 ``per_level``
    加到每条伤害上，多段时那样做就是凭空放大数值。
    """
    notes = notes if notes is not None else []
    raw = raw_damage if isinstance(raw_damage, Mapping) else {}
    rows = raw.get("parts") if isinstance(raw.get("parts"), list) else []
    damage: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    for row in rows:
        dice = ""
        types: list[str] = []
        scaling: Mapping[str, Any] = {}
        number = 0
        denomination = 0
        if isinstance(row, Mapping):
            number = _as_int(row.get("number"), 0)
            denomination = _as_int(row.get("denomination"), 0)
            custom = row.get("custom") if isinstance(row.get("custom"), Mapping) else {}
            formula = _text(custom.get("formula")) if custom.get("enabled") else ""
            dice = formula or (f"{number}d{denomination}" if number and denomination else "")
            bonus = _text(row.get("bonus"))
            if bonus and _NUMERIC_BONUS_RE.match(bonus):
                dice = f"{dice}{int(bonus):+d}" if dice else f"{int(bonus):+d}"
            elif bonus:
                notes.append(f"伤害加值「{bonus}」是公式，未并入骰式。")
            types = [_text(item).casefold() for item in row.get("types") or [] if _text(item)]
            scaling = row.get("scaling") if isinstance(row.get("scaling"), Mapping) else {}
        elif isinstance(row, (list, tuple)) and row:
            dice = _text(row[0])
            types = [_text(item).casefold() for item in row[1:] if _text(item)]
        if not dice:
            notes.append("伤害条目没有可读的骰式，已跳过。")
            continue
        if len(types) > 1:
            notes.append(
                f"伤害条目声明了多种类型（{'、'.join(types)}），只按第一种结算。"
            )
        if not types:
            notes.append("伤害条目没有声明伤害类型，按引擎默认（force）结算。")
        damage.append({"dice": dice, "type": types[0] if types else ""})
        scale_formula = _text(scaling.get("formula"))
        mode = _text(scaling.get("mode")).casefold()
        if scale_formula:
            rules.append({"kind": "damage_dice", "per_level": scale_formula})
        elif mode == "whole" and number and denomination:
            # dnd5e 4.x 口径：``mode=whole`` + ``number=N`` = 每高一环多 N 颗骰。
            rules.append(
                {
                    "kind": "damage_dice",
                    "per_level": f"{max(1, _as_int(scaling.get('number'), 1))}d{denomination}",
                }
            )
        elif mode:
            notes.append(f"伤害的升环方式「{mode}」未翻译，未自动升环。")
    if len(damage) > 1 and rules:
        notes.append("多段伤害的升环方式无法用单条规则表达，未自动升环。")
        rules = []
    return damage, rules, notes


def _healing_translation(
    raw_healing: Any,
    *,
    notes: list[str],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """``healing`` 文档 → ``(entry["healing"], 升环规则)``（认 4.x 与 3.x）。"""
    raw = raw_healing if isinstance(raw_healing, Mapping) else {}
    if not raw:
        return None, []
    number = _as_int(raw.get("number"), 0)
    denomination = _as_int(raw.get("denomination"), 0)
    custom = raw.get("custom") if isinstance(raw.get("custom"), Mapping) else {}
    formula = _text(custom.get("formula")) if custom.get("enabled") else ""
    dice = formula or (f"{number}d{denomination}" if number and denomination else "")
    if not dice:
        notes.append("治疗条目没有可读的骰式，已跳过。")
        return None, []
    bonus = _text(raw.get("bonus"))
    add_modifier = False
    if bonus and _NUMERIC_BONUS_RE.match(bonus):
        dice = f"{dice}{int(bonus):+d}"
    elif bonus:
        # ``@mod`` / ``@abilities.xxx.mod`` = 加上施法属性调整值（引擎支持的开关）。
        add_modifier = bool(re.search(r"@[A-Za-z]+", bonus))
        if not add_modifier:
            notes.append(f"治疗加值「{bonus}」未翻译。")
    healing: dict[str, Any] = {"dice": dice}
    if add_modifier:
        healing["add_spellcasting_modifier"] = True
    rules: list[dict[str, Any]] = []
    scaling = raw.get("scaling") if isinstance(raw.get("scaling"), Mapping) else {}
    scale_formula = _text(scaling.get("formula"))
    if scale_formula:
        rules.append({"kind": "healing_dice", "per_level": scale_formula})
    elif _text(scaling.get("mode")).casefold() == "whole" and number and denomination:
        rules.append(
            {
                "kind": "healing_dice",
                "per_level": f"{max(1, _as_int(scaling.get('number'), 1))}d{denomination}",
            }
        )
    return healing, rules


def _range_translation(raw_range: Any, notes: list[str]) -> dict[str, Any]:
    """``range`` 文档 → ``entry["range_spec"]``（5e 里只有这几类）。"""
    raw = raw_range if isinstance(raw_range, Mapping) else {}
    units = _text(raw.get("units")).casefold()
    value = _as_int(raw.get("value"), 0)
    if units in {"touch", "触碰"}:
        return {"type": "touch", "feet": None}
    if units in {"self", "自身"}:
        return {"type": "self", "feet": None}
    if units in {"ft", "feet", "foot", "尺", "英尺"}:
        return {"type": "ranged", "feet": max(0, value)} if value > 0 else {"type": "special", "feet": None}
    if units in {"mi", "mile", "miles"}:
        return {"type": "ranged", "feet": max(0, value) * 5280} if value > 0 else {"type": "special", "feet": None}
    if units in {"spec", "special"}:
        return {"type": "special", "feet": None}
    if units in {"any", "unlimited", "sight"}:
        return {"type": "unlimited", "feet": None}
    if units:
        notes.append(f"射程单位「{units}」未翻译，按 special 处理。")
    return {"type": "special", "feet": None}


def _range_text(raw_range: Any) -> str:
    """``range`` 文档 → 旧字段 ``range`` 的人读文案（``target_mode`` 读它判自身）。"""
    raw = raw_range if isinstance(raw_range, Mapping) else {}
    units = _text(raw.get("units")).casefold()
    value = _as_int(raw.get("value"), 0)
    if units in {"self", "自身"}:
        return "self"
    if units in {"touch", "触碰"}:
        return "touch"
    if units in {"ft", "feet", "foot", "尺", "英尺"} and value > 0:
        return f"{value} feet"
    if units in {"mi", "mile", "miles"} and value > 0:
        return f"{value} mile"
    return units or ""


def _duration_translation(
    raw_duration: Any,
    *,
    concentration: bool,
    notes: list[str],
) -> dict[str, Any]:
    """``duration`` 文档 → ``entry["duration_spec"]``。"""
    raw = raw_duration if isinstance(raw_duration, Mapping) else {}
    units = _text(raw.get("units")).casefold()
    unit = SPELL_DURATION_UNITS.get(units)
    if unit is None:
        if units:
            notes.append(f"持续时间单位「{units}」未翻译，按 special 处理。")
        unit = "special" if units else "instant"
    value = max(0, _as_int(raw.get("value"), 0)) if unit not in {"instant", "permanent"} else 0
    # ``anchor`` 故意不写：交给 ``spell_schema.duration_spec`` 按 unit 与专注
    # 自己推（它与数据包条目走同一份推断，两边不会漂移）。
    return {"value": value, "unit": unit, "concentration": concentration}


def _target_translation(
    raw_target: Any,
    *,
    notes: list[str],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """``target`` 文档 → ``(entry["target_spec"], entry["area_spec"])``。

    4.x 形态是 ``{affects: {type, count}, template: {type, size}}``，3.x 是扁平的
    ``{type, value, units}``；两种都认。
    """
    raw = raw_target if isinstance(raw_target, Mapping) else {}
    affects = raw.get("affects") if isinstance(raw.get("affects"), Mapping) else raw
    kind_raw = _text(affects.get("type")).casefold()
    kind = SPELL_TARGET_TYPES.get(kind_raw)
    if kind is None:
        notes.append(f"目标类型「{kind_raw}」未翻译，按 any 放行。")
        kind = "any"
    count_raw = affects.get("count", affects.get("value"))
    count: int | None = None
    if count_raw not in (None, ""):
        parsed = _as_int(count_raw, -1)
        if parsed >= 0:
            count = parsed
        else:
            notes.append(f"目标数量「{_text(count_raw)}」是公式，未翻译（不限制数量）。")
    template = raw.get("template") if isinstance(raw.get("template"), Mapping) else {}
    shape_raw = _text(template.get("type")).casefold()
    area: dict[str, Any] | None = None
    if shape_raw:
        shape = SPELL_AREA_SHAPES.get(shape_raw)
        if shape is None:
            notes.append(f"区域形状「{shape_raw}」未翻译，按 sphere 处理。")
            shape = "sphere"
        size = _as_int(template.get("size"), 0)
        if size <= 0:
            notes.append("区域没有声明尺寸，按 0 尺记录。")
        area = {"shape": shape, "size_ft": max(0, size), "moves_with_caster": False}
    if kind == "self":
        scope = "self"
    elif area is not None:
        scope = "area"
    elif count is not None and count > 1:
        scope = "multi"
    else:
        scope = "single"
    spec = {
        "type": kind,
        "count": count,
        "voluntary": False,
        "visible": True,
        "scope": scope,
        "exclude_types": [],
    }
    return spec, area


def _spell_document_entry(document: Mapping[str, Any]) -> dict[str, Any]:
    """一条 FVTT 物品文档（``type == "spell"``）→ 本引擎的法术条目。

    只读文档真实声明的内容；翻译不出来的字段留空并写进 ``_notes``
    （``cast`` 把它们放进返回的 ``notes``，DM 能看到缺了什么）。
    """
    system = document.get("system") if isinstance(document.get("system"), Mapping) else {}
    notes: list[str] = []
    activities = _spell_activities(document)
    activity = _primary_activity(activities, notes)
    system_like = activity if isinstance(activity, Mapping) else system
    action_type = _text(system.get("actionType")).casefold()
    legacy = SPELL_ACTION_TYPES.get(action_type, "")

    level = _as_int(system.get("level"), -1)
    if level < 0:
        notes.append("源条目没有声明法术环阶，按 0 环处理。")
        level = 0
    school_raw = _text(system.get("school")).casefold()
    school = SPELL_SCHOOLS.get(school_raw, school_raw)
    if school_raw and school_raw not in SPELL_SCHOOLS:
        notes.append(f"法术学派「{school_raw}」未翻译，按原文记录。")

    raw_activation = system.get("activation") if isinstance(system.get("activation"), Mapping) else {}
    if not raw_activation and isinstance(activity, Mapping):
        candidate = activity.get("activation")
        raw_activation = candidate if isinstance(candidate, Mapping) else {}
    activation_raw = _text(raw_activation.get("type")).casefold()
    activation = SPELL_ACTIVATIONS.get(activation_raw)
    activation_value = _as_int(raw_activation.get("value", raw_activation.get("cost")), 0)
    if activation is None:
        if activation_raw:
            notes.append(f"激活类型「{activation_raw}」未翻译，按 special 处理。")
            activation = "special"
        else:
            activation = "action"
    casting_time = SPELL_ACTIVATION_TEXT[activation]
    if activation == "special" and activation_raw:
        casting_time = f"{activation_value} {activation_raw}".strip()

    properties = {
        _text(item).casefold() for item in system.get("properties") or [] if _text(item)
    }
    raw_duration = system.get("duration") if isinstance(system.get("duration"), Mapping) else {}
    if not raw_duration and isinstance(activity, Mapping):
        candidate = activity.get("duration")
        raw_duration = candidate if isinstance(candidate, Mapping) else {}
    activity_duration = (
        activity.get("duration") if isinstance(activity, Mapping) and isinstance(activity.get("duration"), Mapping) else {}
    )
    concentration = bool(
        "concentration" in properties
        or raw_duration.get("concentration")
        or activity_duration.get("concentration")
    )
    ritual = "ritual" in properties

    raw_range = system.get("range") if isinstance(system.get("range"), Mapping) else {}
    if not raw_range and isinstance(activity, Mapping):
        candidate = activity.get("range")
        raw_range = candidate if isinstance(candidate, Mapping) else {}
    raw_target = system.get("target") if isinstance(system.get("target"), Mapping) else {}
    if isinstance(activity, Mapping):
        candidate = activity.get("target")
        if isinstance(candidate, Mapping) and candidate:
            raw_target = candidate

    target_spec, area_spec = _target_translation(raw_target, notes=notes)

    # -- 结算：攻击 / 豁免 / 自动伤害 / 治疗 ------------------------------
    save: dict[str, Any] | None = None
    attack: dict[str, Any] | None = None
    automatic = False
    raw_save = system_like.get("save") if isinstance(system_like.get("save"), Mapping) else {}
    if not raw_save and isinstance(system.get("save"), Mapping):
        raw_save = system.get("save")
    ability = raw_save.get("ability")
    if isinstance(ability, (list, tuple)):
        ability = ability[0] if ability else ""
    ability = _text(ability).casefold()
    if ability:
        raw_damage_doc = system_like.get("damage") if isinstance(system_like.get("damage"), Mapping) else {}
        save = {
            "ability": ability,
            "half_on_success": _text(raw_damage_doc.get("onSave")).casefold() == "half",
        }
    raw_attack = system_like.get("attack") if isinstance(system_like.get("attack"), Mapping) else {}
    attack_type_raw = raw_attack.get("type")
    if isinstance(attack_type_raw, Mapping):
        attack_type_raw = attack_type_raw.get("value")
    attack_text = _text(attack_type_raw).casefold()
    activity_kind = _activity_kind(activity) if isinstance(activity, Mapping) else ""
    if attack_text or legacy in {"melee", "ranged"} or activity_kind == "attack":
        kind = attack_text or legacy
        attack = {"type": "melee" if "melee" in kind else "ranged"}

    damage_rows, upcast_rules, _ = _damage_translation(
        system_like.get("damage"), notes=notes
    )
    healing, healing_rules = _healing_translation(
        system_like.get("healing"), notes=notes
    )
    if healing is None and legacy == "heal":
        # 3.x 的治疗法术用 ``damage.parts`` 承载治疗骰（``actionType=heal``）。
        heal_damage, heal_rules, _ = _damage_translation(
            system_like.get("damage"), notes=notes
        )
        if heal_damage:
            healing = {"dice": heal_damage[0]["dice"]}
            healing_rules = [
                {"kind": "healing_dice", "per_level": row["per_level"]}
                for row in heal_rules
                if row.get("per_level")
            ]
            damage_rows = []
    if healing is not None:
        damage_rows = damage_rows[:0]
    if not save and not attack and damage_rows:
        # 既没有攻击也没有豁免的伤害（Magic Missile 那类「damage」活动）：
        # 引擎的施法循环默认会为「有伤害但没豁免」的条目掷一次攻击骰，
        # 这里显式标成自动命中，免得把必然命中打成一次攻击检定。
        automatic = True
    legacy_scaling = system.get("scaling") if isinstance(system.get("scaling"), Mapping) else {}
    if _text(legacy_scaling.get("type")).casefold() == "slot_level":
        per_level = _text(legacy_scaling.get("per_level"))
        if per_level:
            target_rules = healing_rules if healing is not None else upcast_rules
            if not target_rules:
                target_rules.append({"kind": "healing_dice" if healing is not None else "damage_dice", "per_level": per_level})
                if healing is not None:
                    healing_rules = target_rules
                else:
                    upcast_rules = target_rules
    rules = healing_rules if healing is not None else upcast_rules

    entry: dict[str, Any] = {
        "id": _text(document.get("id")),
        "name": _text(document.get("name")),
        "level": level,
        "school": school,
        "casting_time": casting_time,
        "activation": {"type": activation},
        "range": _range_text(raw_range),
        "range_spec": _range_translation(raw_range, notes),
        "duration_spec": _duration_translation(
            raw_duration, concentration=concentration, notes=notes
        ),
        "concentration": concentration,
        "ritual": ritual,
        "target_spec": target_spec,
        "resolution": {
            "kind": "save" if save else ("attack" if attack else ("healing" if healing else "automatic")),
            "ability": _text((save or {}).get("ability")).casefold(),
            "half_on_success": bool((save or {}).get("half_on_success")),
            "attack_type": _text((attack or {}).get("type")).casefold(),
        },
        "save": save,
        "attack": attack,
        "damage": damage_rows,
        "upcast": {"rules": rules},
        "_card_document": True,
        "_notes": notes,
    }
    if area_spec is not None:
        entry["area_spec"] = area_spec
        entry["area"] = {"shape": area_spec["shape"], "radius_ft": area_spec["size_ft"]}
    if healing is not None:
        entry["healing"] = healing
    if automatic:
        entry["automatic_damage"] = True
    secondary_raw = [
        row
        for row in activities
        if row is not activity and _activity_kind(row) in SPELL_RESOLUTION_ACTIVITIES
    ]
    if secondary_raw:
        translated_secondary = [
            _translate_resolution_activity(row, notes=notes) for row in secondary_raw
        ]
        entry["secondary_activities"] = translated_secondary
        if area_spec is None:
            first_sec_area = next(
                (item["area_spec"] for item in translated_secondary if isinstance(item.get("area_spec"), Mapping)),
                None,
            )
            if first_sec_area is not None:
                entry["secondary_area"] = {
                    "shape": first_sec_area["shape"],
                    "size_ft": first_sec_area["size_ft"],
                }
    if not activities:
        notes.append("源条目没有活动数据（旧形态），只翻译了基础字段，伤害需手动结算。")
    return entry


def _card_spell_documents(card: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """卡面上 ``type == "spell"`` 的条目文档（``item_documents`` + 装备行）。"""
    return [
        document
        for document in _card_item_documents(card)
        if _text(document.get("type")).casefold() == "spell"
    ]


def _card_spell_entry(
    card: Mapping[str, Any] | None,
    spell: Any,
) -> dict[str, Any] | None:
    """按 id / 名字 / identifier 在卡面条目文档里找法术并翻译成条目。

    对不上返回 ``None``（调用方维持「数据包没有该法术」的可读错误）。
    """
    wanted = _name_keys(spell)
    if not wanted:
        return None
    best: dict[str, Any] | None = None
    for document in _card_spell_documents(card):
        system = document.get("system") if isinstance(document.get("system"), Mapping) else {}
        keys: set[str] = set()
        for value in (
            document.get("id"),
            document.get("name"),
            system.get("identifier"),
        ):
            keys |= _name_keys(value)
        if not (keys & wanted):
            continue
        entry = _spell_document_entry(document)
        # 精确命中文档 id 时立刻收工（同名条目以 id 为准）。
        if _text(document.get("id")).casefold() in {_text(spell).casefold()}:
            return entry
        best = best or entry
    return best


def _card_spell_available(
    entry: Mapping[str, Any],
    known: list[str],
    prepared: list[str],
) -> bool:
    """卡面条目文档的法术：文档在卡上，还要出现在已知/准备列表里。

    列表为空时与 SRD 路径的 ``fallback`` 同口径（不过滤）。名字比对用
    :func:`_name_keys`——列表里是 FVTT 原始全名（``妖火 Faerie Fire``），
    文档里是主名（``妖火``）。
    """
    declared = [row for row in (prepared, known) if row]
    if not declared:
        return True
    keys = _name_keys(entry.get("name")) | _name_keys(entry.get("id"))
    if not keys:
        return False
    return any(_name_keys(name) & keys for row in declared for name in row)


def _spell_row(
    entry: Mapping[str, Any],
    slots: Mapping[str, Any],
    known: list[str],
    prepared: list[str],
) -> dict[str, Any]:
    """一条法术条目 → 法术清单的一行（数据包与卡面条目共用同一形状）。"""
    level = _as_int(entry.get("level"), 0)
    slot_row = slots.get(str(level)) if level else None
    remaining = (
        max(0, _as_int(slot_row.get("max"), 0) - _as_int(slot_row.get("used"), 0))
        if isinstance(slot_row, Mapping)
        else 0
    )
    return {
        "id": _text(entry.get("id")),
        "name": _spell_label(entry),
        "level": level,
        "school": _text(entry.get("school")),
        "casting_time": _text(entry.get("casting_time")),
        "range": _text(entry.get("range")),
        "concentration": bool(entry.get("concentration")),
        "ritual": bool(entry.get("ritual")),
        "prepared": not prepared or _matches(prepared, entry),
        "known": not known or _matches(known, entry),
        "castable": level == 0 or remaining > 0,
    }


def prepare_spellcasting(combatant: dict[str, Any], sheet: Mapping[str, Any]) -> None:
    """开战时把施法档案、法术位与已知/准备列表挂到战斗者上。"""
    profile = spellcasting_profile(sheet)
    if profile is None:
        return
    combatant["spellcasting"] = profile
    if not isinstance(combatant.get("spell_slots"), dict) or not combatant["spell_slots"]:
        combatant["spell_slots"] = spell_slots_from_sheet(sheet)
    raw = _spellcasting_raw(sheet)
    combatant["spells_known"] = _name_list(
        raw.get("known") or raw.get("spells_known") or sheet.get("spellsKnown")
    )
    combatant["spells_prepared"] = _name_list(raw.get("prepared") or raw.get("spells_prepared"))
    stored_points = raw.get("spell_points")
    if isinstance(stored_points, Mapping) and stored_points.get("max") is not None:
        combatant["spell_points"] = {
            "max": max(0, _as_int(stored_points.get("max"), 0)),
            "used": max(0, _as_int(stored_points.get("used"), 0)),
        }


def persist_spellcasting(card: dict[str, Any], combatant: Mapping[str, Any]) -> None:
    """把战斗中的法术位写回卡面 ``sheet.spellcasting.slots``。"""
    slots = combatant.get("spell_slots")
    if not isinstance(slots, Mapping):
        return
    sheet = card.get("sheet") if isinstance(card.get("sheet"), Mapping) else {}
    sheet = dict(sheet)
    profile = sheet.get("spellcasting")
    profile = dict(profile) if isinstance(profile, Mapping) else {}
    profile["slots"] = {str(key): dict(value) for key, value in slots.items() if isinstance(value, Mapping)}
    points = combatant.get("spell_points")
    if isinstance(points, Mapping):
        profile["spell_points"] = {
            "max": max(0, _as_int(points.get("max"), 0)),
            "used": max(0, _as_int(points.get("used"), 0)),
        }
        # 法术点制下的已消耗量已经折算进 points，法术位的 used 保持 0，
        # 避免下次开战重复扣点。
        for row in profile["slots"].values():
            row["used"] = 0
    sheet["spellcasting"] = profile
    card["sheet"] = sheet


class Dnd5eSpells:
    """5e 法术结算；核心通过 ``spell.cast`` / ``spell.list`` 工具间接调用。"""

    ruleset_id = "dnd5e"

    def __init__(self, *, combat: Any = None, checks: Any = None, effects: Any = None) -> None:
        self.combat = combat
        self._checks = checks
        self.effects = effects or Dnd5eEffects()

    @property
    def checks(self) -> Any:
        if self._checks is None:
            from dnd5e_plugin.checks import Dnd5eChecks

            self._checks = Dnd5eChecks()
        return self._checks

    def sync_effect_light(self, holder: Mapping[str, Any], *, context: Any = None) -> dict[str, Any]:
        """把角色身上效果声明的光源同步到它绑定的地图棋子（可选能力）。

        核心（``trpg_server.room_spells``）在法术落盘、专注打断与非战斗效果
        到期之后按 ``getattr(spells, "sync_effect_light")`` 调用；没有地图插件、
        没有房间目录或角色没有棋子时返回 ``status=skipped``，不做任何事。
        """
        from dnd5e_plugin.map_link import sync_effect_light

        return sync_effect_light(context, holder)

    # -- 列表与可用性 -----------------------------------------------------
    def list_spells(self, combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> dict[str, Any]:
        sheet = sheet_of(card) if isinstance(card, Mapping) else {}
        profile = combatant.get("spellcasting") if isinstance(combatant.get("spellcasting"), Mapping) else spellcasting_profile(sheet)
        slots = combatant.get("spell_slots") if isinstance(combatant.get("spell_slots"), Mapping) else spell_slots_from_sheet(sheet)
        known, prepared = _spell_lists(combatant, card)
        class_entry = _class_entry(sheet)
        class_id = _text(class_entry.get("id")) if class_entry else ""
        available: list[dict[str, Any]] = []
        fallback = not known and not prepared
        seen: set[str] = set()
        for entry in _pack_entries("spell"):
            if not self._is_available(entry, known, prepared, class_id, fallback):
                continue
            row = _spell_row(entry, slots, known, prepared)
            available.append(row)
            seen |= _name_keys(row.get("name")) | _name_keys(row.get("id"))
        # 世界包导入的法术不在 dnd5e-srd 里，但文档就在卡上：施法已经能回落读到
        # 它们，清单也必须列出来，否则玩家在房间里根本点不到。
        for document in _card_item_documents(card):
            if _text(document.get("type")).casefold() != "spell":
                continue
            entry = _spell_document_entry(document)
            if not entry:
                continue
            keys = _name_keys(entry.get("name")) | _name_keys(entry.get("id"))
            if keys & seen:
                # 数据包与该文档同一条法术（例如 Hold Person）：只列一次，
                # 保留数据包那份，行为与之前一致。
                continue
            if not _card_spell_available(entry, known, prepared):
                continue
            row = _spell_row(entry, slots, known, prepared)
            row["origin"] = "card"
            available.append(row)
            seen |= keys
        return {
            "class": class_id,
            "ability": _text((profile or {}).get("ability")),
            "spell_save_dc": _as_int((profile or {}).get("spellSaveDC"), 0) or None,
            "spell_attack_bonus": _as_int((profile or {}).get("spellAttackBonus"), 0) or None,
            "slots": {
                str(level): {
                    "max": _as_int(row.get("max"), 0),
                    "used": _as_int(row.get("used"), 0),
                    "remaining": max(0, _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0)),
                }
                for level, row in slots.items()
                if isinstance(row, Mapping)
            },
            "fallback": fallback,
            "spells": available,
        }

    def _is_available(
        self,
        entry: Mapping[str, Any],
        known: list[str],
        prepared: list[str],
        class_id: str,
        fallback: bool,
    ) -> bool:
        if prepared:
            return _matches(prepared, entry)
        if known:
            return _matches(known, entry)
        if fallback:
            classes = {_text(item).casefold() for item in entry.get("classes") or []}
            return not classes or not class_id or class_id.casefold() in classes
        return False

    def required_slot(self, spell: Any) -> str:
        entry = spell if isinstance(spell, Mapping) else _pack_entry("spell", spell)
        casting_time = _text((entry or {}).get("casting_time")).casefold()
        if "bonus action" in casting_time:
            return "bonus_action"
        if "reaction" in casting_time:
            return "reaction"
        return "action"

    def target_mode(self, spell: Any) -> str:
        """返回 ``self`` / ``target`` / ``none``，供非战斗施法选择目标。"""
        entry = spell if isinstance(spell, Mapping) else _pack_entry("spell", spell)
        if not isinstance(entry, Mapping):
            return "target"
        area = entry.get("area")
        if area:
            return "target"
        if entry.get("attack") or entry.get("save") or entry.get("damage"):
            return "target"
        if _text(entry.get("range")).casefold() in {"self", "自身"}:
            return "self"
        return "none"

    def save_ability(self, spell: Any) -> str:
        """返回法术豁免属性（如 ``dex``）；不需要豁免返回空串。

        核心据此决定是否把豁免拆成待决步骤，从而在策略为 ask 时暂停流程。
        """
        entry = spell if isinstance(spell, Mapping) else _pack_entry("spell", spell)
        save = (entry or {}).get("save") if isinstance(entry, Mapping) else None
        return _text(save.get("ability")) if isinstance(save, Mapping) else ""

    def casting_ability(
        self,
        caster: Mapping[str, Any],
        card: Mapping[str, Any] | None = None,
    ) -> str:
        """返回施法者的施法属性；没有显式配置时按职业与卡面推算。"""
        profile = caster.get("spellcasting") if isinstance(caster.get("spellcasting"), Mapping) else None
        ability = _text((profile or {}).get("ability")).casefold()
        if ability:
            return ability
        computed = spellcasting_profile(sheet_of(card) if isinstance(card, Mapping) else {})
        return _text((computed or {}).get("ability")).casefold()

    def counter_candidates(
        self,
        combat: Mapping[str, Any],
        caster: Mapping[str, Any],
        spell: Any,
    ) -> list[dict[str, Any]]:
        """枚举可对本次施法发动【反制法术】的 5e 战斗者（反应 > 0、已知/准备、有 ≥3 环位）。"""
        if _text(spell).lower() in {"counter-spell", "counterspell", "反制法术"}:
            return []
        rows: list[dict[str, Any]] = []
        for name, combatant in (combat.get("combatants") or {}).items():
            if not isinstance(combatant, Mapping) or combatant is caster:
                continue
            if combatant.get("dead") or combatant.get("unconscious") or combatant.get("dying"):
                continue
            budget = combatant.get("budget") if isinstance(combatant.get("budget"), Mapping) else {}
            if _as_int(budget.get("reaction"), 0) <= 0:
                continue
            known = {
                _text(item).lower()
                for key in ("spells_known", "spells_prepared", "known_spells")
                for item in (combatant.get(key) or [])
            }
            if not ({"counter-spell", "counterspell", "反制法术"} & known):
                continue
            slots = combatant.get("spell_slots") if isinstance(combatant.get("spell_slots"), Mapping) else {}
            avail_levels = [
                lv
                for lv in range(3, 10)
                if isinstance(slots.get(str(lv)), Mapping)
                and _as_int(slots[str(lv)].get("max"), 0) - _as_int(slots[str(lv)].get("used"), 0) > 0
            ]
            if not avail_levels:
                continue
            rows.append(
                {
                    "name": str(name),
                    "is_player": bool(combatant.get("is_player")),
                    "slot_level": avail_levels[0],
                    "available_slot_levels": avail_levels,
                }
            )
        return rows

    def consume_counter_slot(
        self,
        reactor: dict[str, Any] | None,
        requested_slot: int = 0,
        *,
        scheduler: Any = None,
    ) -> int:
        """扣除反制施法者的法术位（支持升环）与反应额度，返回实际消耗的环阶；无可用位或反应时返回 0。"""
        req = _as_int(requested_slot, 0)
        if reactor is None:
            return max(3, min(9, req)) if req >= 3 else 3
        if scheduler is not None and getattr(scheduler, "budget_of", None):
            b = scheduler.budget_of(reactor)
            if isinstance(b, Mapping) and _as_int(b.get("reaction"), 0) <= 0:
                return 0
        elif isinstance(reactor.get("budget"), Mapping):
            if _as_int(reactor["budget"].get("reaction"), 0) <= 0:
                return 0

        reactor_slots = reactor.setdefault("spell_slots", {})
        chosen_slot = 0
        chosen_row: dict[str, Any] | None = None
        if 3 <= req <= 9:
            cand = reactor_slots.get(str(req))
            if isinstance(cand, dict) and _as_int(cand.get("max"), 0) - _as_int(cand.get("used"), 0) > 0:
                chosen_slot = req
                chosen_row = cand
        if chosen_row is None:
            for lv in range(3, 10):
                cand = reactor_slots.get(str(lv))
                if isinstance(cand, dict) and _as_int(cand.get("max"), 0) - _as_int(cand.get("used"), 0) > 0:
                    chosen_slot = lv
                    chosen_row = cand
                    break
        if chosen_row is None or chosen_slot < 3:
            return 0
        chosen_row["used"] = _as_int(chosen_row.get("used"), 0) + 1
        if scheduler is not None and getattr(scheduler, "budget_of", None):
            if scheduler.budget_of(reactor):
                scheduler.spend_budget(reactor, "reaction", 1)
        elif isinstance(reactor.get("budget"), dict):
            reactor["budget"]["reaction"] = max(0, _as_int(reactor["budget"].get("reaction"), 0) - 1)
        return chosen_slot

    def spell_hud_meta(self, spell: Any, card: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """供 VTT 行动面板读取的只读法术元数据（AoE 形状尺寸、豁免属性、次级活动数）。"""
        entry = spell if isinstance(spell, Mapping) else _pack_entry("spell", spell)
        if entry is None and card is not None:
            entry = _card_spell_entry(card, spell)
        if not isinstance(entry, Mapping):
            return {}
        out: dict[str, Any] = {}
        area_spec = entry.get("area_spec") if isinstance(entry.get("area_spec"), Mapping) else None
        area_raw = entry.get("area") if isinstance(entry.get("area"), Mapping) else None
        if area_spec and _as_int(area_spec.get("size_ft"), 0) > 0:
            out["area"] = {
                "shape": _text(area_spec.get("shape")).lower() or "circle",
                "size_ft": _as_int(area_spec.get("size_ft"), 15),
            }
        elif area_raw:
            size_val = _as_int(
                area_raw.get("size_ft")
                or area_raw.get("radius_ft")
                or area_raw.get("length_ft")
                or area_raw.get("size"),
                0,
            )
            if size_val > 0:
                out["area"] = {
                    "shape": _text(area_raw.get("shape") or area_raw.get("type")).lower() or "circle",
                    "size_ft": size_val,
                }
        sec_area = entry.get("secondary_area") if isinstance(entry.get("secondary_area"), Mapping) else None
        if sec_area and _as_int(sec_area.get("size_ft"), 0) > 0:
            out["secondary_area"] = {
                "shape": _text(sec_area.get("shape")).lower() or "circle",
                "size_ft": _as_int(sec_area.get("size_ft"), 5),
            }
        save = entry.get("save") if isinstance(entry.get("save"), Mapping) else None
        if save and _text(save.get("ability")):
            out["save_ability"] = _text(save.get("ability")).lower()
        sec_acts = entry.get("secondary_activities")
        if isinstance(sec_acts, list) and sec_acts:
            out["secondary_activity_count"] = len(sec_acts)
            out["secondary_labels"] = [_text(a.get("name") or a.get("kind")) for a in sec_acts if isinstance(a, Mapping)]
        return out

    # -- 施法 -------------------------------------------------------------
    def cast(
        self,
        caster: dict[str, Any],
        card: Mapping[str, Any] | None = None,
        *,
        spell: Any = "",
        targets: list[dict[str, Any]] | None = None,
        secondary_targets: list[dict[str, Any]] | None = None,
        slot_level: int | None = None,
        target_cards: Mapping[str, Mapping[str, Any]] | None = None,
        rng: Callable[[int], int] | None = None,
        combat: Mapping[str, Any] | None = None,
        settings: Any = None,
        noncombat: bool = False,
        ritual: bool = False,
        save_results: Mapping[str, Any] | None = None,
        advantage: bool = False,
        disadvantage: bool = False,
    ) -> dict[str, Any]:
        entry = _pack_entry("spell", spell)
        if entry is None:
            # 世界包导入的法术不在 dnd5e-srd 里：回落到卡面的条目文档。
            # 翻译出来的条目与数据包条目同形，下面的结算路径完全一致。
            entry = _card_spell_entry(card, spell)
            if entry is None:
                return {"error": f"数据包 dnd5e-srd 中没有法术“{spell}”"}
        # 导入（FVTT 世界包）的法术把可计时 AE 与「回合末重复豁免」记在卡面条目
        # 上，数据包那份没有。合并进**只读副本**：库条目是全局共享的，不能就地改。
        imported = _imported_effect_fields(card, entry, spell)
        if imported:
            entry = {**entry, **imported}
        entry_notes = [_text(note) for note in entry.get("_notes") or [] if _text(note)]
        spell_id = _text(entry.get("id"))
        label = _spell_label(entry)
        level = max(0, _as_int(entry.get("level"), 0))
        known, prepared = _spell_lists(caster, card)
        class_entry = _class_entry(sheet_of(card) if isinstance(card, Mapping) else {})
        class_id = _text(class_entry.get("id")) if class_entry else ""
        fallback = not known and not prepared
        if entry.get("_card_document"):
            # 卡面条目文档的法术：文档在卡上，再按名字核对已知/准备列表。
            available = _card_spell_available(entry, known, prepared)
        else:
            available = self._is_available(entry, known, prepared, class_id, fallback)
        if not available:
            return {"error": f"{caster.get('name')} 没有准备或学会法术“{label}”"}
        if ritual and not entry.get("ritual"):
            return {"error": f"“{label}”不是仪式法术"}

        use_level = level if level == 0 else max(level, _as_int(slot_level, level))
        if level > 0 and use_level > 9:
            return {"error": "法术位环阶不能超过 9"}
        caster_level = max(1, _as_int(caster.get("level"), 1))
        target_list = [target for target in (targets or []) if isinstance(target, dict)]
        # 目标与射程校验必须在扣法术位、打断旧专注之前完成。
        target_errors = spell_schema.validate_targets(
            entry,
            caster,
            target_list,
            slot_level=use_level,
            caster_level=caster_level,
        )
        if target_errors:
            return {"error": "；".join(target_errors)}
        slot_state: dict[str, int] | None = None
        if level > 0 and not ritual:
            slots = caster.get("spell_slots") if isinstance(caster.get("spell_slots"), Mapping) else {}
            row = slots.get(str(use_level)) if isinstance(slots.get(str(use_level)), Mapping) else None
            if row is None:
                return {"error": f"{caster.get('name')} 没有 {use_level} 环法术位"}
            if bool(house_rule(settings, "dnd5e_spell_points", False)):
                # 法术点制：按环阶扣点，不占用法术位；上限由法术位表换算而来。
                points = _spell_points_state(caster)
                cost = SPELL_POINT_COST.get(use_level, 0)
                remaining_points = points["max"] - points["used"]
                if cost <= 0 or remaining_points < cost:
                    return {
                        "error": (
                            f"{caster.get('name')} 的法术点不足"
                            f"（剩余 {remaining_points}，需要 {cost}）"
                        )
                    }
                points["used"] += cost
                caster["spell_points"] = dict(points)
                slot_state = {
                    "level": use_level,
                    "spell_points": {
                        "max": points["max"],
                        "used": points["used"],
                        "remaining": points["max"] - points["used"],
                        "cost": cost,
                    },
                }
            else:
                remaining = _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0)
                if remaining <= 0:
                    return {"error": f"{caster.get('name')} 的 {use_level} 环法术位已用完"}
                row["used"] = _as_int(row.get("used"), 0) + 1
                slot_state = {"level": use_level, "remaining": remaining - 1}

        profile = caster.get("spellcasting") if isinstance(caster.get("spellcasting"), Mapping) else None
        if profile is None:
            profile = spellcasting_profile(sheet_of(card) if isinstance(card, Mapping) else {}) or {}
        dc = _as_int(profile.get("spellSaveDC"), 8 + proficiency_bonus(caster.get("level", 1)))
        attack_bonus = _as_int(profile.get("spellAttackBonus"), proficiency_bonus(caster.get("level", 1)))
        upcast = spell_schema.apply_upcast(
            entry, slot_level=use_level, caster_level=caster_level
        )
        notes: list[str] = list(entry_notes)
        if entry.get("concentration") and isinstance(caster.get("concentration"), Mapping):
            notes.extend(self.end_concentration(caster, combat=combat, reason="施放新的专注法术"))

        spell_info: dict[str, Any] = {
            "id": spell_id,
            "name": label,
            "level": level,
            "slot_level": use_level,
            "concentration": bool(entry.get("concentration")),
            "ritual": bool(entry.get("ritual")),
        }
        if entry.get("_card_document"):
            # 法术事实来自卡面条目文档（世界包导入），不是 dnd5e-srd。
            # 数据包法术不带这个键，输出逐字节不变。
            spell_info["origin"] = "card"
        results: dict[str, Any] = {
            "spell": spell_info,
            "descriptor": spell_schema.describe(entry),
            "upcast": upcast,
            "slot": self.required_slot(entry),
            "slot_state": slot_state,
            "ritual": bool(ritual),
            "noncombat": bool(noncombat),
            "attack": None,
            "saves": [],
            "damage": [],
            "healing": [],
            "effects": [],
            "concentration": None,
            "notes": notes,
        }
        if not target_list and spell_schema.range_spec(entry)["type"] != "self":
            results["summary"] = f"{caster.get('name')} 施放{label}，但没有指定目标。"
            return results

        save = entry.get("save") if isinstance(entry.get("save"), Mapping) else None
        attack = entry.get("attack") if isinstance(entry.get("attack"), Mapping) else None
        concentration_refs: list[dict[str, Any]] = []
        for target in target_list:
            target_name = _text(target.get("name"))
            target_card = (target_cards or {}).get(target_name)
            hit = True
            critical = False
            save_outcome = None
            save_success: bool | None = None
            if save:
                ability = _text(save.get("ability")) or "dex"
                decided = (save_results or {}).get(target_name)
                if isinstance(decided, bool):
                    decided = {"success": decided}
                if isinstance(decided, Mapping) and isinstance(decided.get("success"), bool):
                    # 策略为 ask 时，豁免已由玩家/KP 在等待步骤里决定；这里只消费结果。
                    save_success = bool(decided.get("success"))
                    hit = not save_success
                    results["saves"].append(
                        {
                            "target": target_name,
                            "ability": ability,
                            "success": save_success,
                            "auto_fail": False,
                            "total": decided.get("total"),
                            "dc": dc,
                            "summary": _text(decided.get("summary"))
                            or f"{label}豁免：{'成功' if save_success else '失败'}（已决）。",
                            "dice": [
                                int(item)
                                for item in (decided.get("dice") or [])
                                if isinstance(item, (int, float))
                            ],
                            "detail": dict(decided.get("detail") or {}),
                            "presentation": dict(decided.get("presentation") or {}),
                            "degree": _text(decided.get("degree"))
                            or ("success" if save_success else "failure"),
                            "decided": True,
                        }
                    )
                else:
                    auto, s_disadvantage = save_modifiers(target, ability)
                    s_advantage = save_advantage(target, ability)
                    save_outcome = self.checks.roll_outcome(
                        target_card if isinstance(target_card, Mapping) else card_of(target),
                        CheckRequest(
                            kind="save",
                            name=f"{ability}豁免",
                            target=dc,
                            extra={
                                "ability": ability,
                                "auto_fail": auto,
                                "advantage": s_advantage,
                                "disadvantage": s_disadvantage,
                                "label": f"{label}豁免",
                            },
                        ),
                        rng,
                    )
                    save_success = bool(save_outcome.success)
                    hit = not save_success
                    results["saves"].append(
                        {
                            "target": target_name,
                            "ability": ability,
                            "success": save_success,
                            "auto_fail": auto,
                            "total": save_outcome.total,
                            "dc": save_outcome.target,
                            "summary": save_outcome.presentation.get("summary", ""),
                            # 供骰桌直接消费的 d20 明细；核心只负责转交元数据。
                            "dice": list(save_outcome.dice),
                            "detail": dict(save_outcome.detail),
                            "presentation": dict(save_outcome.presentation),
                            "degree": save_outcome.degree,
                        }
                    )
            elif attack is not None or (
                entry.get("damage")
                and not save
                and not entry.get("projectiles")
                # 卡面条目文档里「没有攻击也没有豁免」的伤害活动（如魔法飞弹）
                # 是自动命中，不能当成一次攻击检定。数据包条目不设这个键。
                and not entry.get("automatic_damage")
            ):
                condition_mods = attack_modifiers(
                    caster,
                    target,
                    ranged=_text((attack or {}).get("type")).casefold() != "melee",
                )
                eff_adv = bool(advantage) or condition_mods["advantage"]
                eff_dis = bool(disadvantage) or condition_mods["disadvantage"]
                if eff_adv and eff_dis:
                    eff_adv = eff_dis = False
                target_ac = _as_int(target.get("armorClass") or target.get("ac"), 10) + effect_ac_bonus(target)
                natural_attack = self.checks.roll_outcome(
                    card if isinstance(card, Mapping) else card_of(caster),
                    CheckRequest(
                        kind="attack",
                        name=f"{label}攻击",
                        target=target_ac,
                        modifier=attack_bonus,
                        extra={
                            "label": f"{label}攻击",
                            "advantage": eff_adv,
                            "disadvantage": eff_dis,
                        },
                    ),
                    rng,
                )
                consume_attack_stances(caster, target)
                hit = bool(natural_attack.success)
                critical = natural_attack.degree == "critical_success"
                results["attack"] = natural_attack.to_dict()
            if not hit and not (save and save.get("half_on_success")):
                if save and save_outcome is not None and save_outcome.success:
                    notes.append(f"{target_name} 豁免成功（{save_outcome.presentation.get('summary', '')}）")
                if save and self.combat is not None:
                    from dnd5e_plugin.combat import _run_workflow_hooks

                    hook_res = _run_workflow_hooks(
                        self.combat,
                        caster,
                        target,
                        {"name": label, "damage_type": (upcast["damage"][0].get("type") if upcast.get("damage") else "force")},
                        attacker_card=card,
                        hit=not save_success,
                        rng=rng,
                        combat=combat,
                        trigger="onSaveSuccess" if save_success else "onSaveFail",
                    )
                    if hook_res and hook_res.get("notes"):
                        notes.extend(str(n) for n in hook_res["notes"] if _text(n))
                continue
            for row in upcast["damage"]:
                dice = _text(row.get("dice"))
                damage_type = _text(row.get("type")) or "force"
                terms, fixed = _parse_damage(dice)
                amount, _detail = _roll_terms(terms, fixed, rng, critical=critical)
                amount *= max(1, _as_int(upcast.get("projectiles"), 1))
                if save and save_success:
                    amount = amount // 2 if save.get("half_on_success") else 0
                if amount <= 0:
                    continue
                if self.combat is None:
                    results["damage"].append(
                        {"target": target_name, "amount": amount, "type": damage_type, "requested": amount}
                    )
                    continue
                applied = self.combat._apply_damage(
                    target,
                    amount,
                    damage_type,
                    critical=critical,
                    combat=combat,
                    rng=rng,
                )
                applied["target"] = target_name
                applied["dice"] = dice
                results["damage"].append(applied)
            healing = upcast.get("healing")
            if isinstance(healing, Mapping) and healing:
                terms, fixed = _parse_damage(healing.get("dice"))
                healed, _detail = _roll_terms(terms, fixed, rng)
                if healing.get("add_spellcasting_modifier"):
                    healed += ability_modifier(ability_score(sheet_of(card) if isinstance(card, Mapping) else {}, _text(profile.get("ability")) or "wis"))
                applied = self._apply_healing(target, max(0, healed))
                applied["target"] = target_name
                results["healing"].append(applied)
            condition = _text(entry.get("applies_condition"))
            if condition:
                effect = self._condition_effect(
                    entry,
                    condition,
                    source=f"{caster.get('name')}:{spell_id}",
                    dc=dc,
                    noncombat=noncombat,
                )
                if effect:
                    effect["id"] = f"spell:{spell_id}:{uuid4().hex[:8]}"
                    stored = add_effect(target, effect)
                    results["effects"].append({**stored, "target": target_name})
                    if entry.get("concentration"):
                        concentration_refs.append({"target": target_name, "id": stored.get("id")})
            spell_effects = entry.get("effects")
            if isinstance(spell_effects, Mapping) and spell_effects:
                if entry.get("concentration") or not _is_instantaneous(entry):
                    effect = {
                        "id": f"spell:{spell_id}:{uuid4().hex[:8]}",
                        "kind": "spell_effect",
                        "scope": "character",
                        "source": f"{caster.get('name')}:{spell_id}",
                        "duration": {"unit": "permanent"}
                        if entry.get("concentration")
                        else _duration_of(entry, noncombat=noncombat),
                        "persistence": "removable",
                        "detail": {"label": label, "effects": dict(spell_effects)},
                    }
                    stored = add_effect(target, effect)
                    results["effects"].append({**stored, "target": target_name})
                    if entry.get("concentration"):
                        concentration_refs.append({"target": target_name, "id": stored.get("id")})
            active_effects = entry.get("active_effects")
            if isinstance(active_effects, list) and active_effects:
                for effect in self._imported_effects(
                    entry,
                    active_effects,
                    label=label,
                    source=f"{caster.get('name')}:{spell_id}",
                    dc=dc,
                    noncombat=noncombat,
                ):
                    stored = add_effect(target, effect)
                    results["effects"].append({**stored, "target": target_name})
                    if entry.get("concentration"):
                        concentration_refs.append({"target": target_name, "id": stored.get("id")})
            if save and not hit and save_outcome is not None and save_outcome.success:
                notes.append(f"{target_name} 豁免成功（{save_outcome.presentation.get('summary', '')}）")
            if save and self.combat is not None:
                from dnd5e_plugin.combat import _run_workflow_hooks

                hook_res = _run_workflow_hooks(
                    self.combat,
                    caster,
                    target,
                    {"name": label, "damage_type": (upcast["damage"][0].get("type") if upcast.get("damage") else "force")},
                    attacker_card=card,
                    hit=not save_success,
                    rng=rng,
                    combat=combat,
                    trigger="onSaveSuccess" if save_success else "onSaveFail",
                )
                if hook_res and hook_res.get("notes"):
                    notes.extend(str(n) for n in hook_res["notes"] if _text(n))

        # 多活动导入法术（如 FVTT *Ice Knife*）：主活动结算后自动依次结算次级活动
        # （例如无论主攻击是否命中，冰晶爆裂仍对 secondary_targets 或原 targets 触发敏捷豁免）。
        sec_activities = entry.get("secondary_activities")
        if isinstance(sec_activities, list) and sec_activities:
            sec_target_list = [
                t
                for t in (secondary_targets if secondary_targets is not None else target_list)
                if isinstance(t, dict)
            ]
            sec_reports: list[dict[str, Any]] = []
            for sec in sec_activities:
                if not isinstance(sec, Mapping):
                    continue
                sec_label = _text(sec.get("name") or sec.get("kind")) or "次级活动"
                sec_entry_like = {
                    "level": level,
                    "damage": list(sec.get("damage") or []),
                    "healing": sec.get("healing"),
                    "upcast": sec.get("upcast") if isinstance(sec.get("upcast"), Mapping) else {"rules": []},
                }
                sec_upcast = spell_schema.apply_upcast(
                    sec_entry_like, slot_level=use_level, caster_level=caster_level
                )
                sec_save = sec.get("save") if isinstance(sec.get("save"), Mapping) else None
                sec_atk = sec.get("attack") if isinstance(sec.get("attack"), Mapping) else None
                sec_report: dict[str, Any] = {
                    "id": _text(sec.get("id")),
                    "name": sec_label,
                    "kind": _text(sec.get("kind")),
                    "saves": [],
                    "attacks": [],
                    "damage": [],
                    "healing": [],
                }
                for starget in sec_target_list:
                    st_name = _text(starget.get("name"))
                    st_card = (target_cards or {}).get(st_name)
                    sec_hit = True
                    sec_crit = False
                    sec_save_success: bool | None = None
                    if sec_save:
                        s_ability = _text(sec_save.get("ability")) or "dex"
                        auto, s_dis = save_modifiers(starget, s_ability)
                        s_adv = save_advantage(starget, s_ability)
                        s_out = self.checks.roll_outcome(
                            st_card if isinstance(st_card, Mapping) else card_of(starget),
                            CheckRequest(
                                kind="save",
                                name=f"{s_ability}豁免",
                                target=dc,
                                extra={
                                    "ability": s_ability,
                                    "auto_fail": auto,
                                    "advantage": s_adv,
                                    "disadvantage": s_dis,
                                    "label": f"{label}·{sec_label}豁免",
                                },
                            ),
                            rng,
                        )
                        sec_save_success = bool(s_out.success)
                        sec_hit = not sec_save_success
                        save_row = {
                            "target": st_name,
                            "ability": s_ability,
                            "success": sec_save_success,
                            "auto_fail": auto,
                            "total": s_out.total,
                            "dc": s_out.target,
                            "summary": s_out.presentation.get("summary", ""),
                            "dice": list(s_out.dice),
                            "detail": dict(s_out.detail),
                            "presentation": dict(s_out.presentation),
                            "degree": s_out.degree,
                            "activity": sec_label,
                        }
                        results["saves"].append(save_row)
                        sec_report["saves"].append(save_row)
                    elif sec_atk is not None:
                        c_mods = attack_modifiers(
                            caster,
                            starget,
                            ranged=_text(sec_atk.get("type")).casefold() != "melee",
                        )
                        e_adv = bool(advantage) or c_mods["advantage"]
                        e_dis = bool(disadvantage) or c_mods["disadvantage"]
                        if e_adv and e_dis:
                            e_adv = e_dis = False
                        st_ac = _as_int(starget.get("armorClass") or starget.get("ac"), 10) + effect_ac_bonus(starget)
                        s_atk_out = self.checks.roll_outcome(
                            card if isinstance(card, Mapping) else card_of(caster),
                            CheckRequest(
                                kind="attack",
                                name=f"{label}·{sec_label}攻击",
                                target=st_ac,
                                modifier=attack_bonus,
                                extra={
                                    "label": f"{label}·{sec_label}攻击",
                                    "advantage": e_adv,
                                    "disadvantage": e_dis,
                                },
                            ),
                            rng,
                        )
                        sec_hit = bool(s_atk_out.success)
                        sec_crit = s_atk_out.degree == "critical_success"
                        atk_row = {**s_atk_out.to_dict(), "target": st_name, "activity": sec_label}
                        sec_report["attacks"].append(atk_row)
                    if not sec_hit and not (sec_save and sec_save.get("half_on_success")):
                        if sec_save and sec_save_success:
                            notes.append(f"{st_name} 通过了{label}·{sec_label}豁免。")
                        continue
                    for row in sec_upcast.get("damage") or []:
                        dice = _text(row.get("dice"))
                        damage_type = _text(row.get("type")) or "force"
                        terms, fixed = _parse_damage(dice)
                        amount, _detail = _roll_terms(terms, fixed, rng, critical=sec_crit)
                        if sec_save and sec_save_success:
                            amount = amount // 2 if sec_save.get("half_on_success") else 0
                        if amount <= 0:
                            continue
                        if self.combat is None:
                            dmg_row = {
                                "target": st_name,
                                "amount": amount,
                                "type": damage_type,
                                "requested": amount,
                                "dice": dice,
                                "activity": sec_label,
                            }
                        else:
                            dmg_row = self.combat._apply_damage(
                                starget,
                                amount,
                                damage_type,
                                critical=sec_crit,
                                combat=combat,
                                rng=rng,
                            )
                            dmg_row["target"] = st_name
                            dmg_row["dice"] = dice
                            dmg_row["activity"] = sec_label
                        results["damage"].append(dmg_row)
                        sec_report["damage"].append(dmg_row)
                    sec_heal = sec_upcast.get("healing")
                    if isinstance(sec_heal, Mapping) and sec_heal:
                        terms, fixed = _parse_damage(sec_heal.get("dice"))
                        healed, _detail = _roll_terms(terms, fixed, rng)
                        if sec_heal.get("add_spellcasting_modifier"):
                            healed += ability_modifier(
                                ability_score(
                                    sheet_of(card) if isinstance(card, Mapping) else {},
                                    _text(profile.get("ability")) or "wis",
                                )
                            )
                        h_row = self._apply_healing(starget, max(0, healed))
                        h_row["target"] = st_name
                        h_row["activity"] = sec_label
                        results["healing"].append(h_row)
                        sec_report["healing"].append(h_row)
                sec_reports.append(sec_report)
            if sec_reports:
                results["secondary_activities"] = sec_reports

        if entry.get("concentration"):
            record = {
                "spell": spell_id,
                "name": label,
                "level": use_level,
                "round": _as_int((combat or {}).get("round"), 0),
                "dc": dc,
                "effects": concentration_refs,
            }
            caster["concentration"] = record
            results["concentration"] = record
            notes.append(f"{caster.get('name')} 开始专注{label}。")
        if ritual and noncombat:
            notes.append("仪式施法额外耗时 10 分钟；需要计时时用 scene.advance 推进时间。")
        results["summary"] = self._summary(caster, label, use_level, results)
        from dnd5e_plugin.combat_actions import build_narrative_cues

        dmg_rows = [r for r in (results.get("damage") or []) if isinstance(r, Mapping)]
        heal_rows = [r for r in (results.get("healing") or []) if isinstance(r, Mapping)]
        total_dmg = sum(_as_int(r.get("effective", r.get("amount")), 0) for r in dmg_rows)
        total_heal = sum(_as_int(r.get("healed", r.get("amount")), 0) for r in heal_rows)
        first_dmg = dmg_rows[0] if dmg_rows else {}
        first_target = target_list[0] if target_list else {}
        atk_dict = results.get("attack") if isinstance(results.get("attack"), Mapping) else None
        results["cues"] = build_narrative_cues(
            kind="heal" if total_heal > 0 and total_dmg <= 0 else ("spell_attack" if atk_dict else "spell"),
            hit=bool(atk_dict.get("success")) if atk_dict else (total_dmg > 0 or bool(results.get("effects"))),
            critical=bool(atk_dict and atk_dict.get("degree") == "critical_success"),
            fumble=bool(atk_dict and atk_dict.get("degree") == "critical_failure"),
            damage=total_dmg,
            damage_type=_text(first_dmg.get("damage_type") or first_dmg.get("type")),
            healing=total_heal,
            target_hp_before=first_dmg.get("hp_before"),
            target_hp_after=first_dmg.get("hp_after"),
            target_max_hp=_as_int(first_target.get("max_hp"), 0) or None,
            target_dead=any(bool(r.get("dead")) for r in dmg_rows),
            target_dying=any(bool(r.get("dying")) for r in dmg_rows),
            resistance=any(bool(r.get("resistance")) for r in dmg_rows),
            vulnerability=any(bool(r.get("vulnerability")) for r in dmg_rows),
            immunity=any(bool(r.get("immunity")) for r in dmg_rows),
            extra_tags=["spell", f"spell_lv_{use_level}"] + (["concentration"] if entry.get("concentration") else []),
        )
        return results

    # -- 持续区域 ---------------------------------------------------------
    def trigger_area(
        self,
        area: Mapping[str, Any],
        target: dict[str, Any],
        target_card: Mapping[str, Any] | None = None,
        *,
        rng: Callable[[int], int] | None = None,
        combat: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """结算一次持续区域触发：豁免 → 伤害/减半 → 施加效果。

        “每目标每回合一次”的去重由核心区域实体负责，这里只做单次结算。
        """
        name = _text(target.get("name"))
        results: dict[str, Any] = {"target": name, "save": None, "damage": [], "effects": []}
        save = area.get("save") if isinstance(area.get("save"), Mapping) else None
        success = False
        if save:
            ability = _text(save.get("ability")) or "dex"
            auto, disadvantage = save_modifiers(target, ability)
            dc = max(1, _as_int(save.get("dc"), _as_int(area.get("dc"), 10)))
            outcome = self.checks.roll_outcome(
                target_card if isinstance(target_card, Mapping) else card_of(target),
                CheckRequest(
                    kind="save",
                    name=f"{ability}豁免",
                    target=dc,
                    extra={
                        "ability": ability,
                        "auto_fail": auto,
                        "disadvantage": disadvantage,
                        "label": f"{_text(area.get('name')) or '区域'}豁免",
                    },
                ),
                rng,
            )
            success = bool(outcome.success)
            results["save"] = {
                "ability": ability,
                "success": success,
                "total": outcome.total,
                "dc": outcome.target,
                "summary": outcome.presentation.get("summary", ""),
                "dice": list(outcome.dice),
                "detail": dict(outcome.detail),
                "presentation": dict(outcome.presentation),
                "degree": outcome.degree,
            }
        if success and not (save and save.get("half_on_success")):
            return results
        for row in area.get("damage") or []:
            if not isinstance(row, Mapping):
                continue
            dice = _text(row.get("dice"))
            damage_type = _text(row.get("type")) or "force"
            terms, fixed = _parse_damage(dice)
            amount, _detail = _roll_terms(terms, fixed, rng)
            if success:
                amount //= 2
            if amount <= 0:
                continue
            if self.combat is None:
                results["damage"].append(
                    {"target": name, "amount": amount, "type": damage_type, "requested": amount}
                )
                continue
            applied = self.combat._apply_damage(
                target, amount, damage_type, combat=combat, rng=rng
            )
            applied["target"] = name
            applied["dice"] = dice
            results["damage"].append(applied)
        effects = area.get("effects")
        if isinstance(effects, Mapping) and effects:
            effect = {
                "id": f"area:{_text(area.get('id'))}:{uuid4().hex[:8]}",
                "kind": "spell_effect",
                "scope": "character",
                "source": _text(area.get("source")) or _text(area.get("name")),
                "duration": {"unit": "round", "remaining": 1},
                "persistence": "removable",
                "detail": {"label": _text(area.get("name")), "effects": dict(effects)},
            }
            stored = add_effect(target, effect)
            results["effects"].append({**stored, "target": name})
        return results

    # -- 专注 -------------------------------------------------------------
    def end_concentration(
        self,
        caster: dict[str, Any],
        *,
        combat: Mapping[str, Any] | None = None,
        reason: str = "",
    ) -> list[str]:
        record = caster.get("concentration")
        if not isinstance(record, Mapping):
            caster.pop("concentration", None)
            return []
        combatants = combat.get("combatants") if isinstance(combat, Mapping) else None
        combatants = combatants if isinstance(combatants, Mapping) else {}
        for ref in record.get("effects") or []:
            if not isinstance(ref, Mapping):
                continue
            target = combatants.get(_text(ref.get("target")))
            if isinstance(target, dict):
                remove_effect(target, effect_id=_text(ref.get("id")))
        caster.pop("concentration", None)
        suffix = f"（{reason}）" if reason else ""
        return [f"{caster.get('name')} 的专注结束{suffix}：{record.get('name') or record.get('spell')}。"]

    def concentration_check(
        self,
        combatant: dict[str, Any],
        damage: int,
        *,
        combat: Mapping[str, Any] | None = None,
        rng: Callable[[int], int] | None = None,
    ) -> list[str]:
        """受伤后的专注检定：DC = max(10, 伤害 // 2)，走 E0 豁免壳。"""
        record = combatant.get("concentration")
        if not isinstance(record, Mapping):
            return []
        if combatant.get("dead") or combatant.get("unconscious"):
            return self.end_concentration(combatant, combat=combat, reason="失去意识")
        if damage <= 0:
            return []
        dc = max(10, int(damage) // 2)
        outcome = self.checks.roll_outcome(
            card_of(combatant),
            CheckRequest(
                kind="save",
                name="体质豁免",
                target=dc,
                extra={"ability": "con", "label": "专注检定"},
            ),
            rng,
        )
        summary = str(outcome.presentation.get("summary") or "")
        if outcome.success:
            return [f"{combatant.get('name')} 专注检定成功（{summary}）"]
        notes = self.end_concentration(combatant, combat=combat, reason="专注检定失败")
        return [f"{combatant.get('name')} 专注被打断（{summary}）", *notes]

    # -- 内部工具 ---------------------------------------------------------
    def _imported_effects(
        self,
        entry: Mapping[str, Any],
        active_effects: list[Any],
        *,
        label: str,
        source: str,
        dc: int,
        noncombat: bool = False,
    ) -> list[dict[str, Any]]:
        """导入的条目级 AE → 核心效果实例（只计时，不派生数值）。

        ``detail.timing_only`` 是这个形状的关键：数值修正由
        ``effect_changes`` 从 AE 的 ``changes`` 算（导入时已随卡面挂好），
        这里再算一遍就是**双算**；这份实例只负责「时长、回合末豁免、到期移除」。

        唯一的例外是光源：``detail.light``（导入器从 ``ATL.light.*`` 抽出）不是
        数值修正，地图棋子读它，见 ``map_link.sync_effect_light``。

        时长优先级：AE 自己的 ``duration`` > 法术自身的持续时间。两者都没有
        （瞬发法术）就不挂——挂上去只会留下永远不走的垃圾效果。
        """
        repeat = entry.get("repeat_save") if isinstance(entry.get("repeat_save"), Mapping) else None
        spell_duration = None
        rows: list[dict[str, Any]] = []
        for raw in active_effects:
            if not isinstance(raw, Mapping):
                continue
            declaration = raw.get("duration") if isinstance(raw.get("duration"), Mapping) else {}
            if not declaration:
                if spell_duration is None:
                    spell_duration = (
                        {}
                        if _is_instantaneous(entry)
                        else _duration_of(entry, noncombat=noncombat)
                    )
                if not spell_duration:
                    continue
            detail: dict[str, Any] = {
                "label": _text(raw.get("name")) or label,
                # 关键：只计时，不参与数值派生（数值已由 effect_changes 负责）。
                "timing_only": True,
                "changes": [
                    dict(change) for change in raw.get("changes") or [] if isinstance(change, Mapping)
                ],
                "repeat_save": dict(repeat) if repeat is not None else None,
            }
            raw_duration = raw.get("duration_raw")
            if isinstance(raw_duration, Mapping) and raw_duration:
                detail["duration_raw"] = dict(raw_duration)
            # 刀 3：AE 声明的 Token 光源（导入器从 ``ATL.light.*`` 抽出来的）。
            # 挂载后由 ``map_link.sync_effect_light`` 写到目标的地图棋子上，
            # 效果被移除/到期时同一条通路把它清掉。
            light = raw.get("light")
            if isinstance(light, Mapping) and light:
                detail["light"] = dict(light)
            if repeat is not None:
                # DC 不写死：重复豁免按施法者 DC 结算。
                detail["save_ends"] = {
                    "ability": _text(repeat.get("ability")) or "con",
                    "dc": dc,
                    "timing": _text(repeat.get("timing")) or "turn_end",
                }
            rows.append(
                {
                    "id": f"fvtt:{_text(entry.get('id'))}:{uuid4().hex[:8]}",
                    "kind": "fvtt_effect",
                    "scope": "character",
                    "source": source,
                    "duration": dict(declaration) or dict(spell_duration or {}),
                    "persistence": "removable",
                    "modifiers": [],
                    "detail": detail,
                }
            )
        return rows

    def _condition_effect(
        self,
        entry: Mapping[str, Any],
        condition: str,
        *,
        source: str,
        dc: int,
        noncombat: bool = False,
    ) -> dict[str, Any] | None:
        duration = {"unit": "permanent"}
        save_ends = None
        if not entry.get("concentration"):
            duration = _duration_of(entry, noncombat=noncombat)
        save = entry.get("save") if isinstance(entry.get("save"), Mapping) else None
        repeat = entry.get("repeat_save") if isinstance(entry.get("repeat_save"), Mapping) else None
        # 专注法术靠专注记录收尾；导入的「回合末重复豁免」法术（Ray of
        # Enfeeblement / Blindness-Deafness 这类非专注）靠每次回合末再豁免一次。
        if save and (entry.get("concentration") or repeat):
            save_ends = {
                "ability": _text((repeat or {}).get("ability"))
                or _text(save.get("ability"))
                or "wis",
                "dc": dc,
                "timing": _text((repeat or {}).get("timing")) or "turn_end",
            }
        return build_condition(condition, source=source, duration=duration, dc=dc, save_ends=save_ends)

    @staticmethod
    def _apply_healing(target: dict[str, Any], amount: int) -> dict[str, Any]:
        before = max(0, _as_int(target.get("hp"), 0))
        max_hp = max(1, _as_int(target.get("max_hp"), 1))
        after = min(max_hp, before + max(0, amount))
        target["hp"] = after
        if after > 0:
            if target.get("dying"):
                target["dying"] = False
                target["stable"] = True
            if _text(target.get("status")).casefold() in {"dying", "unconscious", "stable"}:
                target["status"] = "active"
        return {"hp_before": before, "hp_after": after, "healed": after - before}

    def _summary(
        self,
        caster: Mapping[str, Any],
        label: str,
        slot_level: int,
        results: Mapping[str, Any],
    ) -> str:
        parts = [f"{caster.get('name')} 施放{label}"]
        if results.get("ritual"):
            parts.append("（仪式，不消耗法术位）")
        else:
            parts.append(f"（{slot_level} 环）")
        if results.get("damage"):
            for item in results["damage"]:
                parts.append(
                    f"{item.get('target')} 受到 {item.get('effective', item.get('amount', 0))} 点"
                    f"{item.get('damage_type') or item.get('type') or ''}伤害"
                    f"（HP {item.get('hp_before')}→{item.get('hp_after')}）"
                )
        if results.get("healing"):
            for item in results["healing"]:
                parts.append(f"{item.get('target')} 恢复 {item.get('healed', 0)} HP")
        if results.get("effects"):
            for item in results["effects"]:
                detail = item.get("detail") if isinstance(item.get("detail"), Mapping) else {}
                parts.append(f"{item.get('target')} 获得{detail.get('label') or '效果'}")
        if results.get("concentration"):
            parts.append("专注中")
        return "；".join(parts) + "。"


def _duration_of(entry: Mapping[str, Any], *, noncombat: bool = False) -> dict[str, Any]:
    return spell_schema.effect_duration(
        spell_schema.duration_spec(entry), noncombat=noncombat
    )


def _is_instantaneous(entry: Mapping[str, Any]) -> bool:
    return spell_schema.duration_spec(entry)["unit"] == "instant"


__all__ = [
    "Dnd5eSpells",
    "persist_spellcasting",
    "prepare_spellcasting",
    "spell_slots_from_sheet",
    "spellcasting_profile",
]
