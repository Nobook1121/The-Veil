"""D&D 5e FVTT 风格战术动作、职业战斗特性、反应候选、行动面板与沉浸叙事提示。

核心职责：
1. 标准 5e SRD 战术动作（回避 / 疾走 / 撤离 / 协助 / 躲藏 / 擒抱 / 挣脱 / 推撞 /
   预备 / 起身 / 稳定伤势 / 使用消耗品），避免玩家战斗中只能「普通攻击」。
2. 职业与怪物战斗特性（战士回气/动作如潮/额外攻击、游荡者灵巧动作/偷袭/直觉闪避、
   野蛮人狂暴/鲁莽攻击、圣武士至圣斩/圣疗、武僧气/疾风连击/坚忍防御/疾行如风、
   牧师引导神力、吟游诗人激励），含短休/长休次数恢复。
3. 攻击命中后的多反应候选识别（护盾术 / 直觉闪避 / 吸收元素 / 招架 / 炼狱叱喝）。
4. 面向 VTT 行动栏与 AI DM 的 ``build_combat_options`` 实时行动卡装配，
   严格按观察者裁剪：普通玩家绝不看到敌方精确 HP 或完整怪物数据。
5. 结构化沉浸线索 ``build_narrative_cues``（打击感档位、血量档位变化、VFX/SFX 提示）
   以及面向 AI DM 的 ``build_combat_tactical_brief``（【5e 战况简报】）。
6. 借机攻击（Opportunity Attack）离开威胁范围检测辅助函数。
"""

from __future__ import annotations

import math
import random
import re
from pathlib import Path
from typing import Any, Callable, Mapping

from dnd5e_plugin.effects import (
    Dnd5eEffects,
    condition_ids,
    effective_speed,
    flags_of,
)
from dnd5e_plugin.rules import (
    ability_modifier,
    ability_score,
    proficiency_bonus,
    sheet_of,
)
from trpg_server.ruleset.contracts import CheckRequest
from trpg_server.ruleset.effects import add_effect, effects_of, remove_effect

DAMAGE_TYPE_ZH: dict[str, str] = {
    "slashing": "挥砍",
    "piercing": "穿刺",
    "bludgeoning": "钝击",
    "fire": "火焰",
    "cold": "冷冻",
    "lightning": "闪电",
    "thunder": "雷鸣",
    "acid": "强酸",
    "poison": "毒素",
    "necrotic": "暗蚀",
    "radiant": "光耀",
    "psychic": "心灵",
    "force": "力场",
    "healing": "治疗",
    "untyped": "无类型",
}

ELEMENTAL_DAMAGE_TYPES = frozenset({"acid", "cold", "fire", "lightning", "thunder"})
BPS_DAMAGE_TYPES = frozenset({"bludgeoning", "piercing", "slashing"})

_POTION_HEAL_TABLE: dict[str, tuple[str, str]] = {
    "potion-of-healing": ("2d4+2", "治疗药水"),
    "potion of healing": ("2d4+2", "治疗药水"),
    "治疗药水": ("2d4+2", "治疗药水"),
    "potion-of-greater-healing": ("4d4+4", "强效治疗药水"),
    "potion of greater healing": ("4d4+4", "强效治疗药水"),
    "强效治疗药水": ("4d4+4", "强效治疗药水"),
    "potion-of-superior-healing": ("8d4+8", "极效治疗药水"),
    "potion of superior healing": ("8d4+8", "极效治疗药水"),
    "极效治疗药水": ("8d4+8", "极效治疗药水"),
    "potion-of-supreme-healing": ("10d4+20", "至尊治疗药水"),
    "potion of supreme healing": ("10d4+20", "至尊治疗药水"),
    "至尊治疗药水": ("10d4+20", "至尊治疗药水"),
}

_CLASS_ALIASES: dict[str, str] = {
    "fighter": "fighter",
    "战士": "fighter",
    "rogue": "rogue",
    "游荡者": "rogue",
    "盗贼": "rogue",
    "barbarian": "barbarian",
    "野蛮人": "barbarian",
    "paladin": "paladin",
    "圣武士": "paladin",
    "monk": "monk",
    "武僧": "monk",
    "cleric": "cleric",
    "牧师": "cleric",
    "bard": "bard",
    "吟游诗人": "bard",
    "诗人": "bard",
    "wizard": "wizard",
    "法师": "wizard",
    "sorcerer": "sorcerer",
    "术士": "sorcerer",
    "warlock": "warlock",
    "邪术师": "warlock",
    "契术师": "warlock",
    "ranger": "ranger",
    "游侠": "ranger",
    "druid": "druid",
    "德鲁伊": "druid",
}

