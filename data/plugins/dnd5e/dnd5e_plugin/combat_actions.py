"""5e 战术动作、职业特性、反应触发、借机攻击与战斗简报公开门面。

原单体文件已按职责拆分为：
- ``combat_catalog``: 目录常量、骰式安全计算与叙事提示词块
- ``combat_features_catalog``: 职业特性派生、连击/反应候选解析
- ``tactical_actions``: 行动预算消耗与通用战术动作执行
- ``class_features``: 职业战斗特性执行
- ``combat_hud_options``: 借机攻击检测、HUD 动作清单与战术简报

本模块保持对外符号向后兼容。
"""

from __future__ import annotations

from .class_features import execute_class_feature
from .combat_catalog import (
    BPS_DAMAGE_TYPES,
    DAMAGE_TYPE_ZH,
    ELEMENTAL_DAMAGE_TYPES,
    MAX_DICE_COUNT,
    MAX_DICE_FIXED,
    MAX_DIE_SIDES,
    MAX_PENDING_NARRATIONS,
    TACTICAL_ACTION_CATALOG,
    _ABILITY_FULL_TO_KEY,
    _CLASS_ALIASES,
    _CONDITION_ZH,
    _DICE_RE,
    _FLAT_RE,
    _MULTIATTACK_WORD_TO_INT,
    _POTION_HEAL_TABLE,
    _RIDER_SAVE_RE,
    _as_int,
    _default_rng,
    _roll_die,
    _roll_expression,
    _text,
    build_narrative_cues,
    damage_type_zh,
    hp_tier_of,
)
from .combat_features_catalog import (
    _available_slot_level,
    _feature_names,
    _known_spells_lower,
    bardic_die,
    class_feature_specs,
    class_id_of,
    ensure_feature_uses,
    extra_attacks_count,
    has_cunning_action,
    level_of,
    parse_monster_multiattack,
    parse_rider_save,
    rage_damage_bonus,
    rage_uses_max,
    reaction_candidates_for_attack,
    restore_feature_uses,
    sneak_attack_dice,
)
from .combat_hud_options import (
    _cell_distance_ft,
    _effect_badges,
    _melee_reach_ft,
    _spell_slot_summary,
    build_combat_options,
    build_combat_tactical_brief,
    cell_distance_ft,
    detect_opportunity_attacks,
    diagonal_rule_of,
    record_pending_narration,
)
from .tactical_actions import (
    _check_card,
    _consume_item_quantity,
    _passive_perception,
    _roll_skill,
    _spend_attack_or_action,
    _spend_slot,
    _usable_items,
    execute_tactical_action,
)

__all__ = [
    "BPS_DAMAGE_TYPES",
    "DAMAGE_TYPE_ZH",
    "ELEMENTAL_DAMAGE_TYPES",
    "TACTICAL_ACTION_CATALOG",
    "build_combat_options",
    "build_combat_tactical_brief",
    "build_narrative_cues",
    "class_feature_specs",
    "class_id_of",
    "damage_type_zh",
    "detect_opportunity_attacks",
    "ensure_feature_uses",
    "execute_class_feature",
    "execute_tactical_action",
    "extra_attacks_count",
    "has_cunning_action",
    "hp_tier_of",
    "level_of",
    "parse_monster_multiattack",
    "parse_rider_save",
    "rage_damage_bonus",
    "reaction_candidates_for_attack",
    "record_pending_narration",
    "restore_feature_uses",
    "sneak_attack_dice",
]
