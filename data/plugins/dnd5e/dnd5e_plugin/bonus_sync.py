"""战斗推进时的「可选加值重置粒度」清零点（``each-turn`` / ``each-round``）。

接线点是 ``combat.Dnd5eCombatRules.on_combat_saved``：核心每次战斗状态落盘都会调用它
（``trpg_server.agents.tools.combat._save_combat``），而它是**唯一**同时拿得到
「战斗推进结果」和「房间上下文（能读/写角色卡）」的既有钩子。同级钩子里
``start_turn`` / ``end_turn`` / ``on_round_end`` 拿不到房间上下文（调度器
``TurnScheduler`` 只传 ``combat`` / ``combatant``），``persist_combatant`` 只拿得到
单个战斗者的卡，都不够。

**为什么还要一份进度记录（读一遍 ``combat`` 就能确认的事，不猜）**：

- ``combat`` 里只有**当前**位置：``round`` / ``turn``（``start_combat`` 写入、
  ``TurnScheduler.advance`` 推进），外加 ``order`` / ``combatants`` / ``log``；
- 它**没有**「上一位置」「是否有人结束过回合」「是否跨轮」这类历史字段：一次落盘
  本身看不出边界发生过。``_advance`` 里的 ``round_before`` / ``actor_before`` 只是
  局部变量、不落盘；``_area_turn_starts`` 是「回合开始」队列，而且在
  ``_save_combat`` 开头就被 ``pop`` 掉，钩子看不到。

所以这里把「上次处理到的位置」记在房间自己的插件目录
``plugins/dnd5e/optional-bonus-progress.json``（与 ``house_rule_profiles`` 的房间
档案同一约定：插件自有状态放 ``plugins/<ruleset>/``，不往 ``combat`` 里塞字段、
不往卡面塞标记），比对当前位置得出边界：

- ``round`` 变大 → **跨轮**：清 ``reset="round"`` 的条目；
- 当前行动者变了（或 ``round`` 变大）→ **有人结束过回合**：清 ``reset="turn"`` 的条目。

两种都会清（跨轮必然包含一次回合结束）：``each-turn`` 上游的口径就是「每个回合
重置一次」，跨轮那一刻当然也重置。

战斗的第一次落盘只记位置、不清卡：没有上一次的位置可比，宁可少清一次（少恢复
不会多给），也不去猜历史。位置没变时直接返回、不写盘——一次推进只写一次。

卡面只碰 ``optional_bonus_used`` / ``optional_bonus_reset``（见 ``checks``）：
没有次数概念的加值全程不写键、不扣、不限，这里也不会为它建任何键。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

from dnd5e_plugin.checks import reset_optional_bonus_usage

logger = logging.getLogger(__name__)

RULESET_ID = "dnd5e"
#: 插件自有的「上一次处理到的战斗位置」记录（房间目录下）。
PROGRESS_FILENAME = "optional-bonus-progress.json"
PROGRESS_SCHEMA_VERSION = 1


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _text(value: Any) -> str:
    return str(value or "").strip()


def _progress_path(room_dir: Any) -> Path:
    return Path(room_dir) / "plugins" / RULESET_ID / PROGRESS_FILENAME


def read_progress(room_dir: Any) -> dict[str, Any]:
    """读「上次处理到的位置」；读不到（没写过 / 坏文件）当成从没处理过。"""
    try:
        from trpg_server.json_store import read_json

        data = read_json(_progress_path(room_dir), default={})
    except Exception:  # noqa: BLE001 - 进度不可读按「第一次见到这场战斗」处理
        return {}
    return dict(data) if isinstance(data, Mapping) else {}


def write_progress(room_dir: Any, payload: Mapping[str, Any]) -> None:
    """写回位置记录（原子写）。失败只记日志：宁可下次重清，也不能打掉战斗落盘。"""
    try:
        from trpg_server.json_store import write_json_atomic

        path = _progress_path(room_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(
            path,
            {
                "schema_version": PROGRESS_SCHEMA_VERSION,
                **{str(key): value for key, value in dict(payload).items()},
            },
        )
    except Exception:  # noqa: BLE001 - 见 docstring
        logger.warning("dnd5e optional bonus progress write failed", exc_info=True)


def position_of(combat: Any) -> dict[str, Any] | None:
    """战斗快照里的当前位置 → ``{"round", "turn", "actor"}``；读不出来返回 ``None``。

    ``actor`` 是「当前行动者的名字」：只看 ``round`` / ``turn`` 的数值不够——
    ``join_combat`` 会把新战斗者按先攻插进 ``order`` 并同步挪 ``turn``，那一次
    位置数值变了但**没有任何人结束回合**，用行动者名字就能把这种情况排除掉。
    """
    if not isinstance(combat, Mapping):
        return None
    round_raw = combat.get("round")
    turn_raw = combat.get("turn")
    if round_raw in (None, "") or turn_raw in (None, ""):
        return None
    turn = _as_int(turn_raw, 0)
    order = combat.get("order")
    order = order if isinstance(order, list) else []
    actor = _text(order[turn]) if 0 <= turn < len(order) else ""
    return {"round": max(1, _as_int(round_raw, 1)), "turn": max(0, turn), "actor": actor}


def boundaries_of(previous: Mapping[str, Any], current: Mapping[str, Any]) -> tuple[bool, bool]:
    """``(有人结束过回合, 跨轮)``：上一次处理到的位置 → 当前位置。"""
    previous_round = _as_int(previous.get("round"), 0)
    round_ended = _as_int(current.get("round"), previous_round) > previous_round
    actor_changed = _text(previous.get("actor")) != _text(current.get("actor"))
    return (round_ended or actor_changed), round_ended


def reset_for_advance(context: Any, combat: Any) -> dict[str, Any]:
    """战斗落盘后按推进结果清掉「每回合 / 每轮」恢复的可选加值次数。

    返回一份可读状态（``status`` 是 ``primed`` / ``unchanged`` / ``advanced`` /
    ``cleared`` / ``skipped``）。任何一步失败都只记日志、返回状态：次数恢复失败
    绝不能影响战斗落盘。
    """
    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return {"ok": True, "status": "skipped", "reason": "no_room"}
    current = position_of(combat)
    if current is None:
        # 战斗快照里没有 round/turn（结构残缺或不是战斗状态）：如实跳过，不清任何卡。
        return {"ok": True, "status": "skipped", "reason": "no_position"}
    combat_id = _text(combat.get("id"))
    previous = read_progress(room_dir)
    if _text(previous.get("combat_id")) != combat_id:
        # 第一次见到这场战斗：只记起点。没有上一次位置可比，不猜。
        write_progress(room_dir, {"combat_id": combat_id, **current})
        return {"ok": True, "status": "primed", "reason": "first_save", "to": current}
    turn_ended, round_ended = boundaries_of(previous, current)
    if not (turn_ended or round_ended):
        return {"ok": True, "status": "unchanged", "reason": "", "to": current}
    cleared = _clear_cards(context, combat, turn_ended=turn_ended, round_ended=round_ended)
    # 先清卡、后记位置：中途出错时下次只会重清（幂等），不会漏清。
    write_progress(room_dir, {"combat_id": combat_id, **current})
    return {
        "ok": True,
        "status": "cleared" if cleared else "advanced",
        "reason": "",
        "turn_ended": turn_ended,
        "round_ended": round_ended,
        "cards": cleared,
        "from": previous,
        "to": current,
    }


def player_cards(info: Any, combat: Any) -> list[dict[str, Any]]:
    """战斗里**玩家**战斗者对应的角色卡（按 ``user_id`` 对齐房间成员）。

    NPC / 怪物没有角色卡，跳过；卡是只读副本或成员没绑卡时也不进这个列表。
    """
    members = info.get("members") if isinstance(info, Mapping) else None
    by_user: dict[str, dict[str, Any]] = {}
    for member in members if isinstance(members, list) else []:
        if isinstance(member, dict):
            by_user[_text(member.get("user_id"))] = member
    combatants = combat.get("combatants") if isinstance(combat, Mapping) else None
    if not isinstance(combatants, Mapping):
        return []
    cards: list[dict[str, Any]] = []
    seen: set[int] = set()
    for combatant in combatants.values():
        if not isinstance(combatant, Mapping) or not combatant.get("is_player"):
            continue
        user_id = _text(combatant.get("user_id"))
        if not user_id:
            continue
        member = by_user.get(user_id)
        card = member.get("character_card") if member else None
        if not isinstance(card, dict) or id(card) in seen:
            continue
        seen.add(id(card))
        cards.append(card)
    return cards


def _clear_cards(
    context: Any,
    combat: Mapping[str, Any],
    *,
    turn_ended: bool,
    round_ended: bool,
) -> int:
    """按粒度清掉战斗参加者卡面上的已用次数；返回真的被清过的卡数。"""
    reader = getattr(context, "room_info", None)
    if not callable(reader):
        return 0
    try:
        info = reader()
    except Exception:  # noqa: BLE001 - 读不到房间快照就不清（下次推进还有机会）
        logger.warning("dnd5e optional bonus: room_info unreadable", exc_info=True)
        return 0
    if not isinstance(info, dict):
        return 0
    touched = 0
    for card in player_cards(info, combat):
        if reset_optional_bonus_usage(card, turn_ended=turn_ended, round_ended=round_ended):
            touched += 1
    if touched:
        _save_cards(context, info)
    return touched


def _save_cards(context: Any, info: dict[str, Any]) -> None:
    """把改过的房间快照写回 ``info.json``（与工具层写卡面同一条通路）。"""
    room_dir = getattr(context, "room_dir", None)
    try:
        from trpg_server import room_rules

        room_rules.save_room_info(room_dir, info)
    except Exception:  # noqa: BLE001 - 写回失败只让这次少恢复，不能打掉战斗
        logger.warning("dnd5e optional bonus reset: card write-back failed", exc_info=True)


__all__ = [
    "PROGRESS_FILENAME",
    "boundaries_of",
    "player_cards",
    "position_of",
    "read_progress",
    "reset_for_advance",
    "write_progress",
]
