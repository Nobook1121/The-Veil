"""D&D 5e 类 FVTT 战斗自动化、战术选择、沉浸线索与 AI DM 联动专项测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from trpg_server.agents.tools import combat, spells
from trpg_server.combat.settings import resolve_settings
from trpg_server.plugins import runtime as plugin_runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry
from trpg_server.workflows import engine as wf_engine
from trpg_server.workflows import reactions

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"


@pytest.fixture()
def plugins():
    plugin_runtime.clear_plugin_runtime()
    reset_builtin_registry()
    registry = PluginRegistry(PLUGIN_ROOT).load()
    yield registry
    wf_engine.register_broadcaster(None)
    plugin_runtime.clear_plugin_runtime()
    reset_builtin_registry()


def _seq_rng(values: list[int]):
    it = iter(values)
    last = values[-1] if values else 10

    def _roll(sides: int) -> int:
        nonlocal last
        try:
            last = next(it)
        except StopIteration:
            pass
        return max(1, min(int(sides), int(last)))

    return _roll


class _RoomCtx:
    def __init__(self, room_dir: Path, info: dict[str, Any], *, user_id: str = "1", agent_id: str = "kp") -> None:
        self.room_dir = room_dir
        self.room_id = str(info.get("id") or "r1")
        self.config_dir = room_dir / "config"
        self.scenarios_dir = room_dir / "scenarios"
        self.characters_dir = room_dir / "characters"
        self.user_id = user_id
        self.agent_id = agent_id
        self._info = info
        (room_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")

    def room_info(self) -> dict[str, Any]:
        return json.loads((self.room_dir / "info.json").read_text(encoding="utf-8"))


def _pack_card(data: dict[str, Any]) -> dict[str, Any]:
    return builtin_registry().resolve("dnd5e").schema.pack(data)


def test_dry_run_plan_attack_does_not_trigger_workflow_hooks(plugins) -> None:
    rules = builtin_registry().resolve("dnd5e").combat
    attacker = {
        "name": "艾莉丝",
        "is_player": True,
        "hp": 20,
        "max_hp": 20,
        "armorClass": 15,
        "attacks": [
            {
                "id": "sword",
                "name": "附魔长剑",
                "kind": "melee",
                "attack_bonus": 6,
                "damage_bonus": 3,
                "damage_dice": "1d8",
                "damage_type": "slashing",
                "properties": [],
                "workflow_hooks": [
                    {
                        "status": "converted",
                        "dsl": {
                            "trigger": "onHit",
                            "actions": [
                                {"type": "damage.add", "dice": "2d6", "damage_type": "fire"},
                                {"type": "condition.add", "condition": "poisoned"},
                            ],
                        },
                    }
                ],
            }
        ],
    }
    target = {"name": "地精", "hp": 15, "max_hp": 15, "armorClass": 12, "conditions": [], "effects": []}
    plan = rules.plan_attack_action(attacker, target, {"weapon": "附魔长剑", "attack_roll": 15}, rng=_seq_rng([6, 6]))
    assert plan["success"] is True
    assert target["hp"] == 15
    assert not target["conditions"]
    assert not target["effects"]
    assert "workflow" not in plan


def test_finesse_uses_higher_of_str_and_dex(plugins) -> None:
    rules = builtin_registry().resolve("dnd5e").combat
    card = _pack_card(
        {
            "id": "str-fighter",
            "name": "力战",
            "level": 1,
            "class": "Fighter",
            "abilities": {"str": 18, "dex": 10, "con": 14, "int": 10, "wis": 10, "cha": 10},
            "equipment": [{"id": "dagger", "name": "Dagger", "equipped": True}],
        }
    )
    combatant: dict[str, Any] = {"name": "力战", "is_player": True}
    rules.prepare_combatant(combatant, card=card)
    dagger = combatant["attacks"][0]
    assert dagger["ability"] == "str"
    assert dagger["damage_bonus"] == 4
    assert dagger["attack_bonus"] == 6  # +4 STR +2 prof


def test_crit_summary_distinguishes_expanded_threshold_and_auto_crit(plugins) -> None:
    rules = builtin_registry().resolve("dnd5e").combat
    attacker = {
        "name": "冠军战士",
        "is_player": True,
        "effect_critical_threshold": {"mwak": 19, "rwak": 20},
        "attacks": [{"name": "长剑", "kind": "melee", "attack_bonus": 5, "damage_bonus": 3, "damage_dice": "1d8", "damage_type": "slashing"}],
    }
    target = {"name": "兽人", "hp": 30, "max_hp": 30, "armorClass": 13}
    res19 = rules.resolve_attack_action(attacker, target, {"weapon": "长剑", "attack_roll": 19}, rng=_seq_rng([4, 5]))
    assert res19["critical"] is True
    assert "自然 20" not in res19["summary"]
    assert "阈值 19" in res19["summary"]

    # 麻痹目标近战自动暴击
    paralyzed_target = {"name": "兽人2", "hp": 30, "max_hp": 30, "armorClass": 10}
    rules.effects.apply(paralyzed_target, {"condition": "paralyzed", "source": "hold-person"})
    res_auto = rules.resolve_attack_action(
        {**attacker, "effect_critical_threshold": {"mwak": 20, "rwak": 20}},
        paralyzed_target,
        {"weapon": "长剑", "attack_roll": 12},
        rng=_seq_rng([4, 5]),
    )
    assert res_auto["critical"] is True
    assert "自动暴击" in res_auto["summary"]


def test_condition_add_hook_honors_condition_immunity_and_on_use_on_damaged(plugins) -> None:
    rules = builtin_registry().resolve("dnd5e").combat
    attacker = {
        "name": "刺客",
        "workflow_hooks": [
            {"status": "converted", "dsl": {"trigger": "onUse", "actions": [{"type": "attack.advantage"}]}},
            {"status": "converted", "dsl": {"trigger": "onHit", "actions": [{"type": "condition.add", "condition": "poisoned"}]}},
        ],
        "attacks": [{"name": "毒刃", "kind": "melee", "attack_bonus": 5, "damage_bonus": 2, "damage_dice": "1d6", "damage_type": "piercing"}],
    }
    target = {
        "name": "石魔像",
        "hp": 40,
        "max_hp": 40,
        "armorClass": 12,
        "condition_immunities": ["poisoned"],
        "workflow_hooks": [
            {"status": "converted", "dsl": {"trigger": "onDamaged", "actions": [{"type": "damage.reduce", "dice": "3"}]}},
        ],
    }
    # d20 rolls: 4, 15 (优势取 15 -> 20 vs AC 12 命中); 伤害 1d6=6 + 2 = 8, onDamaged 减 3 => 5
    res = rules.resolve_attack_action(attacker, target, {"weapon": "毒刃"}, rng=_seq_rng([4, 15, 6]))
    assert res["advantage"] is True
    assert res["damage"]["effective"] == 5
    assert target["hp"] == 35
    assert "poisoned" not in (target.get("conditions") or [])
    assert not any((e.get("detail") or {}).get("condition") == "poisoned" for e in (target.get("effects") or []))


def test_surprised_recovers_reaction_at_end_of_first_turn(plugins) -> None:
    rules = builtin_registry().resolve("dnd5e").combat
    actor = {"name": "倒霉蛋", "hp": 12, "max_hp": 12, "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30}}
    cstate = {"round": 1, "surprised": ["倒霉蛋"]}
    rules.start_turn(actor, combat=cstate)
    assert actor["budget"]["action"] == 0
    assert actor["budget"]["reaction"] == 0
    notes = rules.end_turn(actor, combat=cstate)
    assert actor["budget"]["reaction"] == 1
    assert any("反应已恢复" in n for n in notes)


def test_tactical_actions_dodge_dash_disengage_help_hide_grapple_shove_stand_potion(plugins) -> None:
    from dnd5e_plugin.combat_actions import execute_tactical_action
    from dnd5e_plugin.effects import condition_ids, save_advantage

    plugin = builtin_registry().resolve("dnd5e")
    rogue = {
        "name": "影刃",
        "is_player": True,
        "side": "player",
        "class_id": "rogue",
        "level": 3,
        "hp": 10,
        "max_hp": 22,
        "armorClass": 14,
        "speed_ft": 30,
        "abilities": {"str": 14, "dex": 16, "con": 12, "int": 10, "wis": 10, "cha": 10},
        "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30},
        "items": [{"id": "potion-of-healing", "name": "治疗药水", "quantity": 1}],
        "attacks": [{"name": "短剑", "kind": "melee", "ability": "dex", "attack_bonus": 5, "damage_bonus": 3, "damage_dice": "1d6", "damage_type": "piercing", "properties": ["finesse", "light"]}],
    }
    goblin = {
        "name": "地精",
        "is_player": False,
        "side": "enemy",
        "hp": 12,
        "max_hp": 12,
        "armorClass": 13,
        "speed_ft": 30,
        "abilities": {"str": 8, "dex": 14, "con": 10, "int": 10, "wis": 8, "cha": 8},
        "senses": {"passive_perception": 9},
        "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30},
        "attacks": [{"name": "弯刀", "kind": "melee", "attack_bonus": 4, "damage_bonus": 2, "damage_dice": "1d6", "damage_type": "slashing"}],
    }
    cstate = {"round": 1, "turn": 0, "order": ["影刃", "地精"], "combatants": {"影刃": rogue, "地精": goblin}}

    # 回避：给予敏捷豁免优势 & 敌方攻击劣势
    d_res = execute_tactical_action(cstate, rogue, "dodge", effects_engine=plugin.effects)
    assert d_res["ok"] is True
    assert rogue["budget"]["action"] == 0
    assert save_advantage(rogue, "dex") is True
    atk_vs_dodge = plugin.combat.resolve_attack_action(goblin, rogue, {"weapon": "弯刀"}, rng=_seq_rng([18, 4]))
    assert atk_vs_dodge["disadvantage"] is True
    assert atk_vs_dodge["natural"] == 4

    # 游荡者灵巧动作：附赠动作撤离（不结束回合）
    dis_res = execute_tactical_action(cstate, rogue, "disengage", slot="bonus_action", effects_engine=plugin.effects)
    assert dis_res["ok"] is True
    assert rogue["disengaged"] is True
    assert rogue["budget"]["bonus_action"] == 0

    # 疾走
    rogue["budget"]["action"] = 1
    dash_res = execute_tactical_action(cstate, rogue, "dash", effects_engine=plugin.effects)
    assert dash_res["movement_remaining"] == 60

    # 协助：给下次攻击提供一次性优势，攻击后自动消耗
    rogue["budget"]["action"] = 1
    help_res = execute_tactical_action(cstate, rogue, "help", target=goblin, effects_engine=plugin.effects)
    assert help_res["ok"] is True
    atk1 = plugin.combat.resolve_attack_action(rogue, goblin, {"weapon": "短剑"}, rng=_seq_rng([3, 17, 2]))
    assert atk1["advantage"] is True
    atk2 = plugin.combat.resolve_attack_action(rogue, goblin, {"weapon": "短剑"}, rng=_seq_rng([10, 2]))
    assert atk2["advantage"] is False

    # 擒抱与挣脱
    rogue["budget"]["action"] = 1
    g_res = execute_tactical_action(cstate, rogue, "grapple", target=goblin, effects_engine=plugin.effects, rng=_seq_rng([18, 2]))
    assert g_res["success"] is True
    assert "grappled" in condition_ids(goblin)
    esc_res = execute_tactical_action(cstate, goblin, "escape_grapple", effects_engine=plugin.effects, rng=_seq_rng([2, 19]))
    assert esc_res["success"] is True
    assert "grappled" not in condition_ids(goblin)

    # 推倒与起身
    rogue["budget"]["action"] = 1
    s_res = execute_tactical_action(cstate, rogue, "shove", target=goblin, mode="prone", effects_engine=plugin.effects, rng=_seq_rng([17, 3]))
    assert s_res["success"] is True
    assert "prone" in condition_ids(goblin)
    up_res = execute_tactical_action(cstate, goblin, "stand_up", effects_engine=plugin.effects)
    assert up_res["ok"] is True
    assert "prone" not in condition_ids(goblin)
    assert goblin["budget"]["movement"] == 15

    # 饮用治疗药水（2d4+2）
    rogue["budget"]["action"] = 1
    pot_res = execute_tactical_action(cstate, rogue, "use_item", item="治疗药水", effects_engine=plugin.effects, rng=_seq_rng([3, 4]))
    assert pot_res["healing"]["amount"] == 9
    assert rogue["hp"] == 19


def test_class_features_extra_attack_sneak_smite_rage_and_short_rest(tmp_path: Path, plugins, monkeypatch) -> None:
    from dnd5e_plugin.combat_actions import execute_class_feature

    plugin = builtin_registry().resolve("dnd5e")
    fighter_card = _pack_card(
        {
            "id": "f5",
            "name": "雷欧",
            "level": 5,
            "class": "Fighter",
            "abilities": {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 10, "cha": 10},
            "hp": {"current": 25, "max": 44},
            "equipment": [{"id": "longsword", "name": "Longsword", "equipped": True}],
        }
    )
    info = {
        "id": "r-ea",
        "ruleset_id": "dnd5e",
        "house_rules": {},
        "members": [{"user_id": 1, "username": "Leo", "character_card": fighter_card, "character_state": {}}],
    }
    ctx = _RoomCtx(tmp_path, info)
    monkeypatch.setattr(combat, "_roller", _seq_rng([18, 5, 15, 6, 15, 5]))
    combat.start_combat(
        {"participants": ["雷欧", {"name": "食人魔", "ac": 11, "hp": 60, "max_hp": 60, "dex": 8}]},
        ctx,
    )
    # 5 级战士一次 Attack 动作应可连击 2 次！
    a1 = combat.attack_combatant({"attacker": "雷欧", "target": "食人魔"}, ctx)
    assert a1["success"] is True
    a2 = combat.attack_combatant({"attacker": "雷欧", "target": "食人魔"}, ctx)
    assert a2["success"] is True
    a3 = combat.attack_combatant({"attacker": "雷欧", "target": "食人魔", "request_id": "third"}, ctx)
    assert "error" in a3  # 第 3 次行动额度已耗尽

    # 回气 + 动作如潮 + 短休恢复
    cstate = combat._load_combat(ctx)
    leo = cstate["combatants"]["雷欧"]
    leo["hp"] = 20
    sw = execute_class_feature(cstate, leo, "second_wind", rng=_seq_rng([7]))
    assert sw["healing"]["amount"] == 12
    assert leo["hp"] == 32
    surge = execute_class_feature(cstate, leo, "action_surge")
    assert surge["ok"] is True
    assert leo["budget"]["action"] == 1

    rest_out = plugin.rest.short_rest(leo, fighter_card, hit_dice=0, rng=_seq_rng([5]), settings=resolve_settings(info))
    assert "回气" in (rest_out.get("features_restored") or [])
    assert "动作如潮" in (rest_out.get("features_restored") or [])
    assert leo["feature_uses"]["second_wind"]["used"] == 0

    # 野蛮人狂暴（钝穿砍抗性 +2 伤害）与圣武士至圣斩（对亡灵 +1d8）
    barb = {
        "name": "格罗姆",
        "is_player": True,
        "class_id": "barbarian",
        "level": 3,
        "hp": 30,
        "max_hp": 30,
        "armorClass": 13,
        "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30},
        "attacks": [{"name": "战斧", "kind": "melee", "ability": "str", "attack_bonus": 5, "damage_bonus": 3, "damage_dice": "1d8", "damage_type": "slashing"}],
    }
    execute_class_feature(cstate, barb, "rage")
    undead = {"name": "骷髅", "hp": 50, "max_hp": 50, "armorClass": 10, "creature_type": "undead"}
    r_hit = plugin.combat.resolve_attack_action(barb, undead, {"weapon": "战斧", "attack_roll": 15}, rng=_seq_rng([4]))
    assert r_hit["damage"]["effective"] == 9  # 4 + 3 STR + 2 rage
    # 狂暴对挥砍有抗性
    incoming = plugin.combat._apply_damage(barb, 10, "slashing")
    assert incoming["resistance"] is True
    assert incoming["effective"] == 5

    # 至圣斩 1 环打亡灵 = 3d8 光耀
    paladin = {
        "name": "圣骑",
        "is_player": True,
        "class_id": "paladin",
        "level": 2,
        "spell_slots": {"1": {"max": 2, "used": 0}},
        "attacks": [{"name": "长剑", "kind": "melee", "ability": "str", "attack_bonus": 5, "damage_bonus": 3, "damage_dice": "1d8", "damage_type": "slashing"}],
    }
    sm = plugin.combat.resolve_attack_action(paladin, undead, {"weapon": "长剑", "attack_roll": 15, "smite_slot": 1}, rng=_seq_rng([4, 6, 6, 6]))
    assert paladin["spell_slots"]["1"]["used"] == 1
    assert sm["damage"]["effective"] == 25  # (4+3) + (6+6+6)


def test_monster_wolf_rider_save_and_multi_reactions_and_counterspell_upcast(tmp_path: Path, plugins, monkeypatch) -> None:
    from dnd5e_plugin.effects import condition_ids

    plugin = builtin_registry().resolve("dnd5e")
    wolf: dict[str, Any] = {"name": "恶狼", "is_player": False, "monster_id": "wolf"}
    plugin.combat.prepare_combatant(wolf)
    assert wolf["attacks"][0].get("rider_save", {}).get("condition") == "prone"
    victim = {"name": "旅人", "hp": 25, "max_hp": 25, "armorClass": 10, "abilities": {"str": 8}}
    # 2d4+2=[3,3]+2=8, 旅人力量豁免 d20=2 (-1)=1 < DC 11 -> 倒地!
    w_res = plugin.combat.resolve_attack_action(wolf, victim, {"weapon": "Bite", "attack_roll": 15}, rng=_seq_rng([3, 3, 2]))
    assert w_res["success"] is True
    assert "prone" in condition_ids(victim)

    # 验证 workflow_updated 广播 + 护盾术持续至下回合 + 直觉闪避减半 + 4 环反制自动成功
    broadcasts: list[tuple[str, dict[str, Any]]] = []
    wf_engine.register_broadcaster(lambda ev, payload: broadcasts.append((ev, payload)))

    info = {"id": "r-react", "ruleset_id": "dnd5e", "house_rules": {}, "members": []}
    ctx = _RoomCtx(tmp_path, info)
    monkeypatch.setattr(combat, "_roller", _seq_rng([15, 14, 13, 12]))
    combat.start_combat(
        {
            "participants": [
                {"name": "法师", "ac": 12, "hp": 20, "max_hp": 20, "dex": 14, "side": "player"},
                {"name": "高阶游荡", "ac": 12, "hp": 30, "max_hp": 30, "dex": 14, "side": "player"},
                {"name": "强盗", "ac": 12, "hp": 20, "max_hp": 20, "dex": 12, "side": "enemy"},
                {"name": "邪教徒", "ac": 12, "hp": 20, "max_hp": 20, "dex": 10, "side": "enemy"},
            ]
        },
        ctx,
    )
    st = combat._load_combat(ctx)
    st["combatants"]["法师"]["spells_prepared"] = ["shield", "counter-spell"]
    st["combatants"]["法师"]["spell_slots"] = {"1": {"max": 2, "used": 0}, "4": {"max": 1, "used": 0}}
    st["combatants"]["高阶游荡"].update({"is_player": True, "class_id": "rogue", "level": 5})
    st["combatants"]["强盗"]["attacks"] = [{"name": "弯刀", "kind": "melee", "attack_bonus": 4, "damage_bonus": 2, "damage_dice": "1d8", "damage_type": "slashing"}]
    st["combatants"]["邪教徒"]["spells_prepared"] = ["fireball"]
    st["combatants"]["邪教徒"]["spell_slots"] = {"4": {"max": 1, "used": 0}}
    combat._save_combat(ctx, st)

    # 1) 强盗打法师（10+4=14 vs AC 12 命中）-> 弹出护盾术窗口
    monkeypatch.setattr(combat, "_roller", _seq_rng([10, 6]))
    pending_atk = combat.attack_combatant({"attacker": "强盗", "target": "法师", "request_id": "s1"}, ctx)
    assert pending_atk["status"] == "awaiting_reaction"
    assert any(ev == "workflow_updated" for ev, _ in broadcasts)
    fid = pending_atk["workflow"]["id"]
    dec = reactions.decide(tmp_path, fid, "法师", {"decision": "use", "reaction": "shield"}, is_manager=True)
    cont = dec["flow"]["continuation_result"]
    assert cont["shield_used"] is True
    assert cont["success"] is False  # 14 vs AC 17 -> 弹开！
    # 护盾术应持续生效至下回合：再打一次 AC 仍应为 17！
    st2 = combat._load_combat(ctx)
    st2["combatants"]["强盗"]["budget"]["action"] = 1
    combat._save_combat(ctx, st2)
    monkeypatch.setattr(combat, "_roller", _seq_rng([11]))
    second_hit = combat.attack_combatant({"attacker": "强盗", "target": "法师", "request_id": "s2"}, ctx)
    assert second_hit["target_ac"] == 17
    assert second_hit["success"] is False

    # 2) 强盗打 5 级游荡者 -> 直觉闪避将伤害减半
    st3 = combat._load_combat(ctx)
    st3["combatants"]["强盗"]["budget"]["action"] = 1
    combat._save_combat(ctx, st3)
    monkeypatch.setattr(combat, "_roller", _seq_rng([15, 8]))  # 1d8=8 + 2 = 10 -> 减半 = 5
    ud_atk = combat.attack_combatant({"attacker": "强盗", "target": "高阶游荡", "request_id": "ud1"}, ctx)
    assert ud_atk["status"] == "awaiting_reaction"
    assert any(o["id"] == "uncanny_dodge" for o in ud_atk["reaction_options"])
    ud_dec = reactions.decide(tmp_path, ud_atk["workflow"]["id"], "高阶游荡", {"decision": "use", "reaction": "uncanny_dodge"}, is_manager=True)
    assert ud_dec["flow"]["continuation_result"]["damage"]["effective"] == 5

    # 3) 4 环位反制 4 环火球术（无需 3 环位且自动成功不需检定！）
    st4 = combat._load_combat(ctx)
    st4["combatants"]["法师"]["budget"]["reaction"] = 1
    combat._save_combat(ctx, st4)
    cast_res = spells.cast_spell({"caster": "邪教徒", "spell": "fireball", "slot_level": 4, "targets": ["法师"], "request_id": "fb4"}, ctx)
    assert cast_res["status"] == "awaiting_reaction"
    cf_dec = reactions.decide(tmp_path, cast_res["workflow"]["id"], "法师", {"decision": "use", "slot_level": 4}, is_manager=True)
    assert cf_dec["flow"]["continuation_result"]["countered"] is True
    assert cf_dec["flow"]["continuation_result"]["counter_spell"] is None


def test_opportunity_attack_detection_and_ai_dm_tactical_brief(tmp_path: Path, plugins) -> None:
    from dnd5e_plugin.combat_actions import build_combat_tactical_brief, detect_opportunity_attacks

    cstate = {
        "active": True,
        "round": 2,
        "turn": 0,
        "order": ["艾莉丝", "狼"],
        "combatants": {
            "艾莉丝": {"name": "艾莉丝", "is_player": True, "side": "player", "hp": 14, "max_hp": 20, "armorClass": 16, "disengaged": False, "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30}},
            "狼": {"name": "狼", "is_player": False, "side": "enemy", "hp": 5, "max_hp": 11, "armorClass": 13, "traits": [{"name": "Pack Tactics"}], "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 40}, "attacks": [{"name": "Bite", "kind": "melee", "reach_ft": 5}]},
        },
    }
    positions = {"艾莉丝": (2, 2), "狼": (3, 2)}
    triggers = detect_opportunity_attacks(cstate, "艾莉丝", (2, 2), (0, 2), positions)
    assert len(triggers) == 1
    assert triggers[0]["attacker"] == "狼"

    # 撤离后不再触发借机攻击
    cstate["combatants"]["艾莉丝"]["disengaged"] = True
    assert detect_opportunity_attacks(cstate, "艾莉丝", (2, 2), (0, 2), positions) == []

    # AI DM 战况简报经 kp_context 公开服务输出
    info = {"id": "r-brief", "ruleset_id": "dnd5e", "house_rules": {}, "members": []}
    (tmp_path / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps({"combat": cstate}, ensure_ascii=False), encoding="utf-8")
    svc = plugin_runtime.get_service("dnd5e", "kp_context")
    assert svc is not None
    frags = svc.kp_prompt_fragments(_RoomCtx(tmp_path, info))
    joined = "\n".join(frags)
    assert "【5e 战况简报】" in joined
    assert "Pack Tactics" in joined
    assert "动作 1 / 附赠 1" in joined
    assert build_combat_tactical_brief(tmp_path, info)


def test_http_combat_bridge_observer_trimming_handoff_and_policy(tmp_path: Path, plugins, monkeypatch) -> None:
    from dnd5e_plugin.http import bp as dnd5e_bp
    from trpg_server import settings as srv_settings

    rooms_dir = tmp_path / "rooms"
    room_dir = rooms_dir / "r-http"
    room_dir.mkdir(parents=True)
    card = _pack_card(
        {
            "id": "c-p2",
            "name": "鲍勃",
            "level": 3,
            "class": "Fighter",
            "abilities": {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 10, "cha": 10},
            "equipment": [{"id": "longsword", "name": "Longsword", "equipped": True}],
        }
    )
    info = {
        "id": "r-http",
        "name": "5e 战桌",
        "ruleset_id": "dnd5e",
        "creator_id": "1",
        "ai_kp_enabled": True,
        "house_rules": {},
        "members": [
            {"user_id": "1", "username": "DM", "room_role": "owner", "is_active": True},
            {"user_id": "2", "username": "Bob", "room_role": "member", "is_active": True, "character_card": card, "character_state": {}},
        ],
    }
    (room_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    ctx = _RoomCtx(room_dir, info)
    monkeypatch.setattr(combat, "_roller", _seq_rng([19, 3]))
    combat.start_combat({"participants": ["鲍勃", {"name": "地精首领", "monster_id": "goblin"}]}, ctx)

    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.config["ROOMS_DIR"] = rooms_dir
    app.config["CONFIG_DIR"] = tmp_path / "config"
    app.config["SCENARIOS_DIR"] = tmp_path / "scenarios"
    monkeypatch.setattr(srv_settings, "ROOMS_DIR", rooms_dir)
    app.register_blueprint(dnd5e_bp)

    # 玩家视角：看不到敌方精确 HP / AC，只能看定性血量档位
    with app.test_client() as p_client:
        with p_client.session_transaction() as sess:
            sess["user_id"] = "2"
            sess["username"] = "Bob"
            sess["role"] = "USER"
        opt_resp = p_client.get("/api/plugins/dnd5e/rooms/r-http/combat/options")
        assert opt_resp.status_code == 200
        pdata = opt_resp.get_json()["data"]
        enemy_row = next(r for r in pdata["order"] if r["name"] == "地精首领")
        assert enemy_row["hp"] is None
        assert enemy_row["ac"] is None
        assert enemy_row["hp_tier_label"] == "完好"
        assert pdata["can_act"] is True
        assert any(t["id"] == "dodge" and t["available"] for t in pdata["tactical"])
        assert any(f["id"] == "second_wind" for f in pdata["features"])

        # 玩家无权修改自动化策略 -> 403
        pol_deny = p_client.post("/api/plugins/dnd5e/rooms/r-http/combat/policy", json={"preset": "full_auto"})
        assert pol_deny.status_code == 403

        # 玩家执行战术动作「回避」-> 返回带 [战桌已结算] 的 AI DM 交接文案
        dodge_resp = p_client.post("/api/plugins/dnd5e/rooms/r-http/combat/action", json={"kind": "tactical", "action": "dodge"})
        assert dodge_resp.status_code == 200
        dbody = dodge_resp.get_json()["data"]
        assert "[战桌已结算]" in dbody["ai_dm_handoff"]["prompt"]
        assert dbody["ai_dm_handoff"]["auto_narrate"] is True

        # 玩家结束回合 -> 下一位是怪物，next_is_npc=True 且 auto_narrate=True
        end_resp = p_client.post("/api/plugins/dnd5e/rooms/r-http/combat/action", json={"kind": "end_turn"})
        assert end_resp.status_code == 200
        ebody = end_resp.get_json()["data"]
        assert ebody["ai_dm_handoff"]["next_is_npc"] is True
        assert "地精首领" in ebody["ai_dm_handoff"]["prompt"]

    # DM 视角：看到敌方精确 HP & 可切换自动化预设
    with app.test_client() as dm_client:
        with dm_client.session_transaction() as sess:
            sess["user_id"] = "1"
            sess["username"] = "DM"
            sess["role"] = "USER"
        dm_opt = dm_client.get("/api/plugins/dnd5e/rooms/r-http/combat/options").get_json()["data"]
        enemy_dm = next(r for r in dm_opt["order"] if r["name"] == "地精首领")
        assert enemy_dm["hp"] == 7
        assert enemy_dm["ac"] == 15

        pol_ok = dm_client.post("/api/plugins/dnd5e/rooms/r-http/combat/policy", json={"preset": "fast_auto"})
        assert pol_ok.status_code == 200
        assert pol_ok.get_json()["data"]["preset"] == "fast_auto"


def test_new_agent_tools_and_vtt_hud_assets_registered(plugins) -> None:
    from trpg_server.agents.profiles import build_kp_tool_names

    tool_names = {tool.name for tool in plugin_runtime.extra_agent_tools()}
    assert "dnd5e.tactical_action" in tool_names
    assert "dnd5e.combat_options" in tool_names
    kp_tools = set(build_kp_tool_names("dnd5e"))
    assert "dnd5e.tactical_action" in kp_tools
    assert "dnd5e.combat_options" in kp_tools
    assert "dnd5e.tactical_action" not in set(build_kp_tool_names("coc7"))

    manifest = json.loads((PLUGIN_ROOT / "dnd5e-vtt" / "plugin.json").read_text(encoding="utf-8"))
    assets = {a["path"] for a in manifest["capabilities"]["frontend_assets"]}
    assert "ui/dnd5e-combat-hud.js" in assets
    assert "ui/dnd5e-combat-hud.css" in assets


def _ice_knife_card() -> dict[str, Any]:
    return {
        "name": "法师",
        "sheet": {
            "level": 3,
            "class": "wizard",
            "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
            "spellcasting": {
                "ability": "int",
                "spellSaveDC": 13,
                "spellAttackBonus": 5,
                "prepared": ["Ice Knife"],
                "slots": {"1": {"max": 4, "used": 0}, "2": {"max": 2, "used": 0}},
            },
            "item_documents": {
                "ice-knife-doc": {
                    "id": "ice-knife-doc",
                    "name": "Ice Knife",
                    "type": "spell",
                    "system": {
                        "level": 1,
                        "school": "con",
                        "activation": {"type": "action", "cost": 1},
                        "range": {"value": 60, "units": "ft"},
                        "duration": {"units": "inst"},
                        "target": {"affects": {"type": "creature", "count": 1}},
                    },
                    "activities": {
                        "atk1": {
                            "_id": "atk1",
                            "name": "冰锥投掷",
                            "type": "attack",
                            "attack": {"type": {"value": "ranged"}},
                            "damage": {
                                "parts": [
                                    {"number": 1, "denomination": 10, "types": ["piercing"]}
                                ]
                            },
                        },
                        "save1": {
                            "_id": "save1",
                            "name": "冰晶爆裂",
                            "type": "save",
                            "save": {"ability": ["dex"]},
                            "target": {"template": {"type": "sphere", "size": 5, "units": "ft"}},
                            "damage": {
                                "onSave": "none",
                                "parts": [
                                    {
                                        "number": 2,
                                        "denomination": 6,
                                        "types": ["cold"],
                                        "scaling": {"mode": "whole", "formula": "1d6"},
                                    }
                                ],
                            },
                        },
                    },
                }
            },
        },
    }


def test_multi_activity_imported_spell_ice_knife_resolves_even_on_primary_miss(plugins) -> None:
    plugin = builtin_registry().get("dnd5e")
    assert plugin is not None
    spells_engine = plugin.spells
    card = _ice_knife_card()

    meta = spells_engine.spell_hud_meta("Ice Knife", card)
    assert meta["secondary_activity_count"] == 1
    assert meta["secondary_area"] == {"shape": "sphere", "size_ft": 5}

    # 主攻击失手（掷出 2 + 5 = 7 < AC 15），次级冰晶爆裂仍对主目标与溅射目标结算敏捷豁免（双双失败）
    caster = {
        "name": "法师",
        "level": 3,
        "spellcasting": {"ability": "int", "spellSaveDC": 13, "spellAttackBonus": 5},
        "spells_prepared": ["Ice Knife"],
        "spell_slots": {"1": {"max": 4, "used": 0}, "2": {"max": 2, "used": 0}},
    }
    primary_tgt = {"name": "地精A", "hp": 30, "max_hp": 30, "armorClass": 15, "abilities": {"dex": 10}}
    splash_tgt = {"name": "地精B", "hp": 30, "max_hp": 30, "armorClass": 15, "abilities": {"dex": 10}}

    res_miss = spells_engine.cast(
        caster,
        card,
        spell="Ice Knife",
        targets=[primary_tgt],
        secondary_targets=[primary_tgt, splash_tgt],
        slot_level=1,
        # 攻击骰 2(miss) -> A豁免 4(fail) -> A冷伤 5,4(=9) -> B豁免 3(fail) -> B冷伤 6,2(=8)
        rng=_seq_rng([2, 4, 5, 4, 3, 6, 2]),
    )
    assert not res_miss.get("error")
    assert res_miss["attack"]["success"] is False
    assert len(res_miss["secondary_activities"]) == 1
    assert len(res_miss["saves"]) == 2
    assert primary_tgt["hp"] == 21
    assert splash_tgt["hp"] == 22

    # 2 环升环施放且主攻击命中：主伤 1d10(=7) + 次级爆裂升环为 3d6(=4+4+4=12)
    primary_hit = {"name": "地精C", "hp": 40, "max_hp": 40, "armorClass": 12, "abilities": {"dex": 10}}
    res_up = spells_engine.cast(
        caster,
        card,
        spell="Ice Knife",
        targets=[primary_hit],
        slot_level=2,
        # 攻击骰 15(hit) -> 穿刺 7 -> 豁免 2(fail) -> 冷伤 4,4,4(=12)
        rng=_seq_rng([15, 7, 2, 4, 4, 4]),
    )
    assert not res_up.get("error")
    assert res_up["attack"]["success"] is True
    assert primary_hit["hp"] == 21
    assert any(d.get("activity") == "冰晶爆裂" and d.get("effective", d.get("amount")) == 12 for d in res_up["damage"])


def test_diagonal_5_10_5_rule_distance_oa_options_and_veil_map(plugins, tmp_path) -> None:
    from types import SimpleNamespace
    from dnd5e_plugin.combat_actions import build_combat_options, cell_distance_ft, detect_opportunity_attacks
    from trpg_server.agents.room_state import load_room_state, save_room_state
    from trpg_server.json_store import write_json_atomic

    # DMG 5-10-5 序列：1斜=5, 2斜=15, 3斜=20, 4斜=30, (3,2)=20
    assert cell_distance_ft((0, 0), (1, 1), 5, "5-10-5") == 5
    assert cell_distance_ft((0, 0), (2, 2), 5, "5-10-5") == 15
    assert cell_distance_ft((0, 0), (3, 3), 5, "5-10-5") == 20
    assert cell_distance_ft((0, 0), (4, 4), 5, "5-10-5") == 30
    assert cell_distance_ft((0, 0), (3, 2), 5, "5-10-5") == 20
    assert cell_distance_ft((0, 0), (2, 2), 5, "5-5-5") == 10

    plugin = builtin_registry().get("dnd5e")
    assert plugin is not None
    rs_combat = plugin.combat
    info_alt = {"ruleset_id": "dnd5e", "house_rules": {"dnd5e_positioning": "grid", "dnd5e_diagonal_rule": "5-10-5"}}
    assert rs_combat.distance_feet((0, 0), (2, 2), room_info=info_alt) == 15
    assert rs_combat.distance_feet((0, 0), (2, 2), room_info={"ruleset_id": "dnd5e"}) == 10

    # 长柄武器 10ft 触及：从 (1,1) 斜移到 (2,2)，5-5-5 下仍为 10ft 不触发 OA，5-10-5 下为 15ft 触发 OA！
    c_state = {
        "active": True,
        "round": 1,
        "turn": 0,
        "ruleset": "dnd5e",
        "order": ["游荡者", "长戟卫兵"],
        "combatants": {
            "游荡者": {"name": "游荡者", "is_player": True, "side": "player", "hp": 20, "max_hp": 20, "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30}},
            "长戟卫兵": {
                "name": "长戟卫兵",
                "is_player": False,
                "side": "enemy",
                "hp": 30,
                "max_hp": 30,
                "budget": {"action": 1, "bonus_action": 1, "reaction": 1, "movement": 30},
                "attacks": [{"name": "长戟", "kind": "melee", "reach_ft": 10, "bonus": 5, "damage": "1d10+3"}],
            },
        },
    }
    pos = {"游荡者": (2, 2), "长戟卫兵": (0, 0)}
    assert detect_opportunity_attacks(c_state, "游荡者", (1, 1), (2, 2), pos, diagonal_rule="5-5-5") == []
    oa_alt = detect_opportunity_attacks(c_state, "游荡者", (1, 1), (2, 2), pos, diagonal_rule="5-10-5")
    assert len(oa_alt) == 1 and oa_alt[0]["distance_after_ft"] == 15

    # build_combat_options 透出 diagonal_rule、15ft 距离与 cell 坐标
    opts_alt = build_combat_options(
        c_state,
        c_state["combatants"]["游荡者"],
        ruleset=rs_combat,
        settings=SimpleNamespace(house_rules={"dnd5e_diagonal_rule": "5-10-5"}),
        token_positions=pos,
    )
    assert opts_alt["diagonal_rule"] == "5-10-5"
    guard_row = next(t for t in opts_alt["targets"] if t["name"] == "长戟卫兵")
    assert guard_row["distance_ft"] == 15
    assert guard_row["cell"] == {"x": 0, "y": 0}

    # veil-map _apply_combat_cost 经规则无关 distance_feet 钩子扣除 15ft（而非 10ft）
    veil_mod = plugins._modules.get(("veil-map", "entry.py"))
    assert veil_mod is not None
    veil_entry = veil_mod[1]
    room_dir = tmp_path / "r-diag"
    room_dir.mkdir(parents=True)
    write_json_atomic(room_dir / "info.json", {"id": "r-diag", **info_alt})
    save_room_state(room_dir, {"combat": c_state})
    token = {"id": "t1", "name": "游荡者", "combatant_name": "游荡者", "x": 0, "y": 0}
    map_state = {"grid": {"size": 64, "offset_x": 0, "offset_y": 0}, "tokens": [token]}
    ok, code, msg = veil_entry._apply_combat_cost("r-diag", room_dir, map_state, token, 2, 2)
    assert ok, (code, msg)

    after_mov = load_room_state(room_dir)["combat"]["combatants"]["游荡者"]["budget"]["movement"]
    assert after_mov == 15


def test_reaction_hooks_delegated_to_dnd5e_plugin(plugins) -> None:
    from trpg_server.ruleset.effects import effects_of

    plugin = builtin_registry().get("dnd5e")
    assert plugin is not None
    rs_combat = plugin.combat
    rs_spells = plugin.spells

    # 护盾术 pre + post 持续效果
    wizard = {
        "name": "法师",
        "budget": {"reaction": 1},
        "spell_slots": {"1": {"max": 2, "used": 0}},
        "effects": [],
    }
    st = rs_combat.apply_attack_reaction(wizard, "shield", metadata={"reaction_slot_level": 1})
    assert st["applied"] is True and st["shield_used"] is True and st["ac_bonus"] == 5 and st["slot_level"] == 1
    assert wizard["budget"]["reaction"] == 0 and wizard["spell_slots"]["1"]["used"] == 1
    assert not [e for e in effects_of(wizard, kind="spell_effect") if e.get("source") == "shield_spell"]
    rs_combat.after_attack_reaction_resolved(wizard, st)
    assert len([e for e in effects_of(wizard, kind="spell_effect") if e.get("source") == "shield_spell"]) == 1

    # 直觉闪避 / 吸收元素 / 招架
    rogue = {"name": "游荡者", "budget": {"reaction": 1}}
    st_ud = rs_combat.apply_attack_reaction(rogue, "uncanny_dodge")
    assert st_ud["applied"] is True and st_ud["damage_multiplier"] == 0.5

    ranger = {"name": "游侠", "budget": {"reaction": 1}, "spell_slots": {"2": {"max": 1, "used": 0}}, "effects": []}
    st_ae = rs_combat.apply_attack_reaction(ranger, "absorb_elements", matched_option={"slot_level": 1, "damage_type": "cold"})
    assert st_ae["applied"] is True and st_ae["temp_resist_type"] == "cold" and st_ae["slot_level"] == 2
    assert len([e for e in effects_of(ranger, kind="spell_effect") if e.get("source") == "absorb_elements"]) == 1

    # 反制法术候选与升环扣位钩子
    caster = {"name": "邪法师"}
    rival = {
        "name": "守望法师",
        "is_player": True,
        "budget": {"reaction": 1},
        "spells_prepared": ["counterspell"],
        "spell_slots": {"4": {"max": 1, "used": 0}, "5": {"max": 1, "used": 0}},
    }
    cands = rs_spells.counter_candidates({"combatants": {"邪法师": caster, "守望法师": rival}}, caster, "fireball")
    assert len(cands) == 1 and cands[0]["available_slot_levels"] == [4, 5]
    spent_lv = rs_spells.consume_counter_slot(rival, 5)
    assert spent_lv == 5 and rival["spell_slots"]["5"]["used"] == 1 and rival["budget"]["reaction"] == 0


def test_plugin_unplug_isolation_dnd5e_and_coc7(tmp_path, monkeypatch) -> None:
    from trpg_server.plugins.bootstrap import register_plugin_blueprints
    from trpg_server.plugins.registry import PluginStateStore, set_plugin_registry

    # 使用临时 state_store，绝不改动仓库真实 data/plugins/enabled.json
    store = PluginStateStore(tmp_path / "enabled.json")
    store.set_enabled(["dnd5e-srd", "dnd5e", "veil-map", "dnd5e-vtt"])

    app = Flask(__name__)
    app.secret_key = "test-isolation"
    register_plugin_blueprints(app)

    plugin_runtime.clear_plugin_runtime()
    reset_builtin_registry()
    reg = PluginRegistry(PLUGIN_ROOT, state_store=store)
    reg.attach_app(app)
    reg.load()
    set_plugin_registry(reg)
    try:
        assert "dnd5e" in reg.loaded_ids()
        assert builtin_registry().get("dnd5e") is not None
        assert builtin_registry().get("coc7") is not None
        assert plugin_runtime.get_service("dnd5e", "kp_context") is not None

        # 拔出（禁用）dnd5e：路由即时 404，工具/规则集/服务撤销，依赖方连带回滚，coc7 完好无损
        reg.disable("dnd5e")
        assert "dnd5e" not in reg.loaded_ids()
        assert "dnd5e-vtt" not in reg.loaded_ids()
        assert "veil-map" not in reg.loaded_ids()
        assert builtin_registry().get("dnd5e") is None
        assert builtin_registry().get("coc7") is not None
        assert plugin_runtime.get_service("dnd5e", "kp_context") is None
        assert not any(t.name.startswith("dnd5e.") for t in plugin_runtime.extra_agent_tools())
        assert app.test_client().get("/api/plugins/dnd5e/rooms/r1/combat/options").status_code == 404

        # 重新启用 dnd5e：规则集与服务恢复，且核心在拔出 coc7（TRPG_RULESET_PLUGINS=""）时仍可仅凭 dnd5e 运行
        reg.enable("dnd5e")
        assert "dnd5e" in reg.loaded_ids()
        monkeypatch.setenv("TRPG_RULESET_PLUGINS", "")
        reset_builtin_registry()
        assert builtin_registry().get("coc7") is None
        assert builtin_registry().get("dnd5e") is not None
    finally:
        set_plugin_registry(None)
        plugin_runtime.clear_plugin_runtime()
        reset_builtin_registry()

    # 全部第三方插件关闭（PLUGINS_DISABLED / disabled_all=True）：核心启动零报错
    reg_off = PluginRegistry(PLUGIN_ROOT, disabled_all=True, state_store=store).load()
    assert reg_off.loaded_ids() == []
    assert plugin_runtime.extra_agent_tools() == []
