"""M10：剧本 NPC → 5e 战斗者，以及战斗与地图棋子同步。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from trpg_server.plugins import runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"
VEIL_ENTRY = PLUGIN_ROOT / "veil-map" / "entry.py"


def _load_veil_map():
    spec = importlib.util.spec_from_file_location("veil_map_combat_link_test", VEIL_ENTRY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


veil_map = _load_veil_map()


@pytest.fixture()
def plugins():
    runtime.clear_plugin_runtime()
    reset_builtin_registry()
    registry = PluginRegistry(PLUGIN_ROOT).load()
    yield registry
    runtime.clear_plugin_runtime()
    reset_builtin_registry()


def _room_dir(tmp_path: Path) -> Path:
    room = tmp_path / "rooms" / "room1"
    room.mkdir(parents=True)
    info = {
        "id": "room1",
        "name": "战斗联动测试",
        "room_code": "ROOM1",
        "creator_id": "u1",
        "ruleset_id": "dnd5e",
        "members": [
            {
                "user_id": "u1",
                "username": "alice",
                "room_role": "owner",
                "status": "active",
                "is_active": True,
                "character_card": {"name": "Alice"},
            }
        ],
    }
    (room / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return room


def _scene(room_dir: Path, *, pc_cell=(0, 0)) -> None:
    state = veil_map._normalize_map({})
    state["scene_id"] = "default"
    state["revision"] = 1
    state["tokens"] = [
        {
            "id": "pc-alice",
            "name": "Alice",
            "kind": "pc",
            "owner_user_id": "u1",
            "combatant": "Alice",
            "cell_x": pc_cell[0],
            "cell_y": pc_cell[1],
            "x": 0,
            "y": 0,
            "w": 1,
            "h": 1,
            "color": "#c8a35a",
        }
    ]
    veil_map._save_map(
        room_dir,
        state,
        {"request_id": "init-scene", "action": "token.add", "ok": True, "revision": 1},
    )


def _combat(*, active: bool = True, turn: int = 1, hp: int = 27) -> dict:
    return {
        "id": "combat-1",
        "active": active,
        "round": 1,
        "turn": turn,
        "ruleset": "dnd5e",
        "order": ["Alice", "克拉格"],
        "combatants": {
            "Alice": {
                "name": "Alice",
                "is_player": True,
                "user_id": "u1",
                "hp": 10,
                "max_hp": 10,
                "initiative": 15,
                "budget": {"movement": 30},
            },
            "克拉格": {
                "name": "克拉格",
                "display_name": "克拉格",
                "is_player": False,
                "is_npc": True,
                "combatant_id": "klarg",
                "hp": hp,
                "max_hp": 27,
                "initiative": 12,
                "side": "enemy",
                "budget": {"movement": 30},
            },
        },
        "log": [],
    }


def _tokens(room_dir: Path) -> list[dict]:
    state, _source = veil_map.scene_store.load(room_dir)
    return state.get("tokens") or []


def _sync(room_dir: Path, combat: dict) -> dict:
    info = json.loads((room_dir / "info.json").read_text(encoding="utf-8"))
    return veil_map._MapService().sync_combat_tokens(room_dir, info, combat)


def test_combat_start_places_bound_npc_token(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    result = _sync(room_dir, _combat())

    assert result["status"] == "synced"
    assert result["changed"] is True
    assert len(result["placed"]) == 1
    token = next(t for t in _tokens(room_dir) if t["kind"] == "npc")
    assert token["combatant"] == "npc:klarg"
    assert token["combatant_name"] == "克拉格"
    assert token["combat"]["combat_id"] == "combat-1"
    assert token["combat"]["hp"] == 27
    assert token["combat"]["initiative"] == 12
    assert token["combat"]["side"] == "enemy"
    assert token["combat"]["current"] is True
    assert (token["cell_x"], token["cell_y"]) != (0, 0)


def test_hp_and_turn_sync_to_existing_token(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())
    result = _sync(room_dir, _combat(hp=9, turn=1))

    assert result["updated"] >= 1
    token = next(t for t in _tokens(room_dir) if t["kind"] == "npc")
    assert token["combat"]["hp"] == 9
    assert token["combat"]["current"] is True
    alice = next(t for t in _tokens(room_dir) if t["kind"] == "pc")
    assert alice["combat"]["hp"] == 10


def test_combat_position_writes_back_to_token(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())
    combat = _combat()
    combat["combatants"]["克拉格"]["position"] = {
        "scene_id": "default",
        "cell": {"x": 3, "y": 4},
    }
    result = _sync(room_dir, combat)

    assert result["changed"] is True
    token = next(t for t in _tokens(room_dir) if t["kind"] == "npc")
    assert (token["cell_x"], token["cell_y"]) == (3, 4)


def test_map_move_writes_position_into_combat(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())
    combat = _combat(turn=0)
    combat["order"] = ["克拉格", "Alice"]
    (room_dir / "state.json").write_text(
        json.dumps({"combat": combat}, ensure_ascii=False), encoding="utf-8"
    )
    state, _source = veil_map.scene_store.load(room_dir)
    token = next(t for t in state["tokens"] if t["kind"] == "npc")

    ok, code, _message = veil_map._apply_combat_cost(
        "room1", room_dir, state, token, 2, 2
    )
    assert ok is True
    assert code == ""
    saved = json.loads((room_dir / "state.json").read_text(encoding="utf-8"))
    position = saved["combat"]["combatants"]["克拉格"]["position"]
    assert position["cell"] == {"x": 2, "y": 2}
    assert position["scene_id"] == "default"


def test_retreat_status_removes_token(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())
    combat = _combat()
    combat["combatants"]["克拉格"]["status"] = "retreated"
    result = _sync(room_dir, combat)

    assert result["removed"] == 1
    assert all(token["kind"] == "pc" for token in _tokens(room_dir))



def test_combat_end_removes_npc_token_and_clears_pc_snapshot(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())
    result = _sync(room_dir, _combat(active=False))

    assert result["removed"] == 1
    tokens = _tokens(room_dir)
    assert all(token["kind"] == "pc" for token in tokens)
    alice = tokens[0]
    assert not alice.get("combat")
    assert alice["name"] == "Alice"


def test_removed_combatant_drops_its_token(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())
    combat = _combat()
    combat["order"] = ["Alice"]
    combat["combatants"].pop("克拉格")
    result = _sync(room_dir, combat)

    assert result["removed"] == 1
    assert all(token["kind"] == "pc" for token in _tokens(room_dir))


def test_no_scene_degrades_without_creating_map(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    result = _sync(room_dir, _combat())

    assert result["ok"] is True
    assert result["status"] == "skipped"
    assert result["reason"] == "no_scene"
    assert not (room_dir / "plugins" / "veil-map" / "scenes").exists()


def test_start_combat_places_token_through_ruleset_hook(tmp_path, plugins) -> None:
    """真实链路：core start_combat → dnd5e 模块桥接 → 地图服务放置棋子。"""
    from trpg_server.agents.tools import combat

    scenes = tmp_path / "scenarios" / "s1"
    scenes.mkdir(parents=True)
    (scenes / "scenario.json").write_text(
        json.dumps(
            {
                "id": "s1",
                "modules": [
                    {
                        "id": "npc_klarg",
                        "title": "NPC：克拉格",
                        "module_type": "npc",
                        "monster_id": "bugbear",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    context = SimpleNamespace(
        room_dir=room_dir,
        room_id="room1",
        config_dir=tmp_path / "config",
        scenarios_dir=tmp_path / "scenarios",
        characters_dir=tmp_path / "characters",
        room_info=lambda: {
            "id": "room1",
            "ruleset_id": "dnd5e",
            "scenario_id": "s1",
            "house_rules": {},
            "members": [
                {
                    "user_id": "u1",
                    "username": "alice",
                    "room_role": "owner",
                    "status": "active",
                    "is_active": True,
                    "character_card": {"name": "Alice"},
                }
            ],
        },
    )

    started = combat.start_combat(
        {
            "participants": [
                {
                    "module_id": "npc_klarg",
                    "name": "克拉格",
                    "is_npc": True,
                    "side": "enemy",
                }
            ]
        },
        context,
    )
    assert "error" not in started

    state = combat._load_combat(context)
    klarg = state["combatants"]["克拉格"]
    npc_token = next(t for t in _tokens(room_dir) if t["kind"] == "npc")
    assert npc_token["combatant"] == f"npc:{klarg['combatant_id']}"
    assert npc_token["combat"]["combat_id"] == state["id"]
    assert npc_token["combat"]["hp"] == 27
    assert npc_token["combat"]["initiative"] == klarg["initiative"]


def test_combat_end_cleans_other_scenes(tmp_path) -> None:
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _sync(room_dir, _combat())

    # 把 NPC 棋子挪到另一个场景，模拟战斗中切图；结束战斗后必须清掉孤儿。
    scene_state, _source = veil_map.scene_store.load(room_dir)
    npc = next(t for t in scene_state["tokens"] if t["kind"] == "npc")
    scene_state["tokens"] = [t for t in scene_state["tokens"] if t["kind"] == "pc"]
    scene_state["scene_id"] = "default"
    veil_map._save_map(
        room_dir,
        scene_state,
        {"request_id": "remove-active", "action": "token.delete", "ok": True, "revision": scene_state["revision"]},
    )
    other = veil_map._normalize_map({})
    other["scene_id"] = "other"
    other["revision"] = 1
    other["tokens"] = [npc]
    veil_map.scene_store.save(room_dir, other, activate=False)

    result = _sync(room_dir, _combat(active=False))
    assert result["status"] == "synced"
    assert result["removed"] >= 1
    reloaded = veil_map.scene_store.load_scene(room_dir, "other")
    assert reloaded is not None
    assert reloaded.get("tokens") == []


# ---------------------------------------------------------------------------
# 刀 3：效果光源 → 棋子自带光源（dnd5e map_link 的落地端）
# ---------------------------------------------------------------------------


def _info(room_dir: Path) -> dict:
    return json.loads((room_dir / "info.json").read_text(encoding="utf-8"))


def _revision(room_dir: Path) -> int:
    state, _source = veil_map.scene_store.load(room_dir)
    return int(state.get("revision") or 0)


def _pc_token(room_dir: Path, token_id: str = "pc-alice") -> dict:
    return next(token for token in _tokens(room_dir) if token.get("id") == token_id)


def _set_light(room_dir: Path, user_id: str, light):
    return veil_map._MapService().set_token_light_for_user(room_dir, _info(room_dir), user_id, light)


def _effect_light(**overrides) -> dict:
    light = {"bright_cells": 10, "dim_cells": 20, "color": "#ffcc00", "intensity": 0.5}
    light.update(overrides)
    return light


def test_effect_light_is_written_to_the_bound_token(tmp_path) -> None:
    """效果声明的光源真的落到该用户绑定的 PC 棋子上（并标明来源）。"""
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)

    result = _set_light(room_dir, "u1", _effect_light())

    assert result["status"] == "synced" and result["ok"] is True
    assert result["token_id"] == "pc-alice"
    stored = _pc_token(room_dir)["light"]
    assert (stored["bright_cells"], stored["dim_cells"]) == (10, 20)
    assert stored["color"] == "#ffcc00" and stored["intensity"] == 0.5
    # 这盏灯归「效果」管：玩家菜单里只读，效果移除时由服务端清。
    assert stored["source"] == "effect"


def test_effect_light_sync_is_idempotent(tmp_path, monkeypatch) -> None:
    """内容没变就既不写盘也不广播（战斗每回合都会走到这里）。"""
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    assert _set_light(room_dir, "u1", _effect_light())["status"] == "synced"
    revision = _revision(room_dir)

    broadcasts: list[int] = []
    monkeypatch.setattr(
        veil_map,
        "_broadcast_combat_sync",
        lambda info, state: broadcasts.append(int(state.get("revision") or 0)),
    )
    second = _set_light(room_dir, "u1", _effect_light())

    assert second["status"] == "unchanged"
    assert _revision(room_dir) == revision  # 没写盘
    assert broadcasts == []  # 没广播


def test_effect_light_none_clears_only_the_effect_light(tmp_path) -> None:
    """``light=None`` 熄灯；再熄一次是 ``unchanged``（不反复推 revision）。"""
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    _set_light(room_dir, "u1", _effect_light())

    cleared = _set_light(room_dir, "u1", None)

    assert cleared["status"] == "cleared"
    assert _pc_token(room_dir).get("light") is None
    revision = _revision(room_dir)
    assert _set_light(room_dir, "u1", None)["status"] == "unchanged"
    assert _revision(room_dir) == revision


def test_effect_light_skips_when_no_token_is_bound(tmp_path) -> None:
    """没有绑定的棋子 → ``no_token``（绝不凭空造一个棋子出来）。"""
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    before = len(_tokens(room_dir))
    revision = _revision(room_dir)

    result = _set_light(room_dir, "u2", _effect_light())

    assert result["status"] == "skipped" and result["reason"] == "no_token"
    assert len(_tokens(room_dir)) == before
    assert _revision(room_dir) == revision


def test_effect_light_never_blows_out_the_players_torch(tmp_path) -> None:
    """玩家自己点的火把（``source=manual`` / 旧数据）不被法术光源覆盖或清掉。"""
    room_dir = _room_dir(tmp_path)
    _scene(room_dir)
    state = veil_map._normalize_map(veil_map.scene_store.load(room_dir)[0])
    token = next(item for item in state["tokens"] if item["id"] == "pc-alice")
    token["light"] = {"bright_cells": 4, "dim_cells": 8, "color": "#ffaa00"}
    state = veil_map._save_map(
        room_dir,
        state,
        {"request_id": "player-torch", "action": "token.light"},
    )
    assert _pc_token(room_dir)["light"]["source"] == "manual"
    revision = _revision(room_dir)

    blocked = _set_light(room_dir, "u1", _effect_light())
    assert blocked["status"] == "skipped" and blocked["reason"] == "manual_light"
    torch = _pc_token(room_dir)["light"]
    assert (torch["bright_cells"], torch["source"]) == (4, "manual")
    assert _revision(room_dir) == revision

    # 效果到期（light=None）也不能顺手把玩家的火把吹灭。
    end = _set_light(room_dir, "u1", None)
    assert end["status"] == "skipped" and end["reason"] == "manual_light"
    assert _pc_token(room_dir)["light"]["bright_cells"] == 4
