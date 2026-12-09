"""COC7 战斗轮工具。

实现规则书第六章（第 86–110 页）的核心战斗流程：DEX 先攻顺序、近战对抗
（反击/闪避）、极限成功与贯穿、战技、射击难度与故障、护甲、重伤/濒死/死亡
以及急救/医学。骰点、成功等级、展示元数据与日志全部复用 ``dice.py`` 的
既有函数，状态写入沿用房间 ``info.json`` / ``state.json`` 的原子写模式。
"""

from __future__ import annotations

import logging
import random
import re
import time
from dataclasses import replace as _dataclass_replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from trpg_server import weapon_catalog
from trpg_server.agents.room_state import load_room_state, mutate_room_state
from trpg_server.agents.tools.base import AgentTool
from trpg_server.agents.tools.combat_chain import attack_chain
from trpg_server.agents.tools.dice import (
    _context_thresholds,
    _dice_count,
    _dice_roll_metadata,
    _find_member,
    _lookup_check_value,
    _log_roll_result,
    _normalize_bonus_penalty,
    _percentile_roll,
    _result_message,
    _success_level,
)
from trpg_server.combat.contracts import DEFAULT_SKIPPED_STATUSES
from trpg_server.combat.registry import (
    auto_fire_composition,
    build_and_damage_bonus,
    extreme_damage,
    flow_mode,
    get_ruleset,
    initiative_score,
    initial_sanity,
    level_rank,
    skill_names,
    unarmed_weapon,
    weapon_field_rules,
    weapon_malfunction,
)
from trpg_server.combat.scheduler import TurnScheduler
from trpg_server.combat.settings import CombatSettings, resolve_settings
from trpg_server.json_store import write_json_atomic
from trpg_server.room_log import log_room_event
from trpg_server.ruleset.capabilities import combat_rules_of, resource_slot
from trpg_server.ruleset.registry import get_plugin

logger = logging.getLogger(__name__)

# 失去行动能力的默认状态集合；具体规则集可用 skipped_statuses() 覆盖。
SKIPPED_STATUS = DEFAULT_SKIPPED_STATUSES

MAX_BURST = 10


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _as_text(value: Any, fallback: str = "") -> str:
    if value is None:
        return fallback
    return str(value).strip()


def _timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _roller(sides: int) -> int:
    return random.randint(1, sides)


# ---------------------------------------------------------------------------
# 战斗状态读写
# ---------------------------------------------------------------------------
def _load_combat(context: Any) -> dict[str, Any] | None:
    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return None
    combat = load_room_state(room_dir).get("combat")
    if isinstance(combat, dict) and combat.get("active"):
        return combat
    return None


_COMBAT_BROADCASTER: Any = None


def register_broadcaster(fn: Any) -> None:
    """注入战斗状态广播函数：``fn(event, payload)``。"""
    global _COMBAT_BROADCASTER
    _COMBAT_BROADCASTER = fn


def _broadcast_state(combat: dict[str, Any] | None) -> None:
    broadcaster = _COMBAT_BROADCASTER
    if broadcaster is None:
        return
    state = _combat_summary_state(combat) if isinstance(combat, dict) and combat.get("active") else {"active": False}
    payload = {
        **state,
        "room_id": (combat or {}).get("room_id") if isinstance(combat, dict) else None,
        "log": (combat or {}).get("log") if isinstance(combat, dict) else [],
    }
    try:
        broadcaster("combat_updated", payload)
    except Exception:  # noqa: BLE001 - 广播失败不能影响战斗结算
        pass


def _broadcast_dice(context: Any, meta: dict[str, Any]) -> None:
    """把服务端（NPC）掷出的骰子广播给前端骰桌，按房间设置播放动画。"""
    broadcaster = _COMBAT_BROADCASTER
    if broadcaster is None:
        return
    payload = {"room_id": str(getattr(context, "room_id", "") or ""), "meta": meta}
    try:
        broadcaster("combat_dice", payload)
    except Exception:  # noqa: BLE001 - 展示失败不能影响战斗结算
        pass


def _chain_extra(result: Any, damage: Any = None) -> dict[str, Any]:
    """把一次攻击结算整理成 ``combat_log`` 数值链（给聊天卡；无法识别时为空）。

    ``damage`` 用于射击这类伤害散落在 ``shots[]`` 里的返回结构。
    """
    payload = result if isinstance(result, dict) else {}
    if damage is not None:
        payload = {**payload, "damage": damage}
    chain = attack_chain(payload)
    return {"combat_log": chain} if chain else {}


def _percentile_meta(
    roll: int,
    level: str,
    *,
    label: str,
    target: int,
    roller: str,
    ruleset_id: str | None = None,
) -> dict[str, Any]:
    return _dice_roll_metadata(
        {
            "roll": int(roll),
            "rolls": [int(roll)],
            "success": level_rank(ruleset_id).get(level, 0) > 0,
            "success_level": level,
            "bonus_dice": 0,
            "penalty_dice": 0,
        },
        mode="percentile",
        check_name=label,
        target=max(1, int(target or 1)),
        roller=roller,
    )


def _default_ruleset_id() -> str:
    """默认插件 id；注册表为空时返回空串，由战斗注册表给出不可用错误。"""
    try:
        from trpg_server.ruleset import default_ruleset_id

        return default_ruleset_id()
    except RuntimeError:
        return ""


def _combat_settings(context: Any, info: dict[str, Any] | None = None) -> CombatSettings:
    if info is None:
        info = context.room_info() if hasattr(context, "room_info") else None
    return resolve_settings(info)


def _room_rule_options(context: Any, info: dict[str, Any] | None = None):
    """读取当前房间规则集的房规开关（B1：不再写字面 coc7）。

    解析链与阶段 4 P1 的共享解析点 ``room_rules.room_rule_options`` 一致：
    房间规则集 → 插件 ``options`` 能力 → ``resolve_options``。规则集未注册、
    未声明 options 能力或读取失败时按全部关闭处理——coc7 房间结果与直呼其
    ``resolve_options`` 逐位一致；dnd5e 等未声明 options 的规则集全关，
    调用方自然落入既有「房规未开启」分支。
    """
    if info is None:
        info = context.room_info() if context is not None and hasattr(context, "room_info") else None
    try:
        from trpg_server.room_rules import room_rule_options

        return room_rule_options(info if isinstance(info, dict) else None)
    except Exception:  # pragma: no cover - 仅在规则包损坏时触发
        from trpg_server.ruleset.capabilities import NEUTRAL_RULE_OPTIONS

        return NEUTRAL_RULE_OPTIONS


def _combat_detail_rules(settings: CombatSettings):
    """按当前规则集取战斗细节纯规则；规则集未声明该能力时返回 None。"""
    try:
        return combat_rules_of(get_plugin(settings.ruleset_id))
    except Exception:  # pragma: no cover - 仅在注册表为空时触发
        return None


def _sanity_slot(ruleset_id: str | None) -> dict[str, Any] | None:
    """当前规则集的理智资源槽位声明；未声明时返回 ``None``。

    战斗侧的理智字段（战斗者 ``san``、房间状态 ``current_san``、卡面镜像与
    待写回 ``san`` 条目）全部以该槽位为准：规则集不声明理智资源（如 dnd5e
    只有 hp 槽位）时，战斗中的理智读写分支整体跳过，不再写 CoC 键。
    """
    # 空 id 与本文件既有解析口径一致（get_ruleset("")）：回落进程默认插件，
    # 裸调用（无战斗上下文的历史用例与工具路径）按默认规则集取槽位。
    try:
        return resource_slot(get_plugin(str(ruleset_id or "").strip() or None), "san")
    except Exception:  # noqa: BLE001 - 规则集壳缺失时按无理智能力处理
        return None


def _slot_state_value(state: dict[str, Any], card: dict[str, Any], slot: dict[str, Any]) -> int:
    """按插件声明的槽位键读当前值：房间状态优先，缺省回落卡面镜像。

    镜像读取顺序沿用既有口径：主镜像键存在即取值（含 ``None``），再走
    历史别名；数值解析失败逐级回落，最终为 0。
    """
    card_value = None
    for key in _slot_mirror_keys(slot):
        if key in card:
            card_value = card[key]
            break
    return _as_int(state.get(str(slot.get("state"))), _as_int(card_value, 0))


def _slot_mirror_keys(slot: dict[str, Any]) -> list[str]:
    keys = [str(slot.get("mirror") or "")]
    keys.extend(str(alias) for alias in slot.get("mirror_aliases") or ())
    return [key for key in keys if key]


def _combat_ruleset(combat: dict[str, Any], settings: CombatSettings):
    return get_ruleset(str(combat.get("ruleset") or settings.ruleset_id or ""))


def _is_casting(combat: dict[str, Any], name: str) -> bool:
    round_no = int(combat.get("round") or 1)
    for record in combat.get("casting") or []:
        if not isinstance(record, dict) or record.get("caster") != name:
            continue
        if int(record.get("resolve_round") or 0) >= round_no:
            return True
    return False


def _scheduler(
    combat: dict[str, Any],
    context: Any,
    settings: CombatSettings | None = None,
) -> TurnScheduler:
    settings = settings or _combat_settings(context)
    thresholds = _context_thresholds(context) if context is not None else (1, 96)
    # 战斗会话的规则集 id：战斗快照优先，缺省回退房间战斗配置（B1 显式传递）。
    ruleset_id = str(combat.get("ruleset") or settings.ruleset_id or "")
    turn_model = None
    try:
        from trpg_server.ruleset.registry import get_plugin
        from trpg_server.ruleset.session import turn_model_of

        turn_model = turn_model_of(get_plugin(ruleset_id))
    except Exception:  # noqa: BLE001 - 规则集壳缺失时退回旧调度行为
        turn_model = None
    return TurnScheduler(
        _combat_ruleset(combat, settings),
        settings,
        roll_d100=lambda: _percentile_roll(_roller, ruleset_id=ruleset_id)[0],
        roll_die=_roller,
        thresholds=thresholds,
        turn_model=turn_model,
    )


def _dnd5e_room(context: Any) -> bool:
    try:
        return str(_combat_settings(context).ruleset_id or "").strip().lower() == "dnd5e"
    except Exception:  # noqa: BLE001
        return False


def _areas_enabled(context: Any) -> bool:
    return _dnd5e_room(context)


def _broadcast_and_run_combat_hooks(context: Any, combat: dict[str, Any]) -> None:
    """锁外广播战斗状态并执行外设同步/区域钩子，避免持全局房间锁做网络与跨文件 I/O。"""
    room_dir = getattr(context, "room_dir", None)
    pending_turns = combat.pop("_area_turn_starts", None)
    combat["room_id"] = str(getattr(context, "room_id", "") or "")
    _broadcast_state(combat)
    # 可选规则集钩子：战斗状态每次落盘后由插件决定是否同步地图棋子等外设。
    # 钩子失败只记日志，绝不回滚已经成立的战斗。
    try:
        hook = getattr(_combat_ruleset(combat, _combat_settings(context)), "on_combat_saved", None)
        if callable(hook):
            hook(combat, context=context)
    except Exception:  # noqa: BLE001 - 外设同步失败不能影响战斗状态
        logger.warning("combat saved hook failed ruleset=%s", combat.get("ruleset"), exc_info=True)
    if room_dir and isinstance(pending_turns, list) and pending_turns and _areas_enabled(context):
        try:
            from trpg_server.workflows import areas as area_store

            for item in pending_turns:
                if not isinstance(item, dict):
                    continue
                area_store.notify_turn_start(
                    room_dir,
                    str(item.get("actor") or ""),
                    _as_int(item.get("round"), 1),
                    context=context,
                )
        except Exception:  # noqa: BLE001 - 区域钩子失败不能阻断回合保存
            logger.exception("回合开始区域自动触发失败")


def _save_combat(
    context: Any,
    combat: dict[str, Any],
    *,
    defer_post_hooks: bool = False,
) -> None:
    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return
    pending_turns = None if defer_post_hooks else combat.pop("_area_turn_starts", None)

    def _apply(state: dict[str, Any]) -> dict[str, Any]:
        clean = dict(combat)
        clean.pop("_area_turn_starts", None)
        state["combat"] = clean
        return state

    mutate_room_state(room_dir, _apply)
    if defer_post_hooks:
        return
    if pending_turns is not None:
        combat["_area_turn_starts"] = pending_turns
    _broadcast_and_run_combat_hooks(context, combat)


def save_combat(context: Any, combat: dict[str, Any]) -> None:
    """公共战斗状态写入口；插件不要依赖私有 ``_save_combat``。"""
    _save_combat(context, combat)


def _combat_summary_state(combat: dict[str, Any]) -> dict[str, Any]:
    order = combat.get("order") or []
    current = order[combat.get("turn")] if 0 <= int(combat.get("turn") or 0) < len(order) else None
    participants = []
    for name in order:
        combatant = (combat.get("combatants") or {}).get(name) or {}
        row: dict[str, Any] = {
            "name": name,
            "user_id": combatant.get("user_id"),
            "is_player": bool(combatant.get("is_player")),
            "side": combatant.get("side"),
            "dex": combatant.get("dex"),
            "initiative": combatant.get("initiative"),
            "hp": combatant.get("hp"),
            "max_hp": combatant.get("max_hp"),
            "temp_hp": combatant.get("temp_hp"),
            "ac": combatant.get("armorClass") or combatant.get("ac"),
            "status": combatant.get("status"),
            "armor": combatant.get("armor"),
            "budget": dict(combatant.get("budget") or {}),
            "death_saves": combatant.get("death_saves") or None,
            "conditions": list(combatant.get("conditions") or []),
            "effects": list(combatant.get("effects") or []),
            "concentration": combatant.get("concentration") or None,
            "spell_slots": dict(combatant.get("spell_slots") or {}),
            "major_wound": bool(combatant.get("major_wound")),
            "used_dodge": bool(combatant.get("used_dodge")),
            "used_counter": bool(combatant.get("used_counter")),
            "actions_remaining": int(combatant.get("actions_remaining") or 0),
            "actions_per_round": int(combatant.get("actions_per_round") or 1),
            "reactions_this_round": int(combatant.get("reactions_this_round") or 0),
            "ready_weapon": bool(combatant.get("ready_weapon")),
            "disengaged": bool(combatant.get("disengaged")),
            "dying": bool(combatant.get("dying")),
            "stunned": bool(combatant.get("stunned")),
            "knockout_rounds": int(combatant.get("knockout_rounds") or 0),
            "poisoned": bool(combatant.get("poisoned")),
            "poison": combatant.get("poison") or None,
            "surprised": _is_surprised(combat, combatant),
        }
        if "extra_attacks" in combatant:
            row["extra_attacks"] = int(combatant.get("extra_attacks") or 1)
        if "attacks_remaining_in_action" in combatant:
            row["attacks_remaining_in_action"] = int(combatant.get("attacks_remaining_in_action") or 0)
        participants.append(row)
    summary: dict[str, Any] = {
        "active": bool(combat.get("active")),
        "round": combat.get("round"),
        "turn": combat.get("turn"),
        "current": current,
        "order": participants,
        "surprised": combat.get("surprised") or [],
        "ruleset": combat.get("ruleset") or _default_ruleset_id(),
    }
    if isinstance(combat.get("last_event"), dict):
        summary["last_event"] = combat["last_event"]
    return summary


def _append_log(
    combat: dict[str, Any],
    text: str,
    context: Any = None,
    *,
    actor: Any = None,
    mirror: bool = True,
) -> None:
    """写战斗面板日志；``mirror`` 时同步一条到房间日志（source=combat）。

    攻击/射击/伤害/治疗已经通过 ``_log_roll_result`` 写入房间日志，调用方传
    ``mirror=False``，避免同一事件在房间日志里出现两次。
    """
    log = combat.get("log")
    if not isinstance(log, list):
        log = []
        combat["log"] = log
    log.append({"time": _timestamp(), "text": text[:500]})
    del log[:-20]
    room_dir = getattr(context, "room_dir", None) if context is not None else None
    if mirror and room_dir:
        # 玩家可见的战斗记录；服务器控制台只在管理员开启镜像时才会收到。
        log_room_event(
            room_dir,
            text[:500],
            source="combat",
            actor=actor,
            room_id=getattr(context, "room_id", None),
            logger_=logger,
        )


# ---------------------------------------------------------------------------
# 角色数值
# ---------------------------------------------------------------------------
def _card_attributes(card: dict[str, Any]) -> dict[str, Any]:
    attributes = card.get("attributes")
    return attributes if isinstance(attributes, dict) else {}


