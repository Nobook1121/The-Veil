"""5e 战斗借机攻击、HUD 可用动作清单与战术简报（从 combat_actions.py 拆分）."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from dnd5e_plugin.effects import condition_ids, effective_speed, flags_of
from trpg_server.ruleset.effects import effects_of

from .combat_catalog import (
    MAX_PENDING_NARRATIONS,
    TACTICAL_ACTION_CATALOG,
    _CONDITION_ZH,
    _as_int,
    _text,
    damage_type_zh,
    hp_tier_of,
)
from .combat_features_catalog import (
    class_feature_specs,
    class_id_of,
    ensure_feature_uses,
    extra_attacks_count,
    has_cunning_action,
    level_of,
    sneak_attack_dice,
)
from .tactical_actions import _usable_items

# ---------------------------------------------------------------------------
# 借机攻击离开威胁范围检测
# ---------------------------------------------------------------------------
def diagonal_rule_of(settings: Any = None, room_info: Mapping[str, Any] | None = None) -> str:
    """读取房间 ``dnd5e_diagonal_rule``（``5-5-5`` 或 ``5-10-5``）。"""
    raw = ""
    if settings is not None:
        hr = getattr(settings, "house_rules", None)
        if isinstance(hr, Mapping):
            raw = _text(hr.get("dnd5e_diagonal_rule")).lower()
        elif isinstance(settings, Mapping):
            raw = _text(settings.get("dnd5e_diagonal_rule")).lower()
    if not raw and isinstance(room_info, Mapping):
        try:
            from trpg_server.room_rules import resolve_settings

            resolved = resolve_settings(dict(room_info))
            hr = getattr(resolved, "house_rules", None)
            if isinstance(hr, Mapping):
                raw = _text(hr.get("dnd5e_diagonal_rule")).lower()
        except Exception:  # noqa: BLE001
            hr_raw = room_info.get("house_rules")
            if isinstance(hr_raw, Mapping):
                raw = _text(hr_raw.get("dnd5e_diagonal_rule")).lower()
                if not raw and isinstance(hr_raw.get("by_ruleset"), Mapping):
                    rs_map = hr_raw["by_ruleset"].get("dnd5e")
                    if isinstance(rs_map, Mapping):
                        raw = _text(rs_map.get("dnd5e_diagonal_rule")).lower()
    return "5-10-5" if raw == "5-10-5" else "5-5-5"


def cell_distance_ft(
    a: tuple[int, int],
    b: tuple[int, int],
    feet_per_cell: int = 5,
    diagonal_rule: str = "5-5-5",
) -> int:
    """方格测距（英尺）：支持默认 ``5-5-5``（Chebyshev）与 DMG 可选 ``5-10-5``。

    ``5-10-5`` 口径：第 1 步斜向计 1 格（5 尺），第 2 步计 2 格（10 尺），
    即 ``cells = straight + diag + diag // 2``（1 斜=5, 2 斜=15, 3 斜=20, 4 斜=30）。
    """
    dx = abs(int(a[0]) - int(b[0]))
    dy = abs(int(a[1]) - int(b[1]))
    unit = max(1, int(feet_per_cell))
    if str(diagonal_rule or "5-5-5").strip().lower() == "5-10-5":
        diag = min(dx, dy)
        straight = max(dx, dy) - diag
        return (straight + diag + (diag // 2)) * unit
    return max(dx, dy) * unit


def _cell_distance_ft(
    a: tuple[int, int],
    b: tuple[int, int],
    feet_per_cell: int = 5,
    diagonal_rule: str = "5-5-5",
) -> int:
    return cell_distance_ft(a, b, feet_per_cell=feet_per_cell, diagonal_rule=diagonal_rule)


def _melee_reach_ft(combatant: Mapping[str, Any]) -> int:
    best = 5
    for atk in combatant.get("attacks") or []:
        if not isinstance(atk, Mapping):
            continue
        if _text(atk.get("kind")).casefold() == "ranged":
            continue
        reach = _as_int(atk.get("reach_ft"), 0)
        if reach > best:
            best = reach
        props = {_text(p).casefold() for p in (atk.get("properties") or [])}
        if "reach" in props and best < 10:
            best = 10
    return best


def detect_opportunity_attacks(
    combat: Mapping[str, Any],
    mover_name: str,
    from_cell: tuple[int, int],
    to_cell: tuple[int, int],
    token_positions: Mapping[str, tuple[int, int]],
    *,
    feet_per_cell: int = 5,
    diagonal_rule: str = "5-5-5",
) -> list[dict[str, Any]]:
    """移动后检测可能触发的借机攻击候选者（离开敌方近战触及且未撤离）。"""
    combatants = combat.get("combatants") if isinstance(combat.get("combatants"), Mapping) else {}
    mover = combatants.get(mover_name)
    if not isinstance(mover, Mapping):
        return []
    if mover.get("disengaged") or flags_of(mover).get("no_opportunity_attack"):
        return []
    mover_conds = condition_ids(mover)
    if mover_conds & {"invisible", "隐形"}:
        return []
    mover_side = str(mover.get("side") or ("player" if mover.get("is_player") else "enemy"))
    triggers: list[dict[str, Any]] = []
    for name, other in combatants.items():
        if not isinstance(other, Mapping) or name == mover_name:
            continue
        if other.get("dead") or other.get("unconscious") or other.get("dying"):
            continue
        o_side = str(other.get("side") or ("player" if other.get("is_player") else "enemy"))
        if o_side == mover_side:
            continue
        o_flags = flags_of(other)
        if o_flags.get("incapacitated") or o_flags.get("can_take_reactions") is False:
            continue
        if condition_ids(other) & {"blinded", "目盲"}:
            continue
        budget = other.get("budget") if isinstance(other.get("budget"), Mapping) else {}
        if _as_int(budget.get("reaction"), 0) <= 0:
            continue
        pos = token_positions.get(str(name)) or token_positions.get(str(name).casefold())
        if not pos:
            continue
        reach = _melee_reach_ft(other)
        dist_before = _cell_distance_ft(from_cell, pos, feet_per_cell, diagonal_rule=diagonal_rule)
        dist_after = _cell_distance_ft(to_cell, pos, feet_per_cell, diagonal_rule=diagonal_rule)
        if dist_before <= reach < dist_after:
            melee = next(
                (a for a in (other.get("attacks") or []) if isinstance(a, Mapping) and _text(a.get("kind")).casefold() != "ranged"),
                None,
            )
            triggers.append(
                {
                    "attacker": str(name),
                    "target": mover_name,
                    "is_player": bool(other.get("is_player")),
                    "reach_ft": reach,
                    "weapon": _text((melee or {}).get("name")) or "徒手",
                    "distance_before_ft": dist_before,
                    "distance_after_ft": dist_after,
                }
            )
    return triggers


# ---------------------------------------------------------------------------
# FVTT 风格行动卡装配（含观察者裁剪）
# ---------------------------------------------------------------------------
def _effect_badges(combatant: Mapping[str, Any]) -> list[dict[str, Any]]:
    badges: list[dict[str, Any]] = []
    seen: set[str] = set()
    for eff in effects_of(combatant):
        label = _text(eff.get("label"))
        detail = eff.get("detail") if isinstance(eff.get("detail"), Mapping) else {}
        cid = _text(detail.get("condition")).casefold()
        if not label and cid:
            label = _CONDITION_ZH.get(cid, cid)
        if not label:
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        dur = eff.get("duration") if isinstance(eff.get("duration"), Mapping) else {}
        badges.append(
            {
                "id": _text(eff.get("id")),
                "kind": _text(eff.get("kind")),
                "label": label,
                "remaining": dur.get("remaining"),
                "unit": _text(dur.get("unit")),
            }
        )
    for raw in combatant.get("conditions") or []:
        cid = _text(raw).casefold()
        label = _CONDITION_ZH.get(cid, _text(raw))
        if label and label.casefold() not in seen:
            seen.add(label.casefold())
            badges.append({"id": cid, "kind": "condition", "label": label, "remaining": None, "unit": ""})
    return badges


def _spell_slot_summary(combatant: Mapping[str, Any]) -> list[dict[str, Any]]:
    slots = combatant.get("spell_slots") if isinstance(combatant.get("spell_slots"), Mapping) else {}
    rows: list[dict[str, Any]] = []
    for key in sorted(slots.keys(), key=lambda x: (0, int(x)) if str(x).isdigit() else (1, str(x))):
        row = slots.get(key)
        if not isinstance(row, Mapping):
            continue
        mx = max(0, _as_int(row.get("max"), 0))
        used = max(0, _as_int(row.get("used"), 0))
        if mx <= 0:
            continue
        rows.append({"level": str(key), "max": mx, "used": used, "remaining": max(0, mx - used)})
    return rows


def build_combat_options(
    combat: Mapping[str, Any],
    actor: dict[str, Any] | None,
    *,
    actor_card: Mapping[str, Any] | None = None,
    is_manager: bool = False,
    viewer_user_id: str = "",
    ruleset: Any = None,
    settings: Any = None,
    token_positions: Mapping[str, tuple[int, int]] | None = None,
    pending_workflows: list[dict[str, Any]] | None = None,
    ai_kp_enabled: bool = True,
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """装配 FVTT 风格行动面板载荷；严格按观察者裁剪敌方精确 HP。"""
    order_names = [str(n) for n in (combat.get("order") or [])]
    turn_idx = _as_int(combat.get("turn"), 0)
    current_name = order_names[turn_idx] if 0 <= turn_idx < len(order_names) else ""
    combatants = combat.get("combatants") if isinstance(combat.get("combatants"), Mapping) else {}
    positions = token_positions or {}

    order_rows: list[dict[str, Any]] = []
    for name in order_names:
        c = combatants.get(name)
        if not isinstance(c, Mapping):
            continue
        is_player = bool(c.get("is_player"))
        is_self = is_player and bool(viewer_user_id) and str(c.get("user_id") or "") == str(viewer_user_id)
        show_exact = bool(is_manager or is_player)
        tier_id, tier_label = hp_tier_of(
            c.get("hp"),
            c.get("max_hp"),
            dead=bool(c.get("dead")),
            dying=bool(c.get("dying")),
            unconscious=bool(c.get("unconscious")),
        )
        conc = c.get("concentration") if isinstance(c.get("concentration"), Mapping) else None
        row: dict[str, Any] = {
            "name": name,
            "is_player": is_player,
            "is_self": is_self,
            "is_current": name == current_name,
            "side": str(c.get("side") or ("player" if is_player else "enemy")),
            "initiative": _as_int(c.get("initiative"), 0),
            "status": str(c.get("status") or "active"),
            "hp_tier": tier_id,
            "hp_tier_label": tier_label,
            "dead": bool(c.get("dead")),
            "dying": bool(c.get("dying")),
            "unconscious": bool(c.get("unconscious")),
            "surprised": name.casefold() in {_text(s).casefold() for s in (combat.get("surprised") or [])}
            and _as_int(combat.get("round"), 1) == 1,
            "disengaged": bool(c.get("disengaged")),
            "badges": _effect_badges(c),
            "concentration": _text(conc.get("spell_name") or conc.get("spell")) if conc else "",
            "death_saves": dict(c.get("death_saves")) if (show_exact and isinstance(c.get("death_saves"), Mapping)) else None,
        }
        if show_exact:
            row["hp"] = max(0, _as_int(c.get("hp"), 0))
            row["max_hp"] = max(1, _as_int(c.get("max_hp"), 1))
            row["temp_hp"] = max(0, _as_int(c.get("temp_hp"), 0))
            row["ac"] = _as_int(c.get("armorClass") or c.get("ac"), 10)
            row["budget"] = dict(c.get("budget") or {})
        else:
            row["hp"] = None
            row["max_hp"] = None
            row["temp_hp"] = 0
            row["ac"] = None
        order_rows.append(row)

    result: dict[str, Any] = {
        "active": bool(combat.get("active")),
        "round": max(1, _as_int(combat.get("round"), 1)),
        "turn": turn_idx,
        "current": current_name,
        "order": order_rows,
        "is_manager": bool(is_manager),
        "ai_kp_enabled": bool(ai_kp_enabled),
        "policy": dict(policy or {}),
        "pending_workflows": list(pending_workflows or []),
        "pending_opportunity_attacks": [
            dict(r) for r in (combat.get("pending_opportunity_attacks") or []) if isinstance(r, Mapping)
        ],
        "log": list(combat.get("log") or [])[-12:],
        "last_event": combat.get("last_event") if isinstance(combat.get("last_event"), Mapping) else None,
        "actor": None,
        "can_act": False,
        "can_end_turn": False,
        "flanking_enabled": bool(
            isinstance(getattr(settings, "house_rules", None), Mapping)
            and settings.house_rules.get("dnd5e_flanking")
        ),
        "cover_enabled": str(
            (getattr(settings, "house_rules", None) or {}).get("dnd5e_cover_rule", "standard")
        ).lower() != "none",
    }

    if actor is None:
        return result

    actor_name = str(actor.get("name") or "")
    actor_is_current = actor_name == current_name
    actor_owner = str(actor.get("user_id") or "")
    controls_actor = bool(is_manager or (viewer_user_id and actor_owner == str(viewer_user_id)))
    can_act = bool(controls_actor and actor_is_current and not actor.get("dead") and not actor.get("unconscious") and not actor.get("dying"))
    can_end_turn = bool(controls_actor and actor_is_current)
    budget = dict(actor.get("budget") or {"action": 1, "bonus_action": 1, "reaction": 1, "movement": _as_int(actor.get("speed_ft"), 30)})
    extra_per_action = extra_attacks_count(actor, actor_card)
    attacks_rem = max(0, _as_int(actor.get("attacks_remaining_in_action"), 0))
    has_action = _as_int(budget.get("action"), 0) > 0
    has_bonus = _as_int(budget.get("bonus_action"), 0) > 0
    has_reaction = _as_int(budget.get("reaction"), 0) > 0
    rem_move = max(0, _as_int(budget.get("movement"), 0))
    cunning = has_cunning_action(actor, actor_card)
    a_conds = condition_ids(actor)
    a_flags = flags_of(actor)
    incap = bool(a_flags.get("incapacitated") or a_flags.get("can_take_actions") is False)
    sneak_dice = sneak_attack_dice(actor, actor_card)
    sneak_used = bool(actor.get("sneak_attack_used_turn"))
    cid = class_id_of(actor, actor_card)
    lvl = level_of(actor, actor_card)
    slot_rows = _spell_slot_summary(actor)
    available_slot_levels = [int(r["level"]) for r in slot_rows if r["level"].isdigit() and r["remaining"] > 0]
    can_smite = cid == "paladin" and lvl >= 2 and bool(available_slot_levels)

    # 武器攻击列表
    weapons: list[dict[str, Any]] = []
    for atk in actor.get("attacks") or []:
        if not isinstance(atk, Mapping):
            continue
        props = [_text(p).casefold() for p in (atk.get("properties") or []) if _text(p)]
        kind = _text(atk.get("kind")).casefold() or "melee"
        bonus = _as_int(atk.get("attack_bonus"), 0)
        dmg_bonus = _as_int(atk.get("damage_bonus"), 0)
        dmg_dice = _text(atk.get("damage_dice") or "1d4")
        dmg_label = f"{dmg_dice}{'+' + str(dmg_bonus) if dmg_bonus > 0 else (str(dmg_bonus) if dmg_bonus < 0 else '')}"
        is_light = "light" in props
        sneak_ok = bool(sneak_dice and not sneak_used and (kind == "ranged" or "finesse" in props))
        rng_info = atk.get("range") if isinstance(atk.get("range"), Mapping) else {}
        weapons.append(
            {
                "id": _text(atk.get("id") or atk.get("name")),
                "name": _text(atk.get("name")),
                "kind": kind,
                "attack_bonus": bonus,
                "hit_label": f"{'+' if bonus >= 0 else ''}{bonus}",
                "damage_dice": dmg_dice,
                "damage_bonus": dmg_bonus,
                "damage_label": dmg_label,
                "damage_type": _text(atk.get("damage_type") or "bludgeoning"),
                "damage_type_zh": damage_type_zh(atk.get("damage_type") or "bludgeoning"),
                "versatile_dice": _text(atk.get("versatile_dice")),
                "properties": props,
                "reach_ft": _as_int(atk.get("reach_ft"), 10 if "reach" in props else 5),
                "range": dict(rng_info) if rng_info else None,
                "uses": dict(atk.get("uses")) if isinstance(atk.get("uses"), Mapping) else None,
                "can_attack": bool(can_act and not incap and (has_action or attacks_rem > 0)),
                "can_offhand": bool(can_act and not incap and has_bonus and kind == "melee" and is_light),
                "can_reaction": bool(controls_actor and not incap and has_reaction and kind == "melee"),
                "sneak_attack_eligible": sneak_ok,
                "extra_damage": list(atk.get("extra_damage") or []),
                "rider_save": dict(atk.get("rider_save")) if isinstance(atk.get("rider_save"), Mapping) else None,
            }
        )

    # 法术列表
    spells_out: list[dict[str, Any]] = []
    spells_engine = getattr(ruleset, "spells", None) if ruleset is not None else None
    if spells_engine is not None and hasattr(spells_engine, "list_spells"):
        try:
            listing = spells_engine.list_spells(actor, actor_card) or {}
            raw_spells = listing.get("spells") if isinstance(listing, Mapping) else listing
            for sp in raw_spells if isinstance(raw_spells, list) else []:
                if not isinstance(sp, Mapping):
                    continue
                sp_lvl = max(0, _as_int(sp.get("level"), 0))
                req_slot = _text(sp.get("action_slot") or sp.get("required_slot"))
                if not req_slot and hasattr(spells_engine, "required_slot"):
                    req_slot = str(spells_engine.required_slot(sp.get("id") or sp.get("name")) or "action")
                req_slot = req_slot or "action"
                slot_ok = has_action if req_slot == "action" else (has_bonus if req_slot == "bonus_action" else has_reaction)
                upcast_levels = [lv for lv in available_slot_levels if lv >= sp_lvl] if sp_lvl > 0 else [0]
                hud_meta = (
                    spells_engine.spell_hud_meta(sp.get("id") or sp.get("name"), actor_card)
                    if callable(getattr(spells_engine, "spell_hud_meta", None))
                    else {}
                )
                spells_out.append(
                    {
                        "id": _text(sp.get("id") or sp.get("name")),
                        "name": _text(sp.get("name") or sp.get("id")),
                        "level": sp_lvl,
                        "slot": req_slot,
                        "concentration": bool(sp.get("concentration")),
                        "ritual": bool(sp.get("ritual")),
                        "range": _text(sp.get("range")),
                        "save_ability": _text(sp.get("save_ability") or hud_meta.get("save_ability")),
                        "target_mode": _text(sp.get("target_mode")),
                        "area": hud_meta.get("area"),
                        "secondary_area": hud_meta.get("secondary_area"),
                        "secondary_activity_count": _as_int(hud_meta.get("secondary_activity_count"), 0),
                        "secondary_labels": list(hud_meta.get("secondary_labels") or []),
                        "available_slot_levels": upcast_levels,
                        "can_cast": bool(can_act and not incap and slot_ok and (sp_lvl == 0 or bool(upcast_levels)) and sp.get("available", True)),
                        "summary": _text(sp.get("summary") or sp.get("school")),
                    }
                )
        except Exception:  # noqa: BLE001 - 法术清单异常不能拖垮行动栏
            spells_out = []

    # 标准 5e 战术动作列表
    tactical_out: list[dict[str, Any]] = []
    base_speed = max(0, _as_int(actor.get("speed_ft"), 30))
    for spec in TACTICAL_ACTION_CATALOG:
        sid = spec["id"]
        spec_slot = spec["slot"]
        available = can_act and not incap
        reason = ""
        use_slot = spec_slot
        if sid == "stand_up":
            if "prone" not in a_conds:
                available = False
                reason = "当前未倒地"
            elif rem_move < base_speed // 2:
                available = False
                reason = f"需要至少 {base_speed // 2} ft 移动力"
        elif sid == "escape_grapple":
            if "grappled" not in a_conds:
                available = False
                reason = "当前未受擒"
            elif not has_action:
                available = False
                reason = "动作额度已用完"
        elif sid == "stabilize":
            any_dying = any(bool(c.get("dying")) for c in combatants.values() if isinstance(c, Mapping))
            if not any_dying:
                available = False
                reason = "场上没有濒死角色"
            elif not has_action:
                available = False
                reason = "动作额度已用完"
        elif spec.get("uses_attack_slot"):
            if not (has_action or attacks_rem > 0):
                available = False
                reason = "动作与额外攻击已用完"
            elif attacks_rem > 0 and not has_action:
                use_slot = "extra_attack"
        elif spec.get("cunning_bonus") and cunning:
            if not has_action and has_bonus:
                use_slot = "bonus_action"
            elif not has_action and not has_bonus:
                available = False
                reason = "动作与附赠动作均已用完"
        elif spec_slot == "action" and not has_action:
            available = False
            reason = "动作额度已用完"
        elif spec_slot == "bonus_action" and not has_bonus:
            available = False
            reason = "附赠动作已用完"
        tactical_out.append(
            {
                **spec,
                "effective_slot": use_slot,
                "can_use_as_bonus": bool(spec.get("cunning_bonus") and cunning and has_bonus),
                "available": bool(available),
                "reason": reason if not available else "",
            }
        )

    # 职业特性列表
    uses_map = ensure_feature_uses(actor, actor_card)
    features_out: list[dict[str, Any]] = []
    for spec in class_feature_specs(actor, actor_card):
        rkey = str(spec.get("resource_key") or spec["id"])
        row = uses_map.get(rkey)
        mx = _as_int(row.get("max"), 0) if isinstance(row, Mapping) else 0
        used = _as_int(row.get("used"), 0) if isinstance(row, Mapping) else 0
        rem = max(0, mx - used)
        fslot = str(spec.get("slot") or "action")
        slot_ok = True if fslot == "free" else (has_action if fslot == "action" else has_bonus)
        cost = max(1, _as_int(spec.get("cost"), 1))
        uses_ok = True if _as_int(spec.get("max_uses"), 0) <= 0 else rem >= cost
        features_out.append(
            {
                **spec,
                "remaining": rem if mx > 0 else None,
                "max": mx if mx > 0 else None,
                "available": bool(can_act and not incap and slot_ok and uses_ok),
            }
        )

    # 目标列表（带空间距离与射程提示）
    diag_rule = diagonal_rule_of(settings)
    actor_pos = positions.get(actor_name) or positions.get(actor_name.casefold())
    targets_out: list[dict[str, Any]] = []
    for row in order_rows:
        tname = row["name"]
        t_pos = positions.get(tname) or positions.get(tname.casefold())
        dist_ft = (
            _cell_distance_ft(actor_pos, t_pos, 5, diagonal_rule=diag_rule)
            if (actor_pos and t_pos and tname != actor_name)
            else None
        )
        targets_out.append(
            {
                "name": tname,
                "side": row["side"],
                "is_player": row["is_player"],
                "is_self": tname == actor_name,
                "hp": row["hp"],
                "max_hp": row["max_hp"],
                "hp_tier": row["hp_tier"],
                "hp_tier_label": row["hp_tier_label"],
                "status": row["status"],
                "dead": row["dead"],
                "dying": row["dying"],
                "badges": row["badges"],
                "distance_ft": dist_ft,
                "in_melee": (dist_ft is not None and dist_ft <= 5),
                "cell": {"x": int(t_pos[0]), "y": int(t_pos[1])} if t_pos else None,
            }
        )

    # 激励骰/可选加值骰
    inspiration_dice = ""
    for eff in effects_of(actor, kind="feature"):
        det = eff.get("detail") if isinstance(eff.get("detail"), Mapping) else {}
        if det.get("feature") == "bardic_inspiration" and _text(det.get("bonus_dice")):
            inspiration_dice = _text(det.get("bonus_dice"))
            break

    result.update(
        {
            "actor": {
                "name": actor_name,
                "class_id": cid,
                "level": lvl,
                "hp": max(0, _as_int(actor.get("hp"), 0)),
                "max_hp": max(1, _as_int(actor.get("max_hp"), 1)),
                "temp_hp": max(0, _as_int(actor.get("temp_hp"), 0)),
                "ac": _as_int(actor.get("armorClass") or actor.get("ac"), 10),
                "speed_ft": base_speed,
                "budget": budget,
                "extra_attacks_per_action": extra_per_action,
                "attacks_remaining_in_action": attacks_rem,
                "spell_slots": slot_rows,
                "badges": _effect_badges(actor),
                "concentration": actor.get("concentration") or None,
                "death_saves": actor.get("death_saves") or None,
                "ready_state": actor.get("ready_state") or None,
                "sneak_attack_dice": sneak_dice if not sneak_used else "",
                "can_smite": can_smite,
                "smite_slot_levels": available_slot_levels if can_smite else [],
                "cunning_action": cunning,
                "inspiration_dice": inspiration_dice,
            },
            "can_act": can_act,
            "can_end_turn": can_end_turn,
            "diagonal_rule": diag_rule,
            "weapons": weapons,
            "spells": spells_out,
            "tactical": tactical_out,
            "features": features_out,
            "items": _usable_items(actor, actor_card),
            "targets": targets_out,
        }
    )
    return result


# ---------------------------------------------------------------------------
# AI DM 实时战况简报（经 kp_context 服务注入，零改 turn_pipeline.py）
# ---------------------------------------------------------------------------
def record_pending_narration(combat: dict[str, Any], entry: Mapping[str, Any]) -> None:
    """记录一条已由 VTT 服务端结算、等待 AI DM 电影化描写的事件。"""
    bucket = combat.get("pending_narrations")
    if not isinstance(bucket, list):
        bucket = []
        combat["pending_narrations"] = bucket
    bucket.append(dict(entry))
    del bucket[:-MAX_PENDING_NARRATIONS]
    combat["last_event"] = dict(entry)


def build_combat_tactical_brief(room_dir: Any, info: Mapping[str, Any] | None = None) -> str:
    """生成紧凑的【5e 战况简报】，仅在战斗进行中返回非空字符串。"""
    if not room_dir:
        return ""
    try:
        from trpg_server.agents.room_state import load_room_state

        combat = load_room_state(Path(room_dir)).get("combat")
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(combat, Mapping) or not combat.get("active"):
        return ""
    order = [str(n) for n in (combat.get("order") or []) if str(n).strip()]
    turn = _as_int(combat.get("turn"), 0)
    current = order[turn] if 0 <= turn < len(order) else "未知"
    round_no = max(1, _as_int(combat.get("round"), 1))
    combatants = combat.get("combatants") if isinstance(combat.get("combatants"), Mapping) else {}

    lines = [f"【5e 战况简报】第 {round_no} 轮｜当前行动者：{current}"]
    cur_obj = combatants.get(current)
    if isinstance(cur_obj, Mapping):
        b = cur_obj.get("budget") if isinstance(cur_obj.get("budget"), Mapping) else {}
        extra_rem = _as_int(cur_obj.get("attacks_remaining_in_action"), 0)
        extra_txt = f"｜剩余额外攻击 {extra_rem}" if extra_rem > 0 else ""
        role_txt = "玩家" if cur_obj.get("is_player") else "NPC/怪物（由 AI DM 操控）"
        lines.append(
            f"- 当前身份：{role_txt}｜行动经济：动作 {b.get('action', 0)} / 附赠 {b.get('bonus_action', 0)} / "
            f"反应 {b.get('reaction', 0)} / 移动 {b.get('movement', 0)} ft{extra_txt}"
        )

    roster_parts: list[str] = []
    for name in order[:12]:
        c = combatants.get(name)
        if not isinstance(c, Mapping):
            continue
        _tid, tlabel = hp_tier_of(
            c.get("hp"), c.get("max_hp"),
            dead=bool(c.get("dead")), dying=bool(c.get("dying")), unconscious=bool(c.get("unconscious")),
        )
        hp_txt = f"{_as_int(c.get('hp'), 0)}/{_as_int(c.get('max_hp'), 1)}"
        thp = _as_int(c.get("temp_hp"), 0)
        if thp > 0:
            hp_txt += f"+{thp}临时"
        tags = [b["label"] for b in _effect_badges(c)]
        conc = c.get("concentration") if isinstance(c.get("concentration"), Mapping) else None
        if conc:
            tags.append(f"专注:{_text(conc.get('spell_name') or conc.get('spell'))}")
        if c.get("disengaged") and "撤离" not in tags:
            tags.append("撤离")
        traits = [
            _text(t.get("name") if isinstance(t, Mapping) else t)
            for t in (c.get("traits") or [])[:3]
            if _text(t.get("name") if isinstance(t, Mapping) else t)
        ]
        trait_txt = f"（特性:{'/'.join(traits)}）" if (traits and not c.get("is_player")) else ""
        tag_txt = f" [{'、'.join(tags)}]" if tags else ""
        mark = "▶" if name == current else ""
        roster_parts.append(
            f"{mark}{name}(AC{_as_int(c.get('armorClass') or c.get('ac'), 10)},HP {hp_txt}/{tlabel}){tag_txt}{trait_txt}"
        )
    if roster_parts:
        lines.append("- 参战顺位：" + "；".join(roster_parts))

    # 待决工作流（反应/豁免）
    try:
        from trpg_server.workflows.engine import WorkflowEngine
        from trpg_server.workflows.model import FLOW_WAITING

        waiting = WorkflowEngine(room_dir).list(status=FLOW_WAITING, limit=5)
        if waiting:
            w_parts: list[str] = []
            for flow in waiting:
                steps = [
                    f"{s.get('id')}({s.get('label')})"
                    for s in (flow.get("steps") or [])
                    if isinstance(s, Mapping) and s.get("status") == "waiting"
                ]
                if steps:
                    w_parts.append(f"{flow.get('id')}[{flow.get('kind')}]:等待{'、'.join(steps)}")
            if w_parts:
                lines.append("- ⚠ 待决中断窗口：" + "；".join(w_parts) + "（请先询问或用 reaction.resolve / workflow.decide 结算）")
    except Exception:  # noqa: BLE001
        pass

    # 最近战桌已结算动作（防止 AI DM 重复掷骰）
    pending_narr = combat.get("pending_narrations") if isinstance(combat.get("pending_narrations"), list) else []
    if pending_narr:
        recent = [
            f"{_text(e.get('summary'))}" + (f" [体感:{_text((e.get('cues') or {}).get('impact_label'))}]" if isinstance(e.get("cues"), Mapping) and e["cues"].get("impact_label") else "")
            for e in pending_narr[-3:]
            if isinstance(e, Mapping) and _text(e.get("summary"))
        ]
        if recent:
            lines.append("- 最近战桌已权威结算（勿重复掷骰，请直接做电影化描写）：" + " | ".join(recent))

    # 借机攻击提醒
    oa = combat.get("pending_opportunity_attacks")
    if isinstance(oa, list) and oa:
        oa_txt = "；".join(
            f"{_text(r.get('attacker'))} 可对离开 {r.get('reach_ft', 5)} 尺的 {_text(r.get('target'))} 发动借机攻击"
            for r in oa[:3]
            if isinstance(r, Mapping)
        )
        if oa_txt:
            lines.append(f"- ⚠ 借机攻击触发：{oa_txt}（可用 combat.attack 且 slot='reaction' 结算）")

    return "\n".join(lines)
