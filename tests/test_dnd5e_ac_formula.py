"""卡面 AC 公式（``acFormula``）：优先级、回退与幂等。

产品口径（1.2.x）：手写的卡可以用公式算 AC；导入的卡不写 ``acFormula``，
行为与加这个字段之前完全相同。

    acFormula（非空且能求值） > 手填 armorClass > 10 + 敏捷调整值

公式含骰式或写错时**不生效**、回退手填值，且从不抛异常；派生出来的 AC
会写回 ``armorClass`` 作展示值，所以求值阶段绝不能读它（否则
``@attributes.ac.value + 1`` 每打包一次涨 1）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trpg_server import room_rest, room_rules
from trpg_server.plugins import runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"


@pytest.fixture
def plugins():
    runtime.clear_plugin_runtime()
    reset_builtin_registry()
    registry = PluginRegistry(PLUGIN_ROOT).load()
    yield registry
    runtime.clear_plugin_runtime()
    reset_builtin_registry()


def _plugin():
    return builtin_registry().resolve("dnd5e")


def _sheet(**overrides) -> dict:
    base = {
        "id": "ac-formula",
        "name": "Mira",
        "level": 5,
        "class": "Wizard",
        "abilities": {"str": 8, "dex": 16, "con": 12, "int": 16, "wis": 10, "cha": 10},
        "hp": {"current": 24, "max": 24},
        "equipment": [],
    }
    base.update(overrides)
    return base


def _pack(**overrides) -> dict:
    return _plugin().schema.pack(_sheet(**overrides))


def _sheet_of(card: dict) -> dict:
    return card.get("sheet") or {}


# -- a. 没有公式时的回归 ----------------------------------------------------


def test_without_formula_behaviour_is_unchanged(plugins) -> None:
    """没写 acFormula：AC 与手填值一致，卡面不会凭空多出公式字段。"""
    card = _pack(armorClass=16)
    sheet = _sheet_of(card)

    assert sheet["armorClass"] == 16
    assert not sheet.get("acFormula")


def test_without_formula_and_without_armor_class_uses_dex(plugins) -> None:
    """两者都没有：仍是 10 + 敏捷调整值（敏捷 16 → 13）。"""
    assert _sheet_of(_pack())["armorClass"] == 13


# -- b/c. 公式生效与清空 ----------------------------------------------------


def test_formula_drives_armor_class(plugins) -> None:
    """``@abilities.dex.mod + 13``：敏捷 16（+3）→ AC 16。"""
    sheet = _sheet_of(_pack(acFormula="@abilities.dex.mod + 13"))

    assert sheet["armorClass"] == 16
    assert sheet["acFormula"] == "@abilities.dex.mod + 13"


def test_formula_wins_over_hand_filled_value(plugins) -> None:
    """同时写了手填值和公式：公式优先，手填值被算出来的结果覆盖。"""
    sheet = _sheet_of(_pack(armorClass=25, acFormula="10 + 2"))

    assert sheet["armorClass"] == 12


def test_clearing_formula_returns_to_manual_value(plugins) -> None:
    """清空公式后回到手填值。"""
    with_formula = _sheet_of(_pack(armorClass=18, acFormula="10 + 2"))
    assert with_formula["armorClass"] == 12

    cleared = _sheet_of(_pack(armorClass=18, acFormula=""))
    assert cleared["armorClass"] == 18
    assert not cleared.get("acFormula")


# -- d/e. 含骰式与语法错的回退 ----------------------------------------------


@pytest.mark.parametrize(
    ("formula", "reason"),
    [
        ("10 + 1d4", "dice"),
        ("@abilities.dex.mod +", "formula"),
        ("no_such_thing + 3", "formula"),
    ],
)
def test_bad_formula_falls_back_without_raising(plugins, formula: str, reason: str) -> None:
    """骰式 / 语法错 / 引用不存在：不生效、回退手填值，且如实记录原因。"""
    from dnd5e_plugin.schema import _ac_formula

    sheet = _sheet_of(_pack(armorClass=17, acFormula=formula))

    assert sheet["armorClass"] == 17
    assert _ac_formula(sheet)["reason"] == reason


# -- f. 幂等 ----------------------------------------------------------------


def test_pack_is_idempotent(plugins) -> None:
    """同一份输入连打三次，结果逐字节一致。"""
    payload = _sheet(acFormula="@abilities.dex.mod + 13")
    outputs = [json.dumps(_plugin().schema.pack(payload), sort_keys=True, ensure_ascii=False) for _ in range(3)]

    assert len(set(outputs)) == 1


def test_self_referential_formula_does_not_compound(plugins) -> None:
    """``@attributes.ac.value + 1`` 不能每打包一次涨 1（求值时不读已写回的 AC）。"""
    first = _sheet_of(_pack(acFormula="@attributes.ac.value + 1"))
    second = _sheet_of(_plugin().schema.pack(first))
    third = _sheet_of(_plugin().schema.pack(second))

    assert first["armorClass"] == second["armorClass"] == third["armorClass"]


# -- g. 与末端加值档叠加 ----------------------------------------------------


def test_formula_stacks_with_bonus_and_cover(plugins) -> None:
    """公式算出的基底之上仍加 ac.bonus 与 ac.cover（16 + 1 + 2 = 19）。"""
    from dnd5e_plugin.effect_changes import effective_sheet

    sheet = _sheet(acFormula="@abilities.dex.mod + 13")
    # 效果条目是「一条 AE + 若干 changes」，不是直接摊平的 change。
    sheet["effect_changes"] = [
        {
            "id": "eff-ac-bonus",
            "name": "护甲同调",
            "transfer": True,
            "disabled": False,
            "changes": [
                {"key": "system.attributes.ac.bonus", "mode": 2, "value": "1"},
                {"key": "system.attributes.ac.cover", "mode": 2, "value": "2"},
            ],
        }
    ]
    packed = _sheet_of(_plugin().schema.pack(sheet))
    view = effective_sheet(packed)

    assert view.armor_class(16, explicit=False, dex_mod=3) == 19


# -- 战斗侧一致性 -----------------------------------------------------------


def test_combat_armor_class_matches_the_formula(plugins) -> None:
    """带装备文档的卡写了公式时，战斗 AC 用公式值而不是再按装备推一遍。"""
    from dnd5e_plugin.combat import armor_class_from_equipment

    sheet = _sheet_of(_pack(acFormula="@abilities.dex.mod + 18"))
    assert armor_class_from_equipment(sheet) == 21  # 3 + 18

    # 公式坏掉时回退到卡面已写回的 armorClass（不是从零重算），且不抛异常。
    broken = dict(sheet)
    broken["acFormula"] = "10 + 1d4"
    broken.pop("armorClass", None)
    assert armor_class_from_equipment(broken) == 13  # 无显式 AC → 10 + 敏捷 3


# -- h. 公式 + 末端加值：回写卡面不二次叠加 ---------------------------------


def _ac_bonus_effect(value: int = 1) -> dict:
    return {
        "id": "eff-ac-bonus",
        "name": "护甲同调",
        "transfer": True,
        "disabled": False,
        "changes": [{"key": "system.attributes.ac.bonus", "mode": 2, "value": f"+{value}"}],
    }


def test_formula_plus_bonus_survives_writeback(plugins) -> None:
    """c. ``acFormula + ac.bonus`` 同链条：pack → 回写派生值到卡面 → pack ×3，AC 恒等。

    公式``@abilities.dex.mod + 13``（敏捷 16 → +3，基底 16）之上再加
    ``ac.bonus +1`` = 17。回写识别（方案 B）用 ``base_ac`` 快照把「派生回写」
    和「手改」区分开，否则第二遍会把 17 当基底算成 18、再 19……
    """
    schema = _plugin().schema
    sheet = _sheet(acFormula="@abilities.dex.mod + 13")
    sheet["effect_changes"] = [_ac_bonus_effect(1)]

    card = schema.pack(sheet)
    assert _sheet_of(card)["armorClass"] == 16  # 基础值（公式结果）
    assert _sheet_of(card)["base_ac"] == 16
    assert card["armorClass"] == 17             # 16 + 1

    history = []
    for _ in range(3):
        history.append((_sheet_of(card)["armorClass"], card["armorClass"]))
        card["sheet"]["armorClass"] = card["armorClass"]  # 回写派生值到卡面
        card = schema.pack(card)
    assert history == [(16, 17), (16, 17), (16, 17)]