_DICE_RE = re.compile(r"^\s*(\d*)d(\d+)\s*([+-]\s*\d+)?\s*$", re.IGNORECASE)
_FLAT_RE = re.compile(r"^\s*([+-]?\d+)\s*$")
_MULTIATTACK_WORD_TO_INT = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
}
_RIDER_SAVE_RE = re.compile(
    r"DC\s*(\d+)\s+(Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma)"
    r"\s+saving\s+throw\s+or\s+(?:be\s+)?(?:knocked\s+)?(prone|restrained|grappled|poisoned|frightened|paralyzed|stunned|blinded)",
    re.IGNORECASE,
)
_ABILITY_FULL_TO_KEY = {
    "strength": "str",
    "dexterity": "dex",
    "constitution": "con",
    "intelligence": "int",
    "wisdom": "wis",
    "charisma": "cha",
}

_CONDITION_ZH: dict[str, str] = {
    "blinded": "目盲",
    "charmed": "魅惑",
    "deafened": "耳聋",
    "frightened": "恐慌",
    "grappled": "受擒",
    "incapacitated": "失能",
    "invisible": "隐形",
    "paralyzed": "麻痹",
    "petrified": "石化",
    "poisoned": "中毒",
    "prone": "倒地",
    "restrained": "束缚",
    "stunned": "震慑",
    "unconscious": "昏迷",
    "exhaustion": "力竭",
}

# 标准 5e 战术动作静态规格（排序即 VTT 展示序）
TACTICAL_ACTION_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "dodge",
        "name": "回避",
        "en": "Dodge",
        "slot": "action",
        "requires_target": False,
        "icon": "fa-shield",
        "shortcut": "D",
        "description": "专注闪避直至下回合开始：对你发起的攻击检定具有劣势，你的敏捷豁免具有优势。",
    },
    {
        "id": "dash",
        "name": "疾走",
        "en": "Dash",
        "slot": "action",
        "cunning_bonus": True,
        "requires_target": False,
        "icon": "fa-forward",
        "shortcut": "S",
        "description": "本回合获得等于当前速度的额外移动力（ft）。",
    },
    {
        "id": "disengage",
        "name": "撤离",
        "en": "Disengage",
        "slot": "action",
        "cunning_bonus": True,
        "requires_target": False,
        "icon": "fa-sign-out",
        "shortcut": "E",
        "description": "本回合余下时间移动不再触发敌人的借机攻击（不提前结束回合）。",
    },
    {
        "id": "help",
        "name": "协助",
        "en": "Help",
        "slot": "action",
        "requires_target": True,
        "target_hint": "选择要牵制的敌人或协助的盟友",
        "icon": "fa-handshake-o",
        "shortcut": "H",
        "description": "牵制 5 尺内敌人或掩护盟友：下一次针对该目标的攻击检定获得优势。",
    },
    {
        "id": "hide",
        "name": "躲藏",
        "en": "Hide",
        "slot": "action",
        "cunning_bonus": True,
        "requires_target": False,
        "icon": "fa-eye-slash",
        "shortcut": "I",
        "description": "进行敏捷（隐匿）检定对抗敌方被动察觉；成功后进入隐匿，下次攻击获得优势。",
    },
    {
        "id": "grapple",
        "name": "擒抱",
        "en": "Grapple",
        "slot": "action",
        "uses_attack_slot": True,
        "requires_target": True,
        "target_hint": "选择近战目标",
        "icon": "fa-hand-grab-o",
        "shortcut": "G",
        "description": "力量（运动）对抗目标的运动或体操；成功施加「受擒」（速度归 0）。",
    },
    {
        "id": "shove",
        "name": "推撞",
        "en": "Shove",
        "slot": "action",
        "uses_attack_slot": True,
        "requires_target": True,
        "modes": [
            {"id": "prone", "label": "推倒（倒地）"},
            {"id": "push", "label": "推开 5 尺"},
        ],
        "target_hint": "选择近战目标",
        "icon": "fa-arrows-h",
        "shortcut": "V",
        "description": "力量（运动）对抗目标的运动或体操；成功使其「倒地」或推开 5 尺。",
    },
    {
        "id": "ready",
        "name": "预备",
        "en": "Ready",
        "slot": "action",
        "requires_target": False,
        "icon": "fa-clock-o",
        "shortcut": "R",
        "description": "设定触发条件与待命动作；条件满足时消耗反应立刻执行。",
    },
    {
        "id": "stand_up",
        "name": "起身",
        "en": "Stand Up",
        "slot": "movement",
        "requires_target": False,
        "icon": "fa-arrow-up",
        "shortcut": "U",
        "description": "消耗一半基础移动力，解除「倒地」状态。",
    },
    {
        "id": "escape_grapple",
        "name": "挣脱擒抱",
        "en": "Escape Grapple",
        "slot": "action",
        "requires_target": False,
        "icon": "fa-unlock",
        "shortcut": "X",
        "description": "运动或体操对抗擒抱者的运动，成功解除「受擒」状态。",
    },
    {
        "id": "stabilize",
        "name": "稳定伤势",
        "en": "Stabilize",
        "slot": "action",
        "requires_target": True,
        "target_hint": "选择濒死盟友",
        "icon": "fa-medkit",
        "shortcut": "M",
        "description": "DC 10 感知（医药）检定，使 0 HP 濒死盟友稳定下来不再掷死亡豁免。",
    },
)

