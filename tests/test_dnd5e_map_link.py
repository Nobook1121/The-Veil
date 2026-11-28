"""刀 3：效果光源（``effect.detail.light``）→ 地图棋子光源的插件侧胶水。

这一层是**数据通路的后半段**：导入器把 ``ATL.light.*`` 抽成 ``effect.light``，
施法时落进 ``effect.detail.light``，最后必须真的变成地图上的一盏灯。覆盖：

- :func:`effect_light_of`：单效果 / 多效果并集（半径取 max、颜色取第一条、
  ``enabled`` 任一为真）/ 没有光源声明时返回 ``None``（调用方据此熄灯）；
- :func:`sync_effect_light`：地图插件缺席、没有房间目录、角色没有绑定棋子时
  一律 ``skipped``——地图问题绝不炸掉法术结算。

**接线点**（后半段）：光源同步不只挂在战斗落盘（``on_combat_saved``）上——换卡/
绑卡重设 ``character_state``（效果清空）与工具路径摘效果之后，也要当场对齐棋子
光源；地图移动那种持锁落盘（``skip_combat_map_sync``）必须继续跳过。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trpg_server import room_spells
from trpg_server.plugins import runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry
from trpg_server.room_ops.cards import _bind_character, _sync_bound_card_effect_light

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"
DND5E_DIR = PLUGIN_ROOT / "dnd5e"
if str(DND5E_DIR) not in sys.path:
    sys.path.insert(0, str(DND5E_DIR))

from dnd5e_plugin import map_link  # noqa: E402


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


def _effect(light, *, name: str = "Faerie Fire") -> dict:
    """一条效果实例：数值修正只在 ``changes``，光源在 ``detail.light``。"""
    detail: dict = {"label": name, "timing_only": True}
    if light is not None:
        detail["light"] = dict(light)
    return {"id": f"eff-{name}", "name": name, "detail": detail}


def test_effect_light_of_single_effect() -> None:
    holder = {
        "name": "皮普",
        "effects": [
            _effect(
                {
                    "bright_cells": 10,
                    "dim_cells": 20,
                    "color": "#ffcc00",
                    "intensity": 0.5,
                    "angle": 360,
                    "rotation": 0,
                    "enabled": True,
                }
            )
        ],
    }
    assert map_link.effect_light_of(holder) == {
        "bright_cells": 10,
        "dim_cells": 20,
        "color": "#ffcc00",
        "intensity": 0.5,
        "angle": 360,
        "rotation": 0,
        "enabled": True,
    }


def test_effect_light_of_unions_multiple_effects() -> None:
    """多效果并集：半径取 max、颜色取第一条、``enabled`` 任一为真。"""
    holder = {
        "name": "皮普",
        "effects": [
            _effect({"bright_cells": 5, "dim_cells": 5, "color": "#ffcc00"}, name="Faerie Fire"),
            _effect({"bright_cells": 20, "dim_cells": 10, "color": "#00ff00"}, name="Light"),
            # 没有光源声明的效果不参与并集（不能把光「乘没」或「清掉」）。
            _effect(None, name="Hold Person"),
            _effect({"enabled": False, "bright_cells": 0, "dim_cells": 0}, name="Darkness"),
        ],
    }
    light = map_link.effect_light_of(holder)
    assert light is not None
    # 半径取最大：bright 20 / dim max(5, 10) = 10 → 不小于 bright → 20。
    assert (light["bright_cells"], light["dim_cells"]) == (20, 20)
    # 颜色取第一条声明了颜色的效果（先挂上的定色，不每回合换色）。
    assert light["color"] == "#ffcc00"
    assert light["enabled"] is True


def test_effect_light_of_returns_none_without_a_light() -> None:
    """没有任何效果声明光源 → ``None``（调用方据此把棋子上的法术光源清掉）。"""
    assert map_link.effect_light_of({"name": "皮普", "effects": []}) is None
    assert map_link.effect_light_of({"name": "皮普", "effects": [_effect(None)]}) is None
    assert map_link.effect_light_of({"name": "皮普"}) is None
    # 有 ``detail.light`` 但全部 ``enabled=False``，或没有半径：不是光源。
    assert map_link.effect_light_of({"effects": [_effect({"bright_cells": 10, "enabled": False})]}) is None
    assert map_link.effect_light_of({"effects": [_effect({"bright_cells": 0, "dim_cells": 0})]}) is None


def test_sync_effect_light_degrades_silently_without_a_map() -> None:
    """地图缺席不阻断法术：没有房间目录 / 没有绑定用户都只是 ``skipped``。"""
    holder = {"name": "皮普", "user_id": "u1", "effects": [_effect({"bright_cells": 10})]}
    # 完全没有上下文。
    status = map_link.sync_effect_light(None, holder)
    assert status["ok"] is True and status["status"] == "skipped"
    assert status["reason"] == "no_room"
    # 有房间目录但地图插件没注册（测试进程里没有 veil-map 服务）。
    status = map_link.sync_effect_light(SimpleNamespace(room_dir=REPO_ROOT, room_info={}), holder)
    assert status["status"] == "skipped"
    assert status["reason"] == "map_plugin_missing"
    # 没有用户绑定：连地图都不必读。
    no_user = map_link.sync_effect_light(
        SimpleNamespace(room_dir=REPO_ROOT, room_info={}), {"name": "克拉格", "effects": []}
    )
    assert no_user["reason"] == "no_user"


def test_sync_combat_effect_lights_only_walks_player_combatants() -> None:
    """战斗落盘后的光源同步只对玩家战斗者做（NPC 棋子没有 owner，跳过）。"""
    combat = {
        "id": "combat-1",
        "combatants": {
            "Alice": {"name": "Alice", "is_player": True, "user_id": "u1", "effects": []},
            "克拉格": {"name": "克拉格", "is_player": False, "hp": 27},
        },
    }
    summary = map_link.sync_combat_effect_lights(SimpleNamespace(room_dir=None, room_info={}), combat)
    assert summary["ok"] is True
    assert [row["name"] for row in summary["tokens"]] == ["Alice"]
    # 没有房间目录 → 没有棋子被写过，汇总如实说「跳过」。
    assert summary["status"] == "skipped"
    assert map_link.sync_combat_effect_lights(None, {})["reason"] == "no_combat"


# ---------------------------------------------------------------------------
# 接线点：光源同步不止「战斗落盘」这一条路
# ---------------------------------------------------------------------------
class _FakeMapService:
    """只记录调用的假地图服务：验证钩子到底有没有走到地图这一步。

    真正的写盘/广播幂等由地图插件自己保证（``veil-map`` 的
    ``_set_token_light_for_user``：内容没变返回 ``unchanged``），这里只看
    「有没有向地图提出请求」。
    """

    def __init__(self) -> None:
        self.lights: list[tuple[str, dict | None]] = []
        self.tokens: list[str] = []

    def set_token_light_for_user(self, room_dir, info, user_id, light):
        self.lights.append((str(user_id), None if light is None else dict(light)))
        return {"ok": True, "status": "synced" if light is not None else "cleared"}

    def sync_combat_tokens(self, room_dir, info, combat):
        self.tokens.append(str(combat.get("id") or ""))
        return {"ok": True, "status": "synced"}


def _combat_with_a_lit_player() -> dict:
    """一场战斗：玩家 Alice 身上挂着带光源的效果（Faerie Fire 那种）。"""
    return {
        "id": "combat-1",
        "active": True,
        "round": 1,
        "turn": 0,
        "order": ["Alice", "Goblin"],
        "ruleset": "dnd5e",
        "log": [],
        "combatants": {
            "Alice": {
                "name": "Alice",
                "is_player": True,
                "side": "player",
                "user_id": "u1",
                "effects": [_effect({"bright_cells": 10, "dim_cells": 20})],
            },
            "Goblin": {"name": "Goblin", "is_player": False, "side": "enemy"},
        },
    }


def test_locked_combat_save_still_skips_the_map_sync(tmp_path, plugins) -> None:
    """地图移动的持锁落盘（``skip_combat_map_sync``）必须继续一次地图调用都不发。"""
    service = _FakeMapService()
    runtime.register_service("veil-map", "map_service", service)
    locked = SimpleNamespace(room_dir=tmp_path, room_info=lambda: {}, skip_combat_map_sync=True)

    _plugin().combat.on_combat_saved(_combat_with_a_lit_player(), context=locked)

    assert service.lights == [] and service.tokens == []
    # 同一场战斗用普通上下文落盘时照常同步——上面的「空」不是别的原因造成的。
    normal = SimpleNamespace(room_dir=tmp_path, room_info=lambda: {})
    _plugin().combat.on_combat_saved(_combat_with_a_lit_player(), context=normal)
    assert service.tokens == ["combat-1"]
    assert [row[0] for row in service.lights] == ["u1"]


def test_rebinding_a_card_turns_the_effect_light_off_without_a_combat_save(tmp_path, plugins) -> None:
    """换卡/绑卡会重设 ``character_state``（效果清空）→ 棋子上的效果光源当场熄。

    这条路径不经过 ``on_combat_saved``（不起战斗、不落战斗），所以光源必须在绑卡
    这一次调用里就对齐；否则``上一条命``的光要留到下一次战斗落盘才灭。
    """
    service = _FakeMapService()
    runtime.register_service("veil-map", "map_service", service)
    info = {"id": "room-bind", "ruleset_id": "dnd5e", "members": []}
    member = {
        "user_id": "u1",
        "username": "Alice",
        "character_card": _plugin().schema.pack({"id": "card-old", "name": "Alice", "level": 3}),
        "character_state": {
            "current_hp": 10,
            "max_hp": 10,
            "effects": [_effect({"bright_cells": 10, "dim_cells": 20})],
        },
    }
    info["members"].append(member)

    # 前置：这盏法术光正亮在她的棋子上（地图服务记到了这次写入）。
    room_spells.sync_effect_lights(
        tmp_path, info, room_spells.effect_light_holders([member])
    )
    assert service.lights[-1][0] == "u1"
    assert service.lights[-1][1] is not None

    # 换一张卡：``character_state`` 被重设成初始值，效果实例随之清空。
    assert _bind_character(member, _plugin().schema.pack({"id": "card-new", "name": "Alice", "level": 3}), info=info)
    assert not member["character_state"].get("effects")

    _sync_bound_card_effect_light(tmp_path, info, member)

    # 最后一条请求是「熄灯」（``light=None``），且全程没有战斗落盘参与。
    assert service.lights[-1] == ("u1", None)
    assert service.tokens == []


def test_effect_light_holders_follow_the_member_state() -> None:
    """成员 → 最小 holder：只带 ``user_id`` 与当前效果集合（没有就空列表）。"""
    holders = room_spells.effect_light_holders(
        [
            {"user_id": "u1", "username": "Alice", "character_state": {"effects": [_effect({"bright_cells": 10})]}},
            {"user_id": "u2", "username": "Borin", "character_state": {}},
            {"user_id": "u3", "username": "NoCard"},
            "不是成员",
        ]
    )
    assert [holder["user_id"] for holder in holders] == ["u1", "u2", "u3"]
    assert map_link.effect_light_of(holders[0]) is not None
    # 没有效果集合 = 没有光源：下游据此把棋子上的法术光清掉。
    assert map_link.effect_light_of(holders[1]) is None


def test_sync_effect_lights_is_silent_without_a_map_plugin(tmp_path, plugins) -> None:
    """没有地图插件时新入口静默通过（不抛、不写任何东西）。"""
    info = {"id": "room-no-map", "ruleset_id": "dnd5e", "members": []}
    member = {
        "user_id": "u1",
        "username": "Alice",
        "character_state": {"effects": [_effect({"bright_cells": 10})]},
    }
    info["members"].append(member)

    # 测试进程里没有注册 veil-map 服务：这条调用必须只是「什么也没做」。
    room_spells.sync_effect_lights(tmp_path, info, room_spells.effect_light_holders([member]))
    _sync_bound_card_effect_light(tmp_path, info, member)


def test_sync_effect_lights_skips_rulesets_without_light_support(tmp_path) -> None:
    """规则集没有光源能力（CoC7 / 未注册）时也不炸：调用方不用自己兜异常。"""
    info = {"id": "room-coc", "ruleset_id": "coc7", "members": []}
    member = {"user_id": "u1", "username": "调查员", "character_state": {"effects": []}}

    room_spells.sync_effect_lights(tmp_path, info, room_spells.effect_light_holders([member]))
