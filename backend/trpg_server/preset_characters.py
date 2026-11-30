"""剧本预设角色卡（preset characters）：剧本 → 房间的深拷贝、绑定与取值同步。

这个模块只管**纯数据与纯函数**（不读写磁盘、不碰 Flask），房间侧的绑定动作在
:mod:`trpg_server.room_ops.preset_cards`，路由在
:mod:`trpg_server.routes.rooms_members`。

三层存储形状
------------

1. **剧本侧**（``scenarios/scenario-<id>/scenario.json``）::

       "preset_characters": [
           {"id": "preset_01", "name": "古董商", "rulesetId": "coc7", ...完整角色卡...}
       ]

   这是**只读源**。房间永远不回写这里——同一份剧本可以被任意多个房间同时使用，
   一张卡在一局里掉光 SAN 不能污染其它房间的开局数值。

2. **房间侧**（``rooms/<room_id>/info.json``）::

       "preset_characters": [
           {"id": "preset_01", "name": "古董商",
            "sheet": {...房间内可变副本...},
            "preset_bound_user_id": "u-123"}
       ]

   ``sheet`` 是该房间自己的副本；``preset_bound_user_id`` 为空串表示未绑定。

3. **成员侧**：``member.character_card`` 是绑定那一刻 ``sheet`` 的深拷贝，并带
   ``preset_card_id`` 指回房间侧的那张卡。

AI 不可见
---------

预设卡只存在于上面两个**独立字段**里：不进 ``modules``、不进知识库 chunk、不进
触发器；``room.get_character_cards`` 之类只遍历 ``info["members"]``，因此拿不到
待选的预设卡（玩家绑上之后，他手里的那张是 ``member.character_card``，本来就该
让 KP 看到）。
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable, Mapping

# 成员角色卡上标记「这张卡来自房间预设卡」的字段。
PRESET_CARD_ID_FIELD = "preset_card_id"
# 房间预设卡上记录绑定玩家的字段。
PRESET_BOUND_USER_FIELD = "preset_bound_user_id"
# 剧本 / 房间 info 里的字段名。
PRESET_CHARACTERS_KEY = "preset_characters"

# 预设卡 id 的固定前缀：导入时按 ``preset_01`` 生成，房间副本照抄同一个 id。
# 导出这类**只拿到 id** 的路径用它判断「这是房间内的临时卡，不是持久角色卡」。
PRESET_CARD_ID_PREFIX = "preset_"

_ID_PREFIX = PRESET_CARD_ID_PREFIX
_MAX_NAME = 80


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_preset_character(card: Any, index: int = 1) -> dict[str, Any] | None:
    """把一张预设卡收敛成「带稳定 id 与 name 的角色卡」；不可用时返回 ``None``。

    缺少 ``name`` 的卡无法在选卡列表里显示，直接丢弃；``id`` 缺失时按位置补
    ``preset_XX``，保证同一份剧本每次读出来的 id 都一样。
    """
    if not isinstance(card, Mapping):
        return None
    name = _text(card.get("name"))[:_MAX_NAME]
    if not name:
        return None
    entry = deepcopy(dict(card))
    entry["id"] = _text(card.get("id")) or f"{_ID_PREFIX}{index:02d}"
    entry["name"] = name
    return entry


def normalize_preset_characters(cards: Any) -> list[dict[str, Any]]:
    """规范化整份预设卡列表：丢掉坏卡、补 id、去重（后出现的重复 id 让位）。"""
    if not isinstance(cards, Iterable) or isinstance(cards, (str, bytes, Mapping)):
        return []
    normalized: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, card in enumerate(cards, 1):
        entry = normalize_preset_character(card, index)
        if entry is None:
            continue
        if entry["id"] in used:
            suffix = 2
            while f"{entry['id']}_{suffix}" in used:
                suffix += 1
            entry["id"] = f"{entry['id']}_{suffix}"
        used.add(entry["id"])
        normalized.append(entry)
    return normalized


def room_preset_entries(scenario: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """把剧本的预设卡投影成**房间侧**条目（深拷贝，绑定人为空）。

    剧本没有该字段（老剧本 / 手工剧本）时返回空列表：调用方据此保持
    「房间没有预设卡」的旧行为。
    """
    source = (scenario or {}).get(PRESET_CHARACTERS_KEY)
    entries: list[dict[str, Any]] = []
    for card in normalize_preset_characters(source):
        entries.append(
            {
                "id": card["id"],
                "name": card["name"],
                "sheet": deepcopy(card),
                PRESET_BOUND_USER_FIELD: "",
            }
        )
    return entries


def room_presets(info: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """房间侧预设卡列表（只读视图，调用方要改请直接改返回的 dict）。"""
    value = (info or {}).get(PRESET_CHARACTERS_KEY)
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, dict)]


def has_room_presets(info: Mapping[str, Any] | None) -> bool:
    return bool(room_presets(info))


def preset_entry(info: Mapping[str, Any] | None, preset_id: Any) -> dict[str, Any] | None:
    target = _text(preset_id)
    if not target:
        return None
    for entry in room_presets(info):
        if _text(entry.get("id")) == target:
            return entry
    return None


def is_preset_card(character_card: Any) -> bool:
    """这张角色卡是否来自房间预设卡。

    只看卡上的 ``preset_card_id``：持久角色卡永远不会带这个字段（保存链路会
    整份重写），所以它是区分「房间内临时卡」与「玩家自己的卡」的唯一依据。
    """
    if not isinstance(character_card, Mapping):
        return False
    return bool(_text(character_card.get(PRESET_CARD_ID_FIELD)))


def preset_card_id_of(character_card: Any) -> str:
    if not isinstance(character_card, Mapping):
        return ""
    return _text(character_card.get(PRESET_CARD_ID_FIELD))


def is_preset_card_id(card_id: Any) -> bool:
    """只看 id 前缀判断这张卡是不是预设卡。

    给「只拿到 id、拿不到卡面」的路径用（角色卡导出接口按 URL 里的 id 查库）。
    卡面在手时仍应优先用 :func:`is_preset_card`：它看的是绑定标记而不是命名约定。
    """
    text = _text(card_id)
    return bool(text) and text.startswith(PRESET_CARD_ID_PREFIX)


def bound_preset_entry(info: Mapping[str, Any] | None, user_id: Any) -> dict[str, Any] | None:
    """该玩家当前占着哪张房间预设卡（没有则 ``None``）。

    玩家侧也存了 ``preset_card_id``，但房间侧的 ``preset_bound_user_id`` 才是
    权威：房管改绑、玩家退出都以它为准，两边短暂不一致时以房间侧为准。
    """
    target = _text(user_id)
    if not target:
        return None
    for entry in room_presets(info):
        if _text(entry.get(PRESET_BOUND_USER_FIELD)) == target:
            return entry
    return None


def preset_name(info: Mapping[str, Any] | None, preset_id: Any) -> str:
    entry = preset_entry(info, preset_id)
    return _text((entry or {}).get("name"))


def bind_preset_entry(entry: dict[str, Any], user_id: Any) -> None:
    """在房间预设卡上登记绑定人（真正的卡拷贝由调用方写入成员）。"""
    entry[PRESET_BOUND_USER_FIELD] = _text(user_id)


def clear_preset_binding(entry: dict[str, Any]) -> None:
    entry[PRESET_BOUND_USER_FIELD] = ""


def member_sheet_of(member: Mapping[str, Any] | None) -> dict[str, Any] | None:
    card = (member or {}).get("character_card")
    return deepcopy(dict(card)) if isinstance(card, Mapping) else None


def sync_member_sheet_to_preset(info: Mapping[str, Any] | None, member: Mapping[str, Any] | None) -> bool:
    """把成员卡上的最新数值写回**房间副本**；返回是否真的写了。

    绝不写剧本：``sheet`` 是 ``info.json`` 里那份拷贝，剧本记录根本不在这里。
    """
    if not isinstance(info, dict):
        return False
    card = (member or {}).get("character_card")
    if not is_preset_card(card):
        return False
    entry = preset_entry(info, preset_card_id_of(card))
    if entry is None:
        return False
    entry["sheet"] = deepcopy(dict(card))
    # 名字以卡面为准（房管可以在房间内改名），但空名不覆盖预设卡名。
    name = _text((card or {}).get("name"))
    if name:
        entry["name"] = name[:_MAX_NAME]
    return True


def sync_room_preset_sheets(info: Mapping[str, Any] | None) -> int:
    """把所有「仍在场且绑着预设卡」的成员数值同步回房间副本；返回同步张数。

    房间 ``info.json`` 的唯一写入口（:func:`trpg_server.room_rules.save_room_info`）
    会调用它，因此扣 SAN、掉 HP、技能成长这类改动一旦落盘就已经在副本里了，
    不需要每个改动点各自记得同步。
    """
    if not isinstance(info, dict):
        return 0
    synced = 0
    for member in info.get("members") or []:
        if not isinstance(member, dict):
            continue
        if member.get("is_active", True) is False:
            continue
        if str(member.get("status") or "active") == "removed":
            continue
        card = member.get("character_card")
        if not is_preset_card(card):
            continue
        entry = preset_entry(info, preset_card_id_of(card))
        if entry is None:
            continue
        # 只同步「确实绑定在这个玩家名下」的卡：房管改绑后，旧玩家手里的那张卡
        # 已经不再是这张预设卡的代表，不能覆盖新玩家的数值。
        if _text(entry.get(PRESET_BOUND_USER_FIELD)) != _text(member.get("user_id")):
            continue
        if sync_member_sheet_to_preset(info, member):
            synced += 1
    return synced


def release_preset_for_user(info: Mapping[str, Any] | None, member: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """解绑该玩家占用的预设卡：先同步数值，再清空绑定人。

    返回被释放的预设卡条目（没有绑定时 ``None``）。成员的 ``character_card``
    由调用方决定是否清空——退出 / 被踢时成员记录本身已失活，房管解绑时要清空，
    否则同一张预设卡会同时存在两份可写副本。
    """
    if not isinstance(info, dict):
        return None
    user_id = _text((member or {}).get("user_id"))
    entry = bound_preset_entry(info, user_id)
    if entry is None:
        card_id = preset_card_id_of((member or {}).get("character_card"))
        entry = preset_entry(info, card_id) if card_id else None
        if entry is None:
            return None
    if is_preset_card((member or {}).get("character_card")):
        sync_member_sheet_to_preset(info, member)
    clear_preset_binding(entry)
    return entry


def preset_public_view(info: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """给玩家选卡弹窗的最小信息：id / name / 是否被占用 / 是否被自己占用。"""
    members = {
        _text(member.get("user_id")): member
        for member in (info or {}).get("members") or []
        if isinstance(member, dict)
    }
    rows: list[dict[str, Any]] = []
    for entry in room_presets(info):
        bound_user = _text(entry.get(PRESET_BOUND_USER_FIELD))
        bound_member = members.get(bound_user) or {}
        rows.append(
            {
                "id": _text(entry.get("id")),
                "name": _text(entry.get("name")),
                "occupied": bool(bound_user),
                "bound_user_id": bound_user,
                "bound_username": _text(bound_member.get("username")),
            }
        )
    return rows


def preset_admin_view(info: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """给房管面板的完整信息：额外带上卡面摘要，便于下拉框显示更多上下文。"""
    members = {
        _text(member.get("user_id")): member
        for member in (info or {}).get("members") or []
        if isinstance(member, dict)
    }
    rows: list[dict[str, Any]] = []
    for entry in room_presets(info):
        bound_user = _text(entry.get(PRESET_BOUND_USER_FIELD))
        bound_member = members.get(bound_user) or {}
        sheet = entry.get("sheet") if isinstance(entry.get("sheet"), Mapping) else {}
        rows.append(
            {
                "id": _text(entry.get("id")),
                "name": _text(entry.get("name")),
                "occupied": bool(bound_user),
                "bound_user_id": bound_user,
                "bound_username": _text(bound_member.get("username")),
                "sheet": deepcopy(dict(sheet)),
            }
        )
    return rows
