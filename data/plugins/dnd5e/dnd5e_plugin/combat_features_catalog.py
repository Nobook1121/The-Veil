"""5e 职业、专长与反应触发目录推导（从 combat_actions.py 拆分）."""

from __future__ import annotations

import math
import re
from typing import Any, Mapping

from dnd5e_plugin.effects import flags_of
from dnd5e_plugin.rules import ability_modifier, proficiency_bonus, sheet_of

from .combat_catalog import (
    ELEMENTAL_DAMAGE_TYPES,
    _ABILITY_FULL_TO_KEY,
    _CLASS_ALIASES,
    _MULTIATTACK_WORD_TO_INT,
    _RIDER_SAVE_RE,
    _as_int,
    _text,
    damage_type_zh,
)

# ---------------------------------------------------------------------------
# 职业 / 特性派生与资源
# ---------------------------------------------------------------------------
def class_id_of(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> str:
    candidates: list[str] = []
    for source in (combatant, card or {}, sheet_of(card) if isinstance(card, Mapping) else {}):
        if not isinstance(source, Mapping):
            continue
        for key in ("class_id", "classId", "class", "className", "archetype"):
            raw = source.get(key)
            if isinstance(raw, Mapping):
                candidates.append(_text(raw.get("id") or raw.get("name")))
            elif isinstance(raw, str) and raw.strip():
                candidates.append(raw.strip())
    for raw in candidates:
        low = raw.casefold()
        if low in _CLASS_ALIASES:
            return _CLASS_ALIASES[low]
        for alias, cid in _CLASS_ALIASES.items():
            if alias in low:
                return cid
    return ""


def level_of(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> int:
    sheet = sheet_of(card) if isinstance(card, Mapping) else {}
    for raw in (combatant.get("level"), sheet.get("level"), (card or {}).get("level")):
        if raw not in (None, ""):
            return max(1, min(20, _as_int(raw, 1)))
    return 1


def _feature_names(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> set[str]:
    names: set[str] = set()
    sources = [combatant]
    if isinstance(card, Mapping):
        sources.append(card)
        sources.append(sheet_of(card))
    for source in sources:
        for key in ("features", "traits", "class_features"):
            raw = source.get(key)
            for item in raw if isinstance(raw, list) else []:
                if isinstance(item, str) and item.strip():
                    names.add(item.strip().casefold())
                elif isinstance(item, Mapping):
                    for field in ("id", "name", "title"):
                        text = _text(item.get(field))
                        if text:
                            names.add(text.casefold())
    return names


def parse_monster_multiattack(monster: Mapping[str, Any]) -> int:
    """从怪物 actions 解析 Multiattack 次数（缺省 1）。"""
    for action in monster.get("actions") or []:
        if not isinstance(action, Mapping):
            continue
        name = _text(action.get("name")).casefold()
        if name not in {"multiattack", "多重攻击"}:
            continue
        explicit = _as_int(action.get("count"), 0)
        if explicit >= 2:
            return min(6, explicit)
        text = _text(action.get("text") or action.get("description")).casefold()
        m_num = re.search(r"makes?\s+(\d+)\s+.*attacks?", text)
        if m_num:
            return max(2, min(6, int(m_num.group(1))))
        for word, count in _MULTIATTACK_WORD_TO_INT.items():
            if re.search(rf"\b{word}\b", text) or (not word.isascii() and word in text):
                return count
        return 2
    return 1


def parse_rider_save(action: Mapping[str, Any]) -> dict[str, Any] | None:
    """从怪物攻击文本或结构化字段提取命中附带豁免（如狼啃咬 DC 11 力量豁免否则倒地）。"""
    raw = action.get("rider_save") or action.get("save")
    if isinstance(raw, Mapping) and _as_int(raw.get("dc"), 0) > 0:
        ability = _text(raw.get("ability")).casefold()
        ability = _ABILITY_FULL_TO_KEY.get(ability, ability) or "str"
        return {
            "dc": _as_int(raw.get("dc"), 10),
            "ability": ability,
            "condition": _text(raw.get("condition")).casefold(),
            "damage_dice": _text(raw.get("damage_dice")),
            "damage_type": _text(raw.get("damage_type")),
            "half_on_success": bool(raw.get("half_on_success")),
        }
    text = _text(action.get("text") or action.get("description"))
    if not text:
        return None
    match = _RIDER_SAVE_RE.search(text)
    if not match:
        return None
    dc = int(match.group(1))
    ability = _ABILITY_FULL_TO_KEY.get(match.group(2).casefold(), "str")
    condition = match.group(3).casefold()
    return {"dc": dc, "ability": ability, "condition": condition}


def extra_attacks_count(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> int:
    """一次攻击动作（Attack Action）内可打出的武器攻击次数。"""
    explicit = _as_int(combatant.get("extra_attacks"), 0)
    if explicit >= 1:
        return min(6, explicit)
    if not combatant.get("is_player"):
        multi = _as_int(combatant.get("multiattack"), 1)
        return max(1, min(6, multi))
    cid = class_id_of(combatant, card)
    lvl = level_of(combatant, card)
    if cid == "fighter":
        if lvl >= 20:
            return 4
        if lvl >= 11:
            return 3
        if lvl >= 5:
            return 2
    if cid in {"barbarian", "paladin", "ranger", "monk"} and lvl >= 5:
        return 2
    feats = _feature_names(combatant, card)
    if any(k in feats for k in ("extra attack", "extra-attack", "额外攻击")):
        return 2
    return 1


def has_cunning_action(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> bool:
    """是否拥有游荡者「灵巧动作」或地精「灵巧逃脱」（附赠动作撤离/躲藏/疾走）。"""
    if combatant.get("is_player"):
        cid = class_id_of(combatant, card)
        lvl = level_of(combatant, card)
        if cid == "rogue" and lvl >= 2:
            return True
    feats = _feature_names(combatant, card)
    return any(
        key in feats
        for key in (
            "cunning action",
            "cunning-action",
            "灵巧动作",
            "nimble escape",
            "nimble-escape",
            "灵巧逃脱",
        )
    )


def sneak_attack_dice(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> str:
    """游荡者偷袭骰式（非游荡者返回空串）。"""
    cid = class_id_of(combatant, card)
    feats = _feature_names(combatant, card)
    if cid != "rogue" and not any(k in feats for k in ("sneak attack", "sneak-attack", "偷袭")):
        return ""
    lvl = level_of(combatant, card)
    count = max(1, math.ceil(lvl / 2.0))
    return f"{count}d6"


def rage_damage_bonus(level: int) -> int:
    lvl = max(1, int(level))
    if lvl >= 16:
        return 4
    if lvl >= 9:
        return 3
    return 2


def rage_uses_max(level: int) -> int:
    lvl = max(1, int(level))
    if lvl >= 20:
        return 99
    if lvl >= 17:
        return 6
    if lvl >= 12:
        return 5
    if lvl >= 6:
        return 4
    if lvl >= 3:
        return 3
    return 2


def bardic_die(level: int) -> str:
    lvl = max(1, int(level))
    if lvl >= 15:
        return "1d12"
    if lvl >= 10:
        return "1d10"
    if lvl >= 5:
        return "1d8"
    return "1d6"


def class_feature_specs(
    combatant: Mapping[str, Any],
    card: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """根据职业与等级派生可用战斗特性定义（纯函数）。"""
    if not combatant.get("is_player"):
        return []
    cid = class_id_of(combatant, card)
    lvl = level_of(combatant, card)
    abilities = combatant.get("abilities") if isinstance(combatant.get("abilities"), Mapping) else {}
    cha_mod = ability_modifier(_as_int(abilities.get("cha"), 10))
    specs: list[dict[str, Any]] = []
    if cid == "fighter":
        specs.append(
            {
                "id": "second_wind",
                "name": "回气",
                "en": "Second Wind",
                "slot": "bonus_action",
                "max_uses": 1,
                "recovery": "short",
                "requires_target": False,
                "description": f"以附赠动作恢复 1d10 + {lvl} HP（每次短休/长休 1 次）。",
            }
        )
        if lvl >= 2:
            specs.append(
                {
                    "id": "action_surge",
                    "name": "动作如潮",
                    "en": "Action Surge",
                    "slot": "free",
                    "max_uses": 2 if lvl >= 17 else 1,
                    "recovery": "short",
                    "requires_target": False,
                    "description": "不耗动作，本回合立即额外获得 1 个「动作」额度（短休恢复）。",
                }
            )
    elif cid == "barbarian":
        specs.append(
            {
                "id": "rage",
                "name": "狂暴",
                "en": "Rage",
                "slot": "bonus_action",
                "max_uses": rage_uses_max(lvl),
                "recovery": "long",
                "requires_target": False,
                "description": f"附赠动作进入狂暴：钝/穿/砍伤害抗性、力量近战伤害 +{rage_damage_bonus(lvl)}、力量检定与豁免优势。",
            }
        )
        if lvl >= 2:
            specs.append(
                {
                    "id": "reckless_attack",
                    "name": "鲁莽攻击",
                    "en": "Reckless Attack",
                    "slot": "free",
                    "max_uses": 0,
                    "recovery": "turn",
                    "requires_target": False,
                    "description": "本回合力量近战攻击获得优势，但直到你下回合开始敌人对你的攻击也获得优势。",
                }
            )
    elif cid == "paladin":
        specs.append(
            {
                "id": "lay_on_hands",
                "name": "圣疗",
                "en": "Lay on Hands",
                "slot": "action",
                "max_uses": lvl * 5,
                "recovery": "long",
                "pool": True,
                "requires_target": True,
                "target_hint": "选择自己或触及内的盟友",
                "description": f"触碰恢复生命值（总池 {lvl * 5} HP，长休回满；默认每次治疗 5 HP 或自选）。",
            }
        )
    elif cid == "monk" and lvl >= 2:
        specs.extend(
            [
                {
                    "id": "flurry_of_blows",
                    "name": "疾风连击",
                    "en": "Flurry of Blows",
                    "slot": "bonus_action",
                    "resource_key": "ki",
                    "cost": 1,
                    "max_uses": lvl,
                    "recovery": "short",
                    "requires_target": False,
                    "description": "消耗 1 点气与附赠动作，获得 2 次额外徒手打击机会（短休恢复）。",
                },
                {
                    "id": "patient_defense",
                    "name": "坚忍防御",
                    "en": "Patient Defense",
                    "slot": "bonus_action",
                    "resource_key": "ki",
                    "cost": 1,
                    "max_uses": lvl,
                    "recovery": "short",
                    "requires_target": False,
                    "description": "消耗 1 点气，以附赠动作执行「回避」（短休恢复）。",
                },
                {
                    "id": "step_of_the_wind",
                    "name": "疾行如风",
                    "en": "Step of the Wind",
                    "slot": "bonus_action",
                    "resource_key": "ki",
                    "cost": 1,
                    "max_uses": lvl,
                    "recovery": "short",
                    "requires_target": False,
                    "description": "消耗 1 点气，以附赠动作同时「撤离」并「疾走」（短休恢复）。",
                },
            ]
        )
    elif cid == "cleric" and lvl >= 2:
        cd_max = 3 if lvl >= 18 else (2 if lvl >= 6 else 1)
        specs.append(
            {
                "id": "channel_divinity",
                "name": "引导神力：守护生命",
                "en": "Channel Divinity",
                "slot": "action",
                "max_uses": cd_max,
                "recovery": "short",
                "requires_target": True,
                "target_hint": "选择盟友（最多恢复至半血）",
                "description": f"消耗 1 次引导神力，治疗目标最多 {lvl * 5} HP（不超过其生命上限的一半，短休恢复）。",
            }
        )
    elif cid == "bard":
        specs.append(
            {
                "id": "bardic_inspiration",
                "name": "诗人激励",
                "en": "Bardic Inspiration",
                "slot": "bonus_action",
                "max_uses": max(1, cha_mod),
                "recovery": "short" if lvl >= 5 else "long",
                "requires_target": True,
                "target_hint": "选择一名盟友",
                "description": f"以附赠动作赐予盟友一颗 {bardic_die(lvl)} 激励骰（可用于攻击/检定/豁免）。",
            }
        )
    return specs


def ensure_feature_uses(
    combatant: dict[str, Any],
    card: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """初始化并补全 ``combatant['feature_uses']``，已记录的消耗保持不动。"""
    sheet = sheet_of(card) if isinstance(card, Mapping) else {}
    saved = sheet.get("feature_uses") if isinstance(sheet.get("feature_uses"), Mapping) else {}
    uses = combatant.get("feature_uses")
    if not isinstance(uses, dict):
        uses = {}
        combatant["feature_uses"] = uses
    for spec in class_feature_specs(combatant, card):
        max_val = _as_int(spec.get("max_uses"), 0)
        if max_val <= 0:
            continue
        rkey = str(spec.get("resource_key") or spec["id"])
        if rkey in uses and isinstance(uses[rkey], dict):
            uses[rkey]["max"] = max_val
            uses[rkey]["recovery"] = spec.get("recovery") or "long"
            continue
        prior = saved.get(rkey) if isinstance(saved.get(rkey), Mapping) else None
        used = _as_int(prior.get("used"), 0) if prior else 0
        uses[rkey] = {
            "max": max_val,
            "used": max(0, min(max_val, used)),
            "recovery": spec.get("recovery") or "long",
            "label": "气（Ki）" if rkey == "ki" else spec["name"],
        }
    return uses


def restore_feature_uses(
    holder: dict[str, Any],
    sheet: Mapping[str, Any] | None,
    *,
    kind: str = "short",
) -> list[str]:
    """短休/长休恢复职业特性次数；短休也恢复 ``pact`` 契约法术位。"""
    restored: list[str] = []
    buckets: list[dict[str, Any]] = []
    if isinstance(holder.get("feature_uses"), dict):
        buckets.append(holder["feature_uses"])
    if isinstance(sheet, dict):
        inner = sheet.get("sheet") if isinstance(sheet.get("sheet"), dict) else sheet
        if isinstance(inner.get("feature_uses"), dict) and inner["feature_uses"] is not holder.get("feature_uses"):
            buckets.append(inner["feature_uses"])
    allowed = {"short", "turn"} if kind == "short" else {"short", "long", "turn"}
    for bucket in buckets:
        for key, row in bucket.items():
            if not isinstance(row, dict):
                continue
            recovery = _text(row.get("recovery")).lower() or "long"
            if recovery in allowed and _as_int(row.get("used"), 0) > 0:
                row["used"] = 0
                label = _text(row.get("label")) or key
                if label not in restored:
                    restored.append(label)
    if kind == "short":
        slots = holder.get("spell_slots")
        if isinstance(slots, dict):
            pact = slots.get("pact")
            if isinstance(pact, dict) and _as_int(pact.get("used"), 0) > 0:
                pact["used"] = 0
                restored.append("契约法术位")
            for lv, row in slots.items():
                if isinstance(row, dict) and row.get("recovery") == "short" and _as_int(row.get("used"), 0) > 0:
                    row["used"] = 0
                    restored.append(f"{lv} 环短休法术位")
    return restored


def _available_slot_level(combatant: Mapping[str, Any], minimum: int = 1) -> int:
    slots = combatant.get("spell_slots")
    if not isinstance(slots, Mapping):
        return 0
    for level in range(max(1, int(minimum or 1)), 10):
        row = slots.get(str(level))
        if isinstance(row, Mapping) and _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0) > 0:
            return level
    return 0


def _known_spells_lower(combatant: Mapping[str, Any]) -> set[str]:
    return {
        _text(item).casefold()
        for key in ("spells_known", "spells_prepared", "known_spells")
        for item in (combatant.get(key) or [])
        if _text(item)
    }


def reaction_candidates_for_attack(
    target: Mapping[str, Any] | None,
    attacker: Mapping[str, Any] | None,
    attack: Mapping[str, Any] | None,
    plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """攻击命中后、伤害结算前，目标可用的全部 5e 反应选项。

    支持：
    - ``shield``（护盾术）：非暴击命中、有 ≥1 环法术位 → AC +5（持续至下回合开始）
    - ``uncanny_dodge``（直觉闪避）：游荡者 Lv5+ → 本次攻击伤害减半
    - ``absorb_elements``（吸收元素）：元素伤害、有 ≥1 环法术位 → 对该元素获抗性并附带 +1d6 充能
    - ``parry``（招架）：怪物/特性含 Parry、近战攻击、非暴击 → AC +熟练加值
    """
    if not isinstance(target, Mapping) or not isinstance(plan, Mapping):
        return []
    if not plan.get("success"):
        return []
    if target.get("dead") or target.get("unconscious") or target.get("dying"):
        return []
    t_flags = flags_of(target)
    if t_flags.get("incapacitated") or t_flags.get("can_take_reactions") is False:
        return []
    budget = target.get("budget") if isinstance(target.get("budget"), Mapping) else {}
    if _as_int(budget.get("reaction"), 0) <= 0:
        return []
    known = _known_spells_lower(target)
    is_crit = bool(plan.get("critical"))
    slot1 = _available_slot_level(target, 1)
    options: list[dict[str, Any]] = []
    if not is_crit and slot1 > 0 and ({"shield", "护盾术"} & known):
        options.append(
            {
                "id": "shield",
                "label": "护盾术 (+5 AC)",
                "description": f"消耗 {slot1} 环法术位与反应，AC +5 直至你下回合开始（可能使本次攻击落空）。",
                "slot_level": slot1,
                "ac_bonus": 5,
            }
        )
    dtype = _text((attack or {}).get("damage_type")).casefold()
    if slot1 > 0 and dtype in ELEMENTAL_DAMAGE_TYPES and (
        {"absorb-elements", "absorb_elements", "absorb elements", "吸收元素"} & known
    ):
        options.append(
            {
                "id": "absorb_elements",
                "label": f"吸收元素（{damage_type_zh(dtype)}抗性）",
                "description": f"消耗 {slot1} 环法术位与反应，对本次{damage_type_zh(dtype)}伤害获得抗性，下次近战命中额外 +{slot1}d6。",
                "slot_level": slot1,
                "damage_type": dtype,
            }
        )
    cid = class_id_of(target)
    lvl = level_of(target)
    feats = _feature_names(target)
    if (cid == "rogue" and lvl >= 5) or ({"uncanny dodge", "uncanny-dodge", "直觉闪避"} & feats):
        options.append(
            {
                "id": "uncanny_dodge",
                "label": "直觉闪避（伤害减半）",
                "description": "消耗反应，将本次命中的攻击伤害减半。",
                "slot_level": 0,
                "damage_multiplier": 0.5,
            }
        )
    attack_kind = _text((attack or {}).get("kind")).casefold() or "melee"
    raw_reactions = [
        _text(item.get("name") if isinstance(item, Mapping) else item).casefold()
        for item in (target.get("reactions") or [])
    ]
    if not is_crit and attack_kind == "melee" and (
        any("parry" in r or "招架" in r for r in raw_reactions)
        or bool({"parry", "招架"} & feats)
    ):
        pb = _as_int(target.get("proficiency_bonus"), proficiency_bonus(lvl))
        options.append(
            {
                "id": "parry",
                "label": f"招架 (+{pb} AC)",
                "description": f"消耗反应，对本次近战攻击获得 +{pb} AC。",
                "slot_level": 0,
                "ac_bonus": pb,
            }
        )
    return options
