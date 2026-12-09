"""5e 通用战术动作与消耗预算执行（从 combat_actions.py 拆分）."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from dnd5e_plugin.effects import Dnd5eEffects, condition_ids, effective_speed, flags_of
from dnd5e_plugin.rules import ability_modifier, proficiency_bonus, sheet_of
from trpg_server.ruleset.contracts import CheckRequest
from trpg_server.ruleset.effects import add_effect, effects_of, remove_effect

from .combat_catalog import (
    _POTION_HEAL_TABLE,
    _as_int,
    _default_rng,
    _roll_expression,
    _text,
    build_narrative_cues,
)
from .combat_features_catalog import (
    class_id_of,
    extra_attacks_count,
    has_cunning_action,
    level_of,
)

# ---------------------------------------------------------------------------
# 消耗预算辅助
# ---------------------------------------------------------------------------
def _spend_slot(actor: dict[str, Any], slot: str, amount: int = 1) -> tuple[bool, str]:
    if slot == "free":
        return True, ""
    budget = actor.get("budget")
    if not isinstance(budget, dict):
        return True, ""
    if slot not in budget:
        return False, f"{actor.get('name')} 没有行动槽“{slot}”"
    current = max(0, _as_int(budget.get(slot), 0))
    if current < amount:
        label_map = {"action": "动作", "bonus_action": "附赠动作", "reaction": "反应", "movement": "移动力"}
        return False, f"{actor.get('name')} 的{label_map.get(slot, slot)}不足（剩余 {current}，需要 {amount}）"
    budget[slot] = current - amount
    return True, ""


def _spend_attack_or_action(actor: dict[str, Any]) -> tuple[bool, str, str]:
    """擒抱/推撞可替代一次「额外攻击」；否则消耗完整 action 并开启剩余攻击次数。"""
    rem = max(0, _as_int(actor.get("attacks_remaining_in_action"), 0))
    if rem > 0:
        actor["attacks_remaining_in_action"] = rem - 1
        return True, "extra_attack", ""
    ok, err = _spend_slot(actor, "action", 1)
    if not ok:
        return False, "action", err
    extra = extra_attacks_count(actor)
    if extra > 1:
        actor["attacks_remaining_in_action"] = extra - 1
    return True, "action", ""


def _check_card(combatant: Mapping[str, Any], card: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if isinstance(card, Mapping) and card:
        return card
    return {
        "name": combatant.get("name"),
        "sheet": {
            "level": _as_int(combatant.get("level"), 1),
            "abilities": dict(combatant.get("abilities") or {}),
            "proficiencies": dict(combatant.get("proficiencies") or {}),
            "skills": dict(combatant.get("skills") or {}),
        },
    }


def _roll_skill(
    combatant: Mapping[str, Any],
    card: Mapping[str, Any] | None,
    skill_name: str,
    *,
    dc: int = 10,
    advantage: bool = False,
    disadvantage: bool = False,
    rng: Any = None,
) -> dict[str, Any]:
    from dnd5e_plugin.checks import Dnd5eChecks

    checks = Dnd5eChecks()
    outcome = checks.roll_outcome(
        _check_card(combatant, card),
        CheckRequest(
            kind="skill",
            name=skill_name,
            target=dc,
            extra={"advantage": advantage, "disadvantage": disadvantage},
        ),
        rng or _default_rng,
    )
    return {
        "skill": skill_name,
        "total": _as_int(outcome.total, 0),
        "dice": list(outcome.dice),
        "dc": dc,
        "success": bool(outcome.success),
        "degree": outcome.degree,
        "summary": str((outcome.presentation or {}).get("summary") or ""),
    }


def _usable_items(combatant: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    sheet = sheet_of(card) if isinstance(card, Mapping) else {}
    raw = sheet.get("equipment")
    if isinstance(raw, Mapping):
        raw = raw.get("items")
    if not isinstance(raw, list):
        raw = combatant.get("items") if isinstance(combatant.get("items"), list) else []
    rows: list[dict[str, Any]] = []
    for entry in raw:
        if isinstance(entry, str):
            key = entry.strip().casefold()
            if key in _POTION_HEAL_TABLE:
                dice, zh = _POTION_HEAL_TABLE[key]
                rows.append({"id": entry.strip(), "name": zh, "heal_dice": dice, "quantity": 1, "kind": "potion"})
            continue
        if not isinstance(entry, Mapping):
            continue
        name = _text(entry.get("name") or entry.get("id") or entry.get("item_id"))
        if not name:
            continue
        key = name.casefold()
        item_id = _text(entry.get("id") or entry.get("item_id") or name)
        qty = _as_int(entry.get("quantity"), 1)
        uses = entry.get("uses") if isinstance(entry.get("uses"), Mapping) else None
        remaining = _as_int(uses.get("value"), qty) if uses else qty
        if remaining <= 0:
            continue
        matched = _POTION_HEAL_TABLE.get(key) or _POTION_HEAL_TABLE.get(item_id.casefold())
        category = _text(entry.get("category") or entry.get("type")).casefold()
        if matched:
            dice, zh = matched
            rows.append(
                {
                    "id": item_id,
                    "name": zh if name.isascii() else name,
                    "heal_dice": dice,
                    "quantity": remaining,
                    "kind": "potion",
                }
            )
        elif category in {"consumable", "potion", "scroll", "tool", "消耗品", "药水"} or uses is not None:
            rows.append(
                {
                    "id": item_id,
                    "name": name,
                    "heal_dice": _text(entry.get("heal_dice")),
                    "quantity": remaining,
                    "kind": category or "consumable",
                }
            )
    return rows


def _consume_item_quantity(
    combatant: dict[str, Any],
    card: dict[str, Any] | None,
    identifier: str,
) -> dict[str, Any] | None:
    key = _text(identifier).casefold()
    sources: list[list[Any]] = []
    if isinstance(card, dict):
        sheet = card.get("sheet") if isinstance(card.get("sheet"), dict) else card
        eq = sheet.get("equipment")
        if isinstance(eq, dict):
            eq = eq.get("items")
        if isinstance(eq, list):
            sources.append(eq)
    if isinstance(combatant.get("items"), list):
        sources.append(combatant["items"])
    for eq in sources:
        for idx, entry in enumerate(eq):
            if isinstance(entry, str) and entry.strip().casefold() == key:
                matched = _POTION_HEAL_TABLE.get(key)
                eq.pop(idx)
                return {
                    "id": entry.strip(),
                    "name": matched[1] if matched else entry.strip(),
                    "heal_dice": matched[0] if matched else "",
                }
            if not isinstance(entry, dict):
                continue
            names = {
                _text(entry.get("id")).casefold(),
                _text(entry.get("item_id")).casefold(),
                _text(entry.get("name")).casefold(),
            }
            matched = next((_POTION_HEAL_TABLE[n] for n in names if n in _POTION_HEAL_TABLE), None)
            if matched:
                names.add(matched[1].casefold())
            if key not in names:
                continue
            uses = entry.get("uses") if isinstance(entry.get("uses"), dict) else None
            if uses is not None:
                cur = _as_int(uses.get("value"), 0)
                if cur <= 0:
                    return None
                uses["value"] = cur - 1
            else:
                cur = _as_int(entry.get("quantity"), 1)
                if cur <= 0:
                    return None
                entry["quantity"] = cur - 1
            return {
                "id": _text(entry.get("id") or entry.get("item_id") or entry.get("name")),
                "name": _text(entry.get("name")) or (matched[1] if matched else identifier),
                "heal_dice": _text(entry.get("heal_dice")) or (matched[0] if matched else ""),
            }
    return None


def _passive_perception(combatant: Mapping[str, Any]) -> int:
    senses = combatant.get("senses") if isinstance(combatant.get("senses"), Mapping) else {}
    if senses.get("passive_perception") not in (None, ""):
        return _as_int(senses.get("passive_perception"), 10)
    abilities = combatant.get("abilities") if isinstance(combatant.get("abilities"), Mapping) else {}
    wis_mod = ability_modifier(_as_int(abilities.get("wis"), 10))
    skills = combatant.get("skills") if isinstance(combatant.get("skills"), Mapping) else {}
    if skills.get("perception") not in (None, ""):
        return 10 + _as_int(skills.get("perception"), wis_mod)
    profs = combatant.get("proficiencies") if isinstance(combatant.get("proficiencies"), Mapping) else {}
    skill_profs = {_text(s).casefold() for s in (profs.get("skills") or [])}
    pb = _as_int(combatant.get("proficiency_bonus"), proficiency_bonus(level_of(combatant)))
    return 10 + wis_mod + (pb if ("perception" in skill_profs or "察觉" in skill_profs) else 0)


# ---------------------------------------------------------------------------
# 执行标准 5e 战术动作
# ---------------------------------------------------------------------------
def execute_tactical_action(
    combat: dict[str, Any],
    actor: dict[str, Any],
    action_id: str,
    *,
    target: dict[str, Any] | None = None,
    mode: str = "",
    trigger: str = "",
    readied_action: str = "",
    item: str = "",
    slot: str = "",
    allow_bonus_override: bool = False,
    actor_card: dict[str, Any] | None = None,
    target_card: Mapping[str, Any] | None = None,
    effects_engine: Any = None,
    rng: Any = None,
) -> dict[str, Any]:
    """执行一项标准 5e SRD 战术动作（修改 combatant 状态并返回结构化结果）。"""
    aid = _text(action_id).casefold().replace("-", "_")
    name = str(actor.get("name") or "")
    if actor.get("dead") or actor.get("unconscious") or actor.get("dying"):
        return {"error": f"{name} 当前无法行动（{actor.get('status')}）。"}
    a_flags = flags_of(actor)
    if a_flags.get("incapacitated") or a_flags.get("can_take_actions") is False:
        return {"error": f"{name} 处于失能状态，无法执行战术动作。"}
    effects = effects_engine or Dnd5eEffects()
    rng = rng or _default_rng
    req_slot = _text(slot).casefold()

    if aid == "dodge":
        can_ki = class_id_of(actor, actor_card) == "monk" and level_of(actor, actor_card) >= 2
        if req_slot == "bonus_action" and not (can_ki or allow_bonus_override):
            return {"error": "只有拥有对应职业特性或由 DM 指定时才能以附赠动作回避（武僧请使用「坚忍防御」）。"}
        use_slot = "bonus_action" if (req_slot == "bonus_action" and (can_ki or allow_bonus_override)) else "action"
        ok, err = _spend_slot(actor, use_slot, 1)
        if not ok:
            return {"error": err}
        remove_effect(actor, kind="stance", source="dodge")
        add_effect(
            actor,
            {
                "kind": "stance",
                "label": "回避",
                "source": "dodge",
                "duration": {"unit": "turn", "remaining": 1, "timing": "turn_start"},
                "detail": {
                    "stance": "dodge",
                    "effects": {
                        "attacks_against_disadvantage": True,
                        "dex_saves_advantage": True,
                    },
                },
            },
        )
        actor["used_dodge"] = True
        summary = f"{name} 采取【回避】姿态：直至下回合开始，针对其的攻击具有劣势，敏捷豁免具有优势。"
        return {
            "ok": True,
            "action": "dodge",
            "actor": name,
            "slot": use_slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["dodge"]),
        }

    if aid == "dash":
        can_bonus = has_cunning_action(actor, actor_card)
        use_slot = "bonus_action" if (req_slot == "bonus_action" and can_bonus) else "action"
        ok, err = _spend_slot(actor, use_slot, 1)
        if not ok:
            return {"error": err}
        gain = effective_speed(actor, _as_int(actor.get("speed_ft"), 30))
        budget = actor.setdefault("budget", {})
        budget["movement"] = max(0, _as_int(budget.get("movement"), 0)) + gain
        summary = f"{name} 执行【疾走】（{ '附赠动作' if use_slot == 'bonus_action' else '动作' }），获得 +{gain} ft 移动力（当前剩余 {budget['movement']} ft）。"
        return {
            "ok": True,
            "action": "dash",
            "actor": name,
            "slot": use_slot,
            "movement_gained": gain,
            "movement_remaining": budget["movement"],
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["dash"]),
        }

    if aid == "disengage":
        can_bonus = has_cunning_action(actor, actor_card)
        use_slot = "bonus_action" if (req_slot == "bonus_action" and can_bonus) else "action"
        ok, err = _spend_slot(actor, use_slot, 1)
        if not ok:
            return {"error": err}
        actor["disengaged"] = True
        remove_effect(actor, kind="stance", source="disengage")
        add_effect(
            actor,
            {
                "kind": "stance",
                "label": "撤离",
                "source": "disengage",
                "duration": {"unit": "turn", "remaining": 1, "timing": "turn_end"},
                "detail": {"stance": "disengage", "effects": {"no_opportunity_attack": True}},
            },
        )
        summary = f"{name} 执行【撤离】（{ '附赠动作' if use_slot == 'bonus_action' else '动作' }）：本回合余下移动不再触发借机攻击。"
        return {
            "ok": True,
            "action": "disengage",
            "actor": name,
            "slot": use_slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["disengage"]),
        }

    if aid == "help":
        if target is None or target is actor:
            return {"error": "【协助】需要指定一个目标（敌人或盟友）。"}
        ok, err = _spend_slot(actor, "action", 1)
        if not ok:
            return {"error": err}
        tname = str(target.get("name") or "")
        actor_side = str(actor.get("side") or ("player" if actor.get("is_player") else "enemy"))
        target_side = str(target.get("side") or ("player" if target.get("is_player") else "enemy"))
        same_side = target_side == actor_side
        remove_effect(target, kind="stance", source=f"help:{name}")
        if same_side:
            add_effect(
                target,
                {
                    "kind": "stance",
                    "label": "受协助（下次攻击优势）",
                    "source": f"help:{name}",
                    "duration": {"unit": "round", "remaining": 1, "timing": "round_end"},
                    "detail": {
                        "stance": "helped_ally",
                        "consume_on_attack": True,
                        "effects": {"attack_rolls_advantage": True},
                    },
                },
            )
            summary = f"{name} 【协助】盟友 {tname}：其下一次攻击/检定获得优势。"
        else:
            add_effect(
                target,
                {
                    "kind": "stance",
                    "label": "被牵制（下击优势）",
                    "source": f"help:{name}",
                    "duration": {"unit": "round", "remaining": 1, "timing": "round_end"},
                    "detail": {
                        "stance": "helped_enemy",
                        "consume_on_attacked": True,
                        "effects": {"attacks_against_advantage": True},
                    },
                },
            )
            summary = f"{name} 牵制【协助】攻击 {tname}：下一次针对 {tname} 的攻击检定获得优势。"
        return {
            "ok": True,
            "action": "help",
            "actor": name,
            "target": tname,
            "slot": "action",
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["help"]),
        }

    if aid == "hide":
        can_bonus = has_cunning_action(actor, actor_card)
        use_slot = "bonus_action" if (req_slot == "bonus_action" and can_bonus) else "action"
        ok, err = _spend_slot(actor, use_slot, 1)
        if not ok:
            return {"error": err}
        actor_side = str(actor.get("side") or ("player" if actor.get("is_player") else "enemy"))
        hostiles = [
            c
            for c in (combat.get("combatants") or {}).values()
            if isinstance(c, Mapping)
            and c is not actor
            and not c.get("dead")
            and not c.get("unconscious")
            and str(c.get("side") or ("player" if c.get("is_player") else "enemy")) != actor_side
        ]
        dc = max([_passive_perception(h) for h in hostiles] or [10])
        roll = _roll_skill(actor, actor_card, "隐匿", dc=dc, rng=rng)
        if roll["success"]:
            remove_effect(actor, kind="stance", source="hide")
            add_effect(
                actor,
                {
                    "kind": "stance",
                    "label": f"隐匿（DC {roll['total']}）",
                    "source": "hide",
                    "duration": {"unit": "minute", "remaining": 1, "timing": "turn_end"},
                    "detail": {
                        "stance": "hidden",
                        "stealth_total": roll["total"],
                        "consume_on_attack": True,
                        "effects": {
                            "attack_rolls_advantage": True,
                            "attacks_against_disadvantage": True,
                        },
                    },
                },
            )
            summary = f"{name} 尝试【躲藏】：隐匿 {roll['total']} vs 敌方最高被动察觉 {dc}，成功隐入暗处（下次攻击获得优势）。"
        else:
            summary = f"{name} 尝试【躲藏】：隐匿 {roll['total']} vs 敌方最高被动察觉 {dc}，未能甩开敌人视线。"
        return {
            "ok": True,
            "action": "hide",
            "actor": name,
            "slot": use_slot,
            "success": roll["success"],
            "roll": roll,
            "summary": summary,
            "cues": build_narrative_cues(
                kind="tactical",
                hit=roll["success"],
                extra_tags=["hide_success" if roll["success"] else "hide_fail"],
            ),
        }

    if aid == "grapple":
        if target is None or target is actor:
            return {"error": "【擒抱】需要指定一个目标。"}
        ok, used_slot, err = _spend_attack_or_action(actor)
        if not ok:
            return {"error": err}
        str_adv = bool(a_flags.get("str_checks_advantage"))
        atk_roll = _roll_skill(actor, actor_card, "运动", dc=10, advantage=str_adv, rng=rng)
        t_ab = target.get("abilities") if isinstance(target.get("abilities"), Mapping) else {}
        def_skill = "运动" if _as_int(t_ab.get("str"), 10) >= _as_int(t_ab.get("dex"), 10) else "体操"
        def_roll = _roll_skill(target, target_card, def_skill, dc=atk_roll["total"], rng=rng)
        won = atk_roll["total"] > def_roll["total"]
        tname = str(target.get("name") or "")
        notes: list[str] = []
        if won:
            applied = effects.apply(target, {"condition": "grappled", "source": name}, combat=combat)
            notes.extend(applied.get("notes") or [])
            if applied.get("immune") or applied.get("applied") is False:
                summary = (
                    f"{name} 对 {tname} 发起【擒抱】：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，"
                    f"命中但 {tname} 对「受擒」免疫。"
                )
            else:
                summary = (
                    f"{name} 对 {tname} 发起【擒抱】：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，成功！"
                    f"{tname} 陷入「受擒」（速度归 0）。"
                )
        else:
            summary = f"{name} 对 {tname} 发起【擒抱】：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，被挣脱。"
        return {
            "ok": True,
            "action": "grapple",
            "actor": name,
            "target": tname,
            "slot": used_slot,
            "success": won,
            "contest": {"attacker": atk_roll, "defender": def_roll},
            "notes": notes,
            "summary": summary,
            "cues": build_narrative_cues(
                kind="tactical",
                hit=won,
                extra_tags=["grapple_success" if won else "grapple_fail"],
            ),
        }

    if aid == "escape_grapple":
        if "grappled" not in condition_ids(actor):
            return {"error": f"{name} 当前并未处于「受擒」状态。"}
        ok, err = _spend_slot(actor, "action", 1)
        if not ok:
            return {"error": err}
        grappler_name = ""
        for eff in effects_of(actor, kind="condition"):
            detail = eff.get("detail") if isinstance(eff.get("detail"), Mapping) else {}
            if _text(detail.get("condition")).casefold() == "grappled":
                grappler_name = _text(eff.get("source"))
                break
        grappler = (combat.get("combatants") or {}).get(grappler_name) if grappler_name else None
        a_ab = actor.get("abilities") if isinstance(actor.get("abilities"), Mapping) else {}
        esc_skill = "运动" if _as_int(a_ab.get("str"), 10) >= _as_int(a_ab.get("dex"), 10) else "体操"
        dc = 10
        def_roll = None
        if isinstance(grappler, Mapping):
            def_roll = _roll_skill(grappler, None, "运动", dc=10, rng=rng)
            dc = def_roll["total"]
        esc_roll = _roll_skill(actor, actor_card, esc_skill, dc=dc, rng=rng)
        won = esc_roll["total"] > dc
        if won:
            effects.remove(actor, "grappled")
            summary = f"{name} 尝试【挣脱擒抱】：{esc_skill} {esc_roll['total']} vs DC {dc}，成功挣脱！"
        else:
            summary = f"{name} 尝试【挣脱擒抱】：{esc_skill} {esc_roll['total']} vs DC {dc}，仍被死死按住。"
        return {
            "ok": True,
            "action": "escape_grapple",
            "actor": name,
            "slot": "action",
            "success": won,
            "contest": {"attacker": esc_roll, "defender": def_roll},
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", hit=won, extra_tags=["escape_grapple"]),
        }

    if aid == "shove":
        if target is None or target is actor:
            return {"error": "【推撞】需要指定一个目标。"}
        shove_mode = "push" if _text(mode).casefold() in {"push", "推开", "away"} else "prone"
        ok, used_slot, err = _spend_attack_or_action(actor)
        if not ok:
            return {"error": err}
        str_adv = bool(a_flags.get("str_checks_advantage"))
        atk_roll = _roll_skill(actor, actor_card, "运动", dc=10, advantage=str_adv, rng=rng)
        t_ab = target.get("abilities") if isinstance(target.get("abilities"), Mapping) else {}
        def_skill = "运动" if _as_int(t_ab.get("str"), 10) >= _as_int(t_ab.get("dex"), 10) else "体操"
        def_roll = _roll_skill(target, target_card, def_skill, dc=atk_roll["total"], rng=rng)
        won = atk_roll["total"] > def_roll["total"]
        tname = str(target.get("name") or "")
        if won and shove_mode == "prone":
            applied = effects.apply(target, {"condition": "prone", "source": name}, combat=combat)
            if applied.get("immune") or applied.get("applied") is False:
                summary = (
                    f"{name} 尝试【推倒】{tname}：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，"
                    f"但 {tname} 对「倒地」免疫。"
                )
            else:
                summary = (
                    f"{name} 【推倒】{tname}：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，成功！"
                    f"{tname} 摔倒在地（5 尺内近战攻击对其获得优势）。"
                )
        elif won:
            summary = f"{name} 【推开】{tname}：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，成功将其推退 5 尺！"
        else:
            summary = f"{name} 尝试【推撞】{tname}：运动 {atk_roll['total']} vs {def_skill} {def_roll['total']}，目标稳住了重心。"
        return {
            "ok": True,
            "action": "shove",
            "mode": shove_mode,
            "actor": name,
            "target": tname,
            "slot": used_slot,
            "success": won,
            "contest": {"attacker": atk_roll, "defender": def_roll},
            "summary": summary,
            "cues": build_narrative_cues(
                kind="tactical",
                hit=won,
                extra_tags=[f"shove_{shove_mode}" if won else "shove_fail"],
            ),
        }

    if aid == "ready":
        ok, err = _spend_slot(actor, "action", 1)
        if not ok:
            return {"error": err}
        trig = _text(trigger) or "敌人进入攻击范围"
        planned = _text(readied_action) or "立即发动一次武器攻击"
        actor["ready_state"] = {"trigger": trig, "action": planned}
        remove_effect(actor, kind="stance", source="ready")
        add_effect(
            actor,
            {
                "kind": "stance",
                "label": f"预备（{trig[:14]}）",
                "source": "ready",
                "duration": {"unit": "turn", "remaining": 1, "timing": "turn_start"},
                "detail": {"stance": "ready", "trigger": trig, "action": planned, "effects": {}},
            },
        )
        summary = f"{name} 采取【预备】动作：若「{trig}」，则消耗反应执行「{planned}」。"
        return {
            "ok": True,
            "action": "ready",
            "actor": name,
            "slot": "action",
            "ready_state": dict(actor["ready_state"]),
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["ready"]),
        }

    if aid == "stand_up":
        if "prone" not in condition_ids(actor):
            return {"error": f"{name} 当前并未倒地。"}
        base_speed = max(0, _as_int(actor.get("speed_ft"), 30))
        cost = base_speed // 2
        if effective_speed(actor, base_speed) <= 0:
            return {"error": f"{name} 当前速度为 0（如受擒/束缚），无法起身。"}
        ok, err = _spend_slot(actor, "movement", cost)
        if not ok:
            return {"error": err}
        effects.remove(actor, "prone")
        rem = _as_int((actor.get("budget") or {}).get("movement"), 0)
        summary = f"{name} 消耗 {cost} ft 移动力【起身】，解除「倒地」状态（剩余移动力 {rem} ft）。"
        return {
            "ok": True,
            "action": "stand_up",
            "actor": name,
            "slot": "movement",
            "movement_spent": cost,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["stand_up"]),
        }

    if aid == "stabilize":
        if target is None:
            return {"error": "【稳定伤势】需要指定一名濒死目标。"}
        if not target.get("dying"):
            return {"error": f"{target.get('name')} 当前并未处于濒死状态。"}
        ok, err = _spend_slot(actor, "action", 1)
        if not ok:
            return {"error": err}
        roll = _roll_skill(actor, actor_card, "医药", dc=10, rng=rng)
        tname = str(target.get("name") or "")
        if roll["success"]:
            saves = dict(target.get("death_saves") or {"successes": 0, "failures": 0})
            saves["stable"] = True
            target.update({"dying": False, "stable": True, "unconscious": True, "status": "stable", "death_saves": saves})
            summary = f"{name} 为 {tname} 急救【稳定伤势】：医药 {roll['total']} vs DC 10，成功稳定！"
        else:
            summary = f"{name} 为 {tname} 急救【稳定伤势】：医药 {roll['total']} vs DC 10，未能止住恶化。"
        return {
            "ok": True,
            "action": "stabilize",
            "actor": name,
            "target": tname,
            "slot": "action",
            "success": roll["success"],
            "roll": roll,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", hit=roll["success"], extra_tags=["stabilize"]),
        }

    if aid in {"use_item", "drink_potion"}:
        item_key = _text(item) or ("治疗药水" if aid == "drink_potion" else "")
        if not item_key:
            return {"error": "请指定要使用的物品名称（item）。"}
        recipient = target or actor
        if recipient.get("dead"):
            return {"error": f"{recipient.get('name')} 已经死亡，常规物品/药水无法对其生效。"}
        use_slot = "bonus_action" if (req_slot == "bonus_action" and allow_bonus_override) else "action"
        ok, err = _spend_slot(actor, use_slot, 1)
        if not ok:
            return {"error": err}
        consumed = _consume_item_quantity(actor, actor_card, item_key)
        if consumed is None:
            # 退还刚扣的行动槽
            budget = actor.get("budget")
            if isinstance(budget, dict) and use_slot in budget:
                budget[use_slot] = _as_int(budget.get(use_slot), 0) + 1
            return {"error": f"{name} 背包中没有可用的「{item_key}」。"}
        rname = str(recipient.get("name") or name)
        heal_dice = _text(consumed.get("heal_dice"))
        if heal_dice:
            healed, rolls, detail = _roll_expression(heal_dice, rng)
            before = max(0, _as_int(recipient.get("hp"), 0))
            mx = max(1, _as_int(recipient.get("max_hp"), 1))
            after = min(mx, before + healed)
            recipient["hp"] = after
            if after > 0 and (recipient.get("dying") or recipient.get("unconscious")):
                recipient.update({"dying": False, "unconscious": False, "stable": False, "status": "active"})
                recipient["death_saves"] = {"successes": 0, "failures": 0, "stable": False}
            summary = f"{name} 使用【{consumed['name']}】（目标 {rname}）：{detail}，恢复 {after - before} HP（{before}→{after}）。"
            return {
                "ok": True,
                "action": "use_item",
                "actor": name,
                "target": rname,
                "item": consumed["name"],
                "consumed_item": consumed,
                "slot": use_slot,
                "healing": {"amount": after - before, "hp_before": before, "hp_after": after, "rolls": rolls, "detail": detail},
                "summary": summary,
                "cues": build_narrative_cues(
                    kind="heal",
                    healing=after - before,
                    target_hp_before=before,
                    target_hp_after=after,
                    target_max_hp=mx,
                    extra_tags=["potion"],
                ),
            }
        summary = f"{name} 使用了物品【{consumed['name']}】。"
        return {
            "ok": True,
            "action": "use_item",
            "actor": name,
            "target": rname,
            "item": consumed["name"],
            "consumed_item": consumed,
            "slot": use_slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["use_item"]),
        }

    return {"error": f"不支持的 5e 战术动作“{action_id}”。"}
