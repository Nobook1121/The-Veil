"""房间侧的预设角色卡：初始化、绑定 / 解绑、数值同步。

数据形状与三层关系见 :mod:`trpg_server.preset_characters`；这里只做**房间内**
的动作（需要清洗角色卡、初始化资源状态、清空成员卡），因此放在 ``room_ops`` 里。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from trpg_server import preset_characters
from trpg_server.preset_characters import PRESET_BOUND_USER_FIELD
from trpg_server.preset_characters import PRESET_CARD_ID_FIELD
from trpg_server.preset_characters import PRESET_CHARACTERS_KEY
from trpg_server.room_ops.cards import _bind_character
from trpg_server.room_ops.storage import _get_scenarios_dir


class PresetCardError(ValueError):
    """预设卡绑定失败；路由据此给出可读的 400/403/404/409。"""

    def __init__(self, message: str, *, status: int = 400, code: str = "preset_card_error", **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra


def load_scenario_presets(scenario_id: Any, scenario_version: Any = None) -> list[dict[str, Any]]:
    """读剧本的预设卡（剧本不存在/读取失败时返回空列表，绝不抛）。"""
    target = str(scenario_id or "").strip()
    if not target:
        return []
    try:
        from trpg_server.scenario_store import load_scenario_by_id

        _, scenario = load_scenario_by_id(
            _get_scenarios_dir(),
            target,
            scenario_version=scenario_version,
        )
    except Exception:  # noqa: BLE001 - 剧本读不出来按「没有预设卡」处理
        return []
    return preset_characters.normalize_preset_characters(
        (scenario or {}).get(PRESET_CHARACTERS_KEY)
    )


def ensure_room_presets(info: dict[str, Any]) -> bool:
    """房间还没有预设卡时，从剧本深拷贝一份进来；返回是否改动。

    建房间时会调用一次；老房间（本功能上线前建的）在首次进房 / 首次管理时补上，
    因此不需要迁移脚本。房间已经有 ``preset_characters``（哪怕是空列表，表示房主
    已经清过）时不再覆盖——否则被改过的数值会在每次进房时被剧本原值重置。
    """
    if not isinstance(info, dict):
        return False
    if PRESET_CHARACTERS_KEY in info:
        return False
    entries = preset_characters.room_preset_entries(
        {"preset_characters": load_scenario_presets(info.get("scenario_id"), info.get("scenario_version"))}
    )
    if not entries:
        return False
    info[PRESET_CHARACTERS_KEY] = entries
    return True


def _member_by_user_id(info: dict[str, Any], user_id: Any) -> dict[str, Any] | None:
    target = str(user_id or "").strip()
    if not target:
        return None
    for member in info.get("members") or []:
        if isinstance(member, dict) and str(member.get("user_id")) == target:
            return member
    return None


def _clear_member_card(member: dict[str, Any]) -> None:
    """解绑后成员不再持有这张卡：卡面与运行状态一起清空，玩家重新选卡。"""
    member.pop("character_card", None)
    member.pop("character_state", None)


def bind_preset_to_member(
    info: dict[str, Any],
    member: dict[str, Any],
    preset_id: Any,
) -> dict[str, Any]:
    """把房间预设卡的**深拷贝**绑给成员；返回被绑定的预设卡条目。

    规则：

    - 卡不存在 → :class:`PresetCardError` 404；
    - 已经被**别的**玩家占着 → 409（房管要改绑请先解绑，或者直接用管理接口强制绑定，
      它会先替原持有人解绑）；
    - 该玩家已绑着另一张预设卡 → 先解绑（同步数值 + 清空绑定人）再绑新的；
    - 该玩家原本拿的是自己的角色卡 → 直接替换：房间内的成员槽只有一张卡，
      「自己的卡」与「预设卡」二选一，玩家自己的持久卡不受影响。
    """
    entry = preset_characters.preset_entry(info, preset_id)
    if entry is None:
        raise PresetCardError(
            "这张剧本预设角色卡不存在或已被移除",
            status=404,
            code="preset_card_not_found",
        )
    user_id = str(member.get("user_id") or "")
    if not user_id:
        raise PresetCardError("玩家信息不完整，无法绑定预设角色卡", status=400, code="preset_card_no_user")
    holder = str(entry.get(PRESET_BOUND_USER_FIELD) or "")
    if holder and holder != user_id:
        holder_member = _member_by_user_id(info, holder) or {}
        raise PresetCardError(
            f"「{entry.get('name')}」已由 {holder_member.get('username') or holder} 使用，请先解绑再改绑",
            status=409,
            code="preset_card_in_use",
            preset_card_id=str(entry.get("id") or ""),
            bound_user_id=holder,
            bound_username=str(holder_member.get("username") or ""),
        )
    # 同一玩家只能绑一张卡：先放掉他手里的另一张预设卡（同步数值后清空）。
    current = preset_characters.bound_preset_entry(info, user_id)
    if current is not None and str(current.get("id")) != str(entry.get("id")):
        preset_characters.release_preset_for_user(info, member)
    sheet = deepcopy(entry.get("sheet")) if isinstance(entry.get("sheet"), dict) else {}
    if not sheet:
        raise PresetCardError(
            "这张剧本预设角色卡没有可用的卡面数据",
            status=409,
            code="preset_card_empty",
        )
    if not _bind_character(member, sheet, info=info):
        raise PresetCardError(
            "预设角色卡数据不完整（缺少名称或 ID）",
            status=400,
            code="preset_card_invalid",
        )
    # ``_sanitize_character_card`` 只保留已知字段，标记必须在绑定之后补写。
    card = member.get("character_card")
    if not isinstance(card, dict):
        raise PresetCardError("预设角色卡绑定失败", status=400, code="preset_card_bind_failed")
    card[PRESET_CARD_ID_FIELD] = str(entry.get("id") or "")
    preset_characters.bind_preset_entry(entry, user_id)
    return entry


def unbind_preset_for_member(info: dict[str, Any], user_id: Any) -> dict[str, Any] | None:
    """解绑某个玩家占用的预设卡：先同步数值回房间副本，再清空绑定人与成员卡。

    返回被释放的预设卡条目；该玩家本来没绑预设卡时返回 ``None``。
    """
    member = _member_by_user_id(info, user_id)
    if member is None:
        # 成员记录已经不在了（例如刚被踢出）：只清房间侧的绑定人。
        entry = preset_characters.bound_preset_entry(info, user_id)
        if entry is None:
            return None
        preset_characters.clear_preset_binding(entry)
        return entry
    entry = preset_characters.release_preset_for_user(info, member)
    if entry is None:
        return None
    _clear_member_card(member)
    return entry


def sync_sheets_on_write(info: dict[str, Any]) -> int:
    """房间落盘前的同步钩子（由 ``room_rules.save_room_info`` 调用）。"""
    return preset_characters.sync_room_preset_sheets(info)