MAX_PENDING_NARRATIONS = 6


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _text(value: Any) -> str:
    return str(value or "").strip()


def _default_rng(sides: int) -> int:
    return random.randint(1, max(1, int(sides)))


def _roll_die(rng: Any, sides: int) -> int:
    sides = max(1, min(100, int(sides)))
    if callable(rng):
        try:
            return max(1, min(sides, int(rng(sides))))
        except TypeError:
            pass
    randint = getattr(rng, "randint", None)
    if callable(randint):
        return max(1, min(sides, int(randint(1, sides))))
    return random.randint(1, sides)


MAX_DICE_COUNT = 30
MAX_DIE_SIDES = 100
MAX_DICE_FIXED = 100


def _roll_expression(expression: str, rng: Any) -> tuple[int, list[int], str]:
    text = _text(expression)
    flat = _FLAT_RE.match(text)
    if flat:
        value = max(0, min(MAX_DICE_FIXED, int(flat.group(1))))
        return value, [], str(value)
    match = _DICE_RE.match(text)
    if not match:
        val = _roll_die(rng, 4)
        return val, [val], f"1d4={val}"
    count = max(1, min(MAX_DICE_COUNT, int(match.group(1) or 1)))
    sides = max(1, min(MAX_DIE_SIDES, int(match.group(2) or 4)))
    fixed = max(-MAX_DICE_FIXED, min(MAX_DICE_FIXED, int((match.group(3) or "0").replace(" ", ""))))
    rolls = [_roll_die(rng, sides) for _ in range(count)]
    total = max(0, sum(rolls) + fixed)
    sign = f"+{fixed}" if fixed > 0 else (str(fixed) if fixed < 0 else "")
    return total, rolls, f"{count}d{sides}{sign}={rolls}"


def damage_type_zh(dtype: Any) -> str:
    key = _text(dtype).casefold()
    return DAMAGE_TYPE_ZH.get(key, key or "无类型")


def hp_tier_of(
    hp: Any,
    max_hp: Any,
    *,
    dead: bool = False,
    dying: bool = False,
    unconscious: bool = False,
) -> tuple[str, str]:
    """定性血量档位（对普通玩家隐藏敌方精确 HP，同时给 AI DM 叙事依据）。"""
    cur = max(0, _as_int(hp, 0))
    mx = max(1, _as_int(max_hp, 1))
    if dead:
        return "dead", "阵亡"
    if dying or cur <= 0:
        return "downed", "倒地濒死" if dying else ("昏迷" if unconscious else "失去战力")
    ratio = cur / float(mx)
    if ratio >= 0.999:
        return "unharmed", "完好"
    if ratio > 0.5:
        return "injured", "轻伤"
    if ratio > 0.25:
        return "bloodied", "重创（血染）"
    return "critical", "濒危"


