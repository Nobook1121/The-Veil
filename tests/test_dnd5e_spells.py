"""E5：D&D 5e 法术位、已知/准备、升环、法术攻击/豁免与专注。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trpg_server.combat.settings import resolve_settings
from trpg_server.plugins import runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"


def _load_real_plugins() -> PluginRegistry:
    runtime.clear_plugin_runtime()
    reset_builtin_registry()
    return PluginRegistry(PLUGIN_ROOT).load()


@pytest.fixture
def plugins():
    registry = _load_real_plugins()
    yield registry
    runtime.clear_plugin_runtime()
    reset_builtin_registry()


def _plugin():
    return builtin_registry().resolve("dnd5e")


def _wizard_card(level: int = 5, known=None, prepared=None) -> dict:
    spellcasting: dict = {}
    if known is not None:
        spellcasting["known"] = list(known)
    if prepared is not None:
        spellcasting["prepared"] = list(prepared)
    return _plugin().schema.pack(
        {
            "id": f"wizard-{level}",
            "name": "Mira",
            "level": level,
            "class": "Wizard",
            "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
            "proficiencies": {"saves": ["int", "wis"], "skills": ["arcana"]},
            "hp": {"current": 24, "max": 24},
            "spellcasting": spellcasting,
            "equipment": [],
        }
    )


def _fighter_card() -> dict:
    return _plugin().schema.pack(
        {
            "id": "fighter-1",
            "name": "Borin",
            "level": 3,
            "class": "Fighter",
            "abilities": {"str": 16, "dex": 12, "con": 14, "int": 8, "wis": 10, "cha": 10},
            "hp": {"current": 30, "max": 30},
            "equipment": [],
        }
    )


def _caster(level: int = 5, known=None, prepared=None) -> dict:
    card = _wizard_card(level, known=known, prepared=prepared)
    combatant = {"name": "Mira", "is_player": True, "side": "player", "level": level}
    _plugin().combat.prepare_combatant(combatant, card=card, settings=None)
    return combatant


def _goblin(name: str = "Goblin") -> dict:
    combatant = {"name": name, "is_player": False, "side": "enemy", "monster_id": "goblin"}
    _plugin().combat.prepare_combatant(combatant, card=None, settings=None)
    return combatant


def _fail_save_max_damage(sides: int) -> int:
    """豁免 d20 取 1（失败），其余骰取最大，便于断言伤害骰数。"""
    return 1 if sides == 20 else sides


class _FakeContext:
    def __init__(self, tmp_path: Path, card: dict | None = None):
        self.room_dir = tmp_path
        self.room_id = "dnd5e-spells"
        self.config_dir = tmp_path / "config"
        self.scenarios_dir = tmp_path / "scenarios"
        self.characters_dir = tmp_path / "characters"
        self._card = card or {}

    def room_info(self) -> dict:
        members = []
        if self._card:
            members.append(
                {
                    "user_id": 1,
                    "username": "Mira",
                    "character_card": self._card,
                    "character_state": {},
                }
            )
        return {
            "id": self.room_id,
            "ruleset_id": "dnd5e",
            "house_rules": {},
            "members": members,
        }


# ---------------------------------------------------------------------------
# 法术位与已知/准备
# ---------------------------------------------------------------------------
def test_wizard_slots_come_from_class_table(plugins):
    caster = _caster(level=3)
    assert caster["spellcasting"]["ability"] == "int"
    assert caster["spellcasting"]["spellSaveDC"] == 13
    assert caster["spellcasting"]["spellAttackBonus"] == 5
    assert caster["spell_slots"] == {
        "1": {"max": 4, "used": 0},
        "2": {"max": 2, "used": 0},
    }


def test_non_caster_has_no_spell_slots(plugins):
    card = _fighter_card()
    combatant = {"name": "Borin", "is_player": True, "side": "player"}
    _plugin().combat.prepare_combatant(combatant, card=card, settings=None)
    assert "spellcasting" not in combatant
    assert not combatant.get("spell_slots")


def test_prepared_list_overrides_known(plugins):
    caster = _caster(level=3, known=["fireball"], prepared=["magic-missile"])
    spells = _plugin().spells
    listing = spells.list_spells(caster, _wizard_card(3, known=["fireball"], prepared=["magic-missile"]))
    ids = {row["id"] for row in listing["spells"]}
    assert "magic-missile" in ids
    assert "fireball" not in ids
    result = spells.cast(
        caster, None, spell="fireball", targets=[_goblin()], slot_level=3, rng=lambda sides: 1
    )
    assert "没有准备" in result["error"]


def test_uncastable_spell_is_rejected(plugins):
    caster = _caster(level=3, known=["magic-missile"])
    result = _plugin().spells.cast(
        caster, None, spell="hold-person", targets=[_goblin()], slot_level=2, rng=lambda sides: 1
    )
    assert "没有准备" in result["error"]


# ---------------------------------------------------------------------------
# 升环与伤害
# ---------------------------------------------------------------------------
def test_fireball_upcast_adds_damage_dice(plugins):
    caster = _caster(level=7, known=["fireball"])
    spells = _plugin().spells
    target_1 = _goblin("Goblin A")
    result_1 = spells.cast(
        caster,
        None,
        spell="fireball",
        targets=[target_1],
        slot_level=3,
        rng=_fail_save_max_damage,
    )
    assert result_1["damage"][0]["dice"] == "8d6"
    assert result_1["damage"][0]["effective"] == 48
    assert target_1["hp"] == 0
    assert result_1["slot_state"] == {"level": 3, "remaining": 2}

    target_2 = _goblin("Goblin B")
    result_2 = spells.cast(
        caster,
        None,
        spell="fireball",
        targets=[target_2],
        slot_level=4,
        rng=_fail_save_max_damage,
    )
    assert result_2["damage"][0]["dice"] == "9d6"
    assert result_2["damage"][0]["effective"] == 54


def test_magic_missile_upcast_adds_projectiles(plugins):
    caster = _caster(level=3, known=["magic-missile"])
    spells = _plugin().spells
    first = _goblin("Goblin A")
    result = spells.cast(
        caster, None, spell="magic-missile", targets=[first], slot_level=1, rng=lambda sides: sides
    )
    assert result["attack"] is None
    assert result["damage"][0]["effective"] == 15

    second = _goblin("Goblin B")
    result = spells.cast(
        caster, None, spell="magic-missile", targets=[second], slot_level=2, rng=lambda sides: sides
    )
    assert result["damage"][0]["effective"] == 20


def test_spell_slot_is_consumed(plugins):
    caster = _caster(level=3, known=["magic-missile"])
    _plugin().spells.cast(
        caster, None, spell="magic-missile", targets=[_goblin()], slot_level=1, rng=lambda sides: 1
    )
    assert caster["spell_slots"]["1"]["used"] == 1


def test_missing_slot_returns_error(plugins):
    caster = _caster(level=3, known=["fireball"])
    result = _plugin().spells.cast(
        caster, None, spell="fireball", targets=[_goblin()], slot_level=3, rng=lambda sides: 1
    )
    assert "没有 3 环法术位" in result["error"]


def test_spell_points_replace_slots_when_enabled(plugins):
    settings = resolve_settings(
        {"ruleset_id": "dnd5e", "house_rules": {"dnd5e_spell_points": True}}
    )
    caster = _caster(level=3, known=["magic-missile"])
    spells = _plugin().spells
    first = spells.cast(
        caster,
        None,
        spell="magic-missile",
        targets=[_goblin()],
        slot_level=1,
        rng=lambda sides: 1,
        settings=settings,
    )
    assert "error" not in first
    assert first["slot_state"]["spell_points"] == {
        "max": 14,
        "used": 2,
        "remaining": 12,
        "cost": 2,
    }
    # 法术位本身不被消耗。
    assert caster["spell_slots"]["1"]["used"] == 0
    for _ in range(6):
        cast = spells.cast(
            caster,
            None,
            spell="magic-missile",
            targets=[_goblin()],
            slot_level=1,
            rng=lambda sides: 1,
            settings=settings,
        )
        assert "error" not in cast
    assert caster["spell_points"] == {"max": 14, "used": 14}
    blocked = spells.cast(
        caster,
        None,
        spell="magic-missile",
        targets=[_goblin()],
        slot_level=1,
        rng=lambda sides: 1,
        settings=settings,
    )
    assert "法术点不足" in blocked["error"]


# ---------------------------------------------------------------------------
# 豁免与攻击
# ---------------------------------------------------------------------------
def test_save_spell_halves_on_success(plugins):
    caster = _caster(level=7, known=["fireball"])
    target = _goblin()
    result = _plugin().spells.cast(
        caster, None, spell="fireball", targets=[target], slot_level=3, rng=lambda sides: 20
    )
    assert result["saves"][0]["success"] is True
    assert result["saves"][0]["ability"] == "dex"
    assert result["damage"][0]["effective"] == 24


def test_save_spell_negates_when_not_half(plugins):
    caster = _caster(level=5, known=["sacred-flame"])
    target = _goblin()
    result = _plugin().spells.cast(
        caster, None, spell="sacred-flame", targets=[target], slot_level=0, rng=lambda sides: 20
    )
    assert result["saves"][0]["success"] is True
    assert result["damage"] == []
    assert target["hp"] == target["max_hp"]


def test_cantrip_scales_with_character_level(plugins):
    caster = _caster(level=5, known=["sacred-flame"])
    result = _plugin().spells.cast(
        caster,
        None,
        spell="sacred-flame",
        targets=[_goblin()],
        slot_level=0,
        rng=_fail_save_max_damage,
    )
    assert result["saves"][0]["success"] is False
    assert result["damage"][0]["dice"] == "2d8"
    assert result["damage"][0]["effective"] == 16


def test_spell_and_effect_tools_end_to_end(tmp_path, plugins):
    from trpg_server.agents.tools import combat as combat_tools
    from trpg_server.agents.tools import effects as effect_tools
    from trpg_server.agents.tools import spells as spell_tools

    card = _wizard_card(5, known=["magic-missile"])
    context = _FakeContext(tmp_path, card)
    started = combat_tools.start_combat(
        {
            "participants": [
                "Mira",
                {"name": "Goblin", "monster_id": "goblin", "is_npc": True, "side": "enemy"},
            ]
        },
        context,
    )
    assert "error" not in started
    combat = combat_tools._load_combat(context)
    if combat["order"][combat["turn"]] != "Mira":
        combat_tools.next_turn({}, context)

    result = spell_tools.cast_spell(
        {"caster": "Mira", "spell": "magic-missile", "targets": ["Goblin"], "slot_level": 1},
        context,
    )
    assert "error" not in result, result
    assert result["damage"]
    state = combat_tools._load_combat(context)
    assert state["combatants"]["Mira"]["budget"]["action"] == 0
    assert state["combatants"]["Mira"]["spell_slots"]["1"]["used"] == 1

    applied = effect_tools.apply_effect({"target": "Goblin", "condition": "poisoned"}, context)
    assert "中毒" in applied["summary"]
    state = combat_tools._load_combat(context)
    assert state["combatants"]["Goblin"]["effects"]

    combat_tools.end_combat({}, context)
    state = combat_tools._load_combat(context)
    assert not state


def test_spell_attack_goes_through_check_shell(plugins, monkeypatch):
    import dnd5e_plugin.spells as spells_module

    entry = {
        "id": "test-bolt",
        "name": "Test Bolt",
        "level": 0,
        "school": "evocation",
        "casting_time": "1 action",
        "range": "60 feet",
        "duration": "instantaneous",
        "concentration": False,
        "classes": ["wizard"],
        "save": None,
        "attack": {"type": "ranged"},
        "damage": [{"dice": "1d10", "type": "fire"}],
        "locales": {"zh-CN": {"name": "测试箭"}},
    }
    original = spells_module._pack_entry

    def fake_entry(type_name, identifier):
        if type_name == "spell" and str(identifier).casefold() in {"test-bolt", "测试箭"}:
            return dict(entry)
        return original(type_name, identifier)

    monkeypatch.setattr(spells_module, "_pack_entry", fake_entry)
    caster = _caster(level=5, known=["test-bolt"])
    target = _goblin()
    result = _plugin().spells.cast(
        caster, None, spell="test-bolt", targets=[target], slot_level=0, rng=lambda sides: 20
    )
    assert result["attack"]["kind"] == "attack"
    assert result["attack"]["degree"] == "critical_success"
    assert result["damage"][0]["effective"] == 20


# ---------------------------------------------------------------------------
# 专注
# ---------------------------------------------------------------------------
def test_second_concentration_ends_first(plugins):
    caster = _caster(level=5, known=["hold-person"])
    spells = _plugin().spells
    first = _goblin("Goblin A")
    second = _goblin("Goblin B")
    combat = {"combatants": {first["name"]: first, second["name"]: second}, "round": 1}

    spells.cast(
        caster,
        None,
        spell="hold-person",
        targets=[first],
        slot_level=2,
        rng=lambda sides: 1,
        combat=combat,
    )
    assert [item["detail"]["condition"] for item in first["effects"]] == ["paralyzed"]
    first_effect_id = first["effects"][0]["id"]
    assert caster["concentration"]["effects"] == [{"target": "Goblin A", "id": first_effect_id}]

    result = spells.cast(
        caster,
        None,
        spell="hold-person",
        targets=[second],
        slot_level=2,
        rng=lambda sides: 1,
        combat=combat,
    )
    assert first["effects"] == []
    assert [item["detail"]["condition"] for item in second["effects"]] == ["paralyzed"]
    assert caster["concentration"]["effects"][0]["target"] == "Goblin B"
    assert any("专注结束" in note for note in result["notes"])


def test_concentration_break_removes_linked_effect(plugins):
    caster = _caster(level=5, known=["hold-person"])
    spells = _plugin().spells
    target = _goblin()
    combat = {"combatants": {target["name"]: target}, "round": 1}
    spells.cast(
        caster,
        None,
        spell="hold-person",
        targets=[target],
        slot_level=2,
        rng=lambda sides: 1,
        combat=combat,
    )
    assert target["effects"]

    notes = spells.concentration_check(caster, 22, combat=combat, rng=lambda sides: 1)
    assert "concentration" not in caster
    assert target["effects"] == []
    assert any("专注被打断" in note for note in notes)


# ---------------------------------------------------------------------------
# 刀 1：导入的条目级 AE → 可计时实例（kind=fvtt_effect）
# ---------------------------------------------------------------------------


def _imported_spell_document(
    name: str,
    *,
    ability: str = "wis",
    value: str = "holdPersonEndSave",
    light: dict | None = None,
) -> dict:
    """一个 FVTT 世界包导入的法术条目文档（形态与 ``convert_actors`` 产物一致）。

    非 transfer 的 AE + midi-qol 的 ``ActivityOverTime``：这正是 sixian 包里
    Ray of Enfeeblement / Blindness 那三条的样子。``light`` 是导入器从
    ``ATL.light.*`` 抽出来的棋子光源（刀 3），只有声明了才写进条目。
    """
    effect = {
        "id": "EFFECT0001",
        "name": name,
        "transfer": False,
        "disabled": False,
        "changes": [
            {"key": "flags.midi-qol.ActivityOverTime", "mode": 5, "value": value}
        ],
        "duration": {"unit": "round", "remaining": 10, "timing": "round_end"},
        "duration_raw": {"seconds": 60, "rounds": 10},
    }
    if light is not None:
        effect["light"] = dict(light)
    return {
        "id": "FVTTITEM0001",
        "name": name,
        "type": "spell",
        "effects": [dict(effect)],
        # 导入器只把非 transfer / 未禁用的 AE 收集到 active_effects。
        "active_effects": [dict(effect)],
        "repeat_save": {"ability": ability, "timing": "turn_end"},
    }


def _card_with_imported_spell(name: str = "Hold Person", **kwargs) -> dict:
    """施法者卡 + 一条导入的法术条目（按名字对回 dnd5e-srd 的 ``hold-person``）。"""
    sheet = {
        "id": "wizard-imported",
        "name": "Mira",
        "level": 5,
        "class": "Wizard",
        "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
        "proficiencies": {"saves": ["int", "wis"], "skills": ["arcana"]},
        "hp": {"current": 24, "max": 24},
        "spellcasting": {"known": ["hold-person"]},
        "equipment": [],
        "item_documents": {"FVTTITEM0001": _imported_spell_document(name, **kwargs)},
    }
    return _plugin().schema.pack(sheet)


def _caster_from_card(card: dict) -> dict:
    combatant = {"name": "Mira", "is_player": True, "side": "player", "level": 5}
    _plugin().combat.prepare_combatant(combatant, card=card, settings=None)
    return combatant


def test_imported_ae_is_mounted_as_timing_only_effect(plugins):
    """施法后目标身上出现 ``kind="fvtt_effect"``：只计时，不派生数值。"""
    card = _card_with_imported_spell("Hold Person", ability="wis")
    caster = _caster_from_card(card)
    spells = _plugin().spells
    target = _goblin()
    combat = {"combatants": {target["name"]: target}, "round": 1}
    result = spells.cast(
        caster,
        card,
        spell="hold-person",
        targets=[target],
        slot_level=2,
        rng=lambda sides: 1,
        combat=combat,
    )
    assert "error" not in result, result
    mounted = [effect for effect in target["effects"] if effect.get("kind") == "fvtt_effect"]
    assert len(mounted) == 1
    effect = mounted[0]
    assert effect["detail"]["timing_only"] is True
    # AE 的时长优先于法术时长（这里是 10 轮，回合末推进）。
    assert effect["duration"] == {"unit": "round", "remaining": 10, "timing": "round_end"}
    # 回合末重复豁免：属性取自导入的 repeat_save，DC 用施法者 DC。
    assert effect["detail"]["save_ends"] == {"ability": "wis", "dc": caster["spellcasting"]["spellSaveDC"], "timing": "turn_end"}
    assert effect["detail"]["repeat_save"] == {"ability": "wis", "timing": "turn_end"}
    # 只计时：不参与数值派生（数值由 effect_changes 从 changes 算，避免双算）。
    assert effect["detail"]["changes"][0]["key"] == "flags.midi-qol.ActivityOverTime"
    assert effect["modifiers"] == []
    assert result["effects"] and any(item.get("kind") == "fvtt_effect" for item in result["effects"])


def test_imported_ae_light_lands_in_detail_light(plugins):
    """刀 3：AE 的光源声明随实例落进 ``detail.light``（地图棋子读这里）。

    导入器从 ``ATL.light.*`` 抽出 ``entry["light"]``；施法挂效果时它进
    ``effect.detail.light``，``map_link.sync_effect_light`` 再把并集写到目标
    的地图棋子上。没声明光源的效果不该平白多出一个 ``light`` 键。
    """
    light = {"bright_cells": 10, "dim_cells": 20, "color": "#ffcc00", "enabled": True}
    card = _card_with_imported_spell("Hold Person", ability="wis", light=light)
    caster = _caster_from_card(card)
    spells = _plugin().spells
    target = _goblin()
    combat = {"combatants": {target["name"]: target}, "round": 1}
    result = spells.cast(
        caster,
        card,
        spell="hold-person",
        targets=[target],
        slot_level=2,
        rng=lambda sides: 1,
        combat=combat,
    )
    assert "error" not in result, result
    mounted = [effect for effect in target["effects"] if effect.get("kind") == "fvtt_effect"]
    assert len(mounted) == 1
    assert mounted[0]["detail"]["light"] == light
    # 光源是实例自己的副本：别让两个目标共享同一个 dict。
    assert mounted[0]["detail"]["light"] is not light
    # 其余口径不变：仍然是「只计时」（光源不是数值修正）。
    assert mounted[0]["detail"]["timing_only"] is True

    # 没有声明光源的 AE：不写 ``light`` 键（而不是写一份空光源）。
    plain = _card_with_imported_spell("Hold Person", ability="wis")
    plain_caster = _caster_from_card(plain)
    other = _goblin()
    plain_combat = {"combatants": {other["name"]: other}, "round": 1}
    spells.cast(
        plain_caster,
        plain,
        spell="hold-person",
        targets=[other],
        slot_level=2,
        rng=lambda sides: 1,
        combat=plain_combat,
    )
    plain_mounted = [effect for effect in other["effects"] if effect.get("kind") == "fvtt_effect"]
    assert plain_mounted and "light" not in plain_mounted[0]["detail"]


def test_imported_ae_without_duration_on_instant_spell_is_skipped(plugins):
    """瞬发法术 + AE 没有时长 → 不挂永久垃圾效果。"""
    card = _plugin().schema.pack(
        {
            "id": "wizard-imported-2",
            "name": "Mira",
            "level": 5,
            "class": "Wizard",
            "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
            "proficiencies": {"saves": ["int", "wis"], "skills": ["arcana"]},
            "hp": {"current": 24, "max": 24},
            "spellcasting": {"known": ["sacred-flame"]},
            "equipment": [],
            "item_documents": {
                "FVTTITEM0002": {
                    "id": "FVTTITEM0002",
                    "name": "Sacred Flame",
                    "type": "spell",
                    "active_effects": [{"name": "Sacred Flame", "changes": []}],
                }
            },
        }
    )
    caster = _caster_from_card(card)
    spells = _plugin().spells
    target = _goblin()
    combat = {"combatants": {target["name"]: target}, "round": 1}
    spells.cast(
        caster,
        card,
        spell="sacred-flame",
        targets=[target],
        slot_level=0,
        rng=lambda sides: 1,
        combat=combat,
    )
    assert [effect for effect in target.get("effects") or [] if effect.get("kind") == "fvtt_effect"] == []


def test_non_concentration_save_spell_gets_end_save_from_repeat_save(plugins):
    """非专注法术有 ``repeat_save`` 也落 ``save_ends``（放宽原来只认专注的条件）。"""
    spells = _plugin().spells
    entry = {
        "id": "blindness",
        "name": "Blindness",
        "save": {"ability": "con"},
        "duration_spec": {"value": 1, "unit": "minute"},
        "repeat_save": {"ability": "con", "timing": "turn_end"},
    }
    effect = spells._condition_effect(entry, "blinded", source="mira:blindness", dc=14)
    assert effect["detail"]["save_ends"] == {"ability": "con", "dc": 14, "timing": "turn_end"}
    # 时长按法术自身（1 分钟 = 10 轮，回合末推进）。
    assert effect["duration"] == {"unit": "round", "remaining": 10, "timing": "round_end"}

    # 没有 repeat_save 也没有专注 → 不落 save_ends（旧行为不变）。
    plain = dict(entry)
    plain.pop("repeat_save")
    plain["concentration"] = False
    assert "save_ends" not in spells._condition_effect(plain, "blinded", source="mira:blindness", dc=14)["detail"]


def test_concentration_survives_successful_save(plugins):
    caster = _caster(level=5, known=["hold-person"])
    spells = _plugin().spells
    target = _goblin()
    combat = {"combatants": {target["name"]: target}, "round": 1}
    spells.cast(
        caster,
        None,
        spell="hold-person",
        targets=[target],
        slot_level=2,
        rng=lambda sides: 1,
        combat=combat,
    )
    notes = spells.concentration_check(caster, 10, combat=combat, rng=lambda sides: 20)
    assert "concentration" in caster
    assert target["effects"]
    assert any("专注检定成功" in note for note in notes)


# -- 世界包导入的法术可以直接施放 -------------------------------------------


def _srd_missing_document(
    name: str = "星光护甲 Starlight Ward",
    *,
    doc_id: str = "",
    level: int = 1,
    unit: str = "self",
    with_activities: bool = True,
) -> dict:
    """一个 **不在 dnd5e-srd** 里的法术条目文档（导入器产出的形状）。

    4.x 形态把结算信息放在 ``system.activities``；老形态只写在 ``system`` 上。
    """
    system: dict = {
        "level": level,
        "school": "abj",
        "properties": ["vocal", "somatic"],
        "activation": {"type": "action", "value": 1},
        "range": {"units": unit},
        "duration": {"value": 1, "units": "hour"},
        "damage": {"parts": []},
    }
    if with_activities:
        system["activities"] = {
            "ACT0001": {
                "type": "utility",
                "activation": {"type": "action", "cost": 1},
                "range": {"units": unit},
                "duration": {"value": 1, "units": "hour"},
            }
        }
    document = {
        "id": doc_id or ("SPELL" + str(abs(hash(name)) % 10**8)),
        "name": name,
        "type": "spell",
        "system": system,
        "effects": [],
        "active_effects": [],
    }
    return document


def _card_with_document(document: dict, name: str) -> dict:
    """施法者卡 + 一条导入文档；已知列表里放 FVTT 原始全名。"""
    sheet = {
        "id": "wizard-document",
        "name": "Mira",
        "level": 5,
        "class": "Wizard",
        "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
        "proficiencies": {"saves": ["int", "wis"], "skills": ["arcana"]},
        "hp": {"current": 24, "max": 24},
        "spellcasting": {"known": [name]},
        "equipment": [],
        "item_documents": {document["id"]: document},
    }
    return _plugin().schema.pack(sheet)


def test_imported_spell_outside_srd_can_be_cast(plugins) -> None:
    """SRD 里没有的法术，靠卡面条目文档也能施放（原来直接报「数据包没有」）。"""
    document = _srd_missing_document()
    card = _card_with_document(document, document["name"])
    caster = _caster_from_card(card)

    result = _plugin().spells.cast(caster, card, spell=document["name"], noncombat=True)

    assert "error" not in result, result.get("error")
    assert result["spell"]["origin"] == "card"
    assert result["spell"]["name"]
    assert result["spell"]["level"] == 1


def test_imported_legacy_document_still_casts(plugins) -> None:
    """老形态（没有 activities，只有 system 上的字段）也能施放，缺的部分进 note。"""
    document = _srd_missing_document(name="旧式护盾 Old Ward", with_activities=False)
    card = _card_with_document(document, document["name"])
    caster = _caster_from_card(card)

    result = _plugin().spells.cast(caster, card, spell=document["name"], noncombat=True)

    assert "error" not in result, result.get("error")
    assert result["spell"]["origin"] == "card"


def test_srd_spell_result_has_no_card_origin_key(plugins) -> None:
    """回归：数据包法术的输出逐字节不变，不带 ``origin``。"""
    card = _wizard_card(level=5, known=["fireball"])
    caster = _caster_from_card(card)
    target = _goblin()
    combat = {"combatants": {target["name"]: target}, "round": 1}

    result = _plugin().spells.cast(
        caster,
        card,
        spell="fireball",
        targets=[target],
        rng=_fail_save_max_damage,
        combat=combat,
    )

    assert "error" not in result
    assert "origin" not in result["spell"]


def test_unknown_spell_still_reports_the_pack_error(plugins) -> None:
    """既不在数据包、卡上也没有文档：维持原来的可读报错，不静默成功。"""
    card = _wizard_card(level=5, known=["fireball"])
    caster = _caster_from_card(card)

    result = _plugin().spells.cast(caster, card, spell="不存在的法术")

    assert "error" in result
    assert "dnd5e-srd" in result["error"]


def test_imported_spell_missing_from_known_list_is_rejected(plugins) -> None:
    """文档在卡上，但不在已知/准备列表里 → 仍然拒绝。"""
    document = _srd_missing_document(name="未学会的法术 Unlearned")
    card = _card_with_document(document, "别的东西")
    caster = _caster_from_card(card)

    result = _plugin().spells.cast(caster, card, spell=document["name"], noncombat=True)

    assert "error" in result
    assert "没有准备或学会" in result["error"]


def test_list_spells_includes_imported_card_spells(plugins) -> None:
    """施法能落回卡面条目，清单也得列出来，否则玩家在房间里点不到。"""
    known = _srd_missing_document(name="星光护甲 Starlight Ward")
    unknown = _srd_missing_document(name="没学会的 Unlearned", doc_id="SPELLUNLEARN01")
    sheet = {
        "id": "wizard-list",
        "name": "Mira",
        "level": 5,
        "class": "Wizard",
        "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
        "proficiencies": {"saves": ["int", "wis"], "skills": ["arcana"]},
        "hp": {"current": 24, "max": 24},
        "spellcasting": {"known": [known["name"]]},
        "equipment": [],
        "item_documents": {known["id"]: known, unknown["id"]: unknown},
    }
    card = _plugin().schema.pack(sheet)
    caster = _caster_from_card(card)

    listing = _plugin().spells.list_spells(caster, card)

    names = [row["name"] for row in listing["spells"]]
    assert "星光护甲" in names or any("星光护甲" in name for name in names)
    imported = [row for row in listing["spells"] if row.get("origin") == "card"]
    assert len(imported) == 1
    assert imported[0]["level"] == 1
    assert not any("没学会的" in name for name in names)


def test_list_spells_pack_rows_have_no_origin_key(plugins) -> None:
    """回归：纯数据包法术的清单行不带 ``origin``，形状与之前一致。"""
    card = _wizard_card(level=5, known=["fireball"])
    caster = _caster_from_card(card)

    listing = _plugin().spells.list_spells(caster, card)

    assert listing["spells"]
    assert all("origin" not in row for row in listing["spells"])


def test_list_spells_dedupes_card_document_of_pack_spell(plugins) -> None:
    """卡上同时有同名文档与数据包条目：只列一次，保留数据包那份。"""
    document = _imported_spell_document("Hold Person")
    sheet = {
        "id": "wizard-dup",
        "name": "Mira",
        "level": 5,
        "class": "Wizard",
        "abilities": {"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 10, "cha": 10},
        "proficiencies": {"saves": ["int", "wis"], "skills": ["arcana"]},
        "hp": {"current": 24, "max": 24},
        "spellcasting": {"known": ["hold-person"]},
        "equipment": [],
        "item_documents": {document["id"]: document},
    }
    card = _plugin().schema.pack(sheet)
    caster = _caster_from_card(card)

    listing = _plugin().spells.list_spells(caster, card)

    rows = [row for row in listing["spells"] if row["id"] == "hold-person"]
    assert len(rows) == 1
    assert "origin" not in rows[0]
