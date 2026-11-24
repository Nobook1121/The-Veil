"""刀 3：效果光源（``effect.detail.light``）→ 地图棋子光源的插件侧胶水。

这一层是**数据通路的后半段**：导入器把 ``ATL.light.*`` 抽成 ``effect.light``，
施法时落进 ``effect.detail.light``，最后必须真的变成地图上的一盏灯。覆盖：

- :func:`effect_light_of`：单效果 / 多效果并集（半径取 max、颜色取第一条、
  ``enabled`` 任一为真）/ 没有光源声明时返回 ``None``（调用方据此熄灯）；
- :func:`sync_effect_light`：地图插件缺席、没有房间目录、角色没有绑定棋子时
  一律 ``skipped``——地图问题绝不炸掉法术结算。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
DND5E_DIR = REPO_ROOT / "data" / "plugins" / "dnd5e"
if str(DND5E_DIR) not in sys.path:
    sys.path.insert(0, str(DND5E_DIR))

from dnd5e_plugin import map_link  # noqa: E402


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