def build_narrative_cues(
    *,
    kind: str = "attack",
    hit: bool = False,
    critical: bool = False,
    fumble: bool = False,
    damage: int = 0,
    damage_type: str = "",
    healing: int = 0,
    target_hp_before: int | None = None,
    target_hp_after: int | None = None,
    target_max_hp: int | None = None,
    target_dead: bool = False,
    target_dying: bool = False,
    shield_blocked: bool = False,
    countered: bool = False,
    resistance: bool = False,
    vulnerability: bool = False,
    immunity: bool = False,
    concentration_broken: bool = False,
    extra_tags: list[str] | None = None,
) -> dict[str, Any]:
    """生成结构化沉浸线索：供前端 VFX/SFX 与 AI DM 电影化描写共用。"""
    tags: list[str] = list(extra_tags or [])
    dtype_zh = damage_type_zh(damage_type) if damage_type else ""
    tier_before = ("", "")
    tier_after = ("", "")
    became_bloodied = False
    if target_hp_before is not None and target_max_hp:
        tier_before = hp_tier_of(target_hp_before, target_max_hp)
    if target_hp_after is not None and target_max_hp:
        tier_after = hp_tier_of(
            target_hp_after, target_max_hp, dead=target_dead, dying=target_dying
        )
        if tier_before[0] in {"unharmed", "injured"} and tier_after[0] in {"bloodied", "critical"}:
            became_bloodied = True
            tags.append("became_bloodied")

    if countered:
        impact = "countered"
        label = "法术反制"
        sfx = "counterspell"
        vfx = "arcane_shatter"
    elif shield_blocked:
        impact = "blocked_by_shield"
        label = "护盾弹开"
        sfx = "shield_block"
        vfx = "shield_barrier"
        tags.append("shield_block")
    elif healing > 0:
        impact = "heal"
        label = "恢复生机"
        sfx = "heal"
        vfx = "heal_bloom"
    elif kind == "tactical":
        impact = "tactical"
        label = "战术姿态"
        sfx = "tactical"
        vfx = "stance_ring"
    elif fumble:
        impact = "fumble"
        label = "大失败"
        sfx = "fumble"
        vfx = "miss_whoosh"
        tags.append("fumble")
    elif not hit and kind in {"attack", "spell_attack"}:
        impact = "miss"
        label = "未命中"
        sfx = "miss"
        vfx = "miss_whoosh"
    elif target_dead:
        impact = "killed"
        label = "致命终结"
        sfx = "downed"
        vfx = "crit_burst" if critical else "hit_heavy"
        tags.append("killed")
    elif target_dying:
        impact = "downed"
        label = "击倒濒死"
        sfx = "downed"
        vfx = "crit_burst" if critical else "hit_heavy"
        tags.append("downed")
    elif critical:
        impact = "critical"
        label = "暴击重创"
        sfx = "crit"
        vfx = "crit_burst"
        tags.append("critical")
    else:
        ratio = (damage / float(max(1, target_max_hp or 20))) if damage > 0 else 0.0
        if immunity or damage <= 0:
            impact = "immune" if immunity else "glancing"
            label = "完全免疫" if immunity else "擦伤未透"
            sfx = "shield_block"
            vfx = "miss_whoosh"
        elif ratio >= 0.45:
            impact = "devastating"
            label = "骇人重击"
            sfx = "crit"
            vfx = "hit_heavy"
        elif ratio >= 0.25:
            impact = "heavy"
            label = "沉重打击"
            sfx = "hit_heavy"
            vfx = "hit_flash"
        elif ratio >= 0.1:
            impact = "solid"
            label = "扎实命中"
            sfx = "spell_hit" if "spell" in kind else "hit"
            vfx = "spell_flash" if "spell" in kind else "hit_flash"
        else:
            impact = "glancing"
            label = "轻擦命中"
            sfx = "hit"
            vfx = "hit_flash"

    if resistance:
        tags.append("resisted")
    if vulnerability:
        tags.append("vulnerable")
    if immunity:
        tags.append("immune")
    if concentration_broken:
        tags.append("concentration_broken")
    dedup_tags = list(dict.fromkeys(tag for tag in tags if tag))
    return {
        "impact_tier": impact,
        "impact_label": label,
        "damage_type_zh": dtype_zh,
        "hp_tier_before": tier_before[1],
        "hp_tier_after": tier_after[1],
        "became_bloodied": became_bloodied,
        "flavor_tags": dedup_tags,
        "sfx": sfx,
        "vfx": vfx,
    }
