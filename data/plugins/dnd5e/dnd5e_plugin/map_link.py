"""dnd5e 战斗/效果与 veil-map 棋子同步的插件侧胶水。

核心只按规则集调用 ``on_combat_saved`` / 房间法术入口；地图插件是否加载、
当前房间是否有地图都由这里探测。地图不可用时返回可读状态，不阻断战斗或法术。

两条通路：

- :func:`sync_combat_tokens`：战斗状态（HP / 先攻 / 站位）→ 棋子；
- :func:`sync_effect_light`：角色身上效果声明的光源（``detail.light``，来自
  FVTT ``ATL.light.*``）→ 该角色绑定的棋子自带光源。效果移除/到期后这条通路
  写入 ``None``，棋子上的光随之熄灭。
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

logger = logging.getLogger(__name__)

#: 效果光源里参与并集运算的半径字段（其它字段各有各的合并规则）。
_LIGHT_RADIUS_KEYS = ("bright_cells", "dim_cells")


def _map_service() -> Any | None:
    try:
        from trpg_server.plugins.runtime import get_service

        return get_service("veil-map", "map_service")
    except Exception:  # noqa: BLE001 - 核心未安装插件运行期时静默降级
        return None


def _room_context(context: Any) -> tuple[Any, dict[str, Any]]:
    """取出 ``(room_dir, room_info)``；缺任何一项时返回 ``(None, {})``。"""
    room_dir = getattr(context, "room_dir", None)
    room_info = getattr(context, "room_info", None)
    info = room_info() if callable(room_info) else room_info
    return room_dir, info if isinstance(info, dict) else {}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _effect_light(effect: Any) -> dict[str, Any] | None:
    """单个效果实例声明的光源（``detail.light``）；没声明返回 ``None``。"""
    if not isinstance(effect, Mapping):
        return None
    detail = effect.get("detail")
    if not isinstance(detail, Mapping):
        return None
    light = detail.get("light")
    return dict(light) if isinstance(light, Mapping) and light else None


def effect_light_of(holder: Any) -> dict[str, Any] | None:
    """把角色身上所有效果声明的光源合成一束；没有效果声明光源返回 ``None``。

    并集规则（与「多个发光效果叠在一起」的直觉一致，且对乘法/覆盖顺序不敏感）：

    - ``bright_cells`` / ``dim_cells``：取**最大**（谁的光大听谁的）；
    - ``color``：取**第一个**声明了颜色的效果（先挂上的光源定色，避免同一束
      光每回合换色）；
    - ``intensity``：取**最大**（最亮的那个决定亮度）；
    - ``angle`` / ``rotation``：取**第一条有值**的（锥形光朝向不能靠 max 合成）；
    - ``animation``：取**第一条有值**的（同色同理，只透传不改观感）；
    - ``enabled``：只要有一个 ``True`` 就是 ``True``；
    - ``dim_cells`` 最后仍按「不得小于 ``bright_cells``」夹一次。

    ``None`` 的语义是「这个角色现在不该有法术光源」。调用方据此**清掉**棋子
    上的效果光源（玩家手点的火把不在此列，见 ``veil-map.set_token_light_for_user``）。
    """
    effects = holder.get("effects") if isinstance(holder, Mapping) else None
    merged: dict[str, Any] = {}
    enabled = False
    seen = False
    for effect in effects if isinstance(effects, list) else []:
        light = _effect_light(effect)
        if light is None:
            continue
        seen = True
        if light.get("enabled", True):
            enabled = True
        for key in _LIGHT_RADIUS_KEYS:
            value = _number(light.get(key))
            if value is None:
                continue
            current = _number(merged.get(key))
            if current is None or value > current:
                merged[key] = int(value)
        intensity = _number(light.get("intensity"))
        if intensity is not None:
            current_intensity = _number(merged.get("intensity"))
            if current_intensity is None or intensity > current_intensity:
                merged["intensity"] = intensity
        for key in ("color", "angle", "rotation", "animation"):
            if merged.get(key) is not None:
                continue
            value = light.get(key)
            if value in (None, ""):
                continue
            merged[key] = value
    if not seen or not enabled:
        return None
    bright = int(_number(merged.get("bright_cells")) or 0)
    dim = int(_number(merged.get("dim_cells")) or 0)
    if bright <= 0 and dim <= 0:
        # 有 ``detail.light`` 但没有半径 = 不是光源（导入器也按这个口径丢弃）。
        return None
    merged["bright_cells"] = bright
    merged["dim_cells"] = max(bright, dim)
    merged["enabled"] = True
    return merged


def sync_effect_light(context: Any, holder: Any) -> dict[str, Any]:
    """把 :func:`effect_light_of` 的结果写到该角色绑定的地图棋子上。

    与 :func:`sync_combat_tokens` 同款降级：没有地图插件 / 没有房间目录 / 角色
    没有绑定的棋子都返回 ``status=skipped``，**绝不**中断战斗或法术结算。
    """
    if not isinstance(holder, Mapping):
        return {"ok": True, "status": "skipped", "reason": "no_holder"}
    room_dir, info = _room_context(context)
    if not room_dir:
        return {"ok": True, "status": "skipped", "reason": "no_room"}
    user_id = str(holder.get("user_id") or holder.get("owner_user_id") or "").strip()
    if not user_id:
        return {"ok": True, "status": "skipped", "reason": "no_user"}
    service = _map_service()
    if service is None or not callable(getattr(service, "set_token_light_for_user", None)):
        return {"ok": True, "status": "skipped", "reason": "map_plugin_missing"}
    try:
        return service.set_token_light_for_user(room_dir, info, user_id, effect_light_of(holder))
    except Exception:  # noqa: BLE001 - 棋子光源同步失败不能影响战斗/法术成立
        logger.warning("dnd5e_effect_light_sync_failed", exc_info=True)
        return {"ok": False, "status": "error", "error": "地图棋子光源同步失败。"}


def sync_combat_tokens(context: Any, combat: Any) -> dict[str, Any]:
    """把战斗者状态同步到当前地图棋子；失败只记日志，不影响战斗。"""
    if not isinstance(combat, dict) or not combat.get("id"):
        return {"ok": True, "status": "skipped", "reason": "no_combat"}
    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return {"ok": True, "status": "skipped", "reason": "no_room"}
    service = _map_service()
    if service is None or not callable(getattr(service, "sync_combat_tokens", None)):
        return {"ok": True, "status": "skipped", "reason": "map_plugin_missing"}
    room_info = getattr(context, "room_info", None)
    info = room_info() if callable(room_info) else room_info
    try:
        return service.sync_combat_tokens(room_dir, info if isinstance(info, dict) else {}, combat)
    except Exception:  # noqa: BLE001 - 棋子同步失败不能影响战斗成立
        logger.warning("dnd5e_map_token_sync_failed", exc_info=True)
        return {"ok": False, "status": "error", "error": "地图棋子同步失败。"}


def sync_combat_effect_lights(context: Any, combat: Any) -> dict[str, Any]:
    """战斗落盘后，按战斗者的效果声明同步各自棋子的光源。

    只对**玩家**战斗者做（NPC 棋子没有 ``owner_user_id``，地图服务会返回
    ``no_token``，提前跳过省一次读盘）。返回汇总状态，失败不抛。
    """
    if not isinstance(combat, Mapping):
        return {"ok": True, "status": "skipped", "reason": "no_combat"}
    combatants = combat.get("combatants")
    if not isinstance(combatants, Mapping):
        return {"ok": True, "status": "skipped", "reason": "no_combat"}
    results: list[dict[str, Any]] = []
    for name, combatant in combatants.items():
        if not isinstance(combatant, Mapping) or not combatant.get("is_player"):
            continue
        status = sync_effect_light(context, combatant)
        results.append({"name": str(name), **status})
    changed = [row for row in results if row.get("status") in {"synced", "cleared"}]
    return {
        "ok": all(row.get("ok", True) for row in results),
        "status": "synced" if changed else "skipped",
        "reason": "" if changed else "no_effect_light",
        "tokens": results,
    }


__all__ = [
    "effect_light_of",
    "sync_combat_effect_lights",
    "sync_combat_tokens",
    "sync_effect_light",
]
