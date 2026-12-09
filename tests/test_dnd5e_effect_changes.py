"""效果引擎（FVTT transfer buff）：按路径改数值 + 接入派生值。

覆盖范围（每一项都是真数行为，不是「跑过就行」）：

- 五种模式逐个：2 加 / 1 乘 / 3 取低 / 4 取高 / 5 覆盖，0（custom）只计数；
- 同一个 key 上多条 change 的结算顺序（乘→加→取低→取高→覆盖最后），
  结果与效果挂载顺序无关；
- 镜像 schema 判定：命中 schema 的路径（含 ``flags.*`` / ``ATL.*`` /
  ``activities[...]``）记进镜像并按三档分级（full / stored / unsupported），
  真正的外来命名空间才进 ``unsupported``；骰式值（``+1d4``）进 ``deferred``
  不猜数；
- 列表型 key（``traits.dr`` / ``traits.ci``）的 add / override；
- ``disabled`` 的效果、``transfer`` 但装备行未 ``equipped`` 的效果都不生效；
- 非 transfer 的角色级效果只有 ``applied: true`` 才生效；
- **回归铁律**：卡上一条效果都没有时，:func:`effective_sheet` 返回空视图，
  ``derive`` / ``pack`` 的输出与旧实现（效果引擎合入前的 schema）逐字节一致
  ——快照写死在 :data:`DERIVE_SNAPSHOT` / :data:`PACK_MIRRORS`；
- 接入点：checks（加值与 d20 模式）、combat（AC 与抗性）、statblock（NPC AC）、
  schema（SHEET_FIELDS 声明 ``effect_changes``、二次打包不重复叠加）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from trpg_server.plugins import runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry
from trpg_server.ruleset.contracts import CheckRequest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"
DND5E_DIR = PLUGIN_ROOT / "dnd5e"
if str(DND5E_DIR) not in sys.path:
    sys.path.insert(0, str(DND5E_DIR))

from dnd5e_plugin import effect_changes as ec  # noqa: E402
from dnd5e_plugin.schema import SHEET_FIELDS, Dnd5eCharacterSchema  # noqa: E402


@pytest.fixture()
def plugins():
    runtime.clear_plugin_runtime()
    reset_builtin_registry()
    registry = PluginRegistry(PLUGIN_ROOT).load()
    yield registry
    runtime.clear_plugin_runtime()
    reset_builtin_registry()


def _effect(
    changes: list[dict],
    *,
    name: str = "测试效果",
    transfer: bool = True,
    disabled: bool = False,
    applied: bool | None = None,
    origin: dict | None = None,
) -> dict:
    entry = {
        "id": f"eff-{name}",
        "name": name,
        "transfer": transfer,
        "disabled": disabled,
        "changes": changes,
    }
    if applied is not None:
        entry["applied"] = applied
    if origin is not None:
        entry["origin"] = origin
    return entry


def _ac_change(mode: int, value) -> dict:
    return {"key": "system.attributes.ac.bonus", "mode": mode, "value": value}


def _sheet(effects: list[dict], equipment: list[dict] | None = None) -> dict:
    sheet: dict = {"effect_changes": effects}
    if equipment is not None:
        sheet["equipment"] = equipment
    return sheet


def _gear(effects: list[dict], *, equipped: bool) -> dict:
    row = {"name": "防护戒指", "quantity": 1, "weight": 0.0, "notes": "首饰", "effects": effects}
    if equipped:
        row["equipped"] = True
    return row


# --- 五种模式 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "value", "expected"),
    [
        (ec.MODE_ADD, "+2", 2),
        # 没有原值时 multiply 按 1 起乘（Foundry 口径，不能乘成 0）
        (ec.MODE_MULTIPLY, 3, 3),
        (ec.MODE_DOWNGRADE, 4, 4),
        (ec.MODE_UPGRADE, 4, 4),
        (ec.MODE_OVERRIDE, 7, 7),
    ],
)
def test_each_mode_applies_on_empty_document(mode, value, expected) -> None:
    view = ec.effective_sheet(_sheet([_effect([_ac_change(mode, value)])]))
    assert not view.empty
    assert view.ac_bonus == expected
    assert view.stats["applied"] == 1
    assert view.stats["unsupported"] == 0


def test_mode_custom_is_counted_but_never_applied() -> None:
    view = ec.effective_sheet(_sheet([_effect([_ac_change(ec.MODE_CUSTOM, 5)])]))
    assert view.empty
    assert view.stats["custom"] == 1
    assert view.stats["applied"] == 0
    assert view.report()["custom"] == ["system.attributes.ac.bonus"]


def test_multiply_downgrade_upgrade_use_existing_value() -> None:
    # 同 key 多条：先乘 2（现 3 → 6），再取低 1（→ 1），最后取高 5（→ 5）。
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [
                        _ac_change(ec.MODE_ADD, 3),
                        _ac_change(ec.MODE_MULTIPLY, 2),
                        _ac_change(ec.MODE_DOWNGRADE, 1),
                        _ac_change(ec.MODE_UPGRADE, 5),
                    ]
                )
            ]
        )
    )
    assert view.ac_bonus == 5


def test_same_key_order_is_mode_fixed_and_source_order_independent() -> None:
    changes = [
        _ac_change(ec.MODE_OVERRIDE, 4),
        _ac_change(ec.MODE_ADD, 1),
        _ac_change(ec.MODE_MULTIPLY, 3),
        _ac_change(ec.MODE_DOWNGRADE, 2),
        _ac_change(ec.MODE_UPGRADE, 5),
    ]
    forward = ec.effective_sheet(_sheet([_effect(list(changes))])).ac_bonus
    backward = ec.effective_sheet(_sheet([_effect(list(reversed(changes)))])).ac_bonus
    # 覆盖永远最后：0 →(乘)3 →(加)4 →(取低)2 →(取高)5 →(覆盖)4。
    assert forward == 4
    assert backward == 4


def test_separate_effects_keep_fixed_order_too() -> None:
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [{"key": "system.bonuses.mwak.attack", "mode": ec.MODE_OVERRIDE, "value": 3}],
                    name="覆盖",
                ),
                _effect(
                    [{"key": "system.bonuses.mwak.attack", "mode": ec.MODE_ADD, "value": 2}],
                    name="加值",
                ),
            ]
        )
    )
    assert view.attack_bonus("mwak") == 3


# --- 未知路径 / 骰式值 ------------------------------------------------------


def test_module_namespaces_are_mirrored_not_thrown_away() -> None:
    """模块/前端命名空间（flags / ATL / activities）也命中镜像：

    ``grants.*`` 与 ``ATL.light.*`` 都有消费方（full），角色级的 activities 仍是
    stored。
    """
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [
                        {"key": "flags.midi-qol.grants.advantage.attack.all", "mode": 2, "value": 1},
                        {"key": "ATL.light.bright", "mode": 5, "value": 30},
                        {"key": "activities[attack].attack.ability", "mode": 5, "value": "wis"},
                        _ac_change(ec.MODE_ADD, 1),
                    ]
                )
            ]
        )
    )
    assert view.ac_bonus == 1
    # 全部在镜像模型里 → 没有一条是 unsupported；grants 已有战斗消费方，ATL.light
    # 有棋子光源消费方（刀 3），两者都是 full；角色级的 activities 仍是 stored。
    assert view.stats["unsupported"] == 0
    assert view.stats["applied"] == 3  # ac.bonus + grants + ATL.light.bright
    assert view.stats["stored"] == 1
    keys = {record["key"] for record in view.stored}
    assert keys == {"activities[attack].attack.ability"}
    assert all(record["reason"] == "no-consumer" for record in view.stored)
    # 值真的进了镜像（「记录」不是空话）。
    assert ec.resolve_path(view.doc, "flags.midi-qol.grants.advantage.attack.all") == 1
    assert ec.resolve_path(view.doc, "ATL.light.bright") == 30
    assert ec.unsupported_hint("flags.midi-qol.x").startswith("模块/系统标志")


def test_truly_alien_namespace_is_unsupported() -> None:
    """镜像 schema 都没有的路径才归 unsupported（外来系统/拼写错误）。"""
    view = ec.effective_sheet(
        _sheet([_effect([{"key": "system.dwarvish.forge.temperature", "mode": 2, "value": 1}])])
    )
    assert view.stats["unsupported"] == 1
    assert view.stats["stored"] == 0
    assert view.report()["unsupported"] == ["system.dwarvish.forge.temperature"]
    assert ec.classify_path("system.dwarvish.forge.temperature")[2] == ec.TIER_UNSUPPORTED


@pytest.mark.parametrize(
    "sheet",
    [
        None,
        {},
        {"effect_changes": "not-a-list"},
        {"effect_changes": [None, 1, "x", {"changes": "x"}]},
        {"equipment": [None, {"effects": [None]}]},
    ],
)
def test_dirty_input_degrades_to_empty_view(sheet) -> None:
    view = ec.effective_sheet(sheet)
    assert view.empty
    assert view.report()["stats"]["applied"] == 0


def test_dice_formula_is_deferred_not_guessed() -> None:
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [{"key": "system.bonuses.mwak.attack", "mode": 2, "value": "1d4"}],
                    name="祝福",
                )
            ]
        )
    )
    # 骰式加值不进派生整数，单独记下来给 UI/日志。
    assert view.empty
    assert view.stats["deferred"] == 1
    assert ec.effect_dice_bonus(view, "bonuses.mwak.attack") == "1d4"


# --- 列表型路径 ------------------------------------------------------------


def test_list_paths_add_dedupe_and_override() -> None:
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [
                        {"key": "system.traits.dr.value", "mode": 2, "value": ["fire", "cold"]},
                        {"key": "system.traits.dr.value", "mode": 2, "value": ["fire", "poison"]},
                        # 逗号串也算列表（FVTT 手填常见形态）
                        {"key": "system.traits.ci.value", "mode": 5, "value": "charmed, frightened"},
                    ],
                    name="护符",
                )
            ]
        )
    )
    assert view.traits("dr") == ["fire", "cold", "poison"]
    assert view.traits("ci") == ["charmed", "frightened"]
    # 合并到卡面既有值：保序、去重、卡面在前。
    assert view.extend_traits(["cold", "acid"], "dr") == ["cold", "acid", "fire", "poison"]
    assert view.extend_traits(None, "dv") == []


def test_list_path_ignores_unsupported_modes() -> None:
    view = ec.effective_sheet(
        _sheet(
            [{"effect_changes": []} and _effect([{"key": "system.traits.dr.value", "mode": 1, "value": 2}])]
        )
    )
    assert view.traits("dr") == []
    # 列表 key 只认 add / override：别的模式如实记进 stored（原因写明模式）。
    assert view.stats["deferred"] == 0
    assert view.stats["stored"] == 1
    assert view.stored[0]["reason"] == "mode-1"


# --- 激活判定 --------------------------------------------------------------


def test_disabled_effect_is_inert() -> None:
    view = ec.effective_sheet(
        _sheet([_effect([_ac_change(ec.MODE_ADD, 1)], disabled=True)])
    )
    assert view.empty
    assert view.stats["documents"] == 1 and view.stats["active"] == 0


def test_equipment_effect_needs_transfer_and_equipped() -> None:
    transfer_unequipped = ec.effective_sheet(
        _sheet([], [_gear([_effect([_ac_change(ec.MODE_ADD, 1)])], equipped=False)])
    )
    non_transfer_equipped = ec.effective_sheet(
        _sheet([], [_gear([_effect([_ac_change(ec.MODE_ADD, 1)], transfer=False)], equipped=True)])
    )
    explicit_off = ec.effective_sheet(
        _sheet(
            [],
            [
                _gear(
                    [
                        _effect(
                            [_ac_change(ec.MODE_ADD, 1)],
                            origin={"item_id": "ring", "source": "equipment", "equipped": False},
                        )
                    ],
                    equipped=True,
                )
            ],
        )
    )
    active = ec.effective_sheet(
        _sheet([], [_gear([_effect([_ac_change(ec.MODE_ADD, 1)])], equipped=True)])
    )
    assert transfer_unequipped.empty
    assert non_transfer_equipped.empty
    assert explicit_off.empty
    assert active.ac_bonus == 1
    assert active.stats["active"] == 1


def test_actor_level_effect_needs_transfer_or_applied() -> None:
    passive = ec.effective_sheet(_sheet([_effect([_ac_change(ec.MODE_ADD, 1)], transfer=True)]))
    manual_without_flag = ec.effective_sheet(
        _sheet([_effect([_ac_change(ec.MODE_ADD, 1)], transfer=False)])
    )
    manual_applied = ec.effective_sheet(
        _sheet([_effect([_ac_change(ec.MODE_ADD, 1)], transfer=False, applied=True, name="法师护甲")])
    )
    assert passive.ac_bonus == 1
    assert manual_without_flag.empty
    assert manual_applied.ac_bonus == 1


# --- 路径白名单 ------------------------------------------------------------


def test_supported_paths_have_consumers_and_unknown_ones_do_not() -> None:
    supported = [
        "system.attributes.ac.bonus",
        # 刀 5：AC 公式与 AC 下限都由 armor_class 真实读取（不再只是记录）。
        "system.attributes.ac.formula",
        "system.attributes.ac.min",
        "system.attributes.init.bonus",
        "system.bonuses.abilities.save",
        "system.bonuses.abilities.check",
        "system.bonuses.abilities.saving_throw",
        "system.bonuses.abilities.ability_check",
        "system.bonuses.mwak.attack",
        "system.bonuses.rwak.damage",
        "system.bonuses.msak.attack",
        "system.bonuses.rsak.attack",
        "system.bonuses.spell.dc",
        "system.abilities.dex.check.roll.mode",
        "system.abilities.con.save.roll.mode",
        "system.bonuses.abilities.save.wis",
        "system.bonuses.abilities.check.str",
        "system.bonuses.skills.stealth.check",
        "system.traits.dr.value",
        "system.traits.ci.value",
        "system.attributes.ac.calc",
        # 掩蔽 AC 加值：``armor_class`` 在 ac.bonus 之后叠加，战斗侧再按
        # ``armorClass`` + ``ac_cover`` 只补差额（见下方的双算测试）。
        "system.attributes.ac.cover",
        # 第二刀补全的消费方：属性值合并 / 熟练 / 分速 / 语言 / 减伤 / HP。
        "system.abilities.str.value",
        "system.attributes.prof",
        "system.attributes.movement.fly",
        "system.traits.languages.value",
        "system.traits.dm.amount",
        "system.attributes.hp.max",
        # midi-qol 子集（优势/暴击阈值）有真实消费方。
        "flags.midi-qol.advantage.attack.all",
        "flags.midi-qol.critical.all",
        # 刀 3：ATL.light.*（棋子光源）也有消费方——effect.detail.light →
        # dnd5e_plugin.map_link → veil-map 棋子光源。
        "ATL.light.bright",
        "ATL.light.dim",
        "ATL.light.color",
    ]
    assert all(ec.classify_path(key)[2] == ec.TIER_FULL for key in supported)
    # 命中镜像但没有数值消费方的路径：照实记成 stored（不是 unsupported，
    # 也不是假装生效）。
    for key in (
        "flags.dnd5e.halflingNimbleness",
        # ATL 的非光源字段（Token 外观）没有消费方：本引擎不渲染 Token。
        "ATL.scale",
        "ATL.light.shadows",
        "system.attributes.movement.hover",
        "system.damage.base.number",
        "system.properties",
        # ``ac.flat`` 仍没有运行时消费方：它是**导入期**的 AC 输入值（armor_calc
        # 决策树第 1 条把它原样写进卡面 ``armorClass``），运行时再接一次会与显式
        # ``armorClass`` 双算。掩蔽 ``ac.cover`` 已升 full（见上面的 supported）。
        "system.attributes.ac.flat",
    ):
        kind, path, tier, _note, _scope = ec.classify_path(key)
        assert kind != "unsupported", key
        assert tier == ec.TIER_STORED, key
        assert path, key
    # 只有镜像 schema 里根本没有的路径才是 unsupported。
    for key in ("system.dwarvish.forge", "system.traits.nonsense", "system.attributes.nonsense.value"):
        assert ec.classify_path(key)[2] == ec.TIER_UNSUPPORTED, key


# --- 回归铁律：无效果时与旧实现逐字节一致 ---------------------------------

FIXTURE_SHEET = {
    "level": 5,
    "class": "游荡者",
    "subclass": "刺客",
    "race": "半身人",
    "background": "罪犯",
    "alignment": "混乱中立",
    "abilities": {"str": 10, "dex": 18, "con": 12, "int": 14, "wis": 11, "cha": 8},
    "proficiencies": {
        "saves": ["dex", "int"],
        "skills": ["stealth", "perception", "acrobatics"],
        "expertise": ["stealth"],
        "armor": ["light"],
        "weapons": ["simple", "martial"],
        "tools": ["thieves-tools"],
        "languages": ["common", "halfling"],
    },
    "hp": {"current": 27, "max": 27, "temp": 3},
    "armorClass": 15,
    "speed": 25,
    "initiative": 4,
    "hitDice": "5d8",
    "equipment": [
        {"name": "短剑", "quantity": 2, "weight": 2.0, "notes": "武器", "equipped": True},
        {"name": "皮甲", "quantity": 1, "weight": 10.0, "notes": "轻甲（11）", "equipped": True},
    ],
    "features": ["偷袭", "灵巧动作"],
    "spellcasting": {"ability": "int", "slots": {"1": {"max": 2, "used": 0}}},
    "notes": "",
    "xp": 6500,
}

#: 效果引擎合入**之前**的 ``derive`` 输出（由 ``git archive HEAD`` 的旧插件
#: 实跑得出，原样抄写）。任何人改派生口径都会让这条断言失败——这是铁律。
DERIVE_SNAPSHOT = {
    "abilities": {"str": 10, "dex": 18, "con": 12, "int": 14, "wis": 11, "cha": 8},
    "alignment": "混乱中立",
    "armorClass": 15,
    "attributeCap": 30,
    "background": "罪犯",
    "class": "游荡者",
    "equipment": [
        {"equipped": True, "name": "短剑", "notes": "武器", "quantity": 2, "weight": 2.0},
        {"equipped": True, "name": "皮甲", "notes": "轻甲（11）", "quantity": 1, "weight": 10.0},
    ],
    "features": ["偷袭", "灵巧动作"],
    "hitDice": "5d8",
    "hp": {"current": 27, "max": 27, "temp": 3},
    "initiative": 4,
    "level": 5,
    "maxHp": 27,
    "notes": "",
    "passivePerception": 13,
    "proficiencies": {
        "armor": ["light"],
        "expertise": ["stealth"],
        "languages": ["common", "halfling"],
        "saves": ["dex", "int"],
        "skills": ["stealth", "perception", "acrobatics"],
        "tools": ["thieves-tools"],
        "weapons": ["simple", "martial"],
    },
    "proficiencyBonus": 3,
    "race": "半身人",
    "speed": 25,
    "spellAttackBonus": 5,
    "spellSaveDC": 13,
    "spellcasting": {"ability": "int", "slots": {"1": {"max": 2, "used": 0}}},
    "subclass": "刺客",
    "xp": 6500,
}

PACK_MIRRORS = {
    "level": 5,
    "class": "游荡者",
    "race": "半身人",
    "maxHp": 27,
    "currentHp": 27,
    "tempHp": 3,
    "armorClass": 15,
    "proficiencyBonus": 3,
    "initiative": 4,
    "passivePerception": 13,
    "spellSaveDC": 13,
    "spellAttackBonus": 5,
}


def test_effective_sheet_is_empty_without_any_effect() -> None:
    view = ec.effective_sheet(dict(FIXTURE_SHEET))
    assert view.empty
    assert view.report()["stats"] == {
        "documents": 0,
        "active": 0,
        "changes": 0,
        "applied": 0,
        "stored": 0,
        "unsupported": 0,
        "deferred": 0,
        "custom": 0,
    }


def test_derive_matches_legacy_snapshot_without_effects() -> None:
    import copy

    sheet = copy.deepcopy(FIXTURE_SHEET)
    assert Dnd5eCharacterSchema().derive(sheet) == DERIVE_SNAPSHOT
    # 一次空列表也不许改变任何数（导入器给没有效果的卡写 [] 是常态）；
    # derive 会把输入原样带出，所以只比派生值本身。
    sheet["effect_changes"] = []
    with_empty_list = Dnd5eCharacterSchema().derive(sheet)
    assert with_empty_list["effect_changes"] == []
    assert {
        key: value for key, value in with_empty_list.items() if key != "effect_changes"
    } == DERIVE_SNAPSHOT


def test_pack_mirrors_match_legacy_snapshot_without_effects() -> None:
    import copy

    card = Dnd5eCharacterSchema().pack(
        {"id": "rouge-5", "name": "皮普", "sheet": copy.deepcopy(FIXTURE_SHEET)}
    )
    assert {key: card[key] for key in PACK_MIRRORS} == PACK_MIRRORS
    assert card["sheet"]["armorClass"] == 15


#: 「卡面有效果、但**没有**声明 ``ac.cover``」时的全量输出指纹。做法：把
#: :data:`COVER_FREE_CARD` 走一遍 ``pack`` / 二次 ``pack`` / ``derive``，再拿
#: NPC 模块走 ``combatant_from_module``，四份结果按 ``sort_keys`` 序列化后取
#: sha256。**这份基线由合入 ``ac.cover`` 之前的插件（``git show HEAD`` 的三个
#: 文件）跑出**，用来证明「没声明该字段的角色输出一个字都不变」。
#:
#: 注：改名 ``pип`` → ``皮普``（修西里尔字母笔误）后按 HEAD 插件重算过，值随之
#: 变化（UTF-8 从 3 字节变 6 字节）；同一份 HEAD 代码用旧名字跑得到 6774 字节，
#: 与改名前的当前实现逐字节一致，即新消费方没有改动任何输出。
#:
#: 注 2（``base_ac`` 快照）：这张卡带一条 ``ac.bonus +1``，所以「有效 AC 16 ≠
#: 基础 AC 15」，``pack`` / 二次 ``pack`` / ``derive`` 会按新规则各记一份
#: ``base_ac: 15``。指纹因此在原值（6776 / ``f4b8…``）上多了 45 字节
#: （= 3 × ``"base_ac": 15, ``）。逐键对账过：相对上一版只多了
#: ``/card/sheet/base_ac``、``/pack_again/sheet/base_ac``、``/derive/base_ac``
#: 这三个键，其它一个字没动——包括那个带 ``ac.bonus`` 的 NPC（它走 statblock
#: 的 AC 路径，不记卡面快照）。没有效果的卡不受影响：用另一份「改动前后同一个
#: 指纹」的基线单独守着（``test_imported_card_without_effects_is_byte_identical``）。
#: 谁改了派生/打包口径都会让它失败；只有真的变了才重算。
# 后续 _monster_attacks 增加 reach_ft/range/properties/versatile_dice 等字段后重算基线。
COVER_FREE_DIGEST = "e24f561eb642203e51bf20e783d5497c164de75a3dc83fab43c35e7669ab2cc2"
COVER_FREE_BYTES = 7179

COVER_FREE_CARD = {
    "level": 5,
    "class": "游荡者",
    "subclass": "刺客",
    "race": "半身人",
    "background": "罪犯",
    "alignment": "混乱中立",
    "abilities": {"str": 10, "dex": 18, "con": 12, "int": 14, "wis": 11, "cha": 8},
    "proficiencies": {
        "saves": ["dex", "int"],
        "skills": ["stealth", "perception", "acrobatics"],
        "expertise": ["stealth"],
        "armor": ["light"],
        "weapons": ["simple", "martial"],
        "tools": ["thieves-tools"],
        "languages": ["common", "halfling"],
    },
    "hp": {"current": 27, "max": 27, "temp": 3},
    "armorClass": 15,
    "speed": 25,
    "initiative": 4,
    "hitDice": "5d8",
    "equipment": [
        {"name": "短剑", "quantity": 2, "weight": 2.0, "notes": "武器", "equipped": True},
        {"name": "皮甲", "quantity": 1, "weight": 10.0, "notes": "轻甲", "equipped": True},
    ],
    "features": ["偷袭", "灵巧动作"],
    "spellcasting": {"ability": "int", "slots": {"1": {"max": 2, "used": 0}}},
    "notes": "",
    "xp": 6500,
    # 有效果（一条 full 的 ac.bonus + 一条 stored 的模块 flag），但**没有**
    # ``system.attributes.ac.cover``：新增的掩蔽消费方不许在它身上留任何痕迹。
    "effect_changes": [
        _effect([_ac_change(ec.MODE_ADD, 1)], name="battle-style-defense"),
        _effect(
            [{"key": "flags.midi-qol.someFlag", "mode": ec.MODE_OVERRIDE, "value": True}],
            name="module-leftover",
        ),
    ],
}

COVER_FREE_NPC = {
    "id": "npc_cover_baseline",
    "title": "npc-cover-baseline",
    "module_type": "npc",
    "card_type": "npc",
    "statblock": {
        "abilities": {"str": 16, "dex": 10, "con": 14, "int": 8, "wis": 10, "cha": 8},
        "armorClass": 14,
        "maxHp": 30,
        "attacks": [
            {
                "name": "slam",
                "kind": "melee",
                "attack_bonus": 5,
                "damage_dice": "1d8+3",
                "damage_type": "bludgeoning",
            }
        ],
        "effect_changes": [_effect([_ac_change(ec.MODE_ADD, 2)], name="stone-talisman")],
    },
}


def _cover_free_blob() -> str:
    """上面那张卡 / 那个 NPC 的四份输出（pack、二次 pack、derive、statblock）。"""
    import copy
    import json

    from dnd5e_plugin.statblock import combatant_from_module

    schema = Dnd5eCharacterSchema()
    card = schema.pack({"id": "cover-free", "name": "皮普", "sheet": copy.deepcopy(COVER_FREE_CARD)})
    return json.dumps(
        {
            "card": card,
            "pack_again": schema.pack(copy.deepcopy(card)),
            "derive": schema.derive(copy.deepcopy(COVER_FREE_CARD)),
            "spec": combatant_from_module(copy.deepcopy(COVER_FREE_NPC)),
            "plain_spec": combatant_from_module(
                {"id": "npc_plain", "module_type": "npc", "card_type": "npc", "monster_id": "bugbear"}
            ),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def test_card_without_ac_cover_stays_byte_identical(plugins) -> None:
    """没声明 ``ac.cover`` 的角色 / NPC：输出与合入这条消费方之前逐字节一致。

    需要 ``plugins`` fixture：``plain_spec`` 那条走数据包查表（``bugbear``），
    没有加载内容包时 ``combatant_from_module`` 会按设计抛 ``ValueError``。
    """
    import hashlib

    blob = _cover_free_blob()
    assert len(blob.encode("utf-8")) == COVER_FREE_BYTES
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == COVER_FREE_DIGEST
    # 具体一点的护栏：新字段不许漏进这类输出里。
    assert "ac_cover" not in blob


def test_declaring_ac_cover_does_move_the_output() -> None:
    """反向验证：同一张卡加上 ``ac.cover`` 后输出确实变了（指纹不是空转）。"""
    import copy
    import hashlib

    with_cover = copy.deepcopy(COVER_FREE_CARD)
    with_cover["effect_changes"] = [
        *with_cover["effect_changes"],
        _effect([_ac_cover_change(2)], name="半掩蔽"),
    ]
    blob = Dnd5eCharacterSchema().pack(
        {"id": "cover-free", "name": "皮普", "sheet": with_cover}
    )
    import json

    text = json.dumps(blob, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() != COVER_FREE_DIGEST
    assert blob["armorClass"] == 18  # 15 + 1（防御风格）+ 2（掩蔽）


# --- schema 接入 -----------------------------------------------------------


def test_sheet_fields_declare_effect_changes(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    assert "effect_changes" in SHEET_FIELDS
    assert "effect_changes" in plugin.schema.sheet_fields
    descriptor = plugin.site_agent.descriptor() if hasattr(plugin, "site_agent") else None
    if isinstance(descriptor, dict):
        assert "effect_changes" in descriptor["sheet_fields"]


def test_pack_applies_effect_and_never_double_counts(plugins) -> None:
    import copy

    ring = _effect([_ac_change(ec.MODE_ADD, 1)], name="防护戒指", origin={"source": "equipment"})
    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["equipment"] = [*sheet["equipment"], _gear([ring], equipped=True)]
    card = Dnd5eCharacterSchema().pack({"id": "rouge-5", "name": "皮普", "sheet": sheet})
    # 镜像只存基础值，效果加值只进顶层派生镜像……
    assert card["sheet"]["armorClass"] == 15
    assert card["armorClass"] == 16
    # ……所以再打包一次也不会把 +1 当基础值叠第二遍。
    again = Dnd5eCharacterSchema().pack(card)
    assert again["sheet"]["armorClass"] == 15
    assert again["armorClass"] == 16


def test_effect_bonus_reaches_derived_initiative_and_spell_dc(plugins) -> None:
    import copy

    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [
        _effect([{"key": "system.attributes.init.bonus", "mode": ec.MODE_ADD, "value": 5}], name="警觉"),
        _effect([{"key": "system.bonuses.spell.dc", "mode": ec.MODE_ADD, "value": 1}], name="法器"),
    ]
    derived = Dnd5eCharacterSchema().derive(sheet)
    assert derived["initiative"] == 9  # 敏捷 +4 + 5
    assert derived["spellSaveDC"] == 14  # 13 + 1
    assert derived["spellAttackBonus"] == 5  # DC 加值不碰攻击加值


def test_effect_bonus_reaches_passive_perception(plugins) -> None:
    import copy

    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [
        _effect(
            [{"key": "system.bonuses.skills.perception.check", "mode": ec.MODE_ADD, "value": 2}],
            name="鹰眼",
        )
    ]
    assert Dnd5eCharacterSchema().derive(sheet)["passivePerception"] == 15


# --- checks 接入 -----------------------------------------------------------


def _card_with(plugin, effects: list[dict], *, abilities: dict | None = None) -> dict:
    return plugin.schema.pack(
        {
            "id": "eff-check",
            "name": "皮普",
            "sheet": {
                "level": 5,
                "class": "战士",
                "abilities": abilities
                or {"str": 14, "dex": 12, "con": 12, "int": 10, "wis": 10, "cha": 10},
                "hp": {"current": 30, "max": 30},
                "effect_changes": effects,
            },
        }
    )


def test_check_adds_effect_bonus_and_reports_it(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(
        plugin,
        [_effect([{"key": "system.bonuses.abilities.check", "mode": ec.MODE_ADD, "value": 2}])],
    )
    outcome = plugin.checks.roll_outcome(
        card,
        CheckRequest(kind="check", name="力量检定", target=15),
        rng=lambda sides: 10,
    )
    # 力量 14 → +2，效果再 +2 → 10 + 4 = 14
    assert outcome.total == 14
    assert outcome.detail["effect_modifier"] == 2


def test_check_without_effects_keeps_legacy_detail(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(plugin, [])
    outcome = plugin.checks.roll_outcome(
        card,
        CheckRequest(kind="check", name="力量检定", target=15),
        rng=lambda sides: 10,
    )
    assert outcome.total == 12
    assert "effect_modifier" not in outcome.detail


def test_check_roll_mode_grants_advantage_and_disadvantage(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    advantage_card = _card_with(
        plugin,
        [_effect([{"key": "system.abilities.str.check.roll.mode", "mode": ec.MODE_OVERRIDE, "value": 1}])],
    )
    disadvantage_card = _card_with(
        plugin,
        [_effect([{"key": "system.abilities.str.check.roll.mode", "mode": ec.MODE_OVERRIDE, "value": -1}])],
    )
    rolls = iter([20, 1])
    advantage = plugin.checks.roll_outcome(
        advantage_card,
        CheckRequest(kind="check", name="力量检定", target=15),
        rng=lambda sides: next(rolls),
    )
    assert len(advantage.dice) == 2 and advantage.detail["kept"] == 20
    rolls = iter([20, 1])
    disadvantage = plugin.checks.roll_outcome(
        disadvantage_card,
        CheckRequest(kind="check", name="力量检定", target=15),
        rng=lambda sides: next(rolls),
    )
    assert len(disadvantage.dice) == 2 and disadvantage.detail["kept"] == 1


def test_save_uses_effect_save_bonus(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(
        plugin,
        [_effect([{"key": "system.bonuses.abilities.save", "mode": ec.MODE_ADD, "value": 1}])],
    )
    outcome = plugin.checks.roll_outcome(
        card,
        CheckRequest(kind="save", name="敏捷豁免", target=15),
        rng=lambda sides: 10,
    )
    # 敏捷 12 → +1，效果 +1 → 12
    assert outcome.total == 12
    assert outcome.detail["effect_modifier"] == 1


# --- combat 接入 -----------------------------------------------------------


def test_combatant_gets_effect_ac_and_resistances(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    ring = _effect([_ac_change(ec.MODE_ADD, 1)], name="防护戒指", origin={"source": "equipment"})
    cloak = _effect(
        [{"key": "system.traits.dr.value", "mode": ec.MODE_ADD, "value": ["fire"]}],
        name="耐火斗篷",
        origin={"source": "equipment"},
    )
    card = _card_with(plugin, [])
    card["sheet"]["armorClass"] = 15
    card["sheet"]["equipment"] = [
        _gear([ring], equipped=True),
        {"name": "耐火斗篷", "quantity": 1, "weight": 1.0, "notes": "披风", "equipped": True, "effects": [cloak]},
    ]
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    assert combatant["armorClass"] == 16
    assert "fire" in combatant["damage_resistances"]


def test_combatant_ac_untouched_without_effects(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(plugin, [])
    card["sheet"]["armorClass"] = 15
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    assert combatant["armorClass"] == 15


# --- 掩蔽不双算（战斗侧：armorClass 已含 ac.cover） -------------------------


def _cover_guard_module() -> dict:
    """NPC 模块：``armorClass`` 14 + 一条 ``ac.cover`` 2 的效果。"""
    return {
        "id": "npc_cover_guard",
        "title": "NPC：掩体守卫",
        "module_type": "npc",
        "card_type": "npc",
        "statblock": {
            "abilities": {"str": 16, "dex": 10, "con": 14, "int": 8, "wis": 10, "cha": 8},
            "armorClass": 14,
            "maxHp": 30,
            "attacks": [
                {
                    "name": "石拳",
                    "kind": "melee",
                    "attack_bonus": 5,
                    "damage_dice": "1d8+3",
                    "damage_type": "bludgeoning",
                }
            ],
            "effect_changes": [_effect([_ac_cover_change(2)], name="半掩壁垒")],
        },
    }


def _striker(plugin) -> dict:
    """一个只为掷攻击而存在的攻击者（效果与掩蔽都在目标一侧）。"""
    card = _card_with(plugin, [])
    card["sheet"]["equipment"] = [
        {"name": "长剑", "quantity": 1, "weight": 3.0, "notes": "武器", "equipped": True}
    ]
    combatant = {"is_player": True, "name": "Aria"}
    plugin.combat.prepare_combatant(combatant, card=card)
    return combatant


def test_action_cover_is_not_double_counted_over_the_effect(plugins) -> None:
    """action ``cover=half`` + 效果 ``ac.cover=2``：target_ac 只 +2 一次。

    ``_prepare_player`` 已经把 ``ac.cover`` 并进 ``armorClass`` 并记下
    ``ac_cover``：攻击结算只补 ``max(0, action_cover - ac_cover)`` 的差额。
    """
    plugin = builtin_registry().resolve("dnd5e")
    gear = _gear([_effect([_ac_cover_change(2)], name="半掩壁垒")], equipped=True)
    card = _card_with(plugin, [])
    card["sheet"]["armorClass"] = 15
    card["sheet"]["equipment"] = [gear]
    target = {"is_player": True, "name": "木桩"}
    plugin.combat.prepare_combatant(target, card=card)
    # 卡面 15 + 效果掩蔽 2 = 17，且掩蔽值被记在战斗者上。
    assert target["armorClass"] == 17
    assert target["ac_cover"] == 2

    attacker = _striker(plugin)
    half = plugin.combat.resolve_attack_action(
        attacker, target, {"weapon": "长剑", "attack_roll": 10, "cover": "half"}
    )
    # 只 +2 一次（17），不是 17 + 2 = 19。
    assert half["target_ac"] == 17
    # 不带 action cover：掩蔽来自效果，仍按 17 结算。
    plain = plugin.combat.resolve_attack_action(
        attacker, target, {"weapon": "长剑", "attack_roll": 10}
    )
    assert plain["target_ac"] == 17
    # 四分之三掩蔽取高不叠加：max(5, 2) 的差额是 +3 → 20，不是 17 + 5 = 22。
    tq = plugin.combat.resolve_attack_action(
        attacker, target, {"weapon": "长剑", "attack_roll": 10, "cover": "three_quarters"}
    )
    assert tq["target_ac"] == 20
    # 房规关掉掩体：连效果并进 AC 的那份也摘掉（回到 15）。
    off = plugin.combat.resolve_attack_action(
        attacker,
        target,
        {"weapon": "长剑", "attack_roll": 10, "cover": "half"},
        settings=_no_cover_settings(),
    )
    assert off["target_ac"] == 15


def test_npc_cover_is_not_double_counted_over_the_effect(plugins) -> None:
    """NPC 路径同口径：``statblock`` 透出 ``ac_cover``，攻击不重复叠加。"""
    from dnd5e_plugin.statblock import combatant_from_module

    plugin = builtin_registry().resolve("dnd5e")
    module = _cover_guard_module()
    spec = combatant_from_module(module)
    assert spec["armorClass"] == 16  # 14 + 掩蔽 2
    assert spec["ac_cover"] == 2
    # 没有掩蔽效果的 NPC 不带这个键（输出与旧实现一致）。
    plain = combatant_from_module(
        {"id": "npc_bugbear_plain", "module_type": "npc", "card_type": "npc", "monster_id": "bugbear"}
    )
    assert "ac_cover" not in plain

    target = {"name": "掩体守卫"}
    plugin.combat.prepare_combatant_from_module(target, module)
    assert target["armorClass"] == 16 and target["ac_cover"] == 2

    attacker = _striker(plugin)
    half = plugin.combat.resolve_attack_action(
        attacker, target, {"weapon": "长剑", "attack_roll": 10, "cover": "half"}
    )
    assert half["target_ac"] == 16  # 只 +2 一次
    tq = plugin.combat.resolve_attack_action(
        attacker, target, {"weapon": "长剑", "attack_roll": 10, "cover": "three_quarters"}
    )
    assert tq["target_ac"] == 19  # 16 + (5 - 2)
    off = plugin.combat.resolve_attack_action(
        attacker,
        target,
        {"weapon": "长剑", "attack_roll": 10, "cover": "half"},
        settings=_no_cover_settings(),
    )
    assert off["target_ac"] == 14  # 掩蔽被摘掉，回到基底


class _StubSettings:
    """最小的房规载体：combat 只用 ``settings.house_rules``。"""

    def __init__(self, house_rules: dict) -> None:
        self.house_rules = dict(house_rules)


def _no_cover_settings() -> _StubSettings:
    return _StubSettings({"dnd5e_cover_rule": "none"})


# --- statblock 接入 --------------------------------------------------------


def test_statblock_npc_applies_effect_ac(plugins) -> None:
    from dnd5e_plugin.statblock import combatant_from_module

    module = {
        "id": "npc_stone_guard",
        "title": "NPC：石肤守卫",
        "module_type": "npc",
        "card_type": "npc",
        "statblock": {
            "abilities": {"str": 16, "dex": 10, "con": 14, "int": 8, "wis": 10, "cha": 8},
            "armorClass": 14,
            "maxHp": 30,
            "attacks": [
                {
                    "name": "石拳",
                    "kind": "melee",
                    "attack_bonus": 5,
                    "damage_dice": "1d8+3",
                    "damage_type": "bludgeoning",
                }
            ],
            "effect_changes": [
                _effect([_ac_change(ec.MODE_ADD, 2)], name="石肤护符"),
                _effect(
                    [{"key": "system.traits.di.value", "mode": ec.MODE_ADD, "value": ["poison"]}],
                    name="石肤护符",
                ),
            ],
        },
    }
    spec = combatant_from_module(module)
    assert spec["armorClass"] == 16
    assert "poison" in spec["damage_immunities"]


def test_statblock_without_effects_keeps_pack_values(plugins) -> None:
    from dnd5e_plugin.statblock import combatant_from_module

    module = {
        "id": "npc_bugbear_plain",
        "title": "NPC：熊地精",
        "module_type": "npc",
        "card_type": "npc",
        "monster_id": "bugbear",
    }
    spec = combatant_from_module(module)
    assert spec["armorClass"] == 16
    assert spec["attacks"]


# --- AC 公式（system.attributes.ac.formula） -------------------------------
#
# FVTT 的 ``attributes.ac`` 是「算法选择 + 公式」，不是数值。导入的公式
# （``@abilities.dex.mod + 13``）现在真的求值；但只结算**确定性**公式——
# 含骰式的一律不掷（掷了每次打包都会变出不同 AC，幂等就没了）。
#
# 优先级（写死在 ``EffectiveSheet.armor_class``）：
#   1. 卡面显式 ``armorClass`` → 按 base 走（导入卡算好的 AC 最权威）；
#   2. ``ac.formula``（``ac.calc`` ∈ custom/formula/空）→ 求值；
#   3. ``ac.calc`` 的无甲算法（mage/natural）；
# 求出结果后加 ``ac.bonus``，再夹 ``ac.min`` 下限。


def _ac_formula_change(key: str, value) -> dict:
    return {"key": f"system.attributes.ac.{key}", "mode": ec.MODE_OVERRIDE, "value": value}


def _ac_formula_sheet(
    formula,
    *,
    calc: str = "custom",
    min_ac: int | None = None,
    armor_class: int | None = None,
    bonus: int = 0,
) -> dict:
    """只有一条 AC 公式效果的卡面（敏捷 16 → +3；不给 ``armorClass``）。"""
    changes = [_ac_formula_change("calc", calc)]
    if formula is not None:
        changes.append(_ac_formula_change("formula", formula))
    if min_ac is not None:
        changes.append(_ac_formula_change("min", min_ac))
    if bonus:
        changes.append({"key": "system.attributes.ac.bonus", "mode": ec.MODE_ADD, "value": bonus})
    sheet: dict = {
        "level": 5,
        "abilities": {"str": 10, "dex": 16, "con": 12, "int": 10, "wis": 10, "cha": 10},
        "hp": {"current": 30, "max": 30},
        "speed": 30,
        "effect_changes": [_effect(changes, name="AC 公式")],
    }
    if armor_class is not None:
        sheet["armorClass"] = armor_class
    return sheet


def test_ac_formula_is_evaluated_for_custom_calc(plugins) -> None:
    """``calc=custom`` + ``@abilities.dex.mod + 13`` → AC 精确等于 3 + 13。"""
    sheet = _ac_formula_sheet("@abilities.dex.mod + 13")
    view = ec.effective_sheet(sheet)
    assert not view.empty
    assert view.ac_calc == "custom"
    # 基础值给 13（10 + 敏捷 3）：公式求值后才应该是 16，不能被 base 顶掉。
    assert view.armor_class(13, explicit=False, dex_mod=3) == 16
    assert view.ac_formula == {"formula": "@abilities.dex.mod + 13", "value": 16, "reason": ""}
    # 派生面（derive 直接吃卡面，不先写回基础 AC）同样是 16。
    assert Dnd5eCharacterSchema().derive(sheet)["armorClass"] == 16


def test_ac_formula_accepts_a_plain_number(plugins) -> None:
    """样本里的写法：树肤术把 ``ac.formula`` 写成 ``"16"``（纯数字也算确定性）。"""
    sheet = _ac_formula_sheet("16")
    view = ec.effective_sheet(sheet)
    assert view.armor_class(12, explicit=False, dex_mod=3) == 16
    assert view.ac_formula == {"formula": "16", "value": 16, "reason": ""}


def test_ac_formula_with_dice_is_never_rolled_and_stays_idempotent(plugins) -> None:
    """含骰式的公式不在派生阶段掷：回退基础值，且两次结果相同（幂等）。"""
    sheet = _ac_formula_sheet("10 + 1d4")
    view = ec.effective_sheet(sheet)
    assert view.armor_class(12, explicit=False, dex_mod=3) == 12
    # 如实记成「骰式，暂不结算」，而不是假装算出一个数。
    assert view.ac_formula == {"formula": "10 + 1d4", "value": None, "reason": "dice"}

    schema = Dnd5eCharacterSchema()
    first = schema.derive(sheet)["armorClass"]
    second = schema.derive(sheet)["armorClass"]
    assert (first, second) == (13, 13)  # 10 + 敏捷 3：base 原样，不掷骰
    card = schema.pack({"id": "ac-dice", "name": "皮普", "sheet": dict(sheet)})
    again = schema.pack(card)
    assert card["armorClass"] == again["armorClass"] == 13


@pytest.mark.parametrize(
    "formula",
    [
        "@abilities.nope.mod + 13",  # 引用不存在的路径
        "13 +* 2",  # 语法错
        "floor(",  # 函数没闭合
        "见备注",  # 根本不是公式（描述文字）
    ],
)
def test_ac_formula_failure_falls_back_to_base_without_raising(plugins, formula) -> None:
    sheet = _ac_formula_sheet(formula)
    view = ec.effective_sheet(sheet)
    assert view.armor_class(14, explicit=False, dex_mod=3) == 14
    assert view.ac_formula["formula"] == formula
    assert view.ac_formula["value"] is None and view.ac_formula["reason"] == "formula"
    # 派生面不抛、按基础值走（10 + 敏捷 3）。
    assert Dnd5eCharacterSchema().derive(sheet)["armorClass"] == 13


def test_explicit_card_armor_class_wins_over_formula(plugins) -> None:
    """卡面有显式 ``armorClass`` 时公式不参与（导入卡算好的 AC 优先）。"""
    sheet = _ac_formula_sheet("@abilities.dex.mod + 13", armor_class=18)
    view = ec.effective_sheet(sheet)
    assert view.armor_class(18, explicit=True, dex_mod=3) == 18
    assert view.ac_formula == {
        "formula": "@abilities.dex.mod + 13",
        "value": None,
        "reason": "explicit",
    }
    assert Dnd5eCharacterSchema().derive(sheet)["armorClass"] == 18


def test_ac_formula_ignores_calc_algorithms_other_than_custom(plugins) -> None:
    """``calc=mage`` 时公式不参与，无甲算法照旧（13 + 敏捷）。"""
    sheet = _ac_formula_sheet("@abilities.dex.mod + 13", calc="mage")
    view = ec.effective_sheet(sheet)
    assert view.armor_class(10, explicit=False, dex_mod=3) == 16  # 13 + 3
    assert view.ac_formula["reason"] == "calc"
    assert view.ac_formula["value"] is None


def test_ac_min_clamps_the_formula_result(plugins) -> None:
    """``ac.min`` 是下限：公式算得更低时抬到下限，更高时不压。"""
    low = _ac_formula_sheet("8", min_ac=16)
    view = ec.effective_sheet(low)
    assert view.ac_min == 16
    assert view.armor_class(10, explicit=False, dex_mod=3) == 16
    assert Dnd5eCharacterSchema().derive(low)["armorClass"] == 16

    high = _ac_formula_sheet("@abilities.dex.mod + 13", min_ac=12)
    assert ec.effective_sheet(high).armor_class(10, explicit=False, dex_mod=3) == 16


def test_ac_bonus_is_added_on_top_of_the_formula(plugins) -> None:
    """公式求出结果后仍加 ``ac.bonus``，且夹下限在加值之后。"""
    sheet = _ac_formula_sheet("@abilities.dex.mod + 13", bonus=2)
    view = ec.effective_sheet(sheet)
    assert view.armor_class(10, explicit=False, dex_mod=3) == 18  # 3 + 13 + 2
    clamped = _ac_formula_sheet("8", min_ac=16, bonus=2)
    assert ec.effective_sheet(clamped).armor_class(10, explicit=False, dex_mod=3) == 16


# --- 掩蔽 AC 加值（system.attributes.ac.cover） -----------------------------
#
# FVTT 里 ``attributes.ac.cover`` 是 NumberField（``initial: 0``），装的是
# **掩蔽带来的 AC 加值**（半掩 +2 / 四分之三 +5），不是档位记号。最终 AC 的
# 收尾一行是 ``Math.max(ac.min, ac.base + ac.shield + ac.bonus + ac.cover)``：
# 它和 ``ac.bonus`` 同处「算完还加多少」那一档，不参与「AC 的基底从哪算」的
# 优先级竞争——所以显式 ``armorClass`` 只压基底重算，不压这条加值。


def _ac_cover_change(value, mode: int = ec.MODE_OVERRIDE) -> dict:
    return {"key": "system.attributes.ac.cover", "mode": mode, "value": value}


def _ac_cover_sheet(
    cover: int,
    *,
    mode: int = ec.MODE_OVERRIDE,
    formula=None,
    armor_class: int | None = None,
) -> dict:
    """带一条掩蔽加值的卡面（敏捷 16 → +3）；可选再挂政策略里的公式/显式 AC。"""
    changes = [_ac_cover_change(cover, mode)]
    if formula is not None:
        changes.append(_ac_formula_change("calc", "custom"))
        changes.append(_ac_formula_change("formula", formula))
    sheet: dict = {
        "level": 5,
        "abilities": {"str": 10, "dex": 16, "con": 12, "int": 10, "wis": 10, "cha": 10},
        "hp": {"current": 30, "max": 30},
        "speed": 30,
        "effect_changes": [_effect(changes, name="掩蔽")],
    }
    if armor_class is not None:
        sheet["armorClass"] = armor_class
    return sheet


def test_ac_cover_is_added_on_top_of_the_base_ac(plugins) -> None:
    """半掩 +2 加在基础 AC 之后（``base + ac.cover``），不参与基底竞争。"""
    view = ec.effective_sheet(_ac_cover_sheet(2))
    assert not view.empty
    assert view.ac_cover == 2
    assert view.armor_class(13, explicit=False, dex_mod=3) == 15  # 13 + 2
    # ``ac.bonus`` 与 ``ac.cover`` 同为最后加值档：一起叠。
    sheet = _ac_cover_sheet(2)
    sheet["effect_changes"].append(
        _effect([_ac_change(ec.MODE_ADD, 1)], name="防御风格")
    )
    both = ec.effective_sheet(sheet)
    assert (both.ac_bonus, both.ac_cover) == (1, 2)
    assert both.armor_class(13, explicit=False, dex_mod=3) == 16  # 13 + 1 + 2


def test_ac_cover_survives_an_explicit_armor_class(plugins) -> None:
    """显式 ``armorClass`` 只压「基底重算」：掩蔽加值照加。

    导入卡把护甲/公式结果烘进了 ``sheet.armorClass``，而掩蔽来自 token 状态
    （不在卡面数据里），所以显式 AC 18 + 四分之三掩蔽 5 → 23。
    """
    sheet = _ac_cover_sheet(5, armor_class=18)
    view = ec.effective_sheet(sheet)
    assert view.armor_class(18, explicit=True, dex_mod=3) == 23  # 18 + 5
    # 派生面（derive 吃卡面）同口径：显式 18 是基底，掩蔽再 +5。
    assert Dnd5eCharacterSchema().derive(sheet)["armorClass"] == 23


def test_ac_cover_is_stacked_after_the_formula(plugins) -> None:
    """公式先出基底（16），掩蔽再加：``formula + 4/3 cover``，不互相顶掉。"""
    sheet = _ac_cover_sheet(5, formula="@abilities.dex.mod + 13")
    view = ec.effective_sheet(sheet)
    # ``ac_formula`` 是 ``armor_class`` 的**副产品**（「上一次结算结论」，
    # 空 dict = 还没算过），所以先结算再读诊断。
    assert view.armor_class(10, explicit=False, dex_mod=3) == 21  # 16 + 5
    assert view.ac_formula == {"formula": "@abilities.dex.mod + 13", "value": 16, "reason": ""}
    # 公式与显式 AC 同时存在时：显式当基底、掩蔽照加（公式被 explicit 压掉）。
    both = _ac_cover_sheet(5, formula="@abilities.dex.mod + 13", armor_class=18)
    both_view = ec.effective_sheet(both)
    assert both_view.armor_class(18, explicit=True, dex_mod=3) == 23
    assert both_view.ac_formula["reason"] == "explicit"


def test_ac_cover_pack_is_idempotent(plugins) -> None:
    """同一张卡连打两次包：``ac.cover`` 不叠第二遍，输出逐字节一致。"""
    import copy
    import json

    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [_effect([_ac_cover_change(2)], name="半掩蔽")]
    schema = Dnd5eCharacterSchema()
    first = schema.pack({"id": "cover-idem", "name": "皮普", "sheet": sheet})
    second = schema.pack(copy.deepcopy(first))
    third = schema.pack(copy.deepcopy(second))
    dump = lambda card: json.dumps(card, ensure_ascii=False, sort_keys=True)  # noqa: E731
    assert dump(first) == dump(second) == dump(third)
    # 卡面只存基础值 15；掩蔽只进顶层派生镜像（15 + 2）。
    assert first["sheet"]["armorClass"] == second["sheet"]["armorClass"] == 15
    assert first["armorClass"] == second["armorClass"] == third["armorClass"] == 17
    # 四分之三掩蔽同理：+5 只算一次。
    sheet["effect_changes"] = [_effect([_ac_cover_change(5)], name="四分之三掩蔽")]
    cover5 = schema.pack({"id": "cover-idem", "name": "皮普", "sheet": sheet})
    assert schema.pack(copy.deepcopy(cover5))["armorClass"] == 20  # 15 + 5


def test_formula_number_keeps_the_deferred_contract() -> None:
    """刀 5 只给 AC 加了消费者：``formula_number`` 的「含骰式一律 deferred」不变。"""
    roll_data = ec.effective_sheet(_ac_formula_sheet("@abilities.dex.mod + 13")).roll_data
    assert ec.formula_number("@abilities.dex.mod + 13", roll_data) == (16, "")
    assert ec.formula_number("10 + 1d4", roll_data) == (None, "formula")
    assert ec.formula_number("见备注", roll_data) == (None, "formula")
    assert ec.deterministic_formula_number("10 + 1d4", roll_data) == (None, "dice")


# --- 镜像 schema：路径 → 镜像值 --------------------------------------------
#
# 「完整镜像 + 通用路径求值」的账本：每条路径写进镜像的哪一格、什么类型、
# 落在哪一档。表里没有的路径族（真正的外来命名空间）才归 unsupported。

MIRROR_PATH_TABLE = [
    # (key, mode, value, 镜像路径, 期望镜像值, 分级)
    ("system.attributes.ac.bonus", ec.MODE_ADD, "+1", "system.attributes.ac.bonus", 1, ec.TIER_FULL),
    ("system.attributes.init.bonus", ec.MODE_ADD, 2, "system.attributes.init.bonus", 2, ec.TIER_FULL),
    ("system.attributes.ac.calc", ec.MODE_OVERRIDE, "mage", "system.attributes.ac.calc", "mage", ec.TIER_FULL),
    (
        "system.attributes.ac.formula",
        ec.MODE_OVERRIDE,
        "@abilities.dex.mod + 13",
        "system.attributes.ac.formula",
        "@abilities.dex.mod + 13",
        ec.TIER_FULL,
    ),
    ("system.attributes.ac.min", ec.MODE_OVERRIDE, 16, "system.attributes.ac.min", 16, ec.TIER_FULL),
    ("system.attributes.hp.bonus", ec.MODE_ADD, 5, "system.attributes.hp.bonus", 5, ec.TIER_FULL),
    ("system.attributes.movement.walk", ec.MODE_ADD, 10, "system.attributes.movement.walk", 10, ec.TIER_FULL),
    ("system.attributes.movement.fly", ec.MODE_ADD, 60, "system.attributes.movement.fly", 60, ec.TIER_FULL),
    ("system.attributes.movement.units", ec.MODE_OVERRIDE, "ft", "system.attributes.movement.units", "ft", ec.TIER_STORED),
    ("system.bonuses.mwak.attack", ec.MODE_ADD, 1, "system.bonuses.mwak.attack", 1, ec.TIER_FULL),
    ("system.bonuses.spell.dc", ec.MODE_ADD, 1, "system.bonuses.spell.dc", 1, ec.TIER_FULL),
    ("system.bonuses.abilities.save.dex", ec.MODE_ADD, 1, "system.bonuses.abilities.save.dex", 1, ec.TIER_FULL),
    ("system.bonuses.skills.stealth.check", ec.MODE_ADD, 2, "system.bonuses.skills.stealth.check", 2, ec.TIER_FULL),
    ("system.abilities.dex.check.roll.mode", ec.MODE_ADD, 1, "system.abilities.dex.check.roll.mode", 1, ec.TIER_FULL),
    ("system.abilities.wis.save.roll.mode", ec.MODE_ADD, -1, "system.abilities.wis.save.roll.mode", -1, ec.TIER_FULL),
    ("system.abilities.str.value", ec.MODE_ADD, 2, "system.abilities.str.value", 2, ec.TIER_FULL),
    ("system.attributes.prof", ec.MODE_ADD, 1, "system.attributes.prof", 1, ec.TIER_FULL),
    ("system.attributes.exhaustion", ec.MODE_ADD, 1, "system.attributes.exhaustion", 1, ec.TIER_STORED),
    ("system.traits.dr.value", ec.MODE_ADD, "fire", "system.traits.dr.value", ["fire"], ec.TIER_FULL),
    ("system.traits.ci.value", ec.MODE_ADD, "charmed", "system.traits.ci.value", ["charmed"], ec.TIER_FULL),
    ("system.traits.languages.value", ec.MODE_ADD, "druidic", "system.traits.languages.value", ["druidic"], ec.TIER_FULL),
    ("system.traits.size", ec.MODE_OVERRIDE, "lg", "system.traits.size", "lg", ec.TIER_STORED),
    ("system.details.biography.value", ec.MODE_OVERRIDE, "无名", "system.details.biography.value", "无名", ec.TIER_STORED),
    ("system.currency.gp", ec.MODE_ADD, 5, "system.currency.gp", 5, ec.TIER_STORED),
    ("system.resources.legact.max", ec.MODE_ADD, 1, "system.resources.legact.max", 1, ec.TIER_STORED),
    ("flags.midi-qol.someFlag", ec.MODE_OVERRIDE, True, "flags.midi-qol.someFlag", True, ec.TIER_STORED),
    ("flags.dnd5e.halflingLucky", ec.MODE_OVERRIDE, "true", "flags.dnd5e.halflingLucky", 1, ec.TIER_FULL),
    # 刀 3：ATL.light.bright 是棋子光源（effect.detail.light）→ 有消费方，full。
    ("ATL.light.bright", ec.MODE_UPGRADE, 0, "ATL.light.bright", 0, ec.TIER_FULL),
]


@pytest.mark.parametrize(("key", "mode", "value", "path", "expected", "tier"), MIRROR_PATH_TABLE)
def test_mirror_schema_writes_each_path(key, mode, value, path, expected, tier) -> None:
    view = ec.effective_sheet(_sheet([_effect([{"key": key, "mode": mode, "value": value}])]))
    reachable = [record for record in [*view.applied, *view.stored] if record["key"] == key]
    assert reachable, f"{key} 没有被镜像接住"
    assert reachable[0]["tier"] == tier, key
    assert reachable[0]["path"] == path, key
    assert ec.resolve_path(view.doc, path) == expected, key


def test_atl_light_is_full_tier_because_the_map_token_reads_it() -> None:
    """``ATL.light.*`` 分级为 full：消费方是地图棋子的自带光源。

    消费链：导入器从 ``ATL.light.*`` 抽出 ``effect.light`` → 施法时落
    ``effect.detail.light`` → ``dnd5e_plugin.map_link.sync_effect_light`` →
    ``veil-map.set_token_light_for_user``。所以它不是「已记录·暂无消费方」。
    """
    kind, path, tier, note, _scope = ec.classify_path("ATL.light.bright")
    assert (kind, path, tier) == ("number", "ATL.light.bright", ec.TIER_FULL)
    assert "光源" in note
    for key in (
        "ATL.light.bright",
        "ATL.light.dim",
        "ATL.light.color",
        "ATL.light.alpha",
        "ATL.light.angle",
        "ATL.light.rotation",
        "ATL.light.animation.type",
    ):
        assert ec.classify_path(key)[2] == ec.TIER_FULL, key
    # 生效后镜像里读得到值（full ≠ 只记录），且真的进了 applied。
    view = ec.effective_sheet(
        _sheet([_effect([{"key": "ATL.light.bright", "mode": ec.MODE_OVERRIDE, "value": 20}])])
    )
    assert not view.empty
    assert view.number("ATL.light.bright") == 20
    assert [record["key"] for record in view.applied] == ["ATL.light.bright"]
    # 同族的 Token 外观字段仍然无消费方：stored，不是 unsupported。
    for key in ("ATL.img", "ATL.scale", "ATL.light.shadows"):
        assert ec.classify_path(key)[2] == ec.TIER_STORED, key


@pytest.mark.parametrize(
    "key",
    [
        "system.dwarvish.forge.temperature",
        "system.attributes.nonsense",
        "system.traits.not-a-trait.value",
        "system.bonuses.mwak.not-a-bonus",
        "activities",
    ],
)
def test_paths_outside_the_mirror_are_unsupported(key) -> None:
    view = ec.effective_sheet(_sheet([_effect([{"key": key, "mode": ec.MODE_ADD, "value": 1}])]))
    assert view.stats["unsupported"] == 1
    assert view.stats["applied"] == 0 and view.stats["stored"] == 0
    assert ec.classify_path(key)[2] == ec.TIER_UNSUPPORTED


def test_five_modes_settle_on_the_mirror_in_fixed_order() -> None:
    """乘 → 加 → 取低 → 取高 → 覆盖：结果与挂载顺序无关。"""
    changes = [
        {"key": "system.attributes.hp.bonus", "mode": ec.MODE_MULTIPLY, "value": 2},
        {"key": "system.attributes.hp.bonus", "mode": ec.MODE_ADD, "value": 3},
        {"key": "system.attributes.hp.bonus", "mode": ec.MODE_DOWNGRADE, "value": 7},
        {"key": "system.attributes.hp.bonus", "mode": ec.MODE_UPGRADE, "value": 9},
        {"key": "system.attributes.hp.bonus", "mode": ec.MODE_OVERRIDE, "value": 11},
    ]
    forward = ec.effective_sheet(_sheet([_effect(list(changes))]))
    backward = ec.effective_sheet(_sheet([_effect(list(reversed(changes)))]))
    # override 最后应用 → 两条路径都是 11。
    assert forward.number("attributes.hp.bonus") == 11
    assert backward.number("attributes.hp.bonus") == 11


def test_mirror_records_stored_paths_without_touching_derived_values() -> None:
    """stored 只写镜像，不进任何派生值（empty 仍为真）。"""
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [
                        {"key": "system.attributes.movement.hover", "mode": ec.MODE_OVERRIDE, "value": True},
                        {"key": "system.attributes.exhaustion", "mode": ec.MODE_ADD, "value": 2},
                        {"key": "flags.midi-qol.x", "mode": ec.MODE_OVERRIDE, "value": 1},
                    ]
                )
            ]
        )
    )
    assert view.empty  # 没有 full 级 change
    assert view.stats["stored"] == 3
    assert view.ac_bonus == 0 and view.initiative_bonus == 0
    # hover 是标志位：布尔文本/数字都可能，只断言被镜像收下且不是空视图。
    assert view.value("attributes.movement.hover") in (True, 1, "true")
    assert view.value("system.attributes.exhaustion") == 2


# --- 新接的消费方：速度 / 生命上限 / 武器属性 / 条件免疫 --------------------


def test_movement_walk_feeds_the_single_speed_model(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    fast = _effect(
        [{"key": "system.attributes.movement.walk", "mode": ec.MODE_ADD, "value": 10}],
        name="脚程护符",
        origin={"source": "equipment"},
    )
    flying = _effect(
        [{"key": "system.attributes.movement.fly", "mode": ec.MODE_ADD, "value": 60}],
        name="飞行药水",
        origin={"source": "equipment"},
    )
    card = _card_with(plugin, [])
    card["sheet"]["speed"] = 30
    card["sheet"]["equipment"] = [
        _gear([fast], equipped=True),
        {"name": "飞行药水", "quantity": 1, "weight": 0.0, "notes": "药水", "equipped": True, "effects": [flying]},
    ]
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    # walk 进了单一速度模型；fly 只记录，不改 speed_ft（分速模型未建）。
    assert combatant["speed_ft"] == 40
    view = ec.effective_sheet(card["sheet"])
    assert view.number("attributes.movement.fly") == 60
    assert all(record["tier"] == ec.TIER_STORED for record in view.stored if "fly" in record["key"])


def test_speed_override_replaces_instead_of_adding(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(
        plugin,
        [
            _effect(
                [{"key": "system.attributes.movement.walk", "mode": ec.MODE_OVERRIDE, "value": 15}],
                name="缓慢诅咒",
            )
        ],
    )
    card["sheet"]["speed"] = 30
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    assert combatant["speed_ft"] == 15


def test_hp_bonus_raises_max_hp_everywhere(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(
        plugin,
        [_effect([{"key": "system.attributes.hp.bonus", "mode": ec.MODE_ADD, "value": 5}], name="坚韧")],
    )
    sheet = card["sheet"]
    base = dict(sheet)
    base.pop("effect_changes", None)
    # 卡面 hp.max 是基础值（不会被效果写脏），派生与战斗各自叠加。
    assert sheet["hp"]["max"] == 30
    assert plugin.schema.derive(sheet)["maxHp"] == 35
    assert plugin.schema.derive(base)["maxHp"] == 30
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    assert combatant["max_hp"] == 35


def test_item_scope_properties_and_damage_reach_the_weapon(plugins) -> None:
    """Shillelagh 形态：非 transfer 的物品效果改的是那件武器本身。"""
    plugin = builtin_registry().resolve("dnd5e")
    shillelagh = {
        "id": "shillelagh",
        "name": "Shillelagh",
        "transfer": False,
        "changes": [
            {"key": "system.properties", "mode": ec.MODE_ADD, "value": "finesse"},
            {"key": "system.damage.base.number", "mode": ec.MODE_OVERRIDE, "value": "1"},
            {"key": "system.damage.base.denomination", "mode": ec.MODE_OVERRIDE, "value": "8"},
        ],
        "origin": {"source": "spell", "equipped": True},
    }
    card = _card_with(plugin, [], abilities={"str": 12, "dex": 14, "con": 12, "int": 10, "wis": 10, "cha": 10})
    card["sheet"]["equipment"] = [
        {"name": "Mace", "quantity": 1, "weight": 4.0, "notes": "", "equipped": True, "effects": [shillelagh]}
    ]
    view = ec.effective_sheet(card["sheet"])
    assert view.stats["applied"] == 3 and view.stats["stored"] == 0
    weapon = view.weapon_row({"name": "Mace", "category": "weapon"})
    assert "finesse" in weapon["properties"]
    assert weapon["damage"]["dice"] == "1d8"

    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    row = combatant["attacks"][0]
    # 灵巧 → 敏捷（+2）高于力量（+1），改用敏捷；伤害骰被改成 1d8。
    assert row["ability"] == "dex"
    assert row["damage_dice"] == "1d8"


def test_item_scope_paths_on_an_actor_effect_are_stored_not_faked() -> None:
    """角色级（法术）效果带物品路径时没有目标武器：如实 stored。"""
    view = ec.effective_sheet(
        _sheet(
            [
                _effect(
                    [
                        {"key": "system.properties", "mode": ec.MODE_ADD, "value": "mgc"},
                        {"key": "system.damage.base.denomination", "mode": ec.MODE_OVERRIDE, "value": 8},
                    ],
                    name="Shillelagh",
                    transfer=True,
                )
            ]
        )
    )
    assert view.empty
    assert view.stats["stored"] == 2
    assert all(record["reason"] == "no-consumer" for record in view.stored)


def test_condition_immunity_blocks_the_condition(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(
        plugin,
        [
            _effect(
                [{"key": "system.traits.ci.value", "mode": ec.MODE_ADD, "value": ["charmed", "frightened"]}],
                name="防护善恶",
            )
        ],
    )
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    assert set(combatant["condition_immunities"]) == {"charmed", "frightened"}
    blocked = plugin.effects.apply(combatant, {"condition": "charmed"})
    assert blocked.get("immune") is True
    assert blocked.get("effect") is None
    assert "免疫" in blocked["notes"][0]
    # 没有免疫的条件照常施加。
    allowed = plugin.effects.apply(combatant, {"condition": "poisoned"})
    assert allowed.get("error") is None and allowed.get("effect")


def test_condition_immunity_is_inert_without_effects(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(plugin, [])
    combatant = {"is_player": True, "name": "皮普"}
    plugin.combat.prepare_combatant(combatant, card=card)
    assert "condition_immunities" not in combatant
    assert plugin.effects.apply(combatant, {"condition": "charmed"}).get("effect")


# --- 卡面分组数据形状（效果页签） ------------------------------------------


def test_annotate_sheet_marks_every_change_for_the_ui(plugins) -> None:
    plugin = builtin_registry().resolve("dnd5e")
    card = _card_with(
        plugin,
        [
            _effect([_ac_change(ec.MODE_ADD, 1)], name="战斗风格：防御"),
            _effect(
                [
                    {"key": "flags.midi-qol.someFlag", "mode": ec.MODE_OVERRIDE, "value": True},
                    {"key": "system.dwarvish.forge", "mode": ec.MODE_ADD, "value": 1},
                ],
                name="模块残留",
            ),
        ],
    )
    changes = [change for entry in card["sheet"]["effect_changes"] for change in entry["changes"]]
    by_key = {change["key"]: change for change in changes}
    assert by_key["system.attributes.ac.bonus"]["applied"] == ec.TIER_FULL
    assert by_key["system.attributes.ac.bonus"]["active"] is True
    assert by_key["flags.midi-qol.someFlag"]["applied"] == ec.TIER_STORED
    assert by_key["flags.midi-qol.someFlag"]["reason"] == "no-consumer"
    assert by_key["system.dwarvish.forge"]["applied"] == ec.TIER_UNSUPPORTED
    # 装备行上的效果同样带分级（未装备 → active=False）。
    gear = _gear([_effect([_ac_change(ec.MODE_ADD, 1)], name="戒指")], equipped=False)
    packed = plugin.schema.pack(
        {
            "sheet": {
                "level": 1,
                "abilities": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
                "hp": {"current": 5, "max": 5},
                "equipment": [gear],
            }
        }
    )["sheet"]
    change = packed["equipment"][0]["effects"][0]["changes"][0]
    # 没装备 → 记录在案（stored），active=False，原因写明「未激活」。
    assert change["applied"] == ec.TIER_STORED and change["active"] is False
    assert change["reason"] == "inactive"


def test_annotate_sheet_leaves_effect_free_sheets_byte_identical() -> None:
    sheet = {"level": 5, "class": "游荡者", "hp": {"current": 10, "max": 10}, "equipment": []}
    before = repr(sheet)
    annotated = ec.annotate_sheet(sheet)
    assert "effect_changes" not in annotated
    assert repr(sheet) == before  # 不就地改写调用方的 dict

# --- ``base_ac`` 快照：回写卡面 / derive(derive) 的二次叠加 ------------------
#
# 背景：卡面只有 ``armorClass`` 一个数字，它同时是「用户手填的输入」和「上次
# 派生的输出」。派生值里已经含过 ``ac.bonus`` / ``ac.cover``，一旦它被当成
# 手填值再算一遍，AC 每次打包涨一次。``pack`` / ``derive`` 现在把基础值记进
# ``base_ac``，并与卡面做「回写识别」（方案 B）：
#
#   卡面 == 快照                        → 用快照；
#   卡面 != 快照 且 == 快照过效果的结果  → 判为派生回写，用快照；
#   其余                                → 判为手改，以卡面为准并刷新快照。
#
# **每条用例都带「回写卡面」这一步**：不含它时，``pack`` 只写基础值、根本不会
# 双算，用例修补前就是绿的——那是空转。回写卡面才是真实发生的污染路径。


def _ac_min_change(value, mode: int = ec.MODE_OVERRIDE) -> dict:
    return {"key": "system.attributes.ac.min", "mode": mode, "value": value}


def _writeback_chain(sheet: dict, *, rounds: int = 4) -> list[tuple[int, int]]:
    """pack → 把派生值写回卡面 → pack …… 重复 ``rounds`` 次，返回每轮 (卡面, 顶层)。"""
    import copy

    schema = Dnd5eCharacterSchema()
    card = schema.pack({"id": "wb", "name": "皮普", "sheet": copy.deepcopy(sheet)})
    history: list[tuple[int, int]] = []
    for _ in range(rounds):
        history.append((card["sheet"]["armorClass"], card["armorClass"]))
        card["sheet"]["armorClass"] = card["armorClass"]  # 回写派生值到卡面
        card = schema.pack(copy.deepcopy(card))
    return history


def test_ac_bonus_survives_writeback_to_the_card_face(plugins) -> None:
    """a. ``ac.bonus``：pack → 回写派生值到卡面 → pack ×3，AC 恒等（不涨）。"""
    import copy

    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [_effect([_ac_change(ec.MODE_ADD, 1)], name="防御风格")]
    history = _writeback_chain(sheet)

    assert history == [(15, 16)] * 4
    # 快照记的是基础值；卡面始终是基础值，派生值只在顶层镜像。
    card = Dnd5eCharacterSchema().pack({"id": "wb", "name": "皮普", "sheet": sheet})
    assert card["sheet"]["base_ac"] == 15
    assert card["sheet"]["armorClass"] == 15
    assert card["armorClass"] == 16


def test_ac_bonus_cover_min_combo_survives_writeback(plugins) -> None:
    """b. ``ac.bonus + ac.cover + ac.min`` 组合同链条：回写也不累加（15+1+2 → min 18 = 18）。"""
    import copy

    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [
        _effect(
            [
                _ac_change(ec.MODE_ADD, 1),   # +1
                _ac_cover_change(2),          # +2
                _ac_min_change(18),           # 下限 18
            ],
            name="组合效果",
        )
    ]
    # 15 + 1 + 2 = 18，恰好触到下限；回写派生值后不能变成 19/20。
    assert _writeback_chain(sheet) == [(15, 18)] * 4

    # 下限抬得更高时也稳定：min 20 压住 base + bonus + cover。
    sheet["effect_changes"][0]["changes"][2] = _ac_min_change(20)
    assert _writeback_chain(sheet) == [(15, 20)] * 4


def test_ac_formula_plus_bonus_survives_writeback(plugins) -> None:
    """c. ``acFormula + ac.bonus`` 同链条：公式出基底（17），加值 +1 → 18，回写不累加。"""
    import copy

    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["acFormula"] = "@abilities.dex.mod + 13"  # 敏捷 +4 → 17
    sheet["effect_changes"] = [_effect([_ac_change(ec.MODE_ADD, 1)], name="护甲同调")]
    assert _writeback_chain(sheet) == [(17, 18)] * 4


def test_derive_derive_does_not_compound(plugins) -> None:
    """d. ``derive(derive(x))`` 不累加（裸 sheet 输入也要留住 ``base_ac``）。"""
    import copy

    schema = Dnd5eCharacterSchema()
    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [_effect([_ac_change(ec.MODE_ADD, 1)], name="防御风格")]

    first = schema.derive(copy.deepcopy(sheet))
    assert first["armorClass"] == 16
    assert first["base_ac"] == 15  # 裸 sheet 路径记一份基础值

    second = schema.derive(copy.deepcopy(first))
    third = schema.derive(copy.deepcopy(second))
    assert first["armorClass"] == second["armorClass"] == third["armorClass"] == 16

    # 完整卡输入不往顶层镜像写 base_ac（``sheet_of`` 读子字典，不会累加）。
    card = schema.pack({"id": "wb", "name": "皮普", "sheet": sheet})
    derived = schema.derive(copy.deepcopy(card))
    assert derived["armorClass"] == 16
    assert "base_ac" not in derived


def test_hand_edited_ac_wins_over_the_snapshot(plugins) -> None:
    """e. 手改 AC（卡面值 ≠ 重算值）→ 以卡面为准，且下次仍稳定。"""
    import copy

    schema = Dnd5eCharacterSchema()
    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [_effect([_ac_change(ec.MODE_ADD, 1)], name="防御风格")]
    sheet["armorClass"] = 18  # 重算是 15+1=16，18 是用户真正手改的

    card = schema.pack({"id": "wb", "name": "皮普", "sheet": copy.deepcopy(sheet)})
    assert card["sheet"]["armorClass"] == 18  # 以卡面为准
    assert card["armorClass"] == 19          # 18 + 1
    assert card["sheet"]["base_ac"] == 18    # 快照刷新成手改值

    # 再打一次（不回写）仍是 18 / 19；回写链条也稳定。
    again = schema.pack(copy.deepcopy(card))
    assert again["sheet"]["armorClass"] == 18 and again["armorClass"] == 19
    assert _writeback_chain(sheet) == [(18, 19)] * 4


def test_writeback_recognition_treats_recomputed_face_as_derived(plugins) -> None:
    """方案 B 判定：卡面恰等于「快照重算值」→ 当作派生回写，用快照（不误判成手改）。"""
    import copy

    schema = Dnd5eCharacterSchema()
    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [_effect([_ac_change(ec.MODE_ADD, 1)], name="防御风格")]

    # 先正常打包：快照 15，派生 16。
    card = schema.pack({"id": "wb", "name": "皮普", "sheet": sheet})
    # 模拟一次「外部把派生值回写进卡面、但快照还在」的历史卡。
    card["sheet"]["armorClass"] = 16  # == 15 + 1，恰好命中重算结果
    card["sheet"]["base_ac"] = 15
    resolved = schema.pack(copy.deepcopy(card))
    # 判为回写：基础值仍取 15，而不是把手改值 16 再当基底（那样会变 17）。
    assert resolved["sheet"]["armorClass"] == 15
    assert resolved["armorClass"] == 16


def test_imported_card_without_effects_is_byte_identical(plugins) -> None:
    """f. 导入卡（无 ``effect_changes``）：输出与加 ``base_ac`` 之前逐字节一致。

    指纹由**改动前**的插件跑出（pack、二次 pack、derive 完整卡、derive 裸 sheet
    四份），用来证明「没有效果的卡不会被写入任何新键」。带效果、但效果不碰 AC
    的卡同样不留 ``base_ac``（见 ``test_card_without_ac_cover_stays_byte_identical``）。
    """
    import copy
    import hashlib
    import json

    imported = {
        "level": 7,
        "class": "圣武士",
        "subclass": "奉献",
        "race": "人类",
        "background": "士兵",
        "alignment": "守序善良",
        "abilities": {"str": 16, "dex": 8, "con": 14, "int": 10, "wis": 12, "cha": 16},
        "proficiencies": {
            "saves": ["wis", "cha"],
            "skills": ["athletics", "persuasion"],
            "expertise": [],
            "armor": ["light", "medium", "heavy", "shield"],
            "weapons": ["simple", "martial"],
            "tools": [],
            "languages": ["common"],
        },
        "hp": {"current": 60, "max": 60, "temp": 0},
        "armorClass": 18,
        "speed": 30,
        "hitDice": "7d10",
        "equipment": [
            {
                "name": "链甲",
                "quantity": 1,
                "weight": 55.0,
                "notes": "重甲",
                "equipped": True,
                "base_ac": 16,
                "armor_category": "heavy",
                "dex_bonus": False,
                "strength_min": 13,
            },
            {
                "name": "盾牌",
                "quantity": 1,
                "weight": 6.0,
                "notes": "盾",
                "equipped": True,
                "ac_bonus": 2,
                "armor_category": "shield",
            },
        ],
        "features": ["至圣斩", "神恩"],
        "spellcasting": {"ability": "cha", "slots": {"1": {"max": 4, "used": 1}}},
        "notes": "导入卡",
        "xp": 23000,
    }
    schema = Dnd5eCharacterSchema()
    card = schema.pack({"id": "paladin-7", "name": "布里安娜", "sheet": copy.deepcopy(imported)})
    blob = json.dumps(
        {
            "card": card,
            "pack_again": schema.pack(copy.deepcopy(card)),
            "derive": schema.derive(copy.deepcopy(card)),
            "derive_bare": schema.derive(copy.deepcopy(imported)),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    assert len(blob.encode("utf-8")) == 5209
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == (
        "8ea83ad13b5f72fa944759dfe0abe5de2870884f0d9247990502d41f4cdf5e29"
    )
    assert "base_ac" not in card["sheet"]


def test_frontend_roundtrip_does_not_double_count_ac(plugins) -> None:
    """g. 前端往返：存一次不会把保护弄丢、下次也不会双算。

    实测链条（见汇报）：``pack`` 把**基础值**（不是派生值）写进
    ``sheet.armorClass``；前端 ``normalizeSheet`` 按白名单重建，丢掉的
    ``base_ac`` / ``effect_changes`` 不影响这个口径。两条都要测：

    1. 前端保留 ``base_ac`` 与效果、只是把派生值回写进卡面 —— 数据层用回写
       识别挡住，不双算（这是 ``base_ac`` 存在的意义）；
    2. 当前前端实际行为（白名单丢掉 ``effect_changes`` + ``base_ac``）—— 效果
       不再重算，AC 回到基础值，也不会双算。
    """
    import copy

    schema = Dnd5eCharacterSchema()
    sheet = copy.deepcopy(FIXTURE_SHEET)
    sheet["effect_changes"] = [_effect([_ac_change(ec.MODE_ADD, 1)], name="防御风格")]
    card = schema.pack({"id": "fe", "name": "皮普", "sheet": sheet})
    assert card["sheet"]["armorClass"] == 15 and card["armorClass"] == 16

    # 1) 保留 base_ac + 效果，卡面被写成派生值 16：回写识别判回快照 15。
    keep_snapshot = copy.deepcopy(card)
    keep_snapshot["sheet"]["armorClass"] = card["armorClass"]  # 16（派生值）
    resolved = schema.pack(copy.deepcopy(keep_snapshot))
    assert resolved["sheet"]["armorClass"] == 15
    assert resolved["armorClass"] == 16

    # 2) 当前前端白名单：丢掉 base_ac 与 effect_changes，只留 armorClass=15。
    whitelist = {
        key: copy.deepcopy(value)
        for key, value in card["sheet"].items()
        if key in SHEET_FIELDS
    }
    whitelist.pop("effect_changes", None)  # 前端 normalizeSheet 不收 effect_changes
    whitelist.pop("base_ac", None)          # 也不收基础值快照
    resaved = schema.pack({**copy.deepcopy(card), "sheet": whitelist})
    # 效果已不在卡上 → 不再重算；AC 停在基础值 15，不会因为「上次是 16」而涨。
    assert resaved["sheet"]["armorClass"] == 15
    assert resaved["armorClass"] == 15
    assert "base_ac" not in resaved["sheet"]