def _card_max_hp(card: dict[str, Any]) -> int:
    state_values = (card.get("maxHp"), card.get("max_hp"))
    for value in state_values:
        if value not in (None, ""):
            return max(1, _as_int(value, 1))
    attrs = _card_attributes(card)
    con = _as_int(attrs.get("CON"), 0)
    siz = _as_int(attrs.get("SIZ"), 0)
    return max(1, (con + siz) // 10) if con or siz else 1


def _card_hp(card: dict[str, Any], state: dict[str, Any]) -> tuple[int, int]:
    max_hp = _as_int(state.get("max_hp"), _card_max_hp(card)) or _card_max_hp(card)
    current = state.get("current_hp")
    if current in (None, ""):
        current = card.get("currentHp", card.get("current_hp", max_hp))
    return max(0, min(max_hp, _as_int(current, max_hp))), max_hp


def _combatant_from_member(member: dict[str, Any], ruleset_id: str | None = None) -> dict[str, Any]:
    card = member.get("character_card") if isinstance(member.get("character_card"), dict) else {}
    attrs = _card_attributes(card)
    dex = max(0, _as_int(attrs.get("DEX"), _as_int(card.get("dex"), 0)))
    strength = max(0, _as_int(attrs.get("STR"), _as_int(card.get("str"), 0)))
    size = max(0, _as_int(attrs.get("SIZ"), _as_int(card.get("siz"), 0)))
    constitution = max(0, _as_int(attrs.get("CON"), _as_int(card.get("con"), 50)))
    power = max(0, _as_int(attrs.get("POW"), _as_int(card.get("pow"), 50)))
    luck = max(0, _as_int(attrs.get("LUCK"), _as_int(card.get("luck"), 50)))
    build, damage_bonus, db_terms = build_and_damage_bonus(strength, size, ruleset_id)
    state = member.get("character_state") if isinstance(member.get("character_state"), dict) else {}
    hp, max_hp = _card_hp(card, state)
    # 理智字段的存在性由规则集的 san 资源槽位声明：未声明的规则集不读写理智。
    san_slot = _sanity_slot(ruleset_id)
    names = [str(member.get("username") or ""), str(card.get("name") or "")]
    canonical = str(card.get("name") or member.get("username") or member.get("user_id") or "调查员").strip()
    status = "active"
    if state.get("dead") or (card.get("status") or {}).get("dead"):
        status = "dead"
    elif state.get("dying"):
        status = "dying"
    elif state.get("unconscious") or (card.get("status") or {}).get("unconscious"):
        status = "unconscious"
    combatant = {
        "name": canonical,
        "aliases": [name for name in names if name],
        "user_id": member.get("user_id"),
        "is_player": True,
        "side": "player",
        "dex": dex,
        "initiative": dex,
        "str": strength,
        "siz": size,
        "con": constitution,
        "pow": power,
        "luck": luck,
        "mp": max(0, _as_int(state.get("current_mp", state.get("magic_points", state.get("mp"))), _as_int(card.get("currentMp", card.get("maxMp")), power // 5))),
        "max_mp": max(0, _as_int(state.get("max_mp"), _as_int(card.get("maxMp"), power // 5))),
        "armor": max(0, min(99, _as_int(card.get("armor"), 0))),
        "build": build,
        "damage_bonus": damage_bonus,
        "db_terms": [list(term) for term in db_terms],
        "hp": hp,
        "max_hp": max_hp,
        "status": status,
        "major_wound": bool(state.get("major_wound")),
        "dying": status == "dying",
        "unconscious": status == "unconscious",
        "dead": status == "dead",
        "actions_base": 1,
        "actions_remaining": 1,
        "actions_per_round": 1,
        "reactions_this_round": 0,
        "ready_weapon": bool(state.get("ready_weapon")),
        "fighting": 0,
        "used_dodge": False,
        "used_counter": False,
        "first_aid_used": bool(state.get("first_aid_used")),
        "ammo": {},
        "conditions": [],
    }
    if san_slot is not None:
        combatant["san"] = max(0, _slot_state_value(state, card, san_slot))
    return combatant


def _spec_actions_base(spec: dict[str, Any], weapons: list[dict[str, Any]]) -> int:
    """NPC 每轮行动次数：显式字段优先，其次取武器表里的攻击次数。"""
    explicit = spec.get("actions_per_round", spec.get("attacks"))
    if explicit not in (None, ""):
        match = re.search(r"\d+", str(explicit))
        if match:
            return max(1, int(match.group(0)))
    counts = [
        weapon_catalog.parse_attacks(weapon.get("attacks"))["count"]
        for weapon in weapons
        if isinstance(weapon, dict)
    ]
    return max([1, *counts])


def _combatant_from_spec(spec: dict[str, Any], ruleset_id: str | None = None) -> dict[str, Any]:
    name = _as_text(spec.get("name") or spec.get("player_name"))
    if not name:
        raise ValueError("participants 中的 NPC 条目缺少 name")
    dex = max(0, _as_int(spec.get("dex"), 50))
    strength = max(0, _as_int(spec.get("str"), 50))
    size = max(0, _as_int(spec.get("siz"), 50))
    constitution = max(0, _as_int(spec.get("con"), 50))
    power = max(0, _as_int(spec.get("pow"), 50))
    build_value = spec.get("build")
    if build_value in (None, ""):
        build, damage_bonus, db_terms = build_and_damage_bonus(strength, size, ruleset_id)
    else:
        build = _as_int(build_value, 0)
        _, damage_bonus, db_terms = build_and_damage_bonus(strength, size, ruleset_id)
        if spec.get("damageBonus"):
            damage_bonus = _as_text(spec.get("damageBonus"))
    max_hp = max(1, _as_int(spec.get("max_hp", spec.get("maxHp")), max(1, (constitution + size) // 10)))
    hp = max(0, min(max_hp, _as_int(spec.get("hp", spec.get("current_hp")), max_hp)))
    status = _as_text(spec.get("status"), "active") or "active"
    if status not in {"active", "unconscious", "dying", "dead"}:
        status = "active"
    skills = _skill_map(spec.get("skills"))
    weapons = weapon_catalog.sanitize_character_weapons(spec.get("weapons"))
    # 理智字段的存在性由规则集的 san 资源槽位声明；「未显式给出时取 POW」
    # 的起始值约定由规则集提供（coc7：SAN 起始 = POW）。
    san_slot = _sanity_slot(ruleset_id)
    combatant = {
        "name": name,
        "aliases": [name],
        "user_id": None,
        "is_player": False,
        "side": _as_text(spec.get("side"), "enemy") or "enemy",
        "monster_id": _as_text(spec.get("monster_id") or spec.get("ref_id")),
        "module_id": _as_text(spec.get("module_id")),
        "combatant_id": _as_text(spec.get("combatant_id")),
        "dex": dex,
        "initiative": dex,
        "str": strength,
        "siz": size,
        "con": constitution,
        "pow": power,
        "luck": max(0, _as_int(spec.get("luck"), 50)),
        "mp": max(0, _as_int(spec.get("mp"), power // 5)),
        "build": build,
        "damage_bonus": damage_bonus,
        "db_terms": [list(term) for term in db_terms],
        "hp": hp,
        "max_hp": max_hp,
        "armor": max(0, _as_int(spec.get("armor"), 0)),
        "ac": _as_int(spec.get("ac"), 0) or None,
        "status": status,
        "major_wound": status in {"dying", "dead"} or bool(spec.get("major_wound")),
        "dying": status == "dying",
        "unconscious": status == "unconscious",
        "dead": status == "dead",
        "actions_base": _spec_actions_base(spec, weapons),
        "actions_remaining": _spec_actions_base(spec, weapons),
        "actions_per_round": _spec_actions_base(spec, weapons),
        "reactions_this_round": 0,
        "ready_weapon": bool(spec.get("ready_weapon")),
        "fighting": 0,
        "used_dodge": False,
        "used_counter": False,
        "first_aid_used": False,
        "ammo": {},
        "conditions": [],
        "skills": skills,
        "weapons": weapons,
    }
    if san_slot is not None:
        combatant["san"] = max(0, _as_int(spec.get("san"), initial_sanity(power, ruleset_id)))
    return combatant


def _unique_name(combatants: dict[str, Any], name: str) -> str:
    if name not in combatants:
        return name
    index = 2
    while f"{name}（{index}）" in combatants:
        index += 1
    return f"{name}（{index}）"


NPC_ONLY_FIELDS = {
    "skills",
    "weapons",
    "hp",
    "max_hp",
    "maxHp",
    "current_hp",
    "armor",
    "str",
    "siz",
    "con",
    "build",
    "side",
    "monster_id",
    "ac",
}


def _is_npc_entry(entry: dict[str, Any]) -> bool:
    """区分 participants 中的 NPC 对象与玩家对象。"""
    if entry.get("is_npc") is True:
        return True
    if entry.get("player_name") or entry.get("is_player") is True:
        return False
    return any(key in entry for key in NPC_ONLY_FIELDS)


def _skill_map(value: Any) -> dict[str, int]:
    """技能统一成 {名称: 值}：兼容玩家卡的 dict 与模块卡/导入数据的数组。"""
    if isinstance(value, dict):
        return {str(name): _as_int(number, 0) for name, number in value.items() if str(name).strip()}
    result: dict[str, int] = {}
    for entry in value if isinstance(value, list) else []:
        if not isinstance(entry, dict):
            continue
        name = _as_text(entry.get("name") or entry.get("title"))
        number = entry.get("base") if entry.get("base") is not None else entry.get("value")
        if name:
            result[name] = _as_int(number, 0)
    return result


def _card_number(battle: dict[str, Any], attributes: dict[str, Any], battle_key: str, attr_key: str, fallback: int) -> int:
    candidates = [(battle, battle_key), (attributes, attr_key or battle_key.upper()), (attributes, battle_key.upper())]
    if attr_key:
        candidates.append((battle, attr_key))
    for source, key in candidates:
        value = source.get(key) if isinstance(source, dict) else None
        if value not in (None, ""):
            number = _as_int(value, -1)
            if number >= 0:
                return number
    return fallback


def _scenario_module(context: Any, module_id: str) -> dict[str, Any] | None:
    """按 id 从当前房间绑定的剧本读取 npc/monster 模块卡。"""
    scenarios_dir = getattr(context, "scenarios_dir", None)
    if not scenarios_dir or not module_id:
        return None
    room_info = getattr(context, "room_info", None)
    info = room_info() if callable(room_info) else {}
    scenario_id = info.get("scenario_id") if isinstance(info, dict) else None
    if scenario_id in (None, ""):
        return None
    from trpg_server.scenario_store import load_scenario_by_id

    _, scenario = load_scenario_by_id(Path(scenarios_dir), scenario_id, (info or {}).get("scenario_version"))
    modules = scenario.get("modules") if isinstance(scenario, dict) else None
    for module in modules if isinstance(modules, list) else []:
        if isinstance(module, dict) and str(module.get("id")) == module_id:
            return module
    return None


def _module_combat_spec(module: dict[str, Any]) -> dict[str, Any]:
    """把剧本里的 npc/monster 模块卡转换成 combat.start 的参与者对象。"""
    attributes = module.get("attributes") if isinstance(module.get("attributes"), dict) else {}
    battle = module.get("battle") if isinstance(module.get("battle"), dict) else {}
    module_type = _as_text(module.get("module_type")).lower()
    constitution = _card_number(battle, attributes, "con", "CON", 50)
    size = _card_number(battle, attributes, "siz", "SIZ", 50)
    max_hp = _card_number(battle, attributes, "max_hp", "", -1)
    if max_hp < 1:
        max_hp = _card_number(battle, attributes, "hp", "HP", -1)
    if max_hp < 1:
        max_hp = max(1, (constitution + size) // 10)
    hp = max(0, min(max_hp, _card_number(battle, attributes, "hp", "HP", max_hp)))
    skills = module.get("skills")
    if not skills and isinstance(battle.get("skills"), (dict, list)):
        skills = battle.get("skills")
    weapons = module.get("weapons")
    if not weapons and isinstance(battle.get("weapons"), list):
        weapons = battle.get("weapons")
    return {
        "module_id": _as_text(module.get("id")),
        "name": _as_text(module.get("title") or module.get("code"), "未知敌人")[:80],
        "is_npc": True,
        "side": "enemy" if module_type == "monster" else "npc",
        "dex": _card_number(battle, attributes, "dex", "DEX", 50),
        "str": _card_number(battle, attributes, "str", "STR", 50),
        "siz": size,
        "con": constitution,
        "hp": max(0, min(max_hp, hp)),
        "max_hp": max_hp,
        "armor": _card_number(battle, attributes, "armor", "", 0),
        "skills": _skill_map(skills),
        "weapons": weapons if isinstance(weapons, list) else [],
    }


def _resolve_combatant(combat: dict[str, Any], name: Any) -> dict[str, Any] | None:
    key = _as_text(name).casefold()
    if not key:
        return None
    for combatant in (combat.get("combatants") or {}).values():
        if str(combatant.get("name") or "").casefold() == key:
            return combatant
        aliases = {str(item).casefold() for item in combatant.get("aliases") or [] if str(item).strip()}
        if key in aliases:
            return combatant
    return None


# ---------------------------------------------------------------------------
# 技能与武器
# ---------------------------------------------------------------------------
def _player_card(combatant: dict[str, Any], context: Any) -> dict[str, Any] | None:
    if not combatant.get("is_player"):
        return None
    member = _find_member(str(combatant.get("name") or ""), context)
    if not member:
        return None
    card = member.get("character_card")
    return card if isinstance(card, dict) else None


def _npc_skill(combatant: dict[str, Any], requested: str) -> int | None:
    skills = combatant.get("skills") if isinstance(combatant.get("skills"), dict) else {}
    key = requested.casefold()
    for name, value in skills.items():
        text = str(name).casefold()
        if text == key or key in text or text in key:
            return _as_int(value, 0)
    return None


def _resolve_skill_value(
    combatant: dict[str, Any],
    card: dict[str, Any] | None,
    *,
    requested: str = "",
    skill_key: str = "",
    specialty_key: str = "",
    names: tuple[str, ...] = (),
    default: int = 0,
) -> tuple[int, str]:
    """返回（技能值, 展示名）。优先精确专精，其次技能键，最后按名称匹配。"""
    skills = card.get("skills") if isinstance(card, dict) and isinstance(card.get("skills"), list) else []
    if requested:
        value = _lookup_check_value(card, requested) if isinstance(card, dict) else _npc_skill(combatant, requested)
        if value is not None and value >= 0:
            return value, requested
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        key = _as_text(skill.get("skillKey")).casefold()
        specialty = _as_text(skill.get("specialtyKey")).casefold()
        if skill_key and key == skill_key.casefold() and (not specialty_key or specialty == specialty_key.casefold()):
            return _as_int(skill.get("value"), default), _as_text(skill.get("name"), requested or skill_key)
    for name in names:
        value = _lookup_check_value(card, name) if isinstance(card, dict) else _npc_skill(combatant, name)
        if value is not None and value >= 0:
            return value, name
    if not card and requested:
        value = _npc_skill(combatant, requested)
        if value is not None:
            return value, requested
    return default, requested or (names[0] if names else "格斗")


# CoC 技能名回退表（格斗/射击/闪避）已迁入 coc7 插件（D2）：
# ``combat/rulesets/coc7.py`` 的三张名称表经 ``combat.registry.skill_names``
# 按本场战斗的规则集取用；缺席规则集退空表，不再套用 CoC 名称。


def _weapon_rows(combatant: dict[str, Any], card: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(card, dict):
        for key in ("weapons", "customWeapons"):
            value = card.get(key)
            if isinstance(value, list):
                rows.extend(item for item in value if isinstance(item, dict))
    if isinstance(combatant.get("weapons"), list):
        rows.extend(item for item in combatant["weapons"] if isinstance(item, dict))
    return rows


def _find_weapon(combatant: dict[str, Any], card: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    rows = _weapon_rows(combatant, card)
    if not _as_text(name):
        return rows[0] if rows else None
    key = _as_text(name).casefold()
    for row in rows:
        if _as_text(row.get("name")).casefold() == key:
            return row
    for row in rows:
        if key and key in _as_text(row.get("name")).casefold():
            return row
    return None


def _first_melee_weapon(combatant: dict[str, Any], card: dict[str, Any] | None) -> dict[str, Any] | None:
    """反击时优先使用目标的第一件近战武器；没有则返回 None（按徒手结算）。"""
    for row in _weapon_rows(combatant, card):
        yards = weapon_catalog.weapon_rules(row).get("rangeYards")
        if yards is None or yards <= 0:
            return row
    return None


def _damage_roller(terms: list[tuple[int, int]]) -> tuple[int, list[dict[str, Any]]]:
    total = 0
    detail = []
    for count, sides in terms:
        count = max(0, int(count))
        sides = max(1, int(sides))
        rolls = [_roller(sides) for _ in range(count)] or [0]
        subtotal = sum(rolls) if count else 0
        total += subtotal
        detail.append({"count": count, "sides": sides, "rolls": rolls, "total": subtotal})
    return total, detail


def _compute_damage(
    weapon: dict[str, Any],
    db_terms: list[list[int]],
    *,
    extreme: bool,
    melee: bool,
    segment_index: int = 0,
    allow_impale: bool = True,
    ruleset_id: str | None = None,
) -> tuple[int, str]:
    """按武器伤害、伤害加值与规则集的极限成功规则计算伤害。

    武器骰项 / 固定值 / 伤害加值的拆解是数据层（``weapon_catalog``）职责；
    极限成功时的伤害合成（满骰面 / 贯贯穿追加）是规则集语义，经
    ``combat.registry.extreme_damage`` 查询，缺省退「满骰面、无贯穿」。
    武器行的 ``impale`` 标记（贯穿武器）同属规则集数据语义，经
    ``combat.registry.weapon_field_rules`` 按本场规则集解读，缺席恒不贯穿。
    """
    rules = weapon_catalog.weapon_rules(weapon)
    parsed = rules["damage"]
    segments = parsed.get("segments") or [{"terms": [(1, 3)], "fixed": 0}]
    segment = segments[min(max(0, segment_index), len(segments) - 1)]
    terms = [tuple(term) for term in segment.get("terms") or []]
    fixed = _as_int(segment.get("fixed"), 0)
    impale = bool(weapon_field_rules(weapon, ruleset_id)["impale"])

    add_db = (melee or bool(parsed.get("db"))) and not bool(parsed.get("half_db"))
    half_db = bool(parsed.get("half_db"))
    db = [tuple(term) for term in db_terms if len(term) == 2]
    if half_db:
        db = [(max(0, count) // 2, sides) for count, sides in db]
    if not add_db and not half_db:
        db = []

    if extreme:
        return extreme_damage(
            terms,
            fixed,
            db,
            raw=parsed.get("raw"),
            impale=impale,
            allow_impale=allow_impale,
            roll_damage=_damage_roller,
            ruleset_id=ruleset_id,
        )
    rolled, detail = _damage_roller(terms)
    db_rolled, _ = _damage_roller(db)
    total = rolled + fixed + db_rolled
    detail_text = "，".join(f"{item['count']}D{item['sides']}={item['rolls']}" for item in detail)
    if db:
        detail_text += f"；DB={db_rolled}"
    return max(0, total), detail_text


# ---------------------------------------------------------------------------
# 伤害结算
# ---------------------------------------------------------------------------
def _persist_player_state(context: Any, combatant: dict[str, Any]) -> None:
    if not combatant.get("is_player") or not getattr(context, "room_dir", None):
        return
    info = context.room_info()
    members = info.get("members") if isinstance(info.get("members"), list) else []
    for member in members:
        if not isinstance(member, dict) or member.get("user_id") != combatant.get("user_id"):
            continue
        state = member.setdefault("character_state", {})
        if not isinstance(state, dict):
            state = {}
            member["character_state"] = state
        # 理智回写按规则集的 san 资源槽位：战斗者快照优先，缺省回退房间战斗
        # 配置；规则集未声明理智资源时（如 dnd5e）整段跳过，不再写 CoC 键。
        san_slot = _sanity_slot(
            str(combatant.get("ruleset") or _combat_settings(context, info).ruleset_id or "")
        )
        san_key = str((san_slot or {}).get("state") or "")
        before = {
            "hp": state.get("current_hp"),
            "mp": state.get("current_mp"),
        }
        if san_slot is not None:
            before["san"] = state.get(san_key)
        state["max_hp"] = combatant.get("max_hp")
        state["current_hp"] = max(0, _as_int(combatant.get("hp"), 0))
        state["max_mp"] = max(0, _as_int(combatant.get("max_mp"), _as_int(state.get("max_mp"), 0)))
        state["current_mp"] = max(0, min(state["max_mp"], _as_int(combatant.get("mp"), state["max_mp"])))
        if san_slot is not None:
            state[san_key] = max(0, _as_int(combatant.get("san"), _as_int(state.get(san_key), 0)))
        state["major_wound"] = bool(combatant.get("major_wound"))
        state["dying"] = bool(combatant.get("dying"))
        state["unconscious"] = bool(combatant.get("unconscious"))
        state["dead"] = bool(combatant.get("dead"))
        state["first_aid_used"] = bool(combatant.get("first_aid_used"))
        card = member.get("character_card")
        if isinstance(card, dict):
            card["currentHp"] = state["current_hp"]
            card["current_hp"] = state["current_hp"]
            card["maxHp"] = state["max_hp"]
            card["currentMp"] = state["current_mp"]
            card["maxMp"] = state["max_mp"]
            card["magicPoints"] = state["current_mp"]
            if san_slot is not None:
                for mirror_key in _slot_mirror_keys(san_slot):
                    card[mirror_key] = state[san_key]
            status = card.get("status") if isinstance(card.get("status"), dict) else {}
            status["majorWound"] = bool(combatant.get("major_wound"))
            status["unconscious"] = bool(combatant.get("unconscious"))
            status["dead"] = bool(combatant.get("dead"))
            card["status"] = status
            # 插件可把战斗者字段映射回自己的卡面（如 5e 的 sheet.hp）；
            # CoC7 未声明该钩子，保持原有字段写入路径不变。
            try:
                persist = getattr(
                    get_ruleset(str(combatant.get("ruleset") or "")),
                    "persist_combatant",
                    None,
                )
                if callable(persist):
                    persist(combatant, card)
            except Exception:  # noqa: BLE001 - 回写失败不应中断战斗
                logger.debug("persist_combatant hook failed", exc_info=True)
        # HP / MP 变化并入统一待写回队列，归档时写回持久卡并清标记。
        pending = []
        for kind, value in (("hp", state["current_hp"]), ("mp", state["current_mp"])):
            if before.get(kind) != value:
                pending.append({"type": kind, "value": value, "source": "combat", "reason": "战斗结算"})
        if san_slot is not None and before.get("san") != state[san_key]:
            pending.append(
                {"type": str(san_slot.get("kind")), "value": state[san_key], "source": "combat", "reason": "战斗结算"}
            )
        armor = max(0, min(99, _as_int(combatant.get("armor"), 0)))
        if isinstance(card, dict) and _as_int(card.get("armor"), 0) != armor:
            card["armor"] = armor
            pending.append({"type": "armor", "value": armor, "source": "combat", "reason": "战斗护甲"})
        if pending:
            try:
                from trpg_server import room_rules as _room_rules

                _room_rules.record_room_changes(member, pending)
            except Exception:  # noqa: BLE001 - 登记失败不应中断战斗
                pass
        break
    from trpg_server.room_rules import save_room_info

    save_room_info(context.room_dir, info)


def _apply_damage(
    context: Any,
    combatant: dict[str, Any],
    amount: int,
    *,
    armor: int | None = None,
    ignore_armor: bool = False,
    settings: CombatSettings | None = None,
    persist: bool = True,
    combat: dict[str, Any] | None = None,
    rng: Any = None,
) -> dict[str, Any]:
    """结算一次伤害；具体阈值由规则书插件决定。

    ``persist=False`` 用于战斗进行中的结算：只改 combatant，由战斗状态统一
    保存，避免房间快照与战斗快照互相覆盖。
    """
    settings = settings or _combat_settings(context)
    # 伤害结算里体质检定的骰子按该战斗者的规则集解析（B1 显式传递）：
    # 战斗者快照优先，缺省回退房间战斗配置，与上面取战斗实现同一口径。
    ruleset_id = str(combatant.get("ruleset") or settings.ruleset_id or "")
    ruleset = get_ruleset(ruleset_id)
    outcome = ruleset.resolve_damage(
        combatant,
        amount,
        armor=max(0, int(armor if armor is not None else combatant.get("armor") or 0)),
        ignore_armor=ignore_armor,
        roll_d100=lambda: _percentile_roll(_roller, ruleset_id=ruleset_id)[0],
        thresholds=_context_thresholds(context),
        settings=settings,
    )
    result: dict[str, Any] = {
        "damage": outcome.damage,
        "armor": outcome.armor,
        "effective": outcome.effective,
        "hp_before": outcome.hp_before,
        "hp_after": outcome.hp_after,
        # 伤势状态来自插件的伤害模型；插件没有该概念时置 None，核心按 False 呈现。
        "major_wound": bool(outcome.major_wound),
        "dying": bool(outcome.dying),
        "unconscious": bool(outcome.unconscious),
        "dead": bool(outcome.dead),
        "note": outcome.note,
        "con_check": outcome.extra.get("con_check"),
    }
    # 插件可选的“受伤后”钩子（如专注检定）；核心只搬运返回的提示。
    notes: list[str] = []
    hook = getattr(ruleset, "on_damage_taken", None)
    if callable(hook) and outcome.effective > 0:
        try:
            hook_result = hook(
                combatant,
                outcome,
                rng=rng or _roller,
                settings=settings,
                combat=combat,
            )
        except TypeError:
            try:
                hook_result = hook(combatant, outcome, rng=rng or _roller, settings=settings)
            except Exception:  # noqa: BLE001 - 受伤钩子不能击穿伤害结算
                hook_result = None
        except Exception:  # noqa: BLE001
            hook_result = None
        if isinstance(hook_result, str):
            notes.append(hook_result)
        elif isinstance(hook_result, (list, tuple)):
            notes.extend(str(item) for item in hook_result if str(item or "").strip())
        elif isinstance(hook_result, dict):
            notes.extend(
                str(item) for item in hook_result.get("notes") or [] if str(item or "").strip()
            )
    if notes:
        result["notes"] = notes
    # 瞄准跟踪：受伤即失去瞄准，不需要判断房规是否开启（未开启时字段本就不存在）。
    if outcome.effective > 0 and combatant.get("aiming"):
        combatant["aiming"] = False
        combatant["aim_declared_round"] = 0
        combatant["aim_lost_reason"] = "受伤"
    if persist:
        _persist_player_state(context, combatant)
    return result


def _format_damage_result(target: str, result: dict[str, Any]) -> str:
    text = (
        f"{target} 受到 {result['effective']} 点伤害"
        f"（原伤害 {result['damage']}，护甲 {result['armor']}），HP {result['hp_before']}→{result['hp_after']}"
    )
    if result.get("major_wound"):
        text += "，触发重伤"
    if result.get("con_check"):
        check = result["con_check"]
        text += f"，重伤体质检定 d100={check['roll']} / {check['value']}（{check['level']}）"
    if result.get("dead"):
        text += "，死亡"
    elif result.get("dying"):
        text += "，陷入濒死"
    elif result.get("unconscious"):
        text += "，昏迷"
    if result.get("note"):
        text += f"；{result['note']}"
    for note in result.get("notes") or []:
        text += f"；{note}"
    return text


# ---------------------------------------------------------------------------
# 工具实现
# ---------------------------------------------------------------------------
def _prepare_combatant(
    combatant: dict[str, Any],
    context: Any,
    settings: CombatSettings,
    ruleset: Any,
    *,
    module: dict[str, Any] | None = None,
) -> None:
    """让规则集把角色卡/数据包映射成自己的战斗者字段。

    来自剧本模块的参与者优先走规则集的可选
    ``prepare_combatant_from_module``；未声明该钩子的规则集（如 CoC7）继续
    走原有准备逻辑。核心只转交模块原文，不解释任何规则字段。
    """
    if module is not None:
        prepare_module = getattr(ruleset, "prepare_combatant_from_module", None)
        if callable(prepare_module):
            prepare_module(combatant, module, settings=settings)
            return
    prepare = getattr(ruleset, "prepare_combatant", None)
    if callable(prepare):
        prepare(
            combatant,
            card=_player_card(combatant, context),
            settings=settings,
        )
        return
    combatant["fighting"] = _resolve_skill_value(
        combatant,
        _player_card(combatant, context),
        names=skill_names("melee", settings.ruleset_id),
        default=25,
    )[0]


def start_combat(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    if not getattr(context, "room_dir", None):
        return {"error": "combat tools require a room context"}
    raw = arguments.get("participants")
    entries = raw if isinstance(raw, list) else []
    combatants: dict[str, Any] = {}
    # 剧本模块原文只转交给声明了对应钩子的规则集，不写入战斗状态。
    combatant_modules: dict[str, dict[str, Any]] = {}
    # B1：NPC 体格 / 伤害加值按本场战斗的规则集解析（不跟随进程默认）。
    settings = _combat_settings(context)
    combat_ruleset_id = settings.ruleset_id
    try:
        module_refs = arguments.get("module_ids")
        refs = [str(item).strip() for item in module_refs] if isinstance(module_refs, list) else []
        if arguments.get("module_id"):
            refs.insert(0, _as_text(arguments.get("module_id")))
        for module_id in refs:
            module = _scenario_module(context, module_id)
            if not module:
                return {"error": f"scenario module {module_id} was not found"}
            spec = _module_combat_spec(module)
            if not spec["module_id"]:
                spec["module_id"] = module_id
            combatant = _combatant_from_spec(spec, combat_ruleset_id)
            key = _unique_name(combatants, combatant["name"])
            combatant["name"] = key
            combatants[key] = combatant
            combatant_modules[key] = module
        if entries:
            for entry in entries:
                module_id = _as_text(entry.get("module_id")) if isinstance(entry, dict) else ""
                if module_id:
                    module = _scenario_module(context, module_id)
                    if not module:
                        return {"error": f"scenario module {module_id} was not found"}
                    spec = _module_combat_spec(module)
                    if not spec["module_id"]:
                        spec["module_id"] = module_id
                    for key in ("name", "side", "hp"):
                        value = entry.get(key)
                        if value not in (None, ""):
                            spec[key] = value
                    combatant = _combatant_from_spec(spec, combat_ruleset_id)
                    key = _unique_name(combatants, combatant["name"])
                    combatant["name"] = key
                    combatants[key] = combatant
                    combatant_modules[key] = module
                elif isinstance(entry, dict) and _is_npc_entry(entry):
                    combatant = _combatant_from_spec(entry, combat_ruleset_id)
                    key = _unique_name(combatants, combatant["name"])
                    combatant["name"] = key
                    combatants[key] = combatant
                else:
                    name = entry if isinstance(entry, str) else _as_text(entry.get("name") or entry.get("player_name"))
                    member = _find_member(name, context)
                    if not member:
                        return {"error": f"player {name} was not found in current room"}
                    combatant = _combatant_from_member(member, combat_ruleset_id)
                    key = _unique_name(combatants, combatant["name"])
                    combatant["name"] = key
                    combatants[key] = combatant
        elif not refs:
            members = context.room_info().get("members")
            for member in members if isinstance(members, list) else []:
                if not isinstance(member, dict) or not isinstance(member.get("character_card"), dict):
                    continue
                if member.get("is_active", True) is False or member.get("status", "active") == "removed":
                    continue
                combatant = _combatant_from_member(member, combat_ruleset_id)
                key = _unique_name(combatants, combatant["name"])
                combatant["name"] = key
                combatants[key] = combatant
    except ValueError as exc:
        return {"error": str(exc)}
    if not combatants:
        return {"error": "没有可加入战斗的参与者（请传入 participants 或确保房间成员已绑定角色卡）"}

    ruleset = get_ruleset(settings.ruleset_id)
    surprised_names = [str(name).strip() for name in arguments.get("surprised") or [] if str(name).strip()]
    surprised_set = set(surprised_names)
    for combatant in combatants.values():
        combatant["ruleset"] = ruleset.ruleset_id
        try:
            _prepare_combatant(
                combatant,
                context,
                settings,
                ruleset,
                module=combatant_modules.get(str(combatant.get("name") or "")),
            )
        except ValueError as exc:
            return {"error": str(exc)}
        # 先攻掷骰期间把「被突袭」作为中性标记交给规则集，掷完立刻移除，
        # 不写入战斗状态；规则集按自己的房规决定它是否影响先攻。
        if str(combatant.get("name") or "") in surprised_set:
            combatant["surprised"] = True
        try:
            combatant["initiative"] = ruleset.roll_initiative(combatant, _roller, settings)
        finally:
            combatant.pop("surprised", None)

    if arguments.get("initiative_check"):
        # 可选先攻检定（p105）：大成功首次攻击 1 奖励骰，大失败失去首次攻击。
        # 掷骰与成功等级带都按本场战斗的规则集解析（B1 显式传递）。
        combat_ruleset_id = str(ruleset.ruleset_id or "")
        critical, fumble = _context_thresholds(context)
        for combatant in combatants.values():
            roll, _ = _percentile_roll(_roller, ruleset_id=combat_ruleset_id)
            level = _success_level(
                roll,
                max(1, int(combatant.get("dex") or 1)),
                critical,
                fumble,
                ruleset_id=combat_ruleset_id,
            )
            # 先攻检定的数值合成是规则集语义（等级带排序如何折叠进先攻值），
            # 经 ``combat.registry.initiative_score`` 查询；缺省退「等级×1000+DEX」。
            combatant["initiative"] = initiative_score(
                level, int(combatant.get("dex") or 0), combat_ruleset_id
            )
            combatant["initiative_roll"] = roll
            if level == "critical":
                combatant["first_attack_bonus"] = 1
            elif level == "fumble":
                combatant["lost_first_action"] = True

    order = sorted(
        combatants.keys(),
        key=lambda name: (
            -int(combatants[name].get("initiative") or 0),
            -int(ruleset.initiative_tiebreak(combatants[name]) or 0),
            -int(combatants[name].get("dex") or 0),
        ),
    )
    combat = {
        "active": True,
        "id": uuid4().hex,
        "round": 1,
        "turn": 0,
        "order": order,
        "combatants": combatants,
        "surprised": [str(name) for name in arguments.get("surprised") or [] if str(name).strip()],
        "ruleset": ruleset.ruleset_id,
        "started_at": _timestamp(),
        "log": [],
    }
    # 上一场战斗可能因提前结束留下按回合到期的毒剂；新战斗一律清掉，避免旧毒
    # 打到相同轮数时误触发。条目自带 combat_id，这里再兜一层。
    try:
        from trpg_server import room_poison

        dropped = room_poison.drop_round_entries(context.room_dir)
        if dropped:
            _append_log(combat, f"已清理上一场战斗遗留的 {dropped} 条回合制毒剂。", context)
    except Exception:  # noqa: BLE001 - 清理失败不能阻止开战
        logger.exception("清理上一场战斗遗留的回合制毒剂失败")
    _scheduler_instance = _scheduler(combat, context)
    for text in _scheduler_instance.begin_round(combat):
        _append_log(combat, text, context)
    for text in _scheduler_instance.start_turn(combat):
        _append_log(combat, text, context)
    _append_log(combat, "战斗开始：" + " → ".join(order), context)
    if order and _areas_enabled(context):
        combat.setdefault("_area_turn_starts", []).append(
            {"actor": str(order[int(combat.get("turn") or 0)]), "round": 1}
        )
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    summary = (
        f"战斗开始，第 1 轮。先攻顺序："
        + " → ".join(f"{item['name']}(DEX {item['dex']})" for item in state["order"])
        + f"。当前行动者：{state['current']}。"
    )
    return {**state, "summary": summary}


def join_combat(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """战斗中追加一名参与者，并按先攻插入顺序；不重置其他人的本轮状态。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    settings = _combat_settings(context)
    ruleset = _combat_ruleset(combat, settings)
    source_module: dict[str, Any] | None = None
    try:
        module_id = _as_text(arguments.get("module_id"))
        raw = arguments.get("participant")
        if module_id:
            module = _scenario_module(context, module_id)
            if not module:
                return {"error": f"scenario module {module_id} was not found"}
            spec = _module_combat_spec(module)
            if not spec["module_id"]:
                spec["module_id"] = module_id
            combatant = _combatant_from_spec(spec, settings.ruleset_id)
            source_module = module
        elif isinstance(raw, dict) and (_is_npc_entry(raw) or raw.get("dex") or raw.get("hp")):
            combatant = _combatant_from_spec(raw, settings.ruleset_id)
        else:
            name = raw if isinstance(raw, str) else _as_text((raw or {}).get("name") if isinstance(raw, dict) else "")
            if not name:
                return {"error": "participant 必须是房间成员名、NPC 定义或给出 module_id"}
            member = _find_member(name, context)
            if not member:
                return {"error": f"player {name} was not found in current room"}
            existing_ids = {
                item.get("user_id")
                for item in (combat.get("combatants") or {}).values()
                if isinstance(item, dict)
            }
            if member.get("user_id") in existing_ids:
                return {"error": f"{name} 已经在战斗中"}
            combatant = _combatant_from_member(member, settings.ruleset_id)
    except ValueError as exc:
        return {"error": str(exc)}

    combatants = combat.setdefault("combatants", {})
    key = _unique_name(combatants, combatant["name"])
    combatant["name"] = key
    combatant["ruleset"] = ruleset.ruleset_id
    try:
        _prepare_combatant(combatant, context, settings, ruleset, module=source_module)
    except ValueError as exc:
        return {"error": str(exc)}
    combatant["initiative"] = ruleset.roll_initiative(combatant, _roller, settings)
    if arguments.get("initiative_check"):
        # 加入者沿用本场战斗的规则集做先攻检定（B1 显式传递）。
        combat_ruleset_id = str(combat.get("ruleset") or settings.ruleset_id or "")
        critical, fumble = _context_thresholds(context)
        roll, _ = _percentile_roll(_roller, ruleset_id=combat_ruleset_id)
        level = _success_level(
            roll,
            max(1, int(combatant.get("dex") or 1)),
            critical,
            fumble,
            ruleset_id=combat_ruleset_id,
        )
        combatant["initiative"] = initiative_score(
            level, int(combatant.get("dex") or 0), combat_ruleset_id
        )
        combatant["initiative_roll"] = roll
        if level == "critical":
            combatant["first_attack_bonus"] = 1
        elif level == "fumble":
            combatant["lost_first_action"] = True
    # 只初始化新加入者的本轮行动经济，避免打断正在进行的轮次。
    combatant["actions_per_round"] = ruleset.actions_per_round(combatant, settings)
    combatant["actions_remaining"] = combatant["actions_per_round"]
    combatant["reactions_this_round"] = 0
    combatant["used_dodge"] = False
    combatant["used_counter"] = False
    combatant["disengaged"] = False
    combatant["damage_taken_this_round"] = 0
    _scheduler(combat, context).initialize_combatant(combatant)
    combatants[key] = combatant

    order = combat.setdefault("order", [])
    current = order[int(combat.get("turn") or 0)] if order else None
    insert_at = len(order)
    for index, existing in enumerate(order):
        other_initiative = int((combatants.get(existing) or {}).get("initiative") or 0)
        if other_initiative < int(combatant.get("initiative") or 0):
            insert_at = index
            break
    order.insert(insert_at, key)
    if current in order:
        combat["turn"] = order.index(current)
    _append_log(
        combat,
        f"{key} 加入战斗（先攻 {combatant.get('initiative')}，DEX {combatant.get('dex')}）。",
        context,
        actor=key,
    )
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    return {**state, "summary": f"{key} 加入先攻，当前行动者：{state['current']}。"}


def combat_state(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"active": False, "summary": "当前没有进行中的战斗。"}
    state = _combat_summary_state(combat)
    lines = [
        f"{item['name']}：HP {item['hp']}/{item['max_hp']}，{item['status']}"
        + ("（重伤）" if item.get("major_wound") else "")
        + ("（被突袭）" if item.get("surprised") else "")
        + ("（已闪避）" if item.get("used_dodge") else "")
        + ("（已反击）" if item.get("used_counter") else "")
        for item in state["order"]
    ]
    state["summary"] = f"第 {state['round']} 轮，当前行动者 {state['current']}；" + "；".join(lines)
    return state


def _surprised_set(combat: dict[str, Any]) -> set[str]:
    return {str(name).casefold() for name in combat.get("surprised") or [] if str(name).strip()}


def _is_surprised(combat: dict[str, Any], combatant: dict[str, Any]) -> bool:
    """第 1 轮内该角色是否处于被突袭状态。

    突袭是攻击修正，不是“突袭轮”：被突袭者仍然正常行动，只是首轮近战攻击
    对其自动成功或给攻击者奖励骰（p90-91，报告 §2.5）。
    """
    if int(combat.get("round") or 1) != 1:
        return False
    names = {str(combatant.get("name") or "").casefold()}
    names.update(str(item).casefold() for item in combatant.get("aliases") or [] if str(item).strip())
    return bool(names & _surprised_set(combat))


def _advance(
    combat: dict[str, Any],
    context: Any = None,
    *,
    consume_all: bool = False,
    settings: CombatSettings | None = None,
) -> dict[str, Any]:
    if not (combat.get("order") or []):
        return combat
    round_before = _as_int(combat.get("round"), 1)
    turn_before = _as_int(combat.get("turn"), 0)
    order_before = list(combat.get("order") or [])
    actor_before = order_before[turn_before] if 0 <= turn_before < len(order_before) else ""
    scheduler = _scheduler(combat, context, settings)
    for text in scheduler.advance(combat, consume_all=consume_all):
        _append_log(combat, text, context)
    round_after = _as_int(combat.get("round"), round_before)
    turn_after = _as_int(combat.get("turn"), 0)
    order_after = combat.get("order") or []
    actor_after = order_after[turn_after] if 0 <= turn_after < len(order_after) else ""
    if context is not None and getattr(context, "room_dir", None) and _areas_enabled(context):
        try:
            from trpg_server.workflows import areas as area_store

            if round_after > round_before:
                ticked = area_store.tick_areas(
                    context.room_dir, rounds=round_after - round_before
                )
                for area in ticked.get("expired") or []:
                    _append_log(
                        combat,
                        f"持续区域“{area.get('name')}”持续时间结束。",
                        context,
                    )
        except Exception:  # noqa: BLE001 - 区域推进失败不能阻断回合
            logger.exception("回合推进持续区域失败")
        if actor_after and (actor_after != actor_before or round_after != round_before):
            combat.setdefault("_area_turn_starts", []).append(
                {"actor": actor_after, "round": max(1, round_after)}
            )
    if context is not None:
        for text in _settle_due_poisons(combat, context, settings=settings):
            _append_log(combat, text, context)
        # 战斗外的毒剂队列同样按回合到期；结算本身已写房间日志，这里只进战斗面板。
        round_no = max(1, _as_int(combat.get("round"), 1))
        try:
            narrative = settle_narrative_poisons(
                getattr(context, "room_dir", None),
                round_no=round_no,
                combat=combat,
                combat_id=combat.get("id"),
                room_id=getattr(context, "room_id", None),
                context=context,
                save_combat=False,
            )
        except Exception:  # noqa: BLE001 - 毒剂结算失败不能阻断回合推进
            logger.exception("回合推进结算战斗外毒剂失败")
            narrative = {}
        for text in narrative.get("messages") or []:
            _append_log(combat, text, context, mirror=False)
    return combat


def next_turn(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    combat = _advance(combat, context, consume_all=True)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    summary = f"进入第 {state['round']} 轮，当前行动者：{state['current']}。"
    return {**state, "summary": summary}


def _blocked_by_major_wound(
    context: Any,
    actor: dict[str, Any],
    settings: CombatSettings | None = None,
) -> str | None:
    """房规把重伤设为“无法行动”时，所有显著行动都要被拦住。"""
    settings = settings or _combat_settings(context)
    if settings.major_wound_penalty == "cannot_act" and actor.get("major_wound"):
        return f"{actor.get('name')} 身负重伤，按房规无法行动"
    return None


def delay_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """延迟到本轮末尾行动；若已经是本轮最后一人，则本轮不再行动（p86）。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    order = combat.get("order") or []
    turn = int(combat.get("turn") or 0)
    if not order or not 0 <= turn < len(order):
        return {"error": "当前没有可延迟的行动者"}
    settings = _combat_settings(context)
    actor = (combat.get("combatants") or {}).get(order[turn]) or {}
    blocked = _blocked_by_major_wound(context, actor, settings)
    if blocked:
        return {"error": blocked}
    if turn >= len(order) - 1:
        _append_log(combat, f"{actor.get('name')} 已无更晚的顺位，本轮放弃行动。", context)
        actor["actions_remaining"] = 0
        _advance(combat, context, consume_all=True, settings=settings)
    else:
        name = order.pop(turn)
        order.append(name)
        combat["order"] = order
        combat["turn"] = turn
        _append_log(combat, f"{actor.get('name')} 延迟到本轮末尾。", context)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    return {**state, "summary": f"{actor.get('name')} 延迟行动，当前行动者：{state['current']}。"}


def disengage_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """脱离近战：本轮标记为已脱离，不再被近战缠住（p91）。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    actor_name = _as_text(arguments.get("actor")) or str((combat.get("order") or [""])[int(combat.get("turn") or 0)])
    actor = _resolve_combatant(combat, actor_name)
    if not actor:
        return {"error": f"actor {actor_name} 不在当前战斗中"}
    settings = _combat_settings(context)
    blocked = _blocked_by_major_wound(context, actor, settings)
    if blocked:
        return {"error": blocked}
    if actor.get("disengaged"):
        return {"error": f"{actor.get('name')} 本轮已经脱离近战"}
    actor["disengaged"] = True
    # 瞄准跟踪：移动（脱离近战）会失去瞄准。
    if actor.get("aiming"):
        actor["aiming"] = False
        actor["aim_declared_round"] = 0
        actor["aim_lost_reason"] = "移动"
    _append_log(combat, f"{actor.get('name')} 脱离近战。", context)
    _advance(combat, context, consume_all=True, settings=settings)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    return {**state, "summary": f"{actor.get('name')} 脱离近战，当前行动者：{state['current']}。"}


def reload_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """装填/换弹：把指定武器弹药补满，消耗本轮行动（p97）。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    actor_name = _as_text(arguments.get("actor")) or str((combat.get("order") or [""])[int(combat.get("turn") or 0)])
    actor = _resolve_combatant(combat, actor_name)
    if not actor:
        return {"error": f"actor {actor_name} 不在当前战斗中"}
    settings = _combat_settings(context)
    blocked = _blocked_by_major_wound(context, actor, settings)
    if blocked:
        return {"error": blocked}
    card = _player_card(actor, context)
    weapon_name = _as_text(arguments.get("weapon"))
    weapon = _find_weapon(actor, card, weapon_name) if weapon_name else None
    if weapon is None:
        for row in _weapon_rows(actor, card):
            rules = weapon_catalog.weapon_rules(row)
            if rules.get("ammoCapacity"):
                weapon = row
                break
    if weapon is None:
        return {"error": "没有可装填的远程武器"}
    rules = weapon_catalog.weapon_rules(weapon)
    capacity = rules.get("ammoCapacity")
    if not capacity:
        return {"error": f"{weapon.get('name')} 没有弹匣容量"}
    key = str(weapon.get("name") or "")
    ammo = actor.get("ammo") if isinstance(actor.get("ammo"), dict) else {}
    actor["ammo"] = {**ammo, key: int(capacity)}
    _append_log(combat, f"{actor.get('name')} 为{key}装填（{capacity} 发）。", context)
    _advance(combat, context, consume_all=True, settings=settings)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    return {**state, "summary": f"{key} 已装填，当前行动者：{state['current']}。"}


def ready_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """准备武器：按房规决定是否消耗行动；准备后射击先攻按 DEX+50（p96）。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    actor_name = _as_text(arguments.get("actor")) or str((combat.get("order") or [""])[int(combat.get("turn") or 0)])
    actor = _resolve_combatant(combat, actor_name)
    if not actor:
        return {"error": f"actor {actor_name} 不在当前战斗中"}
    settings = _combat_settings(context)
    blocked = _blocked_by_major_wound(context, actor, settings)
    if blocked:
        return {"error": blocked}
    actor["ready_weapon"] = True
    cost = settings.ready_weapon_cost
    if cost in {"action", "round"}:
        _advance(combat, context, consume_all=True, settings=settings)
    _append_log(combat, f"{actor.get('name')} 准备武器（耗时：{cost}）。", context)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    return {**state, "summary": f"{actor.get('name')} 已准备武器，当前行动者：{state['current']}。"}


def cast_spell(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """战斗内施法：结算时序、MP/SAN 消耗与打断状态，具体效果交给 KP/内容层。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    caster_name = _as_text(arguments.get("caster")) or str((combat.get("order") or [""])[int(combat.get("turn") or 0)])
    caster = _resolve_combatant(combat, caster_name)
    if not caster:
        return {"error": f"caster {caster_name} 不在当前战斗中"}
    settings = _combat_settings(context)
    blocked = _blocked_by_major_wound(context, caster, settings)
    if blocked:
        return {"error": blocked}
    spell = _as_text(arguments.get("spell")) or "未命名法术"
    cast_time = _as_text(arguments.get("cast_time"), "instant").lower()
    if cast_time not in {"instant", "one_round", "two_rounds"}:
        return {"error": "cast_time 只能是 instant、one_round 或 two_rounds"}
    mp_cost = max(0, _as_int(arguments.get("mp_cost"), 0))
    san_cost = max(0, _as_int(arguments.get("san_cost"), 0))
    ruleset = _combat_ruleset(combat, settings)
    damage_before = int(caster.get("damage_taken_this_round") or 0)

    # 先付费：即使被打断，MP 与 SAN 也不退（p206）。资源扣除交给插件，
    # 这样换规则书时法术位/职业资源可以按各自的语义处理。
    # 理智是规则集声明的资源（san 槽位）：规则集没有理智概念的房间跳过这笔
    # SAN 扣除，不凭空给战斗者造出 CoC 的 san 字段。
    mp_result = ruleset.spend_resource(caster, "mp", mp_cost)
    if _sanity_slot(str(combat.get("ruleset") or settings.ruleset_id or "")) is not None:
        ruleset.spend_resource(caster, "san", san_cost)
    # 法术消耗（MP/SAN）同样要进入房间快照与统一写回链，不能只改战斗内对象。
    _persist_player_state(context, caster)
    overflow = int(mp_result.get("overflow") or 0)
    overflow_result = None
    overflow_applied = 0
    if overflow:
        overflow_result = _apply_damage(
            context, caster, overflow, ignore_armor=True, settings=settings
        )
        # 自己的 MP 溢出代价不算“被外力打断”，从打断判定里剔除。
        overflow_applied = int(overflow_result.get("effective") or 0)
    damage_after = int(caster.get("damage_taken_this_round") or 0)
    external_damage = damage_after - damage_before - overflow_applied
    timing = ruleset.spell_timing(cast_time, int(caster.get("dex") or 0))
    resolve_round = int(combat.get("round") or 1) + int(timing.get("round_offset") or 0)
    interrupted = False
    if settings.cast_interrupt == "any_damage" and (damage_before > 0 or external_damage > 0):
        interrupted = True
    elif settings.cast_interrupt == "never":
        interrupted = False
    needs_keeper_decision = settings.cast_interrupt == "keeper"
    record = {
        "caster": caster.get("name"),
        "spell": spell,
        "cast_time": cast_time,
        "resolve_round": resolve_round,
        "resolve_dex": timing.get("dex"),
        "mp_cost": mp_cost,
        "san_cost": san_cost,
        "interrupted": interrupted,
    }
    combat.setdefault("casting", []).append(record)
    _append_log(
        combat,
        f"{caster.get('name')} 施放{spell}（{cast_time}，MP {mp_cost}，SAN {san_cost}），"
        f"预计第 {resolve_round} 轮 DEX {timing.get('dex')} 生效。",
        context,
        actor=caster.get("name"),
    )
    _advance(combat, context, consume_all=True, settings=settings)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    parts = [f"{caster.get('name')} 施放{spell}"]
    if interrupted:
        parts.append("施法被打断，但 MP/SAN 已消耗")
    elif needs_keeper_decision:
        parts.append("是否被打断由 KP 裁定")
    if overflow_result:
        parts.append(f"MP 不足，溢出 {overflow} 点直接扣除 HP")
    parts.append(f"当前行动者：{state['current']}")
    return {
        **state,
        "spell": record,
        "interrupted": interrupted,
        "needs_keeper_decision": needs_keeper_decision,
        "mp_overflow_damage": overflow_result,
        "summary": "；".join(parts) + "。",
    }


def _opposed_rolls(
    context: Any,
    attacker_value: int,
    defender_value: int,
    *,
    bonus: int = 0,
    penalty: int = 0,
    ruleset_id: str | None = None,
):
    """近战对抗掷骰；骰子策略与成功等级带按 ``ruleset_id`` 解析（B1）。"""
    critical, fumble = _context_thresholds(context)
    attack_roll, attack_candidates = _percentile_roll(_roller, bonus, penalty, ruleset_id)
    defense_roll, defense_candidates = _percentile_roll(_roller, ruleset_id=ruleset_id)
    attack_level = _success_level(
        attack_roll, max(1, attacker_value), critical, fumble, ruleset_id=ruleset_id
    )
    defense_level = _success_level(
        defense_roll, max(1, defender_value), critical, fumble, ruleset_id=ruleset_id
    )
    return {
        "attack_roll": attack_roll,
        "attack_candidates": attack_candidates,
        "attack_level": attack_level,
        "defense_roll": defense_roll,
        "defense_candidates": defense_candidates,
        "defense_level": defense_level,
    }


class _ActionContext:
    """续跑攻击时重建最小的房间上下文，不依赖原请求对象。"""

    def __init__(self, room_dir: Any, room_id: str, info: dict[str, Any]):
        self.room_dir = room_dir
        self.room_id = room_id
        self.config_dir = Path(room_dir) / "config"
        self.scenarios_dir = Path(room_dir) / "scenarios"
        self.user_id = 0
        self.agent_id = ""
        self._info = info

    def room_info(self) -> dict[str, Any]:
        return self._info


def _available_slot_level(combatant: dict[str, Any], minimum: int = 1) -> int:
    """返回最低可用法术位环阶；没有则返回 0。"""
    slots = combatant.get("spell_slots")
    if not isinstance(slots, dict):
        return 0
    for level in range(max(1, int(minimum or 1)), 10):
        row = slots.get(str(level))
        if isinstance(row, dict) and _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0) > 0:
            return level
    return 0


def _shield_candidate(target: dict[str, Any] | None) -> dict[str, Any] | None:
    """被攻击方能否使用护盾术：还有反应、认识 shield、还有一环以上法术位。"""
    if not isinstance(target, dict):
        return None
    if target.get("dead") or target.get("unconscious") or target.get("dying"):
        return None
    budget = target.get("budget") if isinstance(target.get("budget"), dict) else {}
    if _as_int(budget.get("reaction"), 0) <= 0:
        return None
    known = {
        str(item).strip().lower()
        for key in ("spells_known", "spells_prepared", "known_spells")
        for item in (target.get(key) or [])
    }
    if "shield" not in known:
        return None
    level = _available_slot_level(target)
    if level <= 0:
        return None
    return {
        "name": str(target.get("name") or ""),
        "is_player": bool(target.get("is_player")),
        "slot_level": level,
    }


def _pending_reaction_flow(room_dir: Any, candidate: str) -> dict[str, Any] | None:
    """目标是否已在某个反应窗口里等待；用于避免重复打开窗口。"""
    try:
        from trpg_server.workflows import reactions

        rows = reactions.pending_for(room_dir, candidate)
    except Exception:  # noqa: BLE001
        return None
    return rows[0] if rows else None


def _consume_spell_slot(combatant: dict[str, Any], level: int) -> None:
    slots = combatant.setdefault("spell_slots", {})
    row = slots.get(str(level))
    if not isinstance(row, dict):
        row = {"max": 1, "used": 0}
        slots[str(level)] = row
    row["used"] = _as_int(row.get("used"), 0) + 1


def _finalize_attack(
    context: Any,
    combat: dict[str, Any],
    attacker: dict[str, Any],
    target: dict[str, Any],
    outcome: Any,
    scheduler: TurnScheduler,
    slot: str,
) -> dict[str, Any]:
    """把一次攻击结果落地：扣预算、写日志、同步专注、保存状态。"""
    if not isinstance(outcome, dict):
        return {"error": "规则集返回了无法识别的攻击结果"}
    if outcome.get("error"):
        return outcome
    if scheduler.budget_of(attacker):
        rem_extra = max(0, _as_int(attacker.get("attacks_remaining_in_action"), 0))
        if slot == "action" and rem_extra > 0:
            attacker["attacks_remaining_in_action"] = rem_extra - 1
        else:
            scheduler.spend_budget(attacker, slot, 1)
            if slot == "action":
                extra_total = max(1, _as_int(attacker.get("extra_attacks"), 1))
                if extra_total > 1:
                    attacker["attacks_remaining_in_action"] = extra_total - 1
    summary = str(outcome.get("summary") or "")
    dmg = outcome.get("damage") if isinstance(outcome.get("damage"), dict) else {}
    combat["last_event"] = {
        "id": uuid4().hex[:12],
        "time": _timestamp(),
        "kind": "attack",
        "attacker": str(attacker.get("name") or ""),
        "target": str(target.get("name") or ""),
        "weapon": str(outcome.get("weapon") or ""),
        "hit": bool(outcome.get("success")),
        "critical": bool(outcome.get("critical")),
        "natural": outcome.get("natural"),
        "total": outcome.get("total"),
        "target_ac": outcome.get("target_ac"),
        "damage": dmg.get("effective") if dmg else 0,
        "damage_type": str(dmg.get("damage_type") or ""),
        "dead": bool(dmg.get("dead")),
        "dying": bool(dmg.get("dying")),
        "resistance": bool(dmg.get("resistance")),
        "vulnerability": bool(dmg.get("vulnerability")),
        "immunity": bool(dmg.get("immunity")),
        "cues": dict(outcome.get("cues")) if isinstance(outcome.get("cues"), dict) else {},
        "summary": summary[:300],
    }
    if summary:
        _append_log(combat, summary, context, mirror=False)
    from trpg_server.workflows import concentration

    concentration.sync(context.room_dir, concentration.holders_from_combat(combat))
    _save_combat(context, combat)
    result = dict(outcome)
    if summary:
        result["visible_message"] = _result_message(
            summary,
            "combat.attack",
            check_type="combat_attack",
            attacker=attacker.get("name"),
            target=target.get("name"),
            extra_metadata={
                "dice_roll": _dice_roll_metadata(
                    result,
                    mode="d20",
                    check_name=str(result.get("weapon") or "攻击"),
                    target=result.get("target_ac"),
                    roller=str(attacker.get("name") or ""),
                ),
                # 数值链：攻击式 → total vs AC → 命中/未命中 → 伤害 → HP a→b。
                **_chain_extra(result),
            },
        )
        _log_roll_result(
            result,
            context,
            tool_name="combat.attack",
            actor=str(attacker.get("name") or ""),
        )
    return result


def _finish_attack_steps(
    flow: dict[str, Any],
    result: dict[str, Any],
    *,
    shield_used: bool = False,
    ac_bonus: int = 0,
    slot_level: int = 0,
) -> None:
    from trpg_server.workflows.model import stamp

    for step in flow.get("steps") or []:
        if not isinstance(step, dict):
            continue
        step_id = str(step.get("id") or "")
        if step_id not in {"attack", "damage"}:
            continue
        if str(step.get("status")) not in {"pending", "running"}:
            continue
        step["status"] = "completed"
        step["finished_at"] = stamp()
        if step_id == "attack":
            step["result"] = {
                **{key: value for key, value in result.items() if key != "visible_message"},
                "shield_used": bool(shield_used),
                "shield_ac_bonus": int(ac_bonus),
                "shield_slot_level": int(slot_level),
            }
        else:
            step["result"] = {
                "damage": result.get("damage"),
                "success": bool(result.get("success")),
                "shield_used": bool(shield_used),
            }


def _attack_after_reaction(room_dir: Any, flow: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """护盾术窗口收束后继续攻击。

    接受时以 +5 AC 重算这次命中（原本命中可能变为未命中），并消耗目标反应
    与法术位；拒绝或超时则按同一颗骰子的原结果结算。重复接受由幂等键与
    可用性复检共同兜住，不会二次扣位。
    """
    from trpg_server.room_rules import load_room_info
    from trpg_server.workflows import reactions

    metadata = flow.get("metadata") if isinstance(flow.get("metadata"), dict) else {}
    guard_notes = [str(item) for item in metadata.get("guard_notes") or [] if str(item or "").strip()]
    info = load_room_info(room_dir)
    context = _ActionContext(room_dir, str(flow.get("room_id") or ""), info)
    combat = _load_combat(context)
    if not combat:
        raise RuntimeError("反应结束后找不到战斗状态")
    attacker = _resolve_combatant(combat, metadata.get("attacker"))
    target = _resolve_combatant(combat, metadata.get("target"))
    if attacker is None or target is None:
        raise RuntimeError("反应结束后找不到攻击双方")
    settings = _combat_settings(context)
    ruleset = _combat_ruleset(combat, settings)
    resolver = getattr(ruleset, "resolve_attack_action", None)
    if not callable(resolver):
        raise RuntimeError("当前规则集没有攻击结算能力")

    target_name = str(target.get("name") or "")
    reacted = reactions.counter_used(flow) == target_name
    chosen_reaction = ""
    chosen_slot_override = 0
    if reacted:
        step_key = reactions.reaction_step_id(target_name)
        for st in flow.get("steps") or []:
            if isinstance(st, dict) and str(st.get("id")) == step_key:
                sres = st.get("result") if isinstance(st.get("result"), dict) else {}
                chosen_reaction = str(sres.get("reaction") or sres.get("option") or "").strip().lower()
                chosen_slot_override = _as_int(sres.get("slot_level"), 0)
                break
    reaction_options = [
        opt for opt in (metadata.get("reaction_options") or []) if isinstance(opt, dict)
    ]
    if reacted and not chosen_reaction:
        chosen_reaction = str(
            (reaction_options[0].get("id") if reaction_options else metadata.get("reaction")) or "shield"
        ).strip().lower()
    matched_opt = next(
        (opt for opt in reaction_options if str(opt.get("id") or "").strip().lower() == chosen_reaction),
        {},
    )
    if reacted:
        allowed_ids = {
            str(opt.get("id") or "").strip().lower()
            for opt in reaction_options
            if str(opt.get("id") or "").strip()
        }
        if allowed_ids and chosen_reaction not in allowed_ids:
            reacted = False
        elif not allowed_ids and metadata.get("reaction"):
            if chosen_reaction != str(metadata.get("reaction") or "").strip().lower():
                reacted = False
    shield_used = False
    reaction_used_id = ""
    ac_bonus = 0
    slot_level = 0
    damage_multiplier = 1.0
    temp_resist_type = ""
    reaction_state: dict[str, Any] = {}
    if reacted:
        react_scheduler = _scheduler(combat, context, settings)
        apply_hook = getattr(ruleset, "apply_attack_reaction", None)
        if callable(apply_hook):
            reaction_state = dict(
                apply_hook(
                    target,
                    chosen_reaction,
                    metadata=metadata,
                    matched_option=matched_opt,
                    slot_override=chosen_slot_override,
                    scheduler=react_scheduler,
                )
                or {}
            )
            shield_used = bool(reaction_state.get("shield_used"))
            reaction_used_id = str(reaction_state.get("reaction_used") or "")
            ac_bonus = _as_int(reaction_state.get("ac_bonus"), 0)
            slot_level = _as_int(reaction_state.get("slot_level"), 0)
            try:
                damage_multiplier = float(reaction_state.get("damage_multiplier", 1.0))
            except (TypeError, ValueError):
                damage_multiplier = 1.0
            temp_resist_type = str(reaction_state.get("temp_resist_type") or "")
            log_line = str(reaction_state.get("log") or "").strip()
            if log_line:
                _append_log(combat, log_line, context)
        else:
            # 规则无关最小兜底：仅用于未实现 apply_attack_reaction 的测试桩规则集。
            budget = target.get("budget") if isinstance(target.get("budget"), dict) else {}
            has_react = _as_int(budget.get("reaction"), 0) > 0
            min_lv = chosen_slot_override or _as_int(matched_opt.get("slot_level"), _as_int(metadata.get("reaction_slot_level"), 0))
            level = _available_slot_level(target, min_lv) if min_lv > 0 else 0
            if has_react and (min_lv <= 0 or level > 0):
                reaction_used_id = chosen_reaction
                ac_bonus = _as_int(matched_opt.get("ac_bonus"), 5 if chosen_reaction == "shield" else 0)
                shield_used = chosen_reaction == "shield"
                slot_level = level
                if react_scheduler.budget_of(target):
                    react_scheduler.spend_budget(target, "reaction", 1)
                if level > 0:
                    _consume_spell_slot(target, level)
                _append_log(
                    combat,
                    f"{target_name} 触发反应 {chosen_reaction}（AC +{ac_bonus}）。",
                    context,
                )
            else:
                _append_log(combat, f"{target_name} 的反应未能生效：反应或资源已不可用。", context)

    action = dict(metadata.get("action") or {})
    action["attack_rolls"] = list(metadata.get("attack_rolls") or [])
    action["attack_roll"] = _as_int(metadata.get("attack_roll"), 0)
    scheduler = _scheduler(combat, context, settings)
    extra_kwargs: dict[str, Any] = {}
    if damage_multiplier != 1.0:
        extra_kwargs["damage_multiplier"] = damage_multiplier
    if temp_resist_type:
        extra_kwargs["temp_resist_type"] = temp_resist_type
    outcome = resolver(
        attacker,
        target,
        action,
        attacker_card=_player_card(attacker, context),
        target_card=_player_card(target, context),
        rng=_roller,
        settings=settings,
        combat=combat,
        ac_bonus=ac_bonus,
        **extra_kwargs,
    )
    after_hook = getattr(ruleset, "after_attack_reaction_resolved", None)
    if callable(after_hook) and reaction_state:
        after_hook(target, reaction_state, outcome=outcome)
    result = _finalize_attack(
        context,
        combat,
        attacker,
        target,
        outcome,
        scheduler,
        str(metadata.get("slot") or "action"),
    )
    if result.get("error"):
        raise RuntimeError(str(result.get("error")))
    if guard_notes:
        result["guard_notes"] = list(guard_notes)
    _finish_attack_steps(
        flow,
        result,
        shield_used=shield_used,
        ac_bonus=ac_bonus,
        slot_level=slot_level,
    )
    return {
        **{key: value for key, value in result.items() if key != "visible_message"},
        "shield_used": bool(shield_used),
        "reaction_used": reaction_used_id,
        "shield_ac_bonus": int(ac_bonus),
        "shield_slot_level": int(slot_level),
        "damage_multiplier": damage_multiplier,
    }


def _attack_d20(
    combat: dict[str, Any],
    attacker: dict[str, Any],
    target: dict[str, Any],
    arguments: dict[str, Any],
    context: Any,
    settings: CombatSettings,
    ruleset: Any,
) -> dict[str, Any]:
    """把整次 d20 攻击交给规则集；核心只做预算、日志与保存。

    攻击与伤害是一个服务端工作流：同一次攻击带流程 id 与幂等键，重复提交
    只返回上次结果，不会再次扣预算或二次伤害。
    """
    resolver = getattr(ruleset, "resolve_attack_action", None)
    if not callable(resolver):
        return {"error": "该规则集声明了 d20 攻击，但没有实现 resolve_attack_action"}
    from trpg_server.workflows.actions import (
        STEP_ATTACK,
        action_steps,
        executor_type_for,
        flow_result,
        prior_flow,
        run_flow_action,
    )

    slot = _as_text(arguments.get("slot") or arguments.get("action_slot") or "action").lower()
    request_key = _as_text(
        arguments.get("request_id")
        or arguments.get("idempotency_key")
        or arguments.get("requestId")
    )
    if not request_key:
        # AI 未显式传幂等键时，用同一回合/攻击者/目标/武器/槽位生成稳定键，
        # 保证重试命中同一流程；额外攻击剩余次数变化时自动区分键。
        turn_key = f"{_as_int(combat.get('round'), 1)}:{_as_int(combat.get('turn'), 0)}"
        ea_rem = max(0, _as_int(attacker.get("attacks_remaining_in_action"), 0))
        key_parts = [
            turn_key,
            str(attacker.get("name") or ""),
            str(target.get("name") or ""),
            _as_text(
                arguments.get("weapon")
                or arguments.get("weapon_id")
                or arguments.get("weapon_name")
                or ""
            ),
            slot,
        ]
        if slot == "action" and ea_rem > 0:
            key_parts.append(f"ea{ea_rem}")
        request_key = "attack:" + ":".join(key_parts)
    room_dir = getattr(context, "room_dir", None)
    # 幂等重试必须在校验预算之前命中：第一次攻击已经花掉动作，不能因此报错。
    existing = prior_flow(room_dir, request_key, STEP_ATTACK)
    if existing is not None:
        flow_existing, cached = existing
        if isinstance(cached, dict):
            return {
                **cached,
                "workflow": {
                    "id": flow_existing.get("id"),
                    "status": flow_existing.get("status"),
                    "duplicate": True,
                },
            }
        awaiting = [
            str(step.get("id")).split(":", 1)[1]
            for step in flow_existing.get("steps") or []
            if str(step.get("id") or "").startswith("reaction:")
            and str(step.get("status")) == "waiting"
        ]
        if awaiting:
            return {
                **_combat_summary_state(combat),
                "status": "awaiting_reaction",
                "summary": "该攻击正在等待反应决定，重复提交不会再次结算。",
                "awaiting": awaiting,
                "workflow": {
                    "id": flow_existing.get("id"),
                    "status": flow_existing.get("status"),
                    "duplicate": True,
                },
            }
        continuation = flow_existing.get("continuation_result")
        if isinstance(continuation, dict):
            return {
                **continuation,
                "workflow": {
                    "id": flow_existing.get("id"),
                    "status": flow_existing.get("status"),
                    "duplicate": True,
                },
            }
    scheduler = _scheduler(combat, context, settings)
    action: dict[str, Any] = dict(arguments)
    budget = scheduler.budget_of(attacker)
    has_extra_attack = slot == "action" and _as_int(attacker.get("attacks_remaining_in_action"), 0) > 0
    if budget and int(budget.get(slot) or 0) <= 0 and not has_extra_attack:
        return {"error": f"{attacker.get('name')} 的 {slot} 行动额度已用完"}
    from trpg_server.workflows.guards import validate_action_report

    blocked, guard_notes = validate_action_report(
        room_dir,
        kind="attack",
        actor=str(attacker.get("name") or ""),
        targets=[str(target.get("name") or "")],
    )
    if blocked:
        return {"error": "；".join(blocked), "code": "workflow.blocked"}

    def resolve(flow: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
        outcome = resolver(
            attacker,
            target,
            action,
            attacker_card=_player_card(attacker, context),
            target_card=_player_card(target, context),
            rng=_roller,
            settings=settings,
            combat=combat,
        )
        result = _finalize_attack(context, combat, attacker, target, outcome, scheduler, slot)
        if guard_notes and isinstance(result, dict):
            result["guard_notes"] = list(guard_notes)
        return result

    if not room_dir:
        # 没有房间目录（嵌入/单测直接调用）时退回直接结算，不创建流程。
        return resolve({}, {})

    initiator_type = executor_type_for(
        is_player=bool(attacker.get("is_player")),
        agent_id=str(getattr(context, "agent_id", "") or ""),
    )
    target_name = str(target.get("name") or "")

    # 目标已在某个反应窗口里等待：同一次攻击重复调用直接返回该窗口；若是
    # 别的反应（如反制法术）占用了队列，本次攻击不再开重复窗口。
    pending = _pending_reaction_flow(room_dir, target_name)
    if pending is not None:
        meta = pending.get("metadata") if isinstance(pending.get("metadata"), dict) else {}
        if pending.get("kind") == "attack" and meta.get("attacker") == str(
            attacker.get("name") or ""
        ):
            return {
                **_combat_summary_state(combat),
                "status": "awaiting_reaction",
                "summary": "该攻击正在等待反应决定，重复提交不会再次结算。",
                "awaiting": [target_name],
                "workflow": {
                    "id": pending.get("id"),
                    "status": pending.get("status"),
                    "duplicate": True,
                },
            }

    # 攻击反应窗口（护盾术 / 直觉闪避 / 吸收元素 / 招架）：先做 dry_run 命中判定，
    # 命中后再经插件钩子枚举目标可用反应；若存在候选则冻结骰面并暂停等待反应。
    planner = getattr(ruleset, "plan_attack_action", None)
    reaction_hook = getattr(ruleset, "reaction_candidates_for_attack", None)
    target_has_reaction = (
        isinstance(target.get("budget"), dict) and _as_int(target["budget"].get("reaction"), 0) > 0
    ) and not (target.get("dead") or target.get("unconscious") or target.get("dying"))
    should_plan = pending is None and callable(planner) and (
        (callable(reaction_hook) and target_has_reaction)
        or (_dnd5e_room(context) and _shield_candidate(target) is not None)
    )
    if should_plan:
        attacker_card = _player_card(attacker, context)
        plan = planner(
            attacker,
            target,
            action,
            attacker_card=attacker_card,
            rng=_roller,
            settings=settings,
            combat=combat,
        )
        if isinstance(plan, dict) and not plan.get("error"):
            action["attack_roll"] = _as_int(plan.get("natural"), 0)
            action["attack_rolls"] = list(plan.get("rolls") or [])
            if "bonus_dice_rolled" in plan:
                action["bonus_dice_rolled"] = _as_int(plan.get("bonus_dice_rolled"), 0)
                if plan.get("bonus_dice_note"):
                    action["bonus_dice_note"] = str(plan.get("bonus_dice_note"))
            if "confirm_roll" in plan:
                action["confirm_roll"] = _as_int(plan.get("confirm_roll"), 10)
            options: list[dict[str, Any]] = []
            if plan.get("success"):
                if callable(reaction_hook):
                    options = list(
                        reaction_hook(attacker, target, action, plan, attacker_card=attacker_card) or []
                    )
                elif not plan.get("critical"):
                    sc = _shield_candidate(target)
                    if sc is not None:
                        options = [{"id": "shield", "label": "护盾术 (+5 AC)", "slot_level": sc["slot_level"], "ac_bonus": 5}]
            if options:
                from trpg_server.workflows import reactions
                from trpg_server.workflows.engine import WorkflowEngine

                first_opt = options[0]
                reactor_row = {
                    "name": target_name,
                    "is_player": bool(target.get("is_player")),
                    "slot_level": _as_int(first_opt.get("slot_level"), 1),
                }
                opt_labels = " / ".join(str(o.get("label") or o.get("id")) for o in options)
                policy_overrides = WorkflowEngine(room_dir).policy()
                window = reactions.open_attack_window(
                    room_dir,
                    room_id=str(getattr(context, "room_id", "") or ""),
                    attacker=str(attacker.get("name") or ""),
                    attacker_type=initiator_type,
                    target=target_name,
                    reactor=reactor_row,
                    action=action,
                    attack_roll=_as_int(action.get("attack_roll"), 0),
                    attack_rolls=action.get("attack_rolls") or [],
                    slot=slot,
                    ttl=60,
                    request_key=request_key,
                    policy_overrides=policy_overrides,
                    metadata={
                        "guard_notes": list(guard_notes),
                        "reaction": str(first_opt.get("id") or "shield"),
                        "reaction_options": options,
                        "weapon": str(plan.get("weapon") or arguments.get("weapon") or ""),
                        "attack_total": _as_int(plan.get("total"), 0),
                        "target_ac": _as_int(plan.get("target_ac"), 10),
                        "critical": bool(plan.get("critical")),
                    },
                )
                if window.get("error"):
                    return {"error": window.get("error"), "code": window.get("code")}
                waiting = window.get("flow") or {}
                if str(waiting.get("status") or "") == "completed":
                    resolved = waiting.get("continuation_result")
                    if not isinstance(resolved, dict):
                        resolved = {}
                    return {
                        **dict(resolved),
                        "status": "resolved",
                        "workflow": {
                            "id": waiting.get("id"),
                            "status": waiting.get("status"),
                            "duplicate": False,
                        },
                    }
                return {
                    **_combat_summary_state(combat),
                    "status": "awaiting_reaction",
                    "summary": (
                        f"{attacker.get('name')} 的{plan.get('weapon') or '攻击'}命中 {target_name}"
                        f"（{plan.get('total')} vs AC {plan.get('target_ac')}），"
                        f"等待反应：{opt_labels}。"
                    ),
                    "awaiting": [target_name],
                    "reaction_options": options,
                    "guard_notes": list(guard_notes),
                    "workflow": {
                        "id": waiting.get("id"),
                        "status": waiting.get("status"),
                        "duplicate": False,
                    },
                }

    outcome = run_flow_action(
        getattr(context, "room_dir", None),
        kind="attack",
        room_id=str(getattr(context, "room_id", "") or ""),
        initiator=str(attacker.get("name") or ""),
        initiator_type=initiator_type,
        steps=action_steps("attack", executor_type=initiator_type),
        handlers={STEP_ATTACK: resolve},
        request_key=request_key,
        metadata={
            "target": str(target.get("name") or ""),
            "weapon": str(arguments.get("weapon") or ""),
        },
    )
    if outcome.get("error"):
        return {"error": outcome["error"], "code": outcome.get("code")}
    flow = outcome.get("flow") or {}
    result = flow_result(flow, STEP_ATTACK) or {}
    if not isinstance(result, dict):
        return {"error": "攻击结算返回了无法识别的结果"}
    if result.get("error"):
        return result
    return {
        **result,
        "workflow": {
            "id": flow.get("id"),
            "status": flow.get("status"),
            "duplicate": bool(outcome.get("duplicate")),
        },
    }


def attack_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    attacker = _resolve_combatant(combat, arguments.get("attacker") or arguments.get("actor"))
    target = _resolve_combatant(combat, arguments.get("target"))
    if not attacker or not target:
        return {"error": "attacker 或 target 不在当前战斗中"}
    if attacker is target:
        return {"error": "attacker 与 target 不能是同一个人"}
    if attacker.get("dead") or attacker.get("unconscious") or attacker.get("dying"):
        return {"error": f"{attacker.get('name')} 当前无法行动（{attacker.get('status')}）"}
    settings = _combat_settings(context)
    if settings.major_wound_penalty == "cannot_act" and attacker.get("major_wound"):
        return {"error": f"{attacker.get('name')} 身负重伤，按房规无法行动"}
    ruleset = _combat_ruleset(combat, settings)
    # 本场战斗的规则集 id：掷骰策略与成功等级带都按它解析（B1 显式传递）。
    combat_ruleset_id = str(combat.get("ruleset") or settings.ruleset_id or "")
    if str(getattr(ruleset, "attack_mode", "opposed")).strip().lower() == "d20":
        return _attack_d20(combat, attacker, target, arguments, context, settings, ruleset)
    room_options = _room_rule_options(context)
    detail_rules = _combat_detail_rules(settings)
    knockout_rule = bool(room_options and room_options.combat_knockout and detail_rules)
    hit_locations = bool(room_options and room_options.combat_hit_locations and detail_rules)
    card = _player_card(attacker, context)
    weapon_name = _as_text(arguments.get("weapon"))
    weapon = _find_weapon(attacker, card, weapon_name) if weapon_name else None
    if weapon_name and weapon is None:
        return {"error": f"{attacker.get('name')} 的角色卡上没有武器“{weapon_name}”"}
    if weapon is None:
        # 徒手武器条目由规则集提供（coc7：格斗（斗殴）/1D3）；缺席退中性徒手。
        weapon = unarmed_weapon(combat_ruleset_id)
    rules = weapon_catalog.weapon_rules(weapon)
    range_yards = rules.get("rangeYards")
    melee = range_yards is None or range_yards <= 0
    if arguments.get("mode"):
        melee = _as_text(arguments.get("mode")).lower() != "ranged"

    skill_value, skill_label = _resolve_skill_value(
        attacker,
        card,
        requested=_as_text(arguments.get("skill")),
        skill_key=_as_text(weapon.get("skillKey")),
        specialty_key=_as_text(weapon.get("specialtyKey")),
        names=skill_names("melee" if melee else "ranged", combat_ruleset_id),
        default=25 if melee else 20,
    )
    if not melee:
        return {"error": "远程攻击请使用 combat.shoot，combat.attack 只处理近战与战技"}

    maneuver = _as_text(arguments.get("maneuver")).lower()
    # NPC 默认反击，除非正在撤退；玩家默认闪避（p87）。
    default_defense = "dodge" if target.get("is_player") else "counter"
    defense = _as_text(arguments.get("defense"), default_defense).lower() or default_defense
    if defense == "block":
        # 核心没有独立格挡；房规开启时把盾牌描述映射为反击（挡开+还击）。
        if settings.shield_action != "counter_alias":
            return {"error": "核心规则没有独立格挡动作，请使用 dodge 或 counter（反击含招架）"}
        defense = "counter"
    if defense not in {"dodge", "counter", "none"}:
        return {"error": "defense 只能是 dodge、counter 或 none"}

    # 施法当轮能否闪避/反击，规则书未规定，由房规决定（报告 §9）。
    if defense != "none" and _is_casting(combat, str(target.get("name") or "")) and not settings.cast_defense_allowed:
        defense = "none"

    ruleset = _combat_ruleset(combat, settings)

    # 先攻检定大失败：失去本轮第一次攻击（p105，可选规则）。
    if attacker.get("lost_first_action"):
        attacker["lost_first_action"] = False
        _append_log(combat, f"{attacker.get('name')} 因先攻检定大失败，失去本轮第一次攻击。", context)
        _advance(combat, context)
        _save_combat(context, combat)
        state = _combat_summary_state(combat)
        return {**state, "summary": f"{attacker.get('name')} 失去第一次攻击，当前行动者：{state['current']}。"}

    bonus = _dice_count(arguments, "bonus_dice", "bonus")
    penalty = _dice_count(arguments, "penalty_dice", "penalty")

    # 突袭是攻击修正，不是“突袭轮”（p90-91，报告 §2.5）。
    forced_surprise_hit = False
    surprised_target = _is_surprised(combat, target)
    if surprised_target:
        if settings.surprise_model == "auto_success":
            defense = "none"
            forced_surprise_hit = True
        else:
            bonus = min(2, bonus + 1)

    # 可选先攻检定大成功：首次攻击 1 奖励骰（p105）。
    if attacker.get("first_attack_bonus"):
        attacker["first_attack_bonus"] = 0
        bonus = min(2, bonus + 1)

    # 寡不敌众：目标本轮已用掉可用的反应次数后，后续近战攻击获得奖励骰（p91）。
    reaction_limit = ruleset.reaction_limit(target, settings)
    if defense != "none" and int(target.get("reactions_this_round") or 0) >= reaction_limit:
        bonus = min(2, bonus + 1)
    target_card = _player_card(target, context)
    if defense == "counter":
        defense_value, defense_label = _resolve_skill_value(
            target, target_card, names=skill_names("melee", combat_ruleset_id), default=25
        )
    elif defense == "dodge":
        defense_value, defense_label = _resolve_skill_value(
            target, target_card, names=skill_names("dodge", combat_ruleset_id), default=max(1, int(target.get("dex") or 0) // 2)
        )
    else:
        defense_value, defense_label = 0, "不防御"

    # 战技：目标体格更大时按级别施加惩罚骰；差距 3 级及以上无效。
    if maneuver:
        difference = int(target.get("build") or 0) - int(attacker.get("build") or 0)
        if difference >= 3:
            return {"error": f"目标体格比攻击者大 {difference} 级，战技无效"}
        if difference >= 1:
            penalty = min(2, penalty + difference)

    # 奖励骰与惩罚骰按规则书 p.79 先抵消，剩余量再夹到 ±2。
    bonus, penalty = _normalize_bonus_penalty(bonus, penalty)

    rolled = _opposed_rolls(
        context,
        skill_value,
        defense_value if defense != "none" else 0,
        bonus=bonus,
        penalty=penalty,
        ruleset_id=combat_ruleset_id,
    )
    # 战斗 UI：玩家自己掷出的攻击骰面以 attack_roll 传入，覆盖服务端随机结果。
    if arguments.get("attack_roll") not in (None, ""):
        try:
            player_roll = max(1, min(100, int(arguments.get("attack_roll"))))
        except (TypeError, ValueError):
            return {"error": "attack_roll 必须是 1-100 的整数"}
        critical, fumble = _context_thresholds(context)
        rolled["attack_roll"] = player_roll
        rolled["attack_candidates"] = []
        rolled["attack_level"] = _success_level(
            player_roll, max(1, skill_value), critical, fumble, ruleset_id=combat_ruleset_id
        )
    attack_rank = level_rank(combat_ruleset_id).get(rolled["attack_level"], 0)
    defense_rank = level_rank(combat_ruleset_id).get(rolled["defense_level"], 0)

    if forced_surprise_hit:
        # 规则书选项：未准备目标近战自动成功，除非攻击者大失败（p90-91）。
        hit = rolled["attack_level"] != "fumble"
        counter_hit = False
    else:
        outcome = ruleset.resolve_melee(
            rolled["attack_level"],
            rolled["defense_level"],
            defense,
        )
        hit = outcome == "hit"
        counter_hit = outcome == "counter_hit"

    target_status = []
    if not hit and not counter_hit:
        target_status.append("本次攻击未命中")
    if defense != "none" and defense_rank > 0:
        target_status.append(f"目标{('闪避' if defense == 'dodge' else '反击')}成功")
    target.setdefault("used_dodge", False)
    target.setdefault("used_counter", False)
    if defense != "none":
        target["reactions_this_round"] = int(target.get("reactions_this_round") or 0) + 1
    if defense == "dodge":
        target["used_dodge"] = True
    elif defense == "counter":
        target["used_counter"] = True

    damage_result = None
    if hit:
        extreme = rolled["attack_level"] == "extreme" or rolled["attack_level"] == "critical"
        knockout_applied = None
        if (
            knockout_rule
            and maneuver in {"knockout", "knock-out", "stun", "击晕"}
            and detail_rules.is_blunt_weapon(weapon)
        ):
            # 击晕房规：钝器战技成功只造成 1 点伤害，并让目标昏迷 1D10 轮（p.106）。
            value, detail = detail_rules.KNOCKOUT_DAMAGE, "击晕攻击（钝器战技）"
            knockout_applied = detail_rules.knockout_result(_roller(10))
        else:
            value, detail = _compute_damage(
                weapon,
                attacker.get("db_terms") or [],
                extreme=extreme,
                melee=melee,
                ruleset_id=combat_ruleset_id,
            )
        damage_result = _apply_damage(
            context,
            target,
            value,
            armor=_as_int(arguments.get("armor"), target.get("armor") or 0)
            if "armor" in arguments
            else target.get("armor") or 0,
            ignore_armor=bool(arguments.get("ignore_armor")),
            settings=settings,
        )
        damage_result["damage_detail"] = detail
        damage_result["weapon"] = weapon.get("name")
        if knockout_applied:
            target["unconscious"] = True
            target["status"] = "unconscious"
            target["knockout_rounds"] = knockout_applied["rounds"]
            damage_result["knockout"] = knockout_applied
        if hit_locations:
            location = detail_rules.hit_location(_roller(20))
            damage_result["hit_location"] = location
            if damage_result.get("major_wound"):
                effect = detail_rules.major_wound_effect(location.get("location"))
                if effect:
                    damage_result["major_wound_effect"] = effect
    elif counter_hit:
        # 反击未持械时同样向规则集查询徒手条目。
        counter_weapon = (
            _first_melee_weapon(target, target_card) or unarmed_weapon(combat_ruleset_id)
        )
        value, detail = _compute_damage(
            counter_weapon,
            target.get("db_terms") or [],
            extreme=False,
            melee=True,
            ruleset_id=combat_ruleset_id,
        )
        damage_result = _apply_damage(
            context,
            attacker,
            value,
            armor=attacker.get("armor") or 0,
            ignore_armor=False,
            settings=settings,
        )
        damage_result["damage_detail"] = detail
        damage_result["weapon"] = counter_weapon.get("name")
        damage_result["counter"] = True

    if maneuver and hit:
        effect = maneuver
        conditions = target.setdefault("conditions", [])
        if effect not in conditions:
            conditions.append(effect)
        target["used_dodge"] = True

    # 攻击即消耗一次显著行动：还有剩余行动则留在当前行动者，否则推进。
    _advance(combat, context)

    parts = [
        f"{attacker.get('name')} 使用{weapon.get('name')}攻击 {target.get('name')}",
        f"攻击 {skill_label} d100={rolled['attack_roll']} / {skill_value}（{rolled['attack_level']}）",
    ]
    if defense != "none":
        parts.append(f"目标 {defense_label} d100={rolled['defense_roll']} / {defense_value}（{rolled['defense_level']}）")
    elif surprised_target:
        parts.append(f"{target.get('name')} 处于突袭轮，无法闪避或反击")
    if rolled["attack_candidates"]:
        parts.append(f"{'奖励骰' if bonus else '惩罚骰'}{rolled['attack_candidates']} 取 {rolled['attack_roll']}")
    if damage_result:
        if counter_hit:
            parts.append(f"{target.get('name')} 反击命中，{attacker.get('name')} 受到伤害")
        parts.append(_format_damage_result(str(target.get('name') if not counter_hit else attacker.get('name')), damage_result))
        parts.append(f"伤害明细：{damage_result.get('damage_detail')}")
        if damage_result.get("knockout"):
            parts.append(f"{target.get('name')} 被击晕，昏迷 {damage_result['knockout']['rounds']} 轮")
        location = damage_result.get("hit_location")
        if location:
            parts.append(f"命中部位：{location.get('location')}")
            if damage_result.get("major_wound_effect"):
                parts.append(damage_result["major_wound_effect"])
    elif attack_rank <= 0 and defense_rank <= 0:
        parts.append("双方均失败，本回合没有伤害")
    elif not hit and not counter_hit:
        parts.append("攻击被防御化解")
    if maneuver and hit:
        parts.append(f"战技成功：{maneuver}")
    summary = "；".join(parts)

    _append_log(combat, summary, mirror=False)
    _save_combat(context, combat)
    # 防御骰由服务端掷出，日志里只有文字；这里补一次骰桌动画，
    # 让玩家能像看自己的骰子一样看到 NPC（或自己）的闪避/反击过程。
    # NPC 主动攻击的骰子已包含在工具消息的 dice_roll 元数据里，不再重复广播。
    if defense != "none":
        _broadcast_dice(
            context,
            _percentile_meta(
                rolled["defense_roll"],
                rolled["defense_level"],
                label=defense_label,
                target=defense_value,
                roller=str(target.get("name") or ""),
                ruleset_id=combat_ruleset_id,
            ),
        )
    result = {
        "attacker": attacker.get("name"),
        "target": target.get("name"),
        "weapon": weapon.get("name"),
        "skill": skill_label,
        "skill_value": skill_value,
        "roll": rolled["attack_roll"],
        "rolls": rolled["attack_candidates"] or [rolled["attack_roll"]],
        "success": hit,
        "success_level": rolled["attack_level"],
        "defense": defense,
        "defense_roll": rolled["defense_roll"],
        "defense_level": rolled["defense_level"],
        "damage": damage_result,
        "summary": summary,
    }
    result["visible_message"] = _result_message(
        summary,
        "combat.attack",
        check_type="combat_attack",
        attacker=attacker.get("name"),
        target=target.get("name"),
        extra_metadata={
            "dice_roll": _dice_roll_metadata(
                result,
                mode="percentile",
                check_name=skill_label,
                target=skill_value,
                roller=str(attacker.get("name") or ""),
            ),
            # 数值链：d100 vs 技能值 → 命中/被化解 → 伤害 → HP a→b。
            **_chain_extra(result),
        },
    )
    _log_roll_result(result, context, tool_name="combat.attack", actor=str(attacker.get("name") or ""))
    return result


def shoot_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    settings = _combat_settings(context)
    # 本场战斗的规则集 id：射击掷骰与成功等级带都按它解析（B1 显式传递）。
    combat_ruleset_id = str(combat.get("ruleset") or settings.ruleset_id or "")
    # 射击流程（百分骰 vs 阈值 / 射程难度带 / 掩体闪避 / 弹药 / 卡壳）是 CoC7
    # 的战斗约定（D3）：仅对声明了 ``shoot_mode="percentile"`` 的规则集开放，
    # 未声明规则集显式拒绝（dnd5e 的远程攻击走 combat.attack 的 d20 分派），
    # 不再静默套用 CoC 流程 + 中性等级带。
    if flow_mode("shoot", combat_ruleset_id) != "percentile":
        return {"error": "当前规则集不支持射击检定，请使用 combat.attack 处理远程攻击"}
    attacker = _resolve_combatant(combat, arguments.get("attacker") or arguments.get("actor"))
    target = _resolve_combatant(combat, arguments.get("target"))
    if not attacker or not target:
        return {"error": "attacker 或 target 不在当前战斗中"}
    if attacker.get("dead") or attacker.get("unconscious") or attacker.get("dying"):
        return {"error": f"{attacker.get('name')} 当前无法行动（{attacker.get('status')}）"}
    if settings.major_wound_penalty == "cannot_act" and attacker.get("major_wound"):
        return {"error": f"{attacker.get('name')} 身负重伤，按房规无法行动"}
    room_options = _room_rule_options(context)
    detail_rules = _combat_detail_rules(settings)
    # 掩体闪避的后续代价：失去下一次攻击（由该房规在上一次射击时写入）。
    if attacker.get("lost_next_attack"):
        attacker["lost_next_attack"] = False
        _append_log(combat, f"{attacker.get('name')} 因上次攻击被掩体闪避，失去本次攻击。", context)
        _advance(combat, context)
        _save_combat(context, combat)
        state = _combat_summary_state(combat)
        return {**state, "summary": f"{attacker.get('name')} 失去下一次攻击，当前行动者：{state['current']}。"}
    # 瞄准跟踪：本轮声明瞄准，消耗一次显著行动，下一轮射击才享受奖励骰。
    if room_options and room_options.combat_aim_tracking and detail_rules and arguments.get("aim_action"):
        allowed, reason = detail_rules.can_declare_aim(attacker)
        if not allowed:
            return {"error": reason}
        attacker.update(detail_rules.declare_aim(combat.get("round")))
        _append_log(combat, f"{attacker.get('name')} 声明瞄准，下一次射击获得奖励骰。", context)
        _advance(combat, context)
        _save_combat(context, combat)
        state = _combat_summary_state(combat)
        return {
            **state,
            "aiming": True,
            "summary": f"{attacker.get('name')} 正在瞄准，下一次射击获得奖励骰；当前行动者：{state['current']}。",
        }
    card = _player_card(attacker, context)
    weapon = _find_weapon(attacker, card, _as_text(arguments.get("weapon")))
    if weapon is None:
        return {"error": "射击需要指定角色卡上已有的远程武器"}
    rules = weapon_catalog.weapon_rules(weapon)
    base_range = rules.get("rangeYards")
    if base_range is None or base_range <= 0:
        return {"error": f"{weapon.get('name')} 不是远程武器"}

    range_text = _as_text(arguments.get("range"))
    difficulty = ""
    distance = None
    beyond_range = False
    if range_text in {"regular", "normal", "hard", "extreme", "普通", "困难", "极难"}:
        difficulty = {"normal": "regular", "普通": "regular"}.get(range_text, range_text)
    elif range_text:
        try:
            distance = float(range_text)
        except ValueError:
            distance = None
    if difficulty:
        pass
    elif distance is not None:
        if distance <= base_range:
            difficulty = "regular"
        elif distance <= base_range * 2:
            difficulty = "hard"
        elif distance <= base_range * 4:
            difficulty = "extreme"
        else:
            # 超出四倍射程：只有大成功（01）的贯穿能命中（p95）。
            beyond_range = True
            difficulty = "extreme"
    else:
        difficulty = "regular"

    skill_value, skill_label = _resolve_skill_value(
        attacker,
        card,
        requested=_as_text(arguments.get("skill")),
        skill_key=_as_text(weapon.get("skillKey")),
        specialty_key=_as_text(weapon.get("specialtyKey")),
        names=skill_names("ranged", combat_ruleset_id),
        default=20,
    )
    bonus = _dice_count(arguments, "bonus_dice", "bonus")
    penalty = _dice_count(arguments, "penalty_dice", "penalty")
    aim_tracking = bool(room_options and room_options.combat_aim_tracking and detail_rules)
    cover_dodge = bool(room_options and room_options.combat_cover_dodge and detail_rules)
    friendly_fire = bool(room_options and room_options.combat_friendly_fire and detail_rules)
    hit_locations = bool(room_options and room_options.combat_hit_locations and detail_rules)
    if aim_tracking:
        # 开启瞄准跟踪后，只有上一轮声明过瞄准才享受奖励骰。
        bonus += detail_rules.aim_bonus(attacker.get("aiming"))
    elif arguments.get("aim"):
        bonus += 1
    if arguments.get("point_blank"):
        bonus += 1
    if arguments.get("target_moving"):
        penalty += 1
    if arguments.get("cover"):
        penalty += detail_rules.cover_penalty(True) if detail_rules else 1
    in_melee = bool(arguments.get("in_melee"))
    if friendly_fire and in_melee:
        penalty += detail_rules.friendly_fire_penalty(True)
    # 体格差：目标比攻击者越大越难命中，越小越容易（规则书 p.96-97）。
    # 骰数取 (目标体格 − 攻击者体格) 并夹到 ±2；正差给惩罚骰、负差给奖励骰。
    build_diff = int(target.get("build") or 0) - int(attacker.get("build") or 0)
    build_diff = max(-2, min(2, build_diff))
    if build_diff > 0:
        penalty += build_diff
    elif build_diff < 0:
        bonus += -build_diff
    # 奖励骰与惩罚骰按规则书 p.79 先抵消，剩余量再夹到 ±2。
    bonus, penalty = _normalize_bonus_penalty(bonus, penalty)

    requested = max(1, min(MAX_BURST, _as_int(arguments.get("burst"), 1)))
    allowance = int((rules.get("attacks") or {}).get("burst") or 1)
    if requested > 1 and allowance <= 1:
        return {"error": f"{weapon.get('name')} 不支持连发或全自动"}
    if 1 < requested <= 3 and requested > allowance:
        return {"error": f"{weapon.get('name')} 每轮最多连发 {allowance} 发"}

    critical, fumble = _context_thresholds(context)
    cover_dodge_note = ""
    if cover_dodge and arguments.get("cover"):
        target_card = _player_card(target, context)
        dodge_value, dodge_label = _resolve_skill_value(
            target,
            target_card,
            names=skill_names("dodge", combat_ruleset_id),
            default=max(1, int(target.get("dex") or 0) // 2),
        )
        dodge_roll, _ = _percentile_roll(_roller, ruleset_id=combat_ruleset_id)
        dodge_level = _success_level(
            dodge_roll, max(1, dodge_value), critical, fumble, ruleset_id=combat_ruleset_id
        )
        if detail_rules.attacker_loses_next_attack(dodge_level):
            attacker["lost_next_attack"] = True
            cover_dodge_note = (
                f"{target.get('name')} 借掩体闪避成功（{dodge_label} d100={dodge_roll} / {dodge_value}，{dodge_level}），"
                f"{attacker.get('name')} 失去下一次攻击"
            )
        else:
            cover_dodge_note = (
                f"{target.get('name')} 借掩体闪避失败（{dodge_label} d100={dodge_roll} / {dodge_value}，{dodge_level}）"
            )
    # 故障值是 CoC 武器表数据语义（D2）：解读归本场战斗的规则集钩子，
    # 缺席规则集恒得 ``None``（不卡壳）；核心不再解析该列。
    malfunction = weapon_field_rules(weapon, combat_ruleset_id)["malfunction"]
    ammo_tracker = attacker.get("ammo") if isinstance(attacker.get("ammo"), dict) else {}
    ammo_key = str(weapon.get("name") or "")
    capacity = rules.get("ammoCapacity")
    current_ammo = ammo_tracker.get(ammo_key)
    if current_ammo is None:
        current_ammo = capacity
    shots: list[dict[str, Any]] = []
    total_damage = 0
    malfunctioned = False
    difficulty_order = ("regular", "hard", "extreme")
    base_rank = difficulty_order.index(difficulty) if difficulty in difficulty_order else 0

    def _threshold_for(rank: int) -> int:
        if rank >= 2:
            return skill_value // 5
        if rank == 1:
            return skill_value // 2
        return skill_value

    threshold = 1 if beyond_range else _threshold_for(base_rank)

    def _resolve_shot(
        shot_no: int,
        bullets: int,
        shot_bonus: int,
        shot_penalty: int,
        diff_rank: int,
        *,
        group_no: int | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        nonlocal current_ammo, malfunctioned
        usable = bullets
        if isinstance(current_ammo, int):
            usable = min(usable, max(0, current_ammo))
        if usable <= 0:
            return {"shot": shot_no, "error": "弹药耗尽，需要装填"}, []
        roll, candidates = _percentile_roll(_roller, shot_bonus, shot_penalty, combat_ruleset_id)
        # 第一发可由玩家自己掷骰（战斗 UI 单发射击）。
        if shot_no == 1 and arguments.get("attack_roll") not in (None, ""):
            try:
                roll = max(1, min(100, int(arguments.get("attack_roll"))))
            except (TypeError, ValueError) as exc:
                raise ValueError("attack_roll 必须是 1-100 的整数") from exc
            candidates = []
        if isinstance(current_ammo, int):
            current_ammo -= usable
        level = _success_level(
            roll, max(1, skill_value), critical, fumble, ruleset_id=combat_ruleset_id
        )
        record: dict[str, Any] = {
            "shot": shot_no,
            "bullets": usable,
            "roll": roll,
            "candidates": candidates,
            "level": level,
            "bonus_dice": shot_bonus,
            "penalty_dice": shot_penalty,
            "difficulty": difficulty_order[diff_rank],
        }
        if group_no is not None:
            record["group"] = group_no
        # 卡壳判定由规则集提供（coc7：骰值 ≥ 故障值即故障）；缺席规则集恒不卡壳。
        # ``malfunction`` 只是武器表数据（故障值），核心不做比较。
        if weapon_malfunction(roll, malfunction, combat_ruleset_id):
            record["malfunction"] = True
            malfunctioned = True
            return record, []
        # 射击入近战大失败：误伤同方幸运最低的同伴（房规）。
        if level == "fumble" and friendly_fire and in_melee:
            victim_name = detail_rules.friendly_fire_victim(
                combat.get("combatants") or {},
                attacker=str(attacker.get("name") or ""),
                target=str(target.get("name") or ""),
                side=attacker.get("side"),
            )
            victim = _resolve_combatant(combat, victim_name) if victim_name else None
            if victim:
                value, detail = _compute_damage(
                    weapon,
                    attacker.get("db_terms") or [],
                    extreme=False,
                    melee=False,
                    segment_index=diff_rank,
                    ruleset_id=combat_ruleset_id,
                )
                applied = _apply_damage(
                    context,
                    victim,
                    value,
                    armor=victim.get("armor") or 0,
                    settings=settings,
                )
                record["friendly_fire"] = {"victim": victim.get("name"), **applied}
                record["friendly_fire_detail"] = detail
        success = (roll <= _threshold_for(diff_rank) or level == "critical") and level != "fumble"
        if beyond_range:
            # 超四倍射程只有 01 能贯穿（p95）。
            success = level == "critical"
        record["hit"] = success
        if not success:
            return record, []
        extreme = level in {"extreme", "critical"}
        if group_no is None:
            hits = 1
            impale_count = 0
        else:
            # 全自动的（命中数, 贯穿数）配比是规则集语义（CoC：常规半数命中，
            # 极难全中且前半贯穿，p97-98）；缺席规则集全中且不贯穿。
            hits, impale_count = auto_fire_composition(usable, extreme, diff_rank, combat_ruleset_id)
        record["hits"] = hits
        applied_list: list[dict[str, Any]] = []
        detail = ""
        for bullet_index in range(hits):
            value, detail = _compute_damage(
                weapon,
                attacker.get("db_terms") or [],
                extreme=extreme,
                melee=False,
                segment_index=diff_rank,
                allow_impale=(group_no is None) or bullet_index < impale_count,
                ruleset_id=combat_ruleset_id,
            )
            applied = _apply_damage(
                context,
                target,
                value,
                armor=target.get("armor") or 0,
                ignore_armor=bool(arguments.get("ignore_armor")),
                settings=settings,
            )
            applied_list.append(applied)
        if hit_locations and applied_list:
            location = detail_rules.hit_location(_roller(20))
            record["hit_location"] = location
            if any(item.get("major_wound") for item in applied_list):
                effect = detail_rules.major_wound_effect(location.get("location"))
                if effect:
                    record["major_wound_effect"] = effect
        if applied_list:
            record["damage"] = applied_list[-1]
            record["damage_detail"] = detail
            record["effective_total"] = sum(item.get("effective", 0) for item in applied_list)
            record["hp_before"] = applied_list[0]["hp_before"]
            record["hp_after"] = applied_list[-1]["hp_after"]
            record["dead"] = any(item.get("dead") for item in applied_list)
            record["dying"] = any(item.get("dying") for item in applied_list)
            record["unconscious"] = any(item.get("unconscious") for item in applied_list)
        return record, applied_list

    try:
        if requested <= 3:
            for index in range(requested):
                shot_bonus = bonus
                shot_penalty = penalty
                if index > 0:
                    if shot_penalty < 2:
                        shot_penalty += 1
                        shot_bonus = 0
                shot, applied = _resolve_shot(
                    index + 1, 1, shot_bonus, shot_penalty, base_rank
                )
                total_damage += sum(item.get("effective", 0) for item in applied)
                shots.append(shot)
                if shot.get("error") or shot.get("malfunction"):
                    break
        else:
            group_size = max(3, skill_value // 10)
            remaining = requested
            group_index = 0
            while remaining > 0:
                bullets = min(group_size, remaining)
                penalty_rank = max(0, group_index - max(0, 2 - penalty))
                shot_penalty = min(2, penalty + group_index)
                shot_bonus = 0 if shot_penalty > 0 else bonus
                shot, applied = _resolve_shot(
                    len(shots) + 1,
                    bullets,
                    shot_bonus,
                    shot_penalty,
                    min(2, base_rank + penalty_rank),
                    group_no=group_index + 1,
                )
                total_damage += sum(item.get("effective", 0) for item in applied)
                shots.append(shot)
                if shot.get("error") or shot.get("malfunction"):
                    break
                remaining -= bullets
                group_index += 1
    except ValueError as exc:
        return {"error": str(exc)}

    if isinstance(current_ammo, int):
        attacker["ammo"] = {**ammo_tracker, ammo_key: current_ammo}

    # 瞄准只服务一次射击：无论命中与否，射击后清除瞄准状态。
    if aim_tracking and attacker.get("aiming"):
        attacker.update(detail_rules.aim_consumed_patch())

    # 一次射击消耗一次显著行动；全自动分组在射击函数内部结算。
    _advance(combat, context)

    parts = [
        f"{attacker.get('name')} 使用{weapon.get('name')}射击 {target.get('name')}",
        f"距离 {distance if distance is not None else '未指定'} 码，{ { 'regular': '普通', 'hard': '困难', 'extreme': '极难' }.get(difficulty, difficulty) }难度，阈值 {threshold}",
        f"射击技能 {skill_label} {skill_value}",
    ]
    if cover_dodge_note:
        parts.append(cover_dodge_note)
    for shot in shots:
        label = f"第 {shot.get('group')} 组（{shot.get('bullets', 1)} 发）" if shot.get("group") else f"第 {shot['shot']} 发"
        if shot.get("error"):
            parts.append(f"{label}：{shot['error']}")
            continue
        if shot.get("malfunction"):
            parts.append(f"{label}：d100={shot['roll']} ≥ 故障值 {malfunction}，武器故障")
            continue
        text = f"{label}：d100={shot['roll']}（{shot['level']}）"
        if shot["candidates"]:
            text += f" 取 {shot['roll']}"
        if shot.get("hit"):
            effective_total = shot.get("effective_total")
            if effective_total is None:
                effective_total = shot["damage"]["effective"]
            text += (
                f" 命中 {shot.get('hits', 1)} 发，伤害 {effective_total}"
                f"（{shot['damage_detail']}），HP {shot['hp_before']}→{shot['hp_after']}"
            )
            if shot.get("dead"):
                text += "，死亡"
            elif shot.get("dying"):
                text += "，濒死"
            elif shot.get("unconscious"):
                text += "，昏迷"
            location = shot.get("hit_location")
            if location:
                text += f"，命中{location.get('location')}"
                if shot.get("major_wound_effect"):
                    text += f"（{shot['major_wound_effect']}）"
        else:
            text += " 未命中"
        if shot.get("friendly_fire"):
            friendly = shot["friendly_fire"]
            text += (
                f"；误伤 {friendly.get('victim')}，伤害 {friendly.get('effective')}"
                f"（{shot.get('friendly_fire_detail')}），HP {friendly.get('hp_before')}→{friendly.get('hp_after')}"
            )
        parts.append(text)
    if malfunctioned:
        parts.append("武器已故障，需要维修或更换")
    summary = "；".join(parts)
    _append_log(combat, summary, mirror=False)
    _save_combat(context, combat)
    # 射击骰已包含在工具消息的 dice_roll 元数据里，前端照常播放动画，无需重复广播。
    result = {
        "attacker": attacker.get("name"),
        "target": target.get("name"),
        "weapon": weapon.get("name"),
        "difficulty": difficulty,
        "threshold": threshold,
        "skill": skill_label,
        "shots": shots,
        "total_damage": total_damage,
        "malfunction": malfunctioned,
        "summary": summary,
    }
    last_roll = next((shot for shot in shots if "roll" in shot), None)
    scored_shots = [shot for shot in shots if isinstance(shot, dict) and "roll" in shot]
    if last_roll:
        result.update(
            {
                "roll": last_roll["roll"],
                "rolls": last_roll.get("candidates") or [last_roll["roll"]],
                "success": bool(last_roll.get("hit")),
                "success_level": last_roll["level"],
            }
        )
    result["visible_message"] = _result_message(
        summary,
        "combat.shoot",
        check_type="combat_shoot",
        attacker=attacker.get("name"),
        target=target.get("name"),
        extra_metadata={
            "dice_roll": _dice_roll_metadata(
                result,
                mode="percentile",
                check_name=skill_label,
                difficulty=difficulty,
                target=threshold,
                roller=str(attacker.get("name") or ""),
            ),
            # 数值链只做单发：连发/全自动的伤害是逐发结算的，拼成一张卡会骗人。
            **(
                _chain_extra(
                    {**result, "skill_value": threshold},
                    scored_shots[0].get("damage"),
                )
                if len(scored_shots) == 1
                else {}
            ),
        }
        if last_roll
        else {},
    )
    _log_roll_result(result, context, tool_name="combat.shoot", actor=str(attacker.get("name") or ""))
    return result


def damage_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    target = _resolve_combatant(combat, arguments.get("target"))
    if not target:
        return {"error": "target 不在当前战斗中"}
    amount = _as_int(arguments.get("amount"), 0)
    expression = _as_text(arguments.get("dice"))
    detail = None
    if expression:
        parsed = weapon_catalog.parse_damage(expression)
        terms = [tuple(term) for term in parsed["segments"][0]["terms"]]
        amount, detail = _damage_roller(terms)
        amount += _as_int(parsed["segments"][0].get("fixed"), 0)
    if amount <= 0:
        return {"error": "amount 或 dice 必须给出正数伤害"}
    applied = _apply_damage(
        context,
        target,
        amount,
        armor=_as_int(arguments.get("armor"), target.get("armor") or 0)
        if "armor" in arguments
        else target.get("armor") or 0,
        ignore_armor=bool(arguments.get("ignore_armor")),
        combat=combat,
        rng=_roller,
    )
    applied["damage_detail"] = detail
    summary = _format_damage_result(str(target.get("name")), applied)
    _append_log(combat, summary, mirror=False)
    _save_combat(context, combat)
    result = {"target": target.get("name"), **applied, "summary": summary}
    result["visible_message"] = _result_message(
        summary, "combat.damage", check_type="combat_damage", target=target.get("name")
    )
    _log_roll_result(result, context, tool_name="combat.damage", actor=str(target.get("name") or ""))
    return result


def treat_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    settings = _combat_settings(context)
    # 本场战斗的规则集 id：急救 / 医学检定按它解析（B1 显式传递）。
    combat_ruleset_id = str(combat.get("ruleset") or settings.ruleset_id or "")
    # 急救 / 医学流程（1 小时窗口、回 1 HP / 1D3、濒死稳定）是 CoC7 的战斗
    # 约定（D3）：仅对声明了 ``treat_mode="first_aid"`` 的规则集开放，
    # 未声明规则集显式拒绝，不再静默套用 CoC 急救 + 中性等级带。
    if flow_mode("treat", combat_ruleset_id) != "first_aid":
        return {"error": "当前规则集不支持急救或医学治疗"}
    target = _resolve_combatant(combat, arguments.get("target"))
    if not target:
        return {"error": "target 不在当前战斗中"}
    if target.get("dead"):
        return {"error": f"{target.get('name')} 已经死亡，无法急救或医学治疗"}
    method = _as_text(arguments.get("method"), "first_aid").lower()
    if method not in {"first_aid", "medicine", "急救", "医学"}:
        return {"error": "method 只能是 first_aid 或 medicine"}
    if method == "急救":
        method = "first_aid"
    if method == "医学":
        method = "medicine"
    within_hour = arguments.get("within_hour") is not False
    same_day = arguments.get("same_day") is not False
    if method == "first_aid" and not within_hour:
        return {"error": "急救必须在受伤后 1 小时内进行"}
    if method == "first_aid" and target.get("first_aid_used"):
        return {"error": "该目标已经接受过急救，本次伤势不能再次急救"}
    healer = target
    healer_name = _as_text(arguments.get("healer"))
    if healer_name:
        healer = _resolve_combatant(combat, healer_name)
        if not healer:
            return {"error": f"healer {healer_name} 不在当前战斗中"}
        if healer.get("dead") or healer.get("unconscious") or healer.get("dying"):
            return {"error": f"{healer.get('name')} 当前无法进行急救或医学治疗（{healer.get('status')}）"}
    healer_card = _player_card(healer, context)
    skill_names = ("急救",) if method == "first_aid" else ("医学",)
    skill_value, skill_label = _resolve_skill_value(
        healer,
        healer_card,
        names=skill_names,
        default=30 if method == "first_aid" else 1,
    )
    success = arguments.get("success")
    roll = level = candidates = None
    if isinstance(success, bool):
        pass
    else:
        # 急救/医学检定按本场战斗的规则集解析（B1 显式传递；
        # combat_ruleset_id 已在入口闸门处解析，D3）。
        critical, fumble = _context_thresholds(context)
        difficulty = "regular"
        if method == "medicine" and not same_day:
            # 医学治疗非当天的伤势才是困难（p101）。
            difficulty = "hard"
        threshold = skill_value // 2 if difficulty == "hard" else skill_value
        roll, candidates = _percentile_roll(_roller, ruleset_id=combat_ruleset_id)
        level = _success_level(
            roll, max(1, skill_value), critical, fumble, ruleset_id=combat_ruleset_id
        )
        success = (roll <= threshold or level == "critical") and level != "fumble"
    healed = 0
    if success:
        if method == "first_aid":
            healed = 1
            target["first_aid_used"] = True
            if target.get("dying"):
                target["dying"] = False
                target["unconscious"] = True
                target["stable"] = True
        else:
            healed, _ = _damage_roller([(1, 3)])
        target["hp"] = min(int(target.get("max_hp") or 1), int(target.get("hp") or 0) + healed)
        _persist_player_state(context, target)
    parts = [
        f"{healer.get('name')} 对 {target.get('name')} 进行{'急救' if method == 'first_aid' else '医学治疗'}（{skill_label} {skill_value}）"
        if healer is not target
        else f"{target.get('name')} 接受{'急救' if method == 'first_aid' else '医学治疗'}（{skill_label} {skill_value}）"
    ]
    if roll is not None:
        parts.append(f"d100={roll} / {skill_value}（{level}）")
        if candidates:
            parts.append(f"取 {roll}")
    parts.append(("成功" if success else "失败") + (f"，恢复 {healed} HP，当前 HP {target.get('hp')}/{target.get('max_hp')}" if success else "，没有恢复 HP"))
    if target.get("stable"):
        parts.append("伤势已稳定，濒死状态解除")
    summary = "；".join(parts)
    _append_log(combat, summary, mirror=False)
    _save_combat(context, combat)
    result = {
        "target": target.get("name"),
        "healer": healer.get("name"),
        "method": method,
        "skill": skill_label,
        "skill_value": skill_value,
        "roll": roll,
        "success": bool(success),
        "success_level": level,
        "healed": healed,
        "hp": target.get("hp"),
        "max_hp": target.get("max_hp"),
        "summary": summary,
    }
    result["visible_message"] = _result_message(
        summary, "combat.treat", check_type="combat_treat", target=target.get("name")
    )
    _log_roll_result(result, context, tool_name="combat.treat", actor=str(target.get("name") or ""))
    return result


def heal_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """直接恢复耐久（KP 手动结算：奖励、药品、剧情效果）。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    target = _resolve_combatant(combat, arguments.get("target") or arguments.get("name"))
    if not target:
        return {"error": f"target {arguments.get('target')} 不在当前战斗中"}
    if target.get("dead"):
        return {"error": f"{target.get('name')} 已死亡，不能恢复耐久"}
    amount = max(0, _as_int(arguments.get("amount"), 0))
    if amount <= 0:
        return {"error": "amount 必须是正整数"}
    before = int(target.get("hp") or 0)
    max_hp = max(1, int(target.get("max_hp") or 1))
    after = min(max_hp, before + amount)
    target["hp"] = after
    if after > 0 and target.get("dying"):
        target["dying"] = False
        target["stable"] = True
    if after > 0 and target.get("status") == "dying":
        target["status"] = "active"
    _persist_player_state(context, target)
    summary = f"{target.get('name')} 恢复 {after - before} 点耐久（{before} → {after}/{max_hp}）。"
    _append_log(combat, summary, context)
    _save_combat(context, combat)
    return {
        **_combat_summary_state(combat),
        "target": target.get("name"),
        "healed": after - before,
        "hp": after,
        "max_hp": max_hp,
        "summary": summary,
    }


def poison_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """毒剂结算：体质抵抗成功伤害减半；``onset_rounds > 0`` 时登记到期轮并自动结算。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    room_options = _room_rule_options(context)
    settings = _combat_settings(context)
    detail_rules = _combat_detail_rules(settings)
    if not (room_options and room_options.combat_poison and detail_rules):
        return {"error": "毒剂房规未开启，请先在房规中开启「毒剂」"}
    target = _resolve_combatant(combat, arguments.get("target"))
    if not target:
        return {"error": f"target {arguments.get('target')} 不在当前战斗中"}
    if target.get("dead"):
        return {"error": f"{target.get('name')} 已死亡，无法结算毒剂"}

    onset = max(0, _as_int(arguments.get("onset_rounds"), 0))
    if onset > 0:
        current_round = max(1, _as_int(combat.get("round"), 1))
        due_round = current_round + onset
        pending = combat.get("pending_poisons")
        if not isinstance(pending, list):
            pending = []
        pending.append(
            {
                "target_id": target.get("id"),
                "target_name": target.get("name"),
                "registered_round": current_round,
                "due_round": due_round,
                "potency": arguments.get("potency"),
                "damage": _as_text(arguments.get("damage"), "1D6") or "1D6",
                "doses": max(1, _as_int(arguments.get("doses"), 1)),
            }
        )
        combat["pending_poisons"] = pending
        summary = (
            f"{target.get('name')} 中毒：{onset} 轮后发作（第 {due_round} 轮），"
            "战斗轮推进到该轮时自动结算。"
        )
        _append_log(combat, summary, context)
        _save_combat(context, combat)
        return {
            **_combat_summary_state(combat),
            "target": target.get("name"),
            "pending": True,
            "onset_rounds": onset,
            "due_round": due_round,
            "summary": summary,
        }

    result = _resolve_poison(
        combat,
        target,
        potency_raw=arguments.get("potency"),
        damage_raw=arguments.get("damage"),
        doses=arguments.get("doses"),
        context=context,
        settings=settings,
        detail_rules=detail_rules,
    )
    _append_log(combat, result["summary"], context)
    _save_combat(context, combat)
    return {**_combat_summary_state(combat), **result}


def _resolve_poison(
    combat: dict[str, Any],
    target: dict[str, Any],
    *,
    potency_raw: Any,
    damage_raw: Any,
    doses: Any,
    context: Any,
    settings: CombatSettings,
    detail_rules: Any,
    persist: bool = True,
) -> dict[str, Any]:
    """单次毒剂伤害结算（即时与延迟到期共用）。"""
    # 毒剂只在开启毒剂房规的房间结算，数学（毒性惩罚骰 / CON 阈值）由
    # ``settings.ruleset_id`` 的规则集提供；掷骰与等级带同源解析（B1）。
    combat_ruleset_id = str(combat.get("ruleset") or settings.ruleset_id or "")
    potency = detail_rules.poison_penalty_dice(potency_raw)
    dose_count = max(1, _as_int(doses, 1))
    expression = _as_text(damage_raw, "1D6") or "1D6"
    con = detail_rules.poison_check_target(target.get("con"))
    critical, fumble = _context_thresholds(context)
    roll, candidates = _percentile_roll(_roller, 0, potency, combat_ruleset_id)
    level = _success_level(roll, con, critical, fumble, ruleset_id=combat_ruleset_id)
    resisted = detail_rules.poison_resisted(level)

    parsed = weapon_catalog.parse_damage(expression)
    terms = [tuple(term) for term in parsed["segments"][0]["terms"]]
    amount, detail = _damage_roller(terms)
    amount += _as_int(parsed["segments"][0].get("fixed"), 0)
    total = max(0, amount) * dose_count
    applied_amount = detail_rules.poison_damage(total, resisted=resisted)
    applied = _apply_damage(
        context, target, applied_amount, settings=settings, persist=persist
    )

    verdict = f"抵抗成功，伤害减半 {total}→{applied_amount}" if resisted else f"抵抗失败，承受 {applied_amount} 点伤害"
    summary = (
        f"{target.get('name')} 中毒（毒性 {potency}，CON {con}，d100={roll}，{level}）："
        f"{verdict}，耐久 {applied.get('hp_before')}→{applied.get('hp_after')}。"
    )
    # 状态位：批次 4 约定 status.poisoned 可查询（中毒记录随战斗状态保存）。
    target["poisoned"] = True
    target["poison"] = {
        "potency": potency,
        "damage": expression,
        "applied": applied_amount,
        "resisted": resisted,
        "doses": dose_count,
    }
    return {
        "target": target.get("name"),
        "check": {"roll": roll, "candidates": candidates, "level": level, "target": con},
        "potency": potency,
        "poison_damage": {"expression": expression, "detail": detail, "total": total, "applied": applied_amount},
        **applied,
        "summary": summary,
    }


def _find_combatant_by_id(combat: dict[str, Any], target_id: Any) -> dict[str, Any] | None:
    key = str(target_id or "")
    if not key:
        return None
    for item in (combat.get("combatants") or {}).values():
        if isinstance(item, dict) and str(item.get("id") or "") == key:
            return item
    return None


def _settle_due_poisons(
    combat: dict[str, Any],
    context: Any,
    *,
    settings: CombatSettings | None = None,
    force: bool = False,
) -> list[str]:
    """结算到期的延迟毒剂；返回写入战斗日志的文本。"""
    pending = combat.get("pending_poisons")
    if not isinstance(pending, list) or not pending:
        return []
    room_options = _room_rule_options(context)
    settings = settings or _combat_settings(context)
    detail_rules = _combat_detail_rules(settings)
    if not (room_options and room_options.combat_poison and detail_rules):
        return []
    round_no = max(1, _as_int(combat.get("round"), 1))
    messages: list[str] = []
    remaining: list[dict[str, Any]] = []
    for entry in pending:
        if not isinstance(entry, dict):
            continue
        target = _find_combatant_by_id(combat, entry.get("target_id")) or _resolve_combatant(
            combat, entry.get("target_name")
        )
        if target is None or target.get("dead"):
            messages.append(f"{entry.get('target_name') or '?'} 的延迟毒剂因目标已倒下而取消。")
            continue
        if not force and _as_int(entry.get("due_round"), 0) > round_no:
            remaining.append(entry)
            continue
        try:
            result = _resolve_poison(
                combat,
                target,
                potency_raw=entry.get("potency"),
                damage_raw=entry.get("damage"),
                doses=entry.get("doses"),
                context=context,
                settings=settings,
                detail_rules=detail_rules,
            )
        except Exception:  # noqa: BLE001 - 单条失败不能拖累整轮结算
            logger.exception("延迟毒剂结算失败：%s", entry.get("target_name"))
            messages.append(
                f"{entry.get('target_name') or '?'} 的延迟毒剂结算失败，已丢弃。"
            )
            continue
        messages.append("延迟毒剂发作：" + str(result["summary"]))
    combat["pending_poisons"] = remaining
    return messages


def settle_poisons_after_time(
    room_dir: Any,
    *,
    room_id: Any = None,
    config_dir: Any = None,
) -> dict[str, Any]:
    """时间推进后结算所有待发作毒剂（时钟粒度是天/小时，视为全部到期）。"""
    context = _TimeAdvanceContext(room_dir, room_id=room_id, config_dir=config_dir)
    messages: list[str] = []
    combat = _load_combat(context)
    touched = False
    if combat:
        try:
            combat_messages = _settle_due_poisons(combat, context, force=True)
        except Exception:  # noqa: BLE001 - 时间推进不能因毒剂结算失败而回滚
            logger.exception("时间推进结算战斗内毒剂失败")
            combat_messages = []
        if combat_messages:
            touched = True
            messages.extend(combat_messages)
    # 战斗进行中同样把战斗外队列结算到 combatant 上，避免房间快照回滚掉这次掉血。
    narrative = settle_narrative_poisons(
        room_dir,
        combat=combat,
        room_id=room_id,
        config_dir=config_dir,
        context=context,
        save_combat=False,
    )
    messages.extend(narrative.get("messages") or [])
    if combat and (touched or narrative.get("messages")):
        try:
            _save_combat(context, combat)
        except Exception:  # noqa: BLE001 - 保存失败不能回滚已经推进的时间
            logger.exception("保存时间推进后的战斗状态失败")
    return {"settled": len(messages), "messages": messages}


def _find_room_member(info: dict[str, Any], name: Any) -> dict[str, Any] | None:
    """按用户名 / 角色名 / 用户 id 找房间成员（战斗外毒剂用）。"""
    key = str(name or "").strip().casefold()
    if not key:
        return None
    members = info.get("members") if isinstance(info.get("members"), list) else []
    for member in members:
        if not isinstance(member, dict):
            continue
        card = member.get("character_card") if isinstance(member.get("character_card"), dict) else {}
        names = {
            str(member.get("username") or "").strip().casefold(),
            str(card.get("name") or "").strip().casefold(),
            str(member.get("user_id") or "").strip().casefold(),
        }
        if key in {item for item in names if item}:
            return member
    return None


def _narrative_poison_rules(context: Any) -> tuple[CombatSettings, Any] | tuple[None, None]:
    """战斗外毒剂只搬运数据，CON 检定等规则数学仍由规则集插件提供。"""
    room_options = _room_rule_options(context)
    settings = _combat_settings(context)
    detail_rules = _combat_detail_rules(settings)
    if not (room_options and room_options.combat_poison and detail_rules):
        return None, None
    return settings, detail_rules


def _find_combatant_by_member(
    combat: dict[str, Any], member: dict[str, Any]
) -> dict[str, Any] | None:
    """在战斗里按房间成员定位 combatant：先认 ``user_id``，再认用户名 / 角色名。"""
    user_id = member.get("user_id")
    if user_id not in (None, ""):
        for item in (combat.get("combatants") or {}).values():
            if isinstance(item, dict) and item.get("user_id") == user_id:
                return item
    card = member.get("character_card") if isinstance(member.get("character_card"), dict) else {}
    for name in (member.get("username"), card.get("name")):
        found = _resolve_combatant(combat, name)
        if found is not None:
            return found
    return None


def settle_narrative_poisons(
    room_dir: Any,
    *,
    round_no: Any = None,
    combat: dict[str, Any] | None = None,
    combat_id: Any = None,
    force_rounds: bool = False,
    room_id: Any = None,
    config_dir: Any = None,
    context: Any = None,
    save_combat: bool = True,
) -> dict[str, Any]:
    """结算战斗外登记的毒剂；不要求 ``combat.active`` 存在。

    战斗进行中（传入手头这场战斗的 ``combat``）时按成员定位到 combatant 直接
    结算，``persist=False`` 只改战斗快照，不写房间 ``info.json``：否则房间快照
    会和战斗快照互相覆盖，下一次战斗动作又把这次掉血回滚掉。每条独立
    try/except，失败条目丢弃并记录；到期项先在房间锁内原子认领（按 id 移出
    队列）再结算，两个结算方不会各认领同一批条目各扣一次。
    """
    from trpg_server import room_poison
    from trpg_server.room_clock import room_lock

    if not room_dir:
        return {"settled": 0, "messages": []}
    if not room_poison.load_queue(room_dir):
        return {"settled": 0, "messages": []}

    ctx = context or _TimeAdvanceContext(room_dir, room_id=room_id, config_dir=config_dir)
    settings, detail_rules = _narrative_poison_rules(ctx)
    if settings is None or detail_rules is None:
        return {"settled": 0, "messages": []}

    from trpg_server import room_clock

    info = ctx.room_info()
    clock = room_clock.read_clock(info)
    now = room_clock.parse_moment((clock or {}).get("current"))
    active = combat if isinstance(combat, dict) and combat.get("active") else None
    scope = str(combat_id or (active or {}).get("id") or "") or None
    # 锁内一次性完成「读队列 → 挑到期 → 按 id 移出」，认领后别的结算方就看不到
    # 这批条目了；伤害在锁外结算，避免长事务占着房间锁。
    with room_lock(room_dir):
        queue = room_poison.load_queue(room_dir)
        due, remaining = room_poison.take_due(
            queue,
            round_no=round_no,
            now=now,
            combat_id=scope,
            force_rounds=force_rounds,
        )
        if due:
            room_poison.save_queue(room_dir, remaining)
    if not due:
        return {"settled": 0, "messages": []}

    messages: list[str] = []
    settled = 0
    try:
        for entry in due:
            label = str(entry.get("target") or entry.get("target_name") or "?").strip()
            try:
                if active is not None:
                    member = _find_room_member(ctx.room_info(), label)
                    target = (
                        _find_combatant_by_member(active, member) if member else None
                    ) or _resolve_combatant(active, label)
                    if target is None:
                        messages.append(f"{label} 的延迟毒剂因目标不在战斗中而取消。")
                        continue
                    if target.get("dead"):
                        messages.append(f"{label} 的延迟毒剂因目标已倒下而取消。")
                        continue
                    result = _resolve_poison(
                        active,
                        target,
                        potency_raw=entry.get("potency"),
                        damage_raw=entry.get("damage"),
                        doses=entry.get("doses"),
                        context=ctx,
                        settings=settings,
                        detail_rules=detail_rules,
                        persist=False,
                    )
                else:
                    # 每条前重新读 info：上一条可能刚改过同一成员的 HP。
                    member = _find_room_member(ctx.room_info(), label)
                    if member is None:
                        messages.append(f"{label} 的延迟毒剂因找不到角色而取消。")
                        continue
                    target = _combatant_from_member(member, settings.ruleset_id)
                    if target.get("dead"):
                        messages.append(f"{label} 的延迟毒剂因目标已倒下而取消。")
                        continue
                    result = _resolve_poison(
                        {},
                        target,
                        potency_raw=entry.get("potency"),
                        damage_raw=entry.get("damage"),
                        doses=entry.get("doses"),
                        context=ctx,
                        settings=settings,
                        detail_rules=detail_rules,
                    )
            except Exception:  # noqa: BLE001 - 单条失败丢弃该条，不能拖累整批或重复扣血
                logger.exception("战斗外毒剂结算失败：%s", label)
                messages.append(f"{label} 的延迟毒剂结算失败，已丢弃。")
                continue
            messages.append("毒剂发作：" + str(result["summary"]))
            settled += 1
    finally:
        # 队列已在认领时按 id 移出，这里只统一保存战斗状态。
        if active is not None and save_combat and (settled or messages):
            try:
                _save_combat(ctx, active)
            except Exception:  # noqa: BLE001 - 保存失败不应吞掉结算消息
                logger.exception("保存战斗内毒剂结算结果失败")
    for text in messages:
        log_room_event(
            room_dir,
            text,
            level="warning",
            actor="系统",
            source="poison",
            room_id=room_id or getattr(ctx, "room_id", None),
        )
    return {"settled": settled, "messages": messages}


def poison_queue(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """战斗外的毒剂登记 / 查看：KP 在叙事里下毒，不依赖战斗状态是否存在。"""
    from trpg_server import room_clock, room_poison

    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return {"error": "poison queue requires a room context"}
    action = str(arguments.get("action") or "list").strip().lower()
    queue = room_poison.load_queue(room_dir)
    if action == "list":
        return {"queue": queue, "summary": room_poison.describe(queue)}
    if action != "add":
        return {"error": f"未知的 action：{action}（可用 add / list）"}

    room_options = _room_rule_options(context)
    settings = _combat_settings(context)
    detail_rules = _combat_detail_rules(settings)
    if not (room_options and room_options.combat_poison and detail_rules):
        return {"error": "毒剂房规未开启，请先在房规中开启「毒剂」"}

    info = context.room_info()
    label = _as_text(arguments.get("target"))
    member = _find_room_member(info, label)
    if member is None:
        return {"error": f"房间成员里找不到 {label or '（未提供 target）'}"}

    common = {
        "target": label,
        "damage": _as_text(arguments.get("damage"), "1D6") or "1D6",
        "potency": arguments.get("potency"),
        "doses": arguments.get("doses"),
    }
    onset_rounds = max(0, _as_int(arguments.get("onset_rounds"), 0))
    onset_hours = max(0, _as_int(arguments.get("onset_hours"), 0))
    onset_days = max(0, _as_int(arguments.get("onset_days"), 0))

    if onset_rounds > 0 and (onset_hours > 0 or onset_days > 0):
        return {
            "error": (
                "onset_rounds 与 onset_hours / onset_days 只能二选一："
                "回合制只在当前战斗里到期，时间制按游戏时钟到期"
            )
        }

    if onset_rounds > 0:
        combat = _load_combat(context)
        if not combat:
            return {
                "error": "按回合到期需要一场进行中的战斗；战斗外请改用 onset_days / onset_hours"
            }
        due_round = max(1, _as_int(combat.get("round"), 1)) + onset_rounds
        entry = room_poison.register(
            room_dir, due_round=due_round, combat_id=combat.get("id"), **common
        )
        return {
            "pending": True,
            "entry": entry,
            "summary": f"{label} 中毒：{onset_rounds} 轮后（第 {due_round} 轮）自动发作。",
        }

    if onset_hours > 0 or onset_days > 0:
        clock = room_clock.read_clock(info)
        current = room_clock.parse_moment((clock or {}).get("current"))
        if current is None:
            return {
                "error": "按游戏时间到期需要先启用并初始化游戏时钟（房规 coc7_game_clock）"
            }
        from datetime import timedelta

        due = current + timedelta(days=onset_days, hours=onset_hours)
        entry = room_poison.register(
            room_dir, due_at=room_clock.format_moment(due), **common
        )
        return {
            "pending": True,
            "entry": entry,
            "summary": f"{label} 中毒：将于 {room_clock.format_display(due)} 发作。",
        }

    target = _combatant_from_member(member, settings.ruleset_id)
    if target.get("dead"):
        return {"error": f"{label} 已死亡，无法结算毒剂"}
    result = _resolve_poison(
        {},
        target,
        potency_raw=arguments.get("potency"),
        damage_raw=arguments.get("damage"),
        doses=arguments.get("doses"),
        context=context,
        settings=settings,
        detail_rules=detail_rules,
    )
    log_room_event(
        room_dir,
        result["summary"],
        level="warning",
        actor="系统",
        source="poison",
        room_id=getattr(context, "room_id", None),
    )
    return {**result, "queue": room_poison.load_queue(room_dir)}


class _TimeAdvanceContext:
    """时间推进结算用的最小上下文：只需要房间目录与 info。"""

    def __init__(self, room_dir: Any, *, room_id: Any = None, config_dir: Any = None):
        self.room_dir = room_dir
        self.room_id = room_id
        self.config_dir = config_dir

    def room_info(self) -> dict[str, Any]:
        from trpg_server.room_rules import load_room_info

        return load_room_info(self.room_dir)


def spend_combat_action(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """通用行动槽扣减：插件声明了 TurnModel 预算后，动作/附赠/反应/移动都走这里。"""
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗，请先调用 combat.start"}
    actor = _resolve_combatant(combat, arguments.get("actor"))
    if actor is None:
        current = (combat.get("order") or [None])[int(combat.get("turn") or 0)]
        actor = _resolve_combatant(combat, current)
    if actor is None:
        return {"error": "当前没有可扣减行动额度的战斗者"}
    slot = _as_text(arguments.get("slot") or arguments.get("action_slot") or "action").lower()
    amount = max(1, _as_int(arguments.get("amount"), 1))
    scheduler = _scheduler(combat, context)
    if not scheduler.budget_of(actor):
        return {"error": f"规则集没有为 {actor.get('name')} 声明行动预算"}
    if not scheduler.spend_budget(actor, slot, amount):
        return {"error": f"{actor.get('name')} 的 {slot} 额度不足（需要 {amount}）"}
    _append_log(combat, f"{actor.get('name')} 消耗 {amount} 点 {slot}。", context)
    _save_combat(context, combat)
    state = _combat_summary_state(combat)
    return {**state, "summary": f"{actor.get('name')} 剩余 {slot}：{scheduler.budget_of(actor).get(slot, 0)}。"}


def end_combat(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    combat = _load_combat(context)
    if not combat:
        return {"error": "当前没有进行中的战斗"}
    from trpg_server import room_poison

    # 先结清本场已到期的回合制毒剂，再取消尚未到期的——战斗一结束就没有轮次
    # 上下文，留着只会在下一场战斗打到相同轮数时误触发。
    try:
        narrative = settle_narrative_poisons(
            getattr(context, "room_dir", None),
            round_no=max(1, _as_int(combat.get("round"), 1)),
            combat=combat,
            combat_id=combat.get("id"),
            room_id=getattr(context, "room_id", None),
            context=context,
            save_combat=False,
        )
        for text in narrative.get("messages") or []:
            _append_log(combat, text, context, mirror=False)
    except Exception:  # noqa: BLE001 - 结算失败不能阻止结束战斗
        logger.exception("战斗结束时结算回合制毒剂失败")
    try:
        dropped = room_poison.drop_round_entries(context.room_dir)
        if dropped:
            _append_log(combat, f"战斗结束，取消 {dropped} 条尚未到期的回合制毒剂。", context, mirror=False)
    except Exception:  # noqa: BLE001 - 清理失败不能阻止结束战斗
        logger.exception("清空回合制毒剂队列失败")
    # 战斗期间毒剂只改 combatant，结束时统一回写房间快照，避免角色卡停在中途数值。
    for combatant in (combat.get("combatants") or {}).values():
        if not isinstance(combatant, dict):
            continue
        try:
            _persist_player_state(context, combatant)
        except Exception:  # noqa: BLE001 - 单个角色回写失败不能阻止结束战斗
            logger.exception("战斗结束回写角色状态失败：%s", combatant.get("name"))
    # 规则集声明了效果能力时，战斗结束清掉可移除效果（条件/临时增益），
    # 休息型与不可逆效果保留。CoC7 没有 effects 能力，保持原样。
    try:
        ruleset = _combat_ruleset(combat, _combat_settings(context))
        if getattr(ruleset, "effects", None) is not None:
            from trpg_server.ruleset.effects import clear_effects

            for combatant in (combat.get("combatants") or {}).values():
                if not isinstance(combatant, dict):
                    continue
                for text in clear_effects(combatant, plugin=ruleset):
                    _append_log(combat, text, context, mirror=False)
    except Exception:  # noqa: BLE001 - 清理失败不能阻止结束战斗
        logger.exception("战斗结束清理效果失败")
    combat["active"] = False
    combat["ended_at"] = _timestamp()
    _append_log(combat, "战斗结束", context)
    _save_combat(context, combat)
    return {"active": False, "round": combat.get("round"), "summary": "战斗结束。"}


# ---------------------------------------------------------------------------
# 工具定义
# ---------------------------------------------------------------------------
COMBAT_START_TOOL = AgentTool(
    name="combat.start",
    description=(
        "开始一轮 COC7 战斗：建立参战者、按 DEX 排序（可选先攻检定）、记录回合与 HP。"
        "房间成员自动读取角色卡；NPC/怪物优先用剧本模块卡：传 module_id，"
        "或 participants 中的对象直接给出 dex/hp/skills/weapons/armor。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "module_id": {"type": "string", "description": "剧本中 npc/monster 模块 id；按模块卡数值自动建参"},
            "module_ids": {"type": "array", "items": {"type": "string"}, "description": "多个 NPC/怪物模块 id"},
            "participants": {
                "type": "array",
                "description": "参战者；字符串表示房间玩家，对象表示玩家或 NPC",
                "items": {
                    "anyOf": [
                        {"type": "string"},
                        {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "player_name": {"type": "string"},
                                "module_id": {"type": "string"},
                                "monster_id": {"type": "string", "description": "内容数据包中的怪物 id（如 SRD 数据包）"},
                                "is_npc": {"type": "boolean"},
                                "side": {"type": "string"},
                                "dex": {"type": "integer"},
                                "str": {"type": "integer"},
                                "siz": {"type": "integer"},
                                "con": {"type": "integer"},
                                "build": {"type": "integer"},
                                "hp": {"type": "integer"},
                                "max_hp": {"type": "integer"},
                                "ac": {"type": "integer", "description": "护甲等级（d20 规则集）"},
                                "armor": {"type": "integer"},
                                "skills": {"type": "object"},
                                "weapons": {"type": "array"},
                            },
                        },
                    ]
                },
            },
            "initiative_check": {"type": "boolean", "description": "是否用敏捷检定代替纯 DEX 排序"},
            "surprised": {"type": "array", "items": {"type": "string"}, "description": "被突袭的参战者"},
        },
    },
    handler=start_combat,
)

COMBAT_STATE_TOOL = AgentTool(
    name="combat.state",
    description="查看当前战斗轮次、行动顺序、当前行动者、HP/重伤/昏迷/濒死与每轮防御状态。",
    parameters={"type": "object", "properties": {}},
    handler=combat_state,
)

COMBAT_NEXT_TOOL = AgentTool(
    name="combat.next",
    description="推进到下一位行动者；到达顺序末尾时轮次 +1，并重置闪避/反击等每轮状态。",
    parameters={"type": "object", "properties": {}},
    handler=next_turn,
)

COMBAT_ATTACK_TOOL = AgentTool(
    name="combat.attack",
    description=(
        "攻击：d20 规则集按攻击加值对 AC 结算命中、暴击、伤害与抗性；"
        "百分制规则集按格斗对抗处理（目标可反击/闪避）。"
        "自动处理成功等级、伤害骰、护甲/抗性与重伤/昏迷/濒死。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "attacker": {"type": "string"},
            "target": {"type": "string"},
            "weapon": {"type": "string", "description": "武器名或数据包 id；省略则使用第一件武器"},
            "skill": {"type": "string", "description": "覆盖使用的技能名（默认按武器技能）"},
            "defense": {"type": "string", "enum": ["dodge", "counter", "none"]},
            "maneuver": {
                "type": "string",
                "description": "战技类型，如 disarm/trip/pin/escape/knockout（缴械/推倒/压制/脱离/击晕）",
            },
            "bonus_dice": {"type": "integer", "minimum": 0, "maximum": 2},
            "penalty_dice": {"type": "integer", "minimum": 0, "maximum": 2},
            "ignore_armor": {"type": "boolean"},
            "slot": {
                "type": "string",
                "description": "d20 规则集的行动槽：action（默认）、bonus_action、reaction",
            },
            "advantage": {"type": "boolean", "description": "d20 规则集：优势"},
            "disadvantage": {"type": "boolean", "description": "d20 规则集：劣势"},
            "cover": {
                "type": "string",
                "enum": ["none", "half", "three_quarters", "full"],
                "description": "d20 规则集：目标掩体",
            },
            "two_handed": {"type": "boolean", "description": "d20 规则集：双手握持，使用 versatile 伤害"},
            "offhand": {"type": "boolean", "description": "d20 规则集：双持副手攻击（不加正属性伤害调整值）"},
            "flanking": {"type": "boolean", "description": "d20 规则集：近战夹击（房规开启时获优势）"},
            "sneak_attack": {"type": "boolean", "description": "d20 规则集：游荡者偷袭（每回合限一次）"},
            "reckless": {"type": "boolean", "description": "d20 规则集：野蛮人鲁莽攻击"},
            "smite_slot": {"type": "integer", "minimum": 1, "maximum": 5, "description": "d20 规则集：圣武士至圣斩消耗法术位环阶"},
            "bonus_dice_formula": {"type": "string", "description": "d20 规则集：攻击额外加值骰（如 1d4 祝福术 / 1d6 诗人激励）"},
            "extra_damage_dice": {"type": "string", "description": "d20 规则集：额外伤害骰（如 1d6 猎人印记）"},
            "range_distance_ft": {"type": "integer", "minimum": 0, "description": "d20 规则集：目标距离（英尺），自动判定远射程劣势/超距"},
            "ranged_in_melee": {"type": "boolean", "description": "d20 规则集：5 尺内有敌对生物时远程攻击劣势"},
            "attack_roll": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "d20 规则集：玩家前端已掷出的 d20 结果（覆盖服务端随机）",
            },
            "request_id": {
                "type": "string",
                "description": "同一 request_id 重复提交只结算一次，不会再次扣行动预算或结算伤害。",
            },
            "idempotency_key": {
                "type": "string",
                "description": "request_id 的别名。",
            },
        },
        "required": ["attacker", "target"],
    },
    handler=attack_combatant,
)

COMBAT_SHOOT_TOOL = AgentTool(
    name="combat.shoot",
    description=(
        "远程射击：按武器射程自动判定普通/困难/极难，支持瞄准、抵近、掩体、移动目标、体格修正、"
        "连发与全自动、武器故障、贯穿伤害。目标不做闪避对抗。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "attacker": {"type": "string"},
            "target": {"type": "string"},
            "weapon": {"type": "string"},
            "range": {"type": "string", "description": "距离（码）或普通/困难/极难"},
            "aim": {"type": "boolean", "description": "上一轮已瞄准（未开启瞄准跟踪房规时直接给奖励骰）"},
            "aim_action": {"type": "boolean", "description": "本轮声明瞄准并消耗行动；瞄准跟踪房规开启时使用"},
            "point_blank": {"type": "boolean", "description": "抵近射击（DEX/5 英尺内）"},
            "cover": {"type": "boolean", "description": "目标处于掩体/部分遮蔽"},
            "in_melee": {"type": "boolean", "description": "目标正与同伴近战（射击入近战房规）"},
            "target_moving": {"type": "boolean", "description": "目标 MOV 8+ 高速移动"},
            "burst": {"type": "integer", "minimum": 1, "maximum": 10},
            "skill": {"type": "string"},
            "bonus_dice": {"type": "integer", "minimum": 0, "maximum": 2},
            "penalty_dice": {"type": "integer", "minimum": 0, "maximum": 2},
            "ignore_armor": {"type": "boolean"},
        },
        "required": ["attacker", "target", "weapon"],
    },
    handler=shoot_combatant,
)

COMBAT_DAMAGE_TOOL = AgentTool(
    name="combat.damage",
    description="对战斗中的目标直接结算伤害（坠落、火烧、毒、法术等），自动处理护甲、重伤、昏迷、濒死与死亡。",
    parameters={
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "amount": {"type": "integer"},
            "dice": {"type": "string", "description": "伤害骰表达式，如 1D6、2D10"},
            "armor": {"type": "integer"},
            "ignore_armor": {"type": "boolean"},
        },
        "required": ["target"],
    },
    handler=damage_combatant,
)

COMBAT_TREAT_TOOL = AgentTool(
    name="combat.treat",
    description=(
        "急救或医学治疗：急救限受伤后 1 小时内且每次伤势只能一次，成功 +1 HP 并稳定濒死；"
        "医学成功 +1D3 HP。未传 success 时自动做对应技能检定。healer 为施救者（默认由目标本人施救）。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "healer": {"type": "string", "description": "施救者；省略则用目标本人的技能"},
            "method": {"type": "string", "enum": ["first_aid", "medicine"]},
            "within_hour": {"type": "boolean"},
            "success": {"type": "boolean", "description": "已有检定结果时直接传入"},
        },
        "required": ["target", "method"],
    },
    handler=treat_combatant,
)

COMBAT_JOIN_TOOL = AgentTool(
    name="combat.join",
    description="战斗中追加参与者：按先攻插入顺序，不重置其他人的本轮行动/反应次数。",
    parameters={
        "type": "object",
        "properties": {
            "participant": {
                "type": "string",
                "description": "房间成员名；NPC 请直接传对象",
            },
            "module_id": {"type": "string", "description": "从场景模组导入的怪物/NPC"},
            "initiative_check": {"type": "boolean", "description": "是否对该参与者做可选敏捷检定"},
        },
    },
    handler=join_combat,
)

COMBAT_HEAL_TOOL = AgentTool(
    name="combat.heal",
    description="直接恢复耐久（KP 手动结算），濒死且耐久回到 1 点以上时解除濒死。",
    parameters={
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "amount": {"type": "integer", "minimum": 1},
        },
        "required": ["target", "amount"],
    },
    handler=heal_combatant,
)

def knockout_combatant(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """击晕（批次 4 房规）：钝器战技命中后只造成 1 点伤害并使目标昏迷 1D10 轮。"""
    room_options = _room_rule_options(context)
    settings = _combat_settings(context)
    detail_rules = _combat_detail_rules(settings)
    if not (room_options and room_options.combat_knockout and detail_rules):
        return {"error": "击晕房规未开启，请先在房规中开启「击晕」"}
    combat = _load_combat(context)
    if not combat.get("active"):
        return {"error": "当前没有进行中的战斗，请先 combat start"}
    label = _as_text(arguments.get("target"))
    target = _resolve_combatant(combat, label)
    if target is None:
        return {"error": f"找不到战斗参与者：{label or '（未提供 target）'}"}
    if target.get("dead"):
        return {"error": f"{target.get('name')} 已死亡，无法击晕"}
    damage = _apply_damage(
        context,
        target,
        detail_rules.KNOCKOUT_DAMAGE,
        settings=settings,
    )
    outcome = detail_rules.knockout_result(_roller(10))
    target["unconscious"] = True
    target["status"] = "unconscious"
    target["stunned"] = True
    target["knockout_rounds"] = outcome["rounds"]
    summary = (
        f"{target.get('name')} 被击晕，昏迷 {outcome['rounds']} 轮；"
        f"耐久 {damage.get('hp_before')}→{damage.get('hp_after')}。"
    )
    _append_log(combat, summary, context)
    _save_combat(context, combat)
    return {
        **_combat_summary_state(combat),
        "knockout": outcome,
        "damage": damage,
        "summary": summary,
    }


def hit_location_check(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """部位命中（批次 4 房规）：掷 1D20 定位，可附重伤后果描述。"""
    settings = _combat_settings(context)
    detail_rules = _combat_detail_rules(settings)
    room_options = _room_rule_options(context)
    if not (room_options and room_options.combat_hit_locations and detail_rules):
        return {"error": "部位命中房规未开启，请先在房规中开启「部位命中」"}
    raw = arguments.get("roll")
    roll = _as_int(raw, 0) if raw not in (None, "") else _roller(20)
    location = detail_rules.hit_location(roll)
    payload: dict[str, Any] = {"hit_location": location, "summary": f"命中部位：{location['location']}"}
    if arguments.get("major_wound"):
        effect = detail_rules.major_wound_effect(location["location"])
        if effect:
            payload["major_wound_effect"] = effect
            payload["summary"] = f"{payload['summary']}；{effect}"
    return payload


COMBAT_POISON_TOOL = AgentTool(
    name="combat.poison",
    description="毒剂结算：体质抵抗成功伤害减半。onset_rounds 大于 0 时登记到期轮，战斗轮推进到该轮时自动结算。",
    parameters={
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "damage": {"type": "string", "description": "伤害表达式，如 1D6 或 2D10+2"},
            "potency": {"type": "integer", "minimum": 0, "maximum": 2, "description": "毒性：CON 检定的惩罚骰数"},
            "doses": {"type": "integer", "minimum": 1, "description": "剂量倍数，默认 1"},
            "onset_rounds": {
                "type": "integer",
                "minimum": 0,
                "description": "发作轮数；大于 0 时延迟到该轮自动结算，传 0 则立即结算",
            },
        },
        "required": ["target", "damage"],
    },
    handler=poison_combatant,
)

COMBAT_POISON_QUEUE_TOOL = AgentTool(
    name="combat.poison_queue",
    description=(
        "战斗外的毒剂登记表。action=add 在叙事里给房间成员下毒：onset_rounds 按战斗回合到期"
        "（需要进行中的战斗），onset_days / onset_hours 按游戏时间到期（需要游戏时钟），"
        "都不给则立即结算；到期后由战斗轮推进或 room time advance 自动结算。action=list 查看待发作列表。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "list"], "description": "默认 list"},
            "target": {"type": "string", "description": "房间成员名 / 角色名"},
            "damage": {"type": "string", "description": "伤害表达式，如 1D6 或 2D10+2"},
            "potency": {"type": "integer", "minimum": 0, "maximum": 2, "description": "毒性：CON 检定的惩罚骰数"},
            "doses": {"type": "integer", "minimum": 1, "description": "剂量倍数，默认 1"},
            "onset_rounds": {"type": "integer", "minimum": 0, "description": "多少轮后发作"},
            "onset_hours": {"type": "integer", "minimum": 0, "description": "多少游戏小时后发作"},
            "onset_days": {"type": "integer", "minimum": 0, "description": "多少游戏天后发作"},
        },
        "required": ["action"],
    },
    handler=poison_queue,
)

COMBAT_KNOCKOUT_TOOL = AgentTool(
    name="combat.knockout",
    description=(
        "击晕（批次 4 房规）：钝器战技命中后结算，造成 1 点伤害并使目标昏迷 1D10 轮。"
        "需要房规 combat.knockout 开启，且必须有进行中的战斗。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "战斗参与者名 / 角色名"},
        },
        "required": ["target"],
    },
    handler=knockout_combatant,
)

COMBAT_HIT_LOCATION_TOOL = AgentTool(
    name="combat.hit_location",
    description=(
        "部位命中（批次 4 房规）：掷 1D20 返回命中部位；major_wound=true 时附部位重伤后果。"
        "需要房规 combat.hit_locations 开启。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "roll": {"type": "integer", "minimum": 1, "maximum": 20, "description": "省略则现掷 1D20"},
            "major_wound": {"type": "boolean", "description": "是否重伤（附带部位后果）"},
        },
    },
    handler=hit_location_check,
)

COMBAT_DELAY_TOOL = AgentTool(
    name="combat.delay",
    description="延迟行动：把自己的回合挪到本轮末尾；若已经是最后一人，则本轮放弃行动。",
    parameters={"type": "object", "properties": {}},
    handler=delay_combatant,
)

COMBAT_DISENGAGE_TOOL = AgentTool(
    name="combat.disengage",
    description="脱离近战：标记本轮已脱离，消耗本次行动。核心规则无借机攻击。",
    parameters={
        "type": "object",
        "properties": {"actor": {"type": "string", "description": "省略则使用当前行动者"}},
    },
    handler=disengage_combatant,
)

COMBAT_RELOAD_TOOL = AgentTool(
    name="combat.reload",
    description="装填/换弹：把指定武器弹药补满，消耗本轮行动。",
    parameters={
        "type": "object",
        "properties": {
            "actor": {"type": "string", "description": "省略则使用当前行动者"},
            "weapon": {"type": "string", "description": "省略则装填第一把有弹匣的远程武器"},
        },
    },
    handler=reload_combatant,
)

COMBAT_READY_TOOL = AgentTool(
    name="combat.ready",
    description="准备武器：准备后射击先攻按 DEX+50；耗时由房规 combat_ready_weapon_cost 决定。",
    parameters={
        "type": "object",
        "properties": {"actor": {"type": "string", "description": "省略则使用当前行动者"}},
    },
    handler=ready_combatant,
)

COMBAT_CAST_TOOL = AgentTool(
    name="combat.cast",
    description=(
        "战斗内施法：按 instant / one_round / two_rounds 计算生效时序，扣除 MP 与 SAN，"
        "MP 不足溢出扣 HP；打断按房规 combat_cast_interrupt 处理。具体法术效果由 KP/内容层结算。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "caster": {"type": "string", "description": "省略则使用当前行动者"},
            "spell": {"type": "string"},
            "cast_time": {
                "type": "string",
                "enum": ["instant", "one_round", "two_rounds"],
                "description": "即时 = DEX+50；1 轮 = 本轮 DEX；2 轮 = 次轮 DEX",
            },
            "mp_cost": {"type": "integer", "minimum": 0},
            "san_cost": {"type": "integer", "minimum": 0},
        },
        "required": ["spell"],
    },
    handler=cast_spell,
)

COMBAT_SPEND_TOOL = AgentTool(
    name="combat.spend",
    description=(
        "扣减通用行动槽。规则集声明 TurnModel 后可用：slot=action/bonus_action/reaction/movement，"
        "amount 为点数（移动按英尺）。用于附赠动作、反应与移动的额度消耗。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "actor": {"type": "string", "description": "省略则使用当前行动者"},
            "slot": {"type": "string", "description": "行动槽 key，如 action、bonus_action、reaction、movement"},
            "amount": {"type": "integer", "minimum": 1, "description": "消耗点数，默认 1；移动按英尺"},
        },
        "required": ["slot"],
    },
    handler=spend_combat_action,
)

COMBAT_END_TOOL = AgentTool(
    name="combat.end",
    description="结束当前战斗轮并保存战斗记录。",
    parameters={"type": "object", "properties": {}},
    handler=end_combat,
)


def _with_room_lock(handler: Any) -> Any:
    """把一次战斗动作的「读状态 → 修改 → 保存」包进统一的房间锁。

    地图插件、房间时钟与工作流都使用 ``room_clock.room_lock``；战斗动作也必须
    用同一把锁，否则移动力扣减与掉血会互相覆盖。锁可重入，动作内部再调用
    ``room_lock``（例如毒剂认领、工作流续跑）不会死锁。
    """

    def wrapped(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
        room_dir = getattr(context, "room_dir", None)
        if not room_dir:
            return handler(arguments, context)
        from trpg_server.room_clock import room_lock

        with room_lock(room_dir):
            return handler(arguments, context)

    wrapped.__name__ = getattr(handler, "__name__", "combat_handler")
    wrapped.__doc__ = getattr(handler, "__doc__", "")
    return wrapped


# 所有会写房间/战斗状态的战斗工具；只读的 combat.state / combat.poison_queue
# 不在此列，避免无谓串行。
_ROOM_LOCKED_HANDLERS = (
    "start_combat",
    "join_combat",
    "next_turn",
    "delay_combatant",
    "disengage_combatant",
    "reload_combatant",
    "ready_combatant",
    "cast_spell",
    "attack_combatant",
    "shoot_combatant",
    "damage_combatant",
    "treat_combatant",
    "heal_combatant",
    "poison_combatant",
    "knockout_combatant",
    "hit_location_check",
    "spend_combat_action",
    "end_combat",
)
for _handler_name in _ROOM_LOCKED_HANDLERS:
    globals()[_handler_name] = _with_room_lock(globals()[_handler_name])


COMBAT_TOOLS = [
    COMBAT_START_TOOL,
    COMBAT_JOIN_TOOL,
    COMBAT_STATE_TOOL,
    COMBAT_NEXT_TOOL,
    COMBAT_DELAY_TOOL,
    COMBAT_DISENGAGE_TOOL,
    COMBAT_RELOAD_TOOL,
    COMBAT_READY_TOOL,
    COMBAT_CAST_TOOL,
    COMBAT_ATTACK_TOOL,
    COMBAT_SHOOT_TOOL,
    COMBAT_DAMAGE_TOOL,
    COMBAT_HEAL_TOOL,
    COMBAT_POISON_TOOL,
    COMBAT_POISON_QUEUE_TOOL,
    COMBAT_KNOCKOUT_TOOL,
    COMBAT_HIT_LOCATION_TOOL,
    COMBAT_TREAT_TOOL,
    COMBAT_SPEND_TOOL,
    COMBAT_END_TOOL,
]
# AgentTool 是不可变 dataclass：把工具对象里的 handler 换成带锁版本。
COMBAT_TOOLS = [
    (
        _dataclass_replace(tool, handler=globals()[tool.handler.__name__])
        if getattr(tool.handler, "__name__", "") in _ROOM_LOCKED_HANDLERS
        else tool
    )
    for tool in COMBAT_TOOLS
]
COMBAT_TOOL_NAMES = [tool.name for tool in COMBAT_TOOLS]

from trpg_server.workflows import continuations

continuations.register("dnd5e.attack_after_reaction", _attack_after_reaction)

