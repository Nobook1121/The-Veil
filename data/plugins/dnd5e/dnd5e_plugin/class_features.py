"""5e 职业战斗特性执行逻辑（从 combat_actions.py 拆分）."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from dnd5e_plugin.effects import effective_speed, flags_of
from trpg_server.ruleset.effects import add_effect, remove_effect

from .combat_catalog import (
    _as_int,
    _default_rng,
    _roll_die,
    _text,
    build_narrative_cues,
)
from .combat_features_catalog import (
    bardic_die,
    class_feature_specs,
    ensure_feature_uses,
    level_of,
    rage_damage_bonus,
)
from .tactical_actions import _spend_slot

# ---------------------------------------------------------------------------
# 执行职业战斗特性
# ---------------------------------------------------------------------------
def execute_class_feature(
    combat: dict[str, Any],
    actor: dict[str, Any],
    feature_id: str,
    *,
    target: dict[str, Any] | None = None,
    amount: int | None = None,
    mode: str = "",
    actor_card: dict[str, Any] | None = None,
    rng: Any = None,
) -> dict[str, Any]:
    """执行职业战斗特性（扣次数与行动槽，返回结构化结果与沉浸线索）。"""
    fid = _text(feature_id).casefold().replace("-", "_")
    name = str(actor.get("name") or "")
    if actor.get("dead") or actor.get("unconscious") or actor.get("dying"):
        return {"error": f"{name} 当前无法行动（{actor.get('status')}）。"}
    a_flags = flags_of(actor)
    if a_flags.get("incapacitated") or a_flags.get("can_take_actions") is False:
        return {"error": f"{name} 处于失能状态，无法执行职业特性。"}
    specs = {s["id"]: s for s in class_feature_specs(actor, actor_card)}
    spec = specs.get(fid)
    if spec is None:
        return {"error": f"{name} 当前职业/等级尚未解锁特性“{feature_id}”。"}
    if fid == "bardic_inspiration" and (target is None or target is actor):
        return {"error": "【诗人激励】需要指定一名盟友。"}
    if fid in {"lay_on_hands", "channel_divinity"}:
        recipient_chk = target or actor
        if recipient_chk.get("dead"):
            return {"error": f"{recipient_chk.get('name')} 已经死亡，无法接收该治疗。"}
        if fid == "channel_divinity":
            cur_hp = max(0, _as_int(recipient_chk.get("hp"), 0))
            max_hp_chk = max(1, _as_int(recipient_chk.get("max_hp"), 1))
            if cur_hp >= max_hp_chk // 2:
                return {"error": f"{recipient_chk.get('name')} 当前生命值已不低于上限一半，无需浪费引导神力。"}
    uses = ensure_feature_uses(actor, actor_card)
    rng = rng or _default_rng
    lvl = level_of(actor, actor_card)
    slot = str(spec.get("slot") or "action")

    rkey = str(spec.get("resource_key") or fid)
    cost = max(1, _as_int(spec.get("cost"), 1))
    is_pool = bool(spec.get("pool"))
    if is_pool:
        row = uses.get(rkey) or {"max": 0, "used": 0}
        avail = max(0, _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0))
        cost = max(1, min(avail, _as_int(amount, min(5, avail)) if amount is not None else min(5, avail)))
        if avail <= 0:
            return {"error": f"{name} 的【{spec['name']}】治疗池已耗尽。"}
    elif _as_int(spec.get("max_uses"), 0) > 0:
        row = uses.get(rkey) or {"max": 0, "used": 0}
        avail = max(0, _as_int(row.get("max"), 0) - _as_int(row.get("used"), 0))
        if avail < cost:
            return {"error": f"{name} 的【{spec['name']}】次数不足（剩余 {avail}/{row.get('max', 0)}）。"}

    ok, err = _spend_slot(actor, slot, 1)
    if not ok:
        return {"error": err}
    if _as_int(spec.get("max_uses"), 0) > 0:
        uses[rkey]["used"] = _as_int(uses[rkey].get("used"), 0) + cost

    if fid == "second_wind":
        rolled = _roll_die(rng, 10)
        heal_amt = rolled + lvl
        before = max(0, _as_int(actor.get("hp"), 0))
        mx = max(1, _as_int(actor.get("max_hp"), 1))
        after = min(mx, before + heal_amt)
        actor["hp"] = after
        summary = f"{name} 发动【回气】：1d10({rolled}) + {lvl} = {heal_amt}，恢复 {after - before} HP（{before}→{after}）。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "target": name,
            "slot": slot,
            "healing": {"amount": after - before, "hp_before": before, "hp_after": after, "rolls": [rolled]},
            "summary": summary,
            "cues": build_narrative_cues(
                kind="heal", healing=after - before, target_hp_before=before, target_hp_after=after, target_max_hp=mx, extra_tags=["second_wind"]
            ),
        }

    if fid == "action_surge":
        budget = actor.setdefault("budget", {})
        budget["action"] = max(0, _as_int(budget.get("action"), 0)) + 1
        summary = f"{name} 发动【动作如潮】！本回合额外获得 1 个「动作」（当前动作额度：{budget['action']}）。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "slot": slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["action_surge"]),
        }

    if fid == "rage":
        bonus = rage_damage_bonus(lvl)
        remove_effect(actor, kind="feature", source="rage")
        add_effect(
            actor,
            {
                "kind": "feature",
                "label": f"狂暴 (+{bonus}伤/物抗)",
                "source": "rage",
                "duration": {"unit": "minute", "remaining": 1, "timing": "turn_end"},
                "detail": {
                    "feature": "rage",
                    "rage_damage": bonus,
                    "effects": {
                        "resistance_bps": True,
                        "str_checks_advantage": True,
                        "str_saves_advantage": True,
                    },
                },
            },
        )
        summary = f"{name} 怒吼着进入【狂暴】！获得钝/穿/砍伤害抗性，力量近战伤害 +{bonus}，力量检定与豁免优势。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "slot": slot,
            "rage_damage": bonus,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["rage"]),
        }

    if fid == "reckless_attack":
        remove_effect(actor, kind="feature", source="reckless_attack")
        add_effect(
            actor,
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
        summary = f"{name} 宣告【鲁莽攻击】：本回合力量近战攻击获得优势，但敌人在你下回合前对你攻击也具优势。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "slot": slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["reckless_attack"]),
        }

    if fid == "lay_on_hands":
        recipient = target or actor
        rname = str(recipient.get("name") or name)
        before = max(0, _as_int(recipient.get("hp"), 0))
        mx = max(1, _as_int(recipient.get("max_hp"), 1))
        after = min(mx, before + cost)
        recipient["hp"] = after
        if after > 0 and (recipient.get("dying") or recipient.get("unconscious")):
            recipient.update({"dying": False, "unconscious": False, "stable": False, "status": "active"})
            recipient["death_saves"] = {"successes": 0, "failures": 0, "stable": False}
        rem = max(0, _as_int(uses[rkey].get("max"), 0) - _as_int(uses[rkey].get("used"), 0))
        summary = f"{name} 对 {rname} 施展【圣疗】，消耗 {cost} 点圣疗池恢复 {after - before} HP（{before}→{after}，剩余池 {rem}）。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "target": rname,
            "slot": slot,
            "healing": {"amount": after - before, "hp_before": before, "hp_after": after},
            "summary": summary,
            "cues": build_narrative_cues(
                kind="heal", healing=after - before, target_hp_before=before, target_hp_after=after, target_max_hp=mx, extra_tags=["lay_on_hands"]
            ),
        }

    if fid == "flurry_of_blows":
        actor["attacks_remaining_in_action"] = max(0, _as_int(actor.get("attacks_remaining_in_action"), 0)) + 2
        summary = f"{name} 消耗 1 点气发动【疾风连击】，获得 2 次额外徒手攻击额度！"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "slot": slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["flurry_of_blows"]),
        }

    if fid == "patient_defense":
        remove_effect(actor, kind="stance", source="dodge")
        add_effect(
            actor,
            {
                "kind": "stance",
                "label": "回避（坚忍防御）",
                "source": "dodge",
                "duration": {"unit": "turn", "remaining": 1, "timing": "turn_start"},
                "detail": {"stance": "dodge", "effects": {"attacks_against_disadvantage": True, "dex_saves_advantage": True}},
            },
        )
        actor["used_dodge"] = True
        summary = f"{name} 消耗 1 点气发动【坚忍防御】（附赠动作回避）：敌方攻击具有劣势，敏捷豁免具有优势。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "slot": slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["dodge", "ki"]),
        }

    if fid == "step_of_the_wind":
        step_mode = "disengage" if (_text(mode) or _text(combat.get("_step_mode"))).casefold() == "disengage" else "dash"
        gain = effective_speed(actor, _as_int(actor.get("speed_ft"), 30))
        if step_mode == "disengage":
            actor["disengaged"] = True
            remove_effect(actor, kind="stance", source="disengage")
            add_effect(
                actor,
                {
                    "kind": "stance",
                    "label": "撤离（疾行如风）",
                    "source": "disengage",
                    "duration": {"unit": "turn", "remaining": 1, "timing": "turn_end"},
                    "detail": {"stance": "disengage", "effects": {"no_opportunity_attack": True}},
                },
            )
            summary = f"{name} 消耗 1 点气发动【疾行如风（撤离）】：本回合移动不再触发借机攻击。"
            tags = ["disengage", "ki"]
        else:
            budget = actor.setdefault("budget", {})
            budget["movement"] = max(0, _as_int(budget.get("movement"), 0)) + gain
            summary = f"{name} 消耗 1 点气发动【疾行如风（疾走）】：获得 +{gain} ft 移动力（当前 {budget['movement']} ft）。"
            tags = ["dash", "ki"]
        return {
            "ok": True,
            "feature": fid,
            "mode": step_mode,
            "actor": name,
            "slot": slot,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=tags),
        }

    if fid == "channel_divinity":
        recipient = target or actor
        rname = str(recipient.get("name") or name)
        before = max(0, _as_int(recipient.get("hp"), 0))
        mx = max(1, _as_int(recipient.get("max_hp"), 1))
        cap = max(before, mx // 2)
        heal_amt = min(lvl * 5, max(0, cap - before))
        after = min(mx, before + heal_amt)
        recipient["hp"] = after
        if after > 0 and (recipient.get("dying") or recipient.get("unconscious")):
            recipient.update({"dying": False, "unconscious": False, "stable": False, "status": "active"})
            recipient["death_saves"] = {"successes": 0, "failures": 0, "stable": False}
        summary = f"{name} 发动【引导神力：守护生命】，圣光笼罩 {rname} 恢复 {after - before} HP（{before}→{after}）。"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "target": rname,
            "slot": slot,
            "healing": {"amount": after - before, "hp_before": before, "hp_after": after},
            "summary": summary,
            "cues": build_narrative_cues(
                kind="heal", healing=after - before, target_hp_before=before, target_hp_after=after, target_max_hp=mx, extra_tags=["channel_divinity"]
            ),
        }

    if fid == "bardic_inspiration":
        if target is None or target is actor:
            return {"error": "【诗人激励】需要指定一名盟友。"}
        die = bardic_die(lvl)
        tname = str(target.get("name") or "")
        remove_effect(target, kind="feature", source="bardic_inspiration")
        add_effect(
            target,
            {
                "kind": "feature",
                "label": f"诗人激励 (+{die})",
                "source": "bardic_inspiration",
                "duration": {"unit": "minute", "remaining": 10, "timing": "turn_end"},
                "detail": {"feature": "bardic_inspiration", "bonus_dice": die, "effects": {}},
            },
        )
        summary = f"{name} 向 {tname} 奏响【诗人激励】，赐予一颗 {die} 激励骰！"
        return {
            "ok": True,
            "feature": fid,
            "actor": name,
            "target": tname,
            "slot": slot,
            "bonus_dice": die,
            "summary": summary,
            "cues": build_narrative_cues(kind="tactical", extra_tags=["bardic_inspiration"]),
        }

    return {"error": f"特性“{feature_id}”尚未实现执行逻辑。"}
