"""!actors.items.effects! → 品种效果（transfer buff）→ 卡面 effect_changes。

这一层是**数据通路**：世界包里的条目级 Active Effect 必须真的进产物，
否则引擎再准也只是空转（此前它们只被计数、被丢弃）。

覆盖：

- heroes 包 41 条条目级效果全部收进 ``ActorIndex.item_effects``（三层复合键
  ``<actorId>.<itemId>.<effectId>``，``_id`` 写回，与 items 同款做法）；
- 41 条全部挂到对应物品/角色卡，汇总计数如实（57 条 change：56 条接入数值 /
  1 条已记录但没有消费方 / 0 条在镜像模型之外）；
- flags/ATL/activities 这类模块/前端字段**不再丢弃**：引擎镜像模型照样
  记下，没有消费方的分级为 stored（「已记录·暂无消费方」）；``ATL.light.*``
  例外——它是棋子光源，有消费方（刀 3），分级 full；真正的外来命名空间才
  算 unsupported，并且**导入器的分级口径 = 引擎镜像 schema 的口径**
  （两边不许漂移）；
- 「战斗风格：防御」这类真能生效的 transfer buff 真的改派生值（AC 12 → 13）；
- sixian 包 14 条同样全挂载（16 条 change：16 条接入数值 / 0 条已记录——
  刀 5 起树肤术的 ``ac.formula`` 也有消费方，由 AC 派生求值）；
- kiwee 深库补强只在**同名**物品上生效（防护戒指 → AC+1/豁免+1），
  模糊命中的魔法物品不会把加值算到凡品身上。

样例包缺失或深库未建时 pytest.skip。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
FVTT_PLUGIN_DIR = REPO_ROOT / "data" / "plugins" / "fvtt-world-import"
DND5E_DIR = REPO_ROOT / "data" / "plugins" / "dnd5e"
for _path in (FVTT_PLUGIN_DIR, DND5E_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from fvtt_world_import import convert_actors as ca  # noqa: E402
from fvtt_world_import import world_package as wp  # noqa: E402

HEROES_ZIP = REPO_ROOT / "docs" / "样本" / "heroes-to-yuanshan-0.1.6.zip"
SIXIAN_ZIP = REPO_ROOT / "docs" / "样本" / "sixianyuchanmian-1.0.1.zip"

#: 两包实测的条目级效果账目（发现数 / change 数 / 三档分级 / transfer 数）。
#: 三档相加 == changes：``full`` 真进数值、``stored`` 已记录但没消费方、
#: ``unsupported`` 连镜像模型都没有（heroes / sixian 实测都是 0）。
#:
#: 刀 1 起 ``flags.midi-qol.ActivityOverTime``（heroes 2 条 / sixian 3 条）从
#: stored 升 full：它有了消费方——导入器把它转成 ``repeat_save``，施法时落成
#: ``detail.save_ends``（回合末重复豁免）。
#:
#: 刀 3 起 ``ATL.light.*``（heroes 4 条）同样从 stored 升 full：它的消费方是
#: 地图棋子光源（``effect.detail.light`` → ``dnd5e_plugin.map_link`` →
#: ``veil-map.set_token_light_for_user``）。于是 heroes 的账目从 48/9 变 52/5。
#:
#: 刀 2 起 ``flags.midi-qol.optional.*``（heroes 4 条：神导术的 label/count/
#: check.all/skill.all）也升 full：它的消费方是「掷骰前可选加值」清单
#: （``checks.bonus_options`` → ``dnd5e.roll_check`` 的 ``bonus_terms``）。
#: 于是 heroes 的账目再变 56/1——只剩 ``flags.dnd5e.halflingNimbleness``
#: 一条没有消费方。
#:
#: 刀 5 起 ``system.attributes.ac.formula``（sixian 树肤术 1 条）从 stored 升
#: full：它的消费方是 AC 派生（``EffectiveSheet.armor_class`` 求出结果后当
#: AC 用，含骰式的公式不掷、回退基础值）。于是 sixian 的账目从 15/1 变 16/0；
#: heroes 不变（56/1，那 1 条是半身人灵巧）。
HEROES_EFFECTS = {
    "documents": 41,
    "changes": 57,
    "full": 56,
    "stored": 1,
    "unsupported": 0,
    "transfer": 8,
}
SIXIAN_EFFECTS = {
    "documents": 14,
    "changes": 16,
    "full": 16,
    "stored": 0,
    "unsupported": 0,
    "transfer": 0,
}


def _require_zip(path: Path) -> Path:
    if not path.exists():
        pytest.skip(f"样例包缺失：{path}")
    return path


class _Package:
    """解包 → 读 actors → 转换；三样东西一起给测试用。"""

    def __init__(self, zip_path: Path, workdir: Path) -> None:
        self.pkg = wp.extract_package(_require_zip(zip_path).read_bytes(), workdir)
        self.index = wp.read_actors(self.pkg)
        # 补强单独测（避免样例包的凡品被深库影响），这里关掉。
        self.converted = ca.convert_world_actors(self.index, item_lookup=None, kiwee_enrich=False)

    def close(self) -> None:
        self.pkg._archive.close()

    def sheets(self) -> list[dict]:
        """所有产物里带效果的「卡面」字典（角色 sheet / NPC statblock）。"""
        rows: list[dict] = []
        for row in self.converted["characters"]:
            rows.append(row["card"]["sheet"])
        for row in self.converted["npcs"]:
            rows.append(row["module"]["statblock"])
        return rows

    def effects_of(self) -> list[dict]:
        """产物里所有挂上的效果条目（角色级 + 装备行）。"""
        found: list[dict] = []
        for sheet in self.sheets():
            found.extend(sheet.get("effect_changes") or [])
            for row in sheet.get("equipment") or []:
                found.extend(row.get("effects") or [])
        return found


@pytest.fixture(scope="module")
def heroes(tmp_path_factory: pytest.TempPathFactory):
    package = _Package(HEROES_ZIP, tmp_path_factory.mktemp("effects-heroes"))
    yield package
    package.close()


@pytest.fixture(scope="module")
def sixian(tmp_path_factory: pytest.TempPathFactory):
    package = _Package(SIXIAN_ZIP, tmp_path_factory.mktemp("effects-sixian"))
    yield package
    package.close()


# -- 数据通路：条目级效果真的收进索引 --------------------------------------


def test_item_effects_are_collected_with_three_part_ids(heroes) -> None:
    index = heroes.index
    assert index.item_effects_total == HEROES_EFFECTS["documents"]
    assert sum(len(rows) for rows in index.item_effects.values()) == HEROES_EFFECTS["documents"]
    assert index.item_effects_dropped == 0
    assert index.orphan_effects == 0
    for owner, rows in index.item_effects.items():
        assert owner in index.documents
        for doc in rows:
            parts = str(doc["_id"]).split(".")
            assert len(parts) == 3
            assert parts[0] == owner
            # 复合键的 item 段必须真能在 items 里找到（否则就是挂空）。
            assert ".".join(parts[:2]) in {item["_id"] for item in index.items[owner]}


def test_item_effects_are_not_mixed_into_actor_level_effects(heroes) -> None:
    for owner, rows in heroes.index.item_effects.items():
        actor_ids = {str(doc["_id"]) for doc in heroes.index.effects.get(owner, [])}
        assert not (actor_ids & {str(doc["_id"]) for doc in rows})


# -- 41 条全通 --------------------------------------------------------------


def test_heroes_all_item_effects_are_mounted(heroes) -> None:
    index = heroes.index
    converted = heroes.converted
    assert converted["totals"]["effects"]["documents"] == HEROES_EFFECTS["documents"]
    assert converted["totals"]["effects"]["changes"] == HEROES_EFFECTS["changes"]
    assert converted["totals"]["effects"]["transfer"] == HEROES_EFFECTS["transfer"]
    # 挂载数 = 索引里的条数：一条不丢（丢弃才是 bug，unsupported 由引擎计数）。
    mounted = heroes.effects_of()
    assert len(mounted) == HEROES_EFFECTS["documents"]
    # 每条都能追回自己的父物品（导入器写回 origin.item_id）。
    by_actor = {
        str(actor_id): {str(doc["_id"]) for doc in rows}
        for actor_id, rows in index.item_effects.items()
    }
    for entry in mounted:
        origin = entry.get("origin") or {}
        item_id = str(origin.get("item_id") or "")
        assert item_id and "." in item_id
        actor_id, _sep, _item = item_id.partition(".")
        assert any(effect_id.startswith(f"{item_id}.") for effect_id in by_actor[actor_id])


def test_heroes_three_tier_counts_are_honest(heroes) -> None:
    """41 条效果 / 57 条 change 的三档分级必须逐条对得上账。"""
    converted = heroes.converted
    totals = converted["totals"]["effects"]
    assert totals["changes"] == HEROES_EFFECTS["changes"]
    assert totals["full"] == HEROES_EFFECTS["full"]
    assert totals["stored"] == HEROES_EFFECTS["stored"]
    assert totals["unsupported"] == HEROES_EFFECTS["unsupported"]
    assert totals["full"] + totals["stored"] + totals["unsupported"] == totals["changes"]
    # 导入器的分级口径 == 引擎镜像 schema 的口径（两边不许漂移）。
    from dnd5e_plugin.effect_changes import classify_path

    changes = [
        change
        for entry in heroes.effects_of()
        for change in entry.get("changes") or []
    ]
    assert len(changes) == HEROES_EFFECTS["changes"]
    drifted = [
        change["key"]
        for change in changes
        if classify_path(change["key"])[2] != ca.effect_key_tier(change["key"])
    ]
    assert drifted == []


def test_heroes_stored_effects_are_kept_not_dropped(heroes) -> None:
    """flags / ATL / activities / 分速 … 这些路径照样在卡面上。"""
    from dnd5e_plugin.effect_changes import TIER_STORED, effective_sheet

    sheet = _character(heroes.converted, "半身人诗人")["card"]["sheet"]
    view = effective_sheet(sheet)
    stored_keys = {record["key"] for record in view.stored}
    # 半身人幸运仍没有消费方（灵巧不参与战斗派生）；可选加值（神导术）从刀 2
    # 起有了消费方（掷骰前清单），不再落在这里。
    assert "flags.dnd5e.halflingNimbleness" in stored_keys
    assert not [key for key in stored_keys if ".optional." in key]
    # ATL.light.bright **有**消费方（棋子光源，刀 3）：它落在 stored 只因为承载
    # 它的 Faerie Fire 效果没激活——理由必须是 inactive，而不是「没有消费方」。
    light_records = [record for record in view.stored if record["key"] == "ATL.light.bright"]
    assert light_records and all(record["reason"] == "inactive" for record in light_records)
    assert all(record["tier"] == TIER_STORED for record in view.stored)
    # 值真的写进了镜像（「已记录」有内容），只是没有数值消费方。
    assert view.value("flags.dnd5e.halflingNimbleness") is not None


def test_activity_over_time_is_full_tier_not_stored(heroes) -> None:
    """``ActivityOverTime`` 升 full：它不再是「没有消费方」。

    导入器把它转成 ``repeat_save``（见 :func:`_activity_over_time` 测试），
    施法时落成 ``detail.save_ends`` —— 于是引擎分级的理由是「效果未激活」，
    而不是「没人读这条路径」。卡面记录也据此从 ``no-consumer`` 变成
    ``inactive``（两种都如实标出，没有假装生效）。
    """
    from dnd5e_plugin.effect_changes import TIER_FULL, TIER_STORED, effective_sheet

    assert ca.effect_key_tier("flags.midi-qol.ActivityOverTime") == TIER_FULL
    # dnd5e 自家命名空间下的同名标志（同一个语义，只差 ``flags.`` 后的段）。
    assert ca.effect_key_tier("flags.dnd5e.ActivityOverTime") == TIER_FULL
    # ATL.light 从刀 3 起也是 full：消费方是棋子光源（effect.detail.light）。
    assert ca.effect_key_tier("ATL.light.bright") == TIER_FULL
    # 其余 ATL 外观字段（img/scale/tint…）没有消费方，仍是 stored。
    assert ca.effect_key_tier("ATL.scale") == TIER_STORED

    sheet = _character(heroes.converted, "半身人诗人")["card"]["sheet"]
    view = effective_sheet(sheet)
    records = [record for record in [*view.applied, *view.stored] if record["key"] == "flags.midi-qol.ActivityOverTime"]
    assert records, "Hideous Laughter 的 ActivityOverTime 应当有分级记录"
    assert records[0]["tier"] == TIER_STORED
    assert records[0]["reason"] == "inactive"  # 未激活，而不是「没有消费方」

    # 激活后（``applied`` 手动施加）就真的落 full：分级口径已经升了。
    import copy

    activated = copy.deepcopy(sheet)
    for entry in activated.get("effect_changes") or []:
        if entry.get("name") == "Hideous Laughter":
            entry["applied"] = True
    active = effective_sheet(activated)
    applied_keys = {record["key"] for record in active.applied}
    assert "flags.midi-qol.ActivityOverTime" in applied_keys
    assert active.value("flags.midi-qol.ActivityOverTime") == "hideousLaughterEndSave"


def test_heroes_effect_warnings_only_for_alien_paths(heroes) -> None:
    """没有「镜像模型之外」的路径就不该出效果告警（stored 进 notes）。"""
    converted = heroes.converted
    assert not [text for text in converted["warnings"] if "效果" in text]
    assert converted["degradations"].get("effects.unsupported", 0) == 0


# -- 刀 3：AE 的 ATL.light.* → 棋子光源（entry["light"]）---------------------


def _light_entry(changes: list[dict], *, name: str = "Faerie Fire") -> dict:
    """把一个带 ``changes`` 的 AE 过一遍导入器（只关心光源的转写）。"""
    doc = {
        "_id": "ACTOR.ITEM.EFFECT",
        "name": name,
        "transfer": False,
        "disabled": False,
        "duration": {"seconds": 60},
        "changes": changes,
    }
    return ca._effect_entry(doc, item_id="ACTOR.ITEM", source="spell", equipped=True)


def _atl(*pairs: tuple[str, object]) -> list[dict]:
    """``("bright", 10)`` → ``[{"key": "ATL.light.bright", "mode": 5, "value": 10}]``。"""
    return [
        {"key": f"ATL.light.{field}", "mode": 5, "value": value} for field, value in pairs
    ]


def test_effect_entry_turns_atl_light_into_token_light() -> None:
    """``ATL.light.*`` → 棋子光源口径（半径取格、dim 不小于 bright）。"""
    entry = _light_entry(_atl(("bright", 10), ("dim", 20), ("color", "#FFCC00")))
    assert entry["light"] == {
        "bright_cells": 10,
        "dim_cells": 20,
        "enabled": True,
        "color": "#ffcc00",
    }
    # 数值字符串也一样（FVTT 里不少作者字段是字符串）。
    loose = _light_entry(_atl(("bright", "5"), ("dim", "12")))
    assert (loose["light"]["bright_cells"], loose["light"]["dim_cells"]) == (5, 12)


def test_effect_entry_clamps_dim_up_to_bright() -> None:
    """``dim < bright`` 时把 dim 夹到 bright（提前夹，产物自解释）。"""
    entry = _light_entry(_atl(("bright", 15), ("dim", 4)))
    assert entry["light"]["bright_cells"] == 15
    assert entry["light"]["dim_cells"] == 15
    # 只声明 bright 时 dim 跟着 bright，而不是留个 0 或者凭空加 8 格。
    only_bright = _light_entry(_atl(("bright", 6)))
    assert only_bright["light"]["dim_cells"] == 6


def test_effect_entry_drops_illegal_color() -> None:
    """非法颜色直接丢弃（不回退成某个颜色，免得凭空造光色）。"""
    for bad in ("#abc", "red", "#12345g", ""):
        entry = _light_entry(_atl(("bright", 10), ("color", bad)))
        assert "color" not in entry["light"], bad
    assert _light_entry(_atl(("bright", 10), ("color", "#00ff00")))["light"]["color"] == "#00ff00"


@pytest.mark.parametrize(
    "changes",
    [
        # 只有别的字段（没有半径）：FVTT 里 ATL 光源默认 0/0，不亮。
        _atl(("color", "#ffcc00"), ("alpha", 0.5), ("angle", 90)),
        # 半径显式都是 0：同样不是光源。
        _atl(("bright", 0), ("dim", 0)),
        # 一条 ATL.light 都没有。
        [{"key": "ATL.img", "mode": 5, "value": "token.png"}],
    ],
)
def test_effect_entry_writes_no_light_without_a_radius(changes) -> None:
    """没有半径就不写 ``light`` 键（不写一份 0 半径的假光源）。"""
    assert "light" not in _light_entry(changes)


def test_effect_entry_maps_alpha_to_intensity_without_scaling() -> None:
    """``alpha``（0..1 亮度比）→ ``intensity``：原样透传，只夹 0..10。

    乘 10 会让「半亮」的光在 lightStrength() 里饱和成满亮，抹掉作者本意。
    """
    assert _light_entry(_atl(("bright", 10), ("alpha", 0.5)))["light"]["intensity"] == 0.5
    assert _light_entry(_atl(("bright", 10), ("alpha", 1)))["light"]["intensity"] == 1
    # 脏数据夹住：负值 → 0，超大值 → 10（veil-map 的上限）。
    assert _light_entry(_atl(("bright", 10), ("alpha", -3)))["light"]["intensity"] == 0
    assert _light_entry(_atl(("bright", 10), ("alpha", 40)))["light"]["intensity"] == 10


# -- 刀 1：AE 的 duration 归一 + 回合末重复豁免 -----------------------------


def _entry_of(duration: dict, *, changes=None, name: str = "Effect") -> dict:
    """把一个 FVTT effect 文档过一遍导入器（只关心 duration 的转写）。"""
    doc = {
        "_id": "ACTOR.ITEM.EFFECT",
        "name": name,
        "transfer": False,
        "disabled": False,
        "duration": duration,
        "changes": changes or [{"key": "system.attributes.ac.bonus", "mode": 2, "value": 1}],
    }
    return ca._effect_entry(doc, item_id="ACTOR.ITEM", source="spell", equipped=True)


@pytest.mark.parametrize(
    "duration,expected",
    [
        # v11 扁平形态：6 秒 = 1 轮，向上取整；不足 1 轮按 1 轮。
        ({"seconds": 6}, {"unit": "round", "remaining": 1, "timing": "round_end"}),
        ({"seconds": 60}, {"unit": "round", "remaining": 10, "timing": "round_end"}),
        ({"seconds": 61}, {"unit": "round", "remaining": 11, "timing": "round_end"}),
        ({"seconds": 0}, {"unit": "round", "remaining": 1, "timing": "round_end"}),
        ({"rounds": 3}, {"unit": "round", "remaining": 3, "timing": "round_end"}),
        ({"turns": 2}, {"unit": "turn", "remaining": 2, "timing": "turn_start"}),
        # dnd5e 3.x/4.x 的 ``{value, units}``（units 大小写不敏感）。
        ({"value": 5, "units": "round"}, {"unit": "round", "remaining": 5, "timing": "round_end"}),
        ({"value": 2, "units": "Turns"}, {"unit": "turn", "remaining": 2, "timing": "turn_start"}),
        (
            {"value": 10, "units": "minute"},
            {"unit": "minute", "remaining": 10, "timing": "time_advance"},
        ),
        (
            {"value": 1, "units": "hour"},
            {"unit": "minute", "remaining": 60, "timing": "time_advance"},
        ),
        (
            {"value": 1, "units": "day"},
            {"unit": "minute", "remaining": 1440, "timing": "time_advance"},
        ),
        # 不按时间推进的几种。
        ({"units": "permanent"}, {"unit": "permanent"}),
        ({"units": "inst"}, {"unit": "permanent"}),
        ({"units": "spec"}, {"unit": "permanent"}),
        ({"value": 0, "units": ""}, {"unit": "permanent"}),
        # 专注由专注记录管：效果本身不按时间推进。
        ({"concentration": True, "value": 1, "units": "minute"}, {"unit": "permanent"}),
    ],
)
def test_effect_duration_normalization(duration, expected) -> None:
    """两种 FVTT duration 形态都归一成 ``{unit, remaining, timing}``。"""
    entry = _entry_of(duration)
    assert entry["duration"] == expected
    # 原值另存，换算错了还能追回原文。
    assert entry["duration_raw"] == duration


def test_effect_duration_absent_writes_no_key() -> None:
    """两种形态都缺 → 不写 duration 键（不要凭空造一个 permanent）。"""
    entry = _entry_of({})
    assert "duration" not in entry
    assert "duration_raw" not in entry


def test_effect_entry_keeps_changes_verbatim() -> None:
    """归一 duration 不影响 changes 三件套（数值口径仍由 effect_changes 负责）。"""
    entry = _entry_of({"rounds": 1}, changes=[{"key": "flags.midi-qol.grants.advantage.attack.all", "mode": 2, "value": True}])
    assert entry["changes"] == [
        {"key": "flags.midi-qol.grants.advantage.attack.all", "mode": 2, "value": True}
    ]


def _repeat_save_doc(name: str, value: str, abilities: list, *, key: str = "flags.midi-qol.ActivityOverTime") -> dict:
    """一个带「回合末重复豁免」标志的 FVTT 法术条目文档。"""
    item = {
        "_id": "ACTOR.ITEM",
        "name": name,
        "type": "spell",
        "system": {"activities": {"act1": {"save": {"ability": abilities}}}},
        "flags": {},
    }
    effect = {
        "_id": "ACTOR.ITEM.EFFECT",
        "name": name,
        "transfer": False,
        "disabled": False,
        "duration": {"seconds": 60, "rounds": 10},
        "changes": [{"key": key, "mode": 5, "value": value}],
    }
    rows = [ca._effect_entry(effect, item_id="ACTOR.ITEM", source="spell", equipped=True)]
    return ca._item_document(item, effects=rows)


def test_activity_over_time_becomes_repeat_save() -> None:
    """midi-qol 的 ``ActivityOverTime`` → ``repeat_save``（属性取自活动上的 save）。"""
    doc = _repeat_save_doc("Ray of Enfeeblement", "rayOfEnfeeblementEndSave", ["con"])
    assert doc["repeat_save"] == {"ability": "con", "timing": "turn_end"}
    # AE 自己带着 duration（非 transfer / 未禁用 → 可计时实例）。
    assert [row["duration"] for row in doc["active_effects"]] == [
        {"unit": "round", "remaining": 10, "timing": "round_end"}
    ]
    # ``effects`` 原样保留（卡面展示与三档统计走它）。
    assert doc["effects"][0]["changes"][0]["key"] == "flags.midi-qol.ActivityOverTime"


def test_activity_over_time_dnd5e_alias_and_defaults() -> None:
    """dnd5e 的同义写法也认；读不到活动 save 时默认 ``con``。"""
    doc = _repeat_save_doc("Blindness", "blindnessEndSave", [], key="flags.dnd5e.activityOverTime")
    assert doc["repeat_save"] == {"ability": "con", "timing": "turn_end"}


def test_no_activity_over_time_flag_means_no_repeat_save() -> None:
    """没有这条 flag 就不写 ``repeat_save``（别把普通 AE 当成回合末豁免）。"""
    # 值不以 EndSave 收尾 → 不是「回合末豁免」那条活动。
    doc = _repeat_save_doc("Fireball", "fireball", ["dex"])
    assert "repeat_save" not in doc
    # 完全无关的 key 更不算。
    other = _repeat_save_doc("Fireball", "fireballEndSave", ["dex"], key="flags.midi-qol.optional.fireball")
    assert "repeat_save" not in other


def test_transfer_effects_are_not_active_effects() -> None:
    """``transfer`` 的 AE 是常驻修正，不进 ``active_effects``（避免施法时重复挂）。"""
    item = {"_id": "ACTOR.ITEM", "name": "Ring", "type": "equipment", "system": {}, "flags": {}}
    doc = {
        "_id": "ACTOR.ITEM.EFFECT",
        "name": "Ring",
        "transfer": True,
        "disabled": False,
        "duration": {"seconds": 6},
        "changes": [{"key": "system.attributes.ac.bonus", "mode": 2, "value": 1}],
    }
    rows = [ca._effect_entry(doc, item_id="ACTOR.ITEM", source="equipment", equipped=True)]
    document = ca._item_document(item, effects=rows)
    assert document["effects"] and "active_effects" not in document


def test_sixian_end_save_effects_carry_duration(sixian) -> None:
    """样本里的三条 EndSave 效果（Ray of Enfeeblement / Deafness / Blindness）带时长。"""
    from dnd5e_plugin.effect_changes import TIER_FULL

    found: dict[str, dict] = {}
    for module in sixian.converted["npcs"]:
        for entry in module["module"]["statblock"].get("effect_changes") or []:
            name = str(entry.get("name") or "")
            for needle in ("Ray of Enfeeblement", "Deafness", "Blindness"):
                if needle in name:
                    found[needle] = entry
    assert set(found) == {"Ray of Enfeeblement", "Deafness", "Blindness"}
    for name, entry in found.items():
        assert entry["duration"] == {"unit": "round", "remaining": 10, "timing": "round_end"}, name
        assert entry["duration_raw"]["seconds"] == 60
        assert entry["transfer"] is False and entry["disabled"] is False
    # 这条 flag 不再是「已记录但没有消费方」：三档计数从 12/4 变 15/1，
    # 且各样例 key 里不会再把它列进 stored。
    totals = sixian.converted["totals"]["effects"]
    assert (totals["full"], totals["stored"]) == (SIXIAN_EFFECTS["full"], SIXIAN_EFFECTS["stored"])
    sample_keys = {
        key
        for module in sixian.converted["npcs"]
        for key in (module.get("effects") or {}).get("stored_keys") or []
    }
    assert "flags.midi-qol.ActivityOverTime" not in sample_keys
    assert ca.effect_key_tier("flags.midi-qol.ActivityOverTime") == TIER_FULL


# -- 真生效的那几条 --------------------------------------------------------


def _derived(sheet: dict) -> dict:
    """卡面 → 派生镜像（AC/先攻/被动察觉），与运行时同一套口径。"""
    import copy

    from dnd5e_plugin.schema import Dnd5eCharacterSchema

    return Dnd5eCharacterSchema().derive(copy.deepcopy(sheet))


def _character(converted: dict, name_fragment: str) -> dict:
    for row in converted["characters"]:
        if name_fragment in row["name"]:
            return row
    raise AssertionError(f"找不到角色：{name_fragment}")


def test_transfer_buff_on_feat_changes_derived_armor_class(heroes) -> None:
    import copy

    from dnd5e_plugin.effect_changes import effective_sheet
    from dnd5e_plugin.schema import Dnd5eCharacterSchema

    row = _character(heroes.converted, "图伊勒")
    sheet = row["card"]["sheet"]
    names = [entry["name"] for entry in sheet.get("effect_changes") or []]
    assert "战斗风格：防御" in names

    with_effect = Dnd5eCharacterSchema().derive(copy.deepcopy(sheet))["armorClass"]
    # 把效果摘掉再算：差值就是这条 transfer buff 的贡献。
    stripped = copy.deepcopy(sheet)
    stripped.pop("effect_changes", None)
    without_effect = Dnd5eCharacterSchema().derive(stripped)["armorClass"]
    assert (without_effect, with_effect) == (12, 13)
    assert effective_sheet(sheet).ac_bonus == 1


def test_disabled_spell_effects_stay_inert(heroes) -> None:
    from dnd5e_plugin.effect_changes import effective_sheet

    # 卓尔法师挂着 Mage Armor / Shield 两条效果，但源包里 disabled=true：
    # 导入照实转写，激活判定交给引擎（不生效，AC 保持 12）。
    sheet = _character(heroes.converted, "卓尔法师")["card"]["sheet"]
    names = [entry["name"] for entry in sheet.get("effect_changes") or []]
    assert "Shield" in names
    assert all(entry.get("disabled") for entry in sheet["effect_changes"] if entry["name"] == "Shield")
    assert effective_sheet(sheet).empty
    assert _derived(sheet)["armorClass"] == 12


def test_alert_feat_shifts_initiative(heroes) -> None:
    from dnd5e_plugin.effect_changes import effective_sheet

    sheet = _character(heroes.converted, "提夫林盗贼")["card"]["sheet"]
    view = effective_sheet(sheet)
    assert view.initiative_bonus == 5  # 警觉 Alert
    # 敏捷 +3 + 5 = 8
    assert _derived(sheet)["initiative"] == 8


# -- sixian 包 --------------------------------------------------------------


def test_sixian_item_effects_are_mounted_too(sixian) -> None:
    index = sixian.index
    assert index.item_effects_total == SIXIAN_EFFECTS["documents"]
    assert sum(len(rows) for rows in index.item_effects.values()) == SIXIAN_EFFECTS["documents"]
    converted = sixian.converted
    assert converted["totals"]["effects"]["documents"] == SIXIAN_EFFECTS["documents"]
    assert converted["totals"]["effects"]["changes"] == SIXIAN_EFFECTS["changes"]
    totals = converted["totals"]["effects"]
    assert totals["full"] == SIXIAN_EFFECTS["full"]
    assert totals["stored"] == SIXIAN_EFFECTS["stored"]
    assert totals["unsupported"] == SIXIAN_EFFECTS["unsupported"]
    assert len(sixian.effects_of()) == SIXIAN_EFFECTS["documents"]


# -- 审计报告：双计数 ------------------------------------------------------


def test_audit_reports_imported_and_three_tier_counts(heroes) -> None:
    report = wp.audit(heroes.pkg)
    assert report["actor_item_effects"] == HEROES_EFFECTS["documents"]
    assert report["actor_item_effects_imported"] == HEROES_EFFECTS["documents"]
    assert report["actor_item_effects_full"] == HEROES_EFFECTS["full"]
    assert report["actor_item_effects_stored"] == HEROES_EFFECTS["stored"]
    assert report["actor_item_effects_unsupported"] == HEROES_EFFECTS["unsupported"]
    notes = [text for text in report["notes"] if "条目级效果" in text]
    assert notes and f"已导入 {HEROES_EFFECTS['documents']} 条" in notes[0]
    assert f"{HEROES_EFFECTS['full']} 条接入数值" in notes[0]
    assert f"{HEROES_EFFECTS['stored']} 条已记录但当前没有消费方" in notes[0]
    # 这类字段本来就不进数值：不该长得像错误。
    assert not [text for text in report["warnings"] if "条目级效果" in text]


def test_audit_keeps_legacy_keys_for_discovered_and_unsupported(sixian) -> None:
    report = wp.audit(sixian.pkg)
    assert report["actor_item_effects"] == SIXIAN_EFFECTS["documents"]
    assert report["actor_item_effects_imported"] == SIXIAN_EFFECTS["documents"]
    assert report["actor_item_effects_full"] == SIXIAN_EFFECTS["full"]
    assert report["actor_item_effects_stored"] == SIXIAN_EFFECTS["stored"]
    assert report["actor_item_effects_unsupported"] == SIXIAN_EFFECTS["unsupported"]


# -- kiwee 深库补强 --------------------------------------------------------


def _kiwee_lookup():
    lookup = ca.default_kiwee_item_lookup()
    if lookup is None:
        pytest.skip("kiwee 深库未建（data/plugins/dnd5e/kiwee-data/kiwee.sqlite3 缺失）")
    return lookup


def test_kiwee_enriches_magic_ring_but_never_a_plain_dagger() -> None:
    lookup = _kiwee_lookup()
    ring = lookup("防护戒指")
    assert isinstance(ring, dict) and ring.get("bonusAc") == "+1"
    # 模糊命中会把「真冰碎片（匕首）」的 +3 AC 算到凡品匕首上——必须拒绝。
    assert lookup("匕首") is None
    assert lookup("皮甲") is None


def test_kiwee_bonus_ac_becomes_a_typed_change() -> None:
    lookup = _kiwee_lookup()
    found = lookup("防护戒指")
    changes = ca._kiwee_changes(found, set())
    keys = {(change["key"], change["mode"], change["value"]) for change in changes}
    assert ("system.attributes.ac.bonus", ca.EFFECT_MODE_NAMES and 2, 1) in keys
    assert ("system.bonuses.abilities.save", 2, 1) in keys


def _ring_index() -> "wp.ActorIndex":
    """一个最小角色 + 一件「防护戒指」的合成索引（不依赖样例包）。"""
    index = wp.ActorIndex()
    actor_id, item_id = "ACTOR0000000001", "ITEM000000000001"
    index.documents[actor_id] = {
        "_id": actor_id,
        "name": "测试角色",
        "type": "character",
        "items": [item_id],
        "system": {
            "abilities": {
                key: {"value": 10}
                for key in ("str", "dex", "con", "int", "wis", "cha")
            },
            "attributes": {"ac": {"flat": 10}, "hp": {"value": 10, "max": 10}},
            "details": {"level": 1},
        },
    }
    index.items[actor_id] = [
        {
            "_id": f"{actor_id}.{item_id}",
            "name": "防护戒指",
            "type": "equipment",
            "system": {
                "equipped": True,
                "quantity": 1,
                "weight": {"value": 0},
                "type": {"value": "ring"},
                "armor": {"value": None},
            },
        }
    ]
    return index


def test_kiwee_enrichment_lands_on_the_equipment_row() -> None:
    lookup = _kiwee_lookup()
    converted = ca.convert_world_actors(_ring_index(), item_lookup=lookup)
    assert converted["totals"]["effects"]["kiwee_enriched"] == 1
    sheet = converted["characters"][0]["card"]["sheet"]
    ring = next(row for row in sheet["equipment"] if row["name"] == "防护戒指")
    entries = ring.get("effects") or []
    assert len(entries) == 1
    assert entries[0]["origin"]["source"].startswith("kiwee:")
    keys = {change["key"] for change in entries[0]["changes"]}
    assert {"system.attributes.ac.bonus", "system.bonuses.abilities.save"} <= keys
    # 补强出来的 AC 真进派生值：10 + 1。
    assert _derived(sheet)["armorClass"] == 11


def test_kiwee_enrichment_skips_plain_gear() -> None:
    lookup = _kiwee_lookup()
    index = _ring_index()
    item = index.items["ACTOR0000000001"][0]
    item["name"] = "匕首"
    converted = ca.convert_world_actors(index, item_lookup=lookup)
    assert converted["totals"]["effects"]["kiwee_enriched"] == 0
    sheet = converted["characters"][0]["card"]["sheet"]
    assert not (sheet.get("equipment") or [{}])[0].get("effects")
    assert _derived(sheet)["armorClass"] == 10


# ---------------------------------------------------------------------------
# FVTT 物品文档（item document）保真
# ---------------------------------------------------------------------------


def test_equipment_rows_keep_full_item_documents(heroes):
    """装备行带规范化文档：type/system/activities/flags 都在，不只扁平行。"""
    sheet = _character(heroes.converted, "图伊勒")["card"]["sheet"]
    weapons = [row for row in sheet["equipment"] if (row.get("item") or {}).get("type") == "weapon"]
    assert weapons, "图伊勒应有武器行"
    doc = weapons[0]["item"]
    assert doc["id"] and doc["name"]
    system = doc["system"]
    assert isinstance(system, dict) and "damage" in system
    assert doc["activities"], "武器文档应保留 activities（攻击/伤害参数）"
    assert isinstance(doc.get("flags"), dict)
    # 非装备条目（职业/种族/子职/法术/专长）进 item_documents。
    documents = sheet.get("item_documents") or {}
    assert isinstance(documents, dict) and documents
    assert all(isinstance(value, dict) and value.get("type") for value in documents.values())


def test_item_document_activities_drive_weapon_row():
    """文档优先于扁平字段：activities 的攻击加值、伤害骰、属性、射程都生效。"""
    from dnd5e_plugin.effect_changes import weapon_row

    row = {
        "id": "test-sword",
        "name": "测试剑",
        "properties": [],
        "damage": {"dice": "1d4", "type": "slashing"},
        "item": {
            "id": "test-sword",
            "type": "weapon",
            "system": {
                "properties": ["finesse"],
                "damage": {"base": {"number": 2, "denomination": 6, "types": ["fire"]}},
                "range": {"value": 20, "long": 60},
                "activities": {
                    "dnd5eactivity000": {
                        "attack": {"bonus": 3, "ability": "finesse"},
                        "damage": {"parts": [{"formula": "3d8"}]},
                    }
                },
            },
        },
    }
    merged = weapon_row(row)
    assert merged["attack_bonus"] == 3
    assert merged["attack_ability"] == "finesse"
    assert "finesse" in merged["properties"]
    assert merged["damage"]["dice"] == "3d8"  # activities 覆盖文档伤害
    assert merged["range"]["normal_ft"] == 20
    assert merged["range"]["long_ft"] == 60


def test_legacy_card_without_item_document_is_unchanged():
    """没有 item / 没有效果视图时，weapon_row 返回原行副本（逐字节一致）。"""
    from dnd5e_plugin.effect_changes import weapon_row

    row = {
        "id": "old",
        "name": "旧剑",
        "properties": ["versatile"],
        "damage": {"dice": "1d8", "type": "slashing"},
    }
    merged = weapon_row(dict(row))
    assert merged == row
    assert merged is not row


def test_item_document_truncation_is_reported():
    """超限文档按层截断并留下可读标记，不静默丢数据。"""
    from fvtt_world_import import convert_actors as ca

    item = {
        "_id": "oversized",
        "name": "超大物品",
        "type": "loot",
        "system": {
            "description": {"value": "说" * 80000},
            "weight": 1,
            "price": {"value": 1},
        },
        "flags": {"huge": "x" * 40000},
    }
    doc = ca._item_document(item)
    assert doc["name"] == "超大物品"
    assert doc.get("_truncated"), "超限文档应标记截断层"
    size = len(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    assert size <= ca.ITEM_DOC_MAX_BYTES + 2048


def test_sixian_barkskin_ac_formula_is_consumed_by_armor_class(sixian) -> None:
    """样本里唯一的 ``system.attributes.ac.formula``（树肤术 ``"16"``）真的被消费。

    刀 5 之前它只是 stored（「已记录·暂无消费方」）；现在 ``armor_class`` 会读
    公式：纯数字公式直接当 AC 用，含骰式的才不掷、回退基础值。

    源包里这条树肤术 effect 是 ``disabled: true``（导入照实转写，激活交给
    引擎），所以下面先激活一份副本再验算——这正是「效果被打开时 AC 变成 16」
    的路径。
    """
    import copy

    from dnd5e_plugin.effect_changes import effective_sheet

    def _has_ac_formula(module: dict) -> bool:
        return any(
            str(change.get("key")) == "system.attributes.ac.formula"
            for entry in module["module"]["statblock"].get("effect_changes") or []
            for change in entry.get("changes") or []
        )

    statblock = next(
        (module["module"]["statblock"] for module in sixian.converted["npcs"] if _has_ac_formula(module)),
        None,
    )
    assert statblock is not None
    # 分级口径：导入器认的档 = 引擎镜像 schema 的档，公式现在是 full（有消费方）。
    assert ca.effect_key_tier("system.attributes.ac.formula") == "full"

    activated = copy.deepcopy(statblock)
    for entry in activated.get("effect_changes") or []:
        if str(entry.get("name")) == "Barkskin":
            entry["disabled"] = False
            entry["transfer"] = True
    view = effective_sheet(activated)
    formula_keys = [
        record["key"] for record in view.applied if str(record["key"]).endswith("attributes.ac.formula")
    ]
    assert formula_keys == ["system.attributes.ac.formula"]
    # 树肤术 = calc「custom」+ formula「16」：没有显式 AC 时 AC 就是 16。
    assert view.armor_class(13, explicit=False, dex_mod=1) == 16
    assert view.ac_formula == {"formula": "16", "value": 16, "reason": ""}
