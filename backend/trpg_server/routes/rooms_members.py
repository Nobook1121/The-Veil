"""房间成员路由：绑定角色卡、移除成员、转让房主、退出、调整房管。"""
from flask import request
from flask import session
from trpg_server.logging_config import user_action_text
from trpg_server.responses import error_response
from trpg_server.responses import success_response
from trpg_server.room_card_occupancy import card_binding_lock
from trpg_server.room_card_occupancy import card_id_of
from trpg_server.room_log import log_room_event
from trpg_server.room_ops.access import (
    _assign_room_owner,
    _can_access,
    _can_bind_character_card,
    _can_manage_members,
    _denied,
    _earliest_active_member,
    _emit_room_members_changed,
    _find_member,
    _is_active_member,
    _is_elevated,
    _require_login,
)
from trpg_server.room_ops.blueprint import bp
from trpg_server.room_ops.cards import (
    _bind_character,
    _card_in_use_response,
    _find_card_conflict,
    _pending_room_changes,
    _sync_bound_card_effect_light,
)
from trpg_server.room_ops.constants import (
    ROOM_MEMBER_REMOVED,
    ROOM_ROLE_ADMIN,
    ROOM_ROLE_MEMBER,
    ROOM_ROLE_OWNER,
)
from trpg_server.room_ops.log import logger
from trpg_server.preset_characters import (
    is_preset_card,
    preset_admin_view,
    preset_card_id_of,
    preset_entry,
    preset_public_view,
    release_preset_for_user,
)
from trpg_server.room_ops.preset_cards import (
    PresetCardError,
    bind_preset_to_member,
    ensure_room_presets,
    unbind_preset_for_member,
)
from trpg_server.room_ops.storage import (
    _find_room,
    _read_room,
    _timestamp,
    _write_room,
)
from trpg_server.room_ops.views import _room_summary
from trpg_server.room_ops.visibility import visible_messages

@bp.route("/api/rooms/<room_id>/members/<user_id>/character", methods=["PUT"])
def bind_room_member_character(room_id, user_id):
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)

    target = _find_member(info, user_id=user_id, active_only=True)
    if not target:
        return error_response("Player not found in room", 404, "Player not found in room")
    if str(target.get("user_id")) != str(session["user_id"]) and not _can_manage_members(info):
        return _denied(room_id)

    data = request.get_json(silent=True) or {}
    preset_id = str(data.get("preset_card_id") or "").strip()
    if preset_id:
        # 剧本预设角色卡：卡不属于任何玩家账号，因此不走 ``_can_bind_character_card``
        # 的归属校验；自己绑自己（或房管代绑）即可。
        if str(target.get("user_id")) != str(session["user_id"]) and not _can_manage_members(info):
            return _denied(room_id)
        try:
            with card_binding_lock():
                ensure_room_presets(info)
                entry = bind_preset_to_member(info, target, preset_id)
                _write_room(room_dir, info)
        except PresetCardError as exc:
            return _preset_error_response(exc)
        # 绑定会重设 ``character_state``（效果清空）：棋子的效果光源跟着熄，锁外调用。
        _sync_bound_card_effect_light(room_dir, info, target)
        log_room_event(
            room_dir,
            user_action_text(session.get("username"), "使用了剧本预设角色卡"),
            actor=session.get("username"),
            room_id=room_id,
            logger_=logger,
            用户ID=session.get("user_id"),
            目标用户=user_id,
            预设卡ID=entry.get("id"),
            角色名=entry.get("name"),
        )
        data = _room_summary(info)
        data["messages"] = visible_messages(room_dir, info, session.get("user_id"))
        return success_response(data, "Preset character card bound")

    character_card = data.get("character_card")
    if not _can_bind_character_card(character_card, target, info):
        return _denied(room_id)
    # 同一玩家只能绑一张卡（自己的或预设的，二选一）：换成自己的卡之前，先把预设卡
    # 连同最新数值放回房间池子，别人才能接着用。顺序不能反——先绑自己的卡再释放，
    # 会把玩家自己的卡面数值同步进预设卡副本。
    preset_released = None
    if is_preset_card(target.get("character_card")):
        preset_released = release_preset_for_user(info, target)
    if not _bind_character(target, character_card, info=info):
        return error_response("Character card is required", 400, "Character card is required")
    # 换卡同样是「绑定」，要在同一把占用锁里校验并落盘，否则先换卡再加入别的房间会绕过校验。
    with card_binding_lock():
        conflict = _find_card_conflict(target.get("character_card"), exclude_room_id=room_id)
        if conflict:
            return _card_in_use_response(conflict)
        _write_room(room_dir, info)
    # 换卡重设了 ``character_state``（效果清空）：棋子上的效果光源跟着熄，锁外调用。
    _sync_bound_card_effect_light(room_dir, info, target)
    log_room_event(
        room_dir,
        user_action_text(session.get("username"), "绑定了房间角色卡"),
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        用户ID=session.get("user_id"),
        目标用户=user_id,
        角色卡ID=target.get("character_card", {}).get("id"),
        角色名=target.get("character_card", {}).get("name"),
        释放的预设卡=(preset_released or {}).get("id"),
    )
    data = _room_summary(info)
    data["messages"] = visible_messages(room_dir, info, session.get("user_id"))
    return success_response(data, "Character bound successfully")


def _preset_error_response(exc):
    """预设卡绑定的可读错误：消息给玩家看，code 给前端分支判断。"""
    return error_response(exc.message, exc.status, exc.code, **(exc.extra or {}))


def _preset_payload(info):
    return {"room_id": info.get("id"), "preset_cards": preset_admin_view(info)}


@bp.route("/api/rooms/<room_id>/preset-cards", methods=["GET"])
def list_room_preset_cards(room_id):
    """房主/房管读预设角色卡面板：每张卡 + 当前绑定玩家 + 卡面。"""
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_manage_members(info):
        return _denied(room_id)
    # 老房间首次打开面板时补一份副本，用户不需要知道「这个剧本什么时候导入的」。
    with card_binding_lock():
        if ensure_room_presets(info):
            _write_room(room_dir, info)
    return success_response(_preset_payload(info), "Preset character cards loaded")


@bp.route("/api/rooms/<room_id>/preset-cards/available", methods=["GET"])
def list_available_preset_cards(room_id):
    """玩家选卡弹窗用：只给 id / 名字 / 是否被占用，不含任何卡面数值。"""
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    with card_binding_lock():
        if ensure_room_presets(info):
            _write_room(room_dir, info)
    return success_response(
        {"room_id": info.get("id"), "preset_cards": preset_public_view(info)},
        "Preset character cards loaded",
    )


@bp.route("/api/rooms/<room_id>/preset-cards/<preset_id>/bind", methods=["PUT"])
def bind_room_preset_card(room_id, preset_id):
    """房管改绑 / 强制绑定（``user_id`` 为空即解绑）。

    目标玩家若已经绑着别的卡，先解绑再绑（另一边拿回自己的卡面或退出预设卡池）。
    """
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_manage_members(info):
        return _denied(room_id)

    data = request.get_json(silent=True) or {}
    raw_user_id = data.get("user_id")
    target_user_id = str(raw_user_id if raw_user_id is not None else "").strip()

    with card_binding_lock():
        info = _read_room(room_dir)
        ensure_room_presets(info)
        entry = None
        try:
            if not target_user_id:
                released = unbind_preset_for_member(info, _bound_user_of(info, preset_id))
                if released is None:
                    return error_response(
                        "这张预设角色卡当前没有绑定玩家",
                        400,
                        "preset_card_not_bound",
                    )
                entry = released
            else:
                target = _find_member(info, user_id=target_user_id, active_only=True)
                if not target:
                    return error_response(
                        "目标玩家不在房间里",
                        400,
                        "preset_card_target_not_in_room",
                    )
                entry = bind_preset_to_member(info, target, preset_id)
        except PresetCardError as exc:
            return _preset_error_response(exc)
        _write_room(room_dir, info)

    if target_user_id:
        target = _find_member(info, user_id=target_user_id, active_only=True)
        if target is not None:
            _sync_bound_card_effect_light(room_dir, info, target)
    action = "绑定了" if target_user_id else "解绑了"
    log_room_event(
        room_dir,
        user_action_text(session.get("username"), f"{action}剧本预设角色卡"),
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        用户ID=session.get("user_id"),
        预设卡ID=preset_id,
        目标用户=target_user_id,
        角色名=(entry or {}).get("name"),
    )
    _emit_room_members_changed(info.get("id") or room_id)
    return success_response(_preset_payload(info), "Preset character card binding updated")


def _bound_user_of(info, preset_id):
    """当前占着这张预设卡的玩家 id（解绑时需要知道放谁）。"""
    entry = preset_entry(info, preset_id)
    return str((entry or {}).get("preset_bound_user_id") or "")

@bp.route("/api/rooms/<room_id>/members/<user_id>", methods=["DELETE"])
def delete_room_member(room_id, user_id):
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_manage_members(info):
        return _denied(room_id)
    if str(user_id) == str(info.get("creator_id")):
        return error_response("Room owner cannot be removed", 400, "Room owner cannot be removed")

    target = _find_member(info, user_id=user_id, active_only=True)
    if not target:
        return error_response("Player not found in room", 404, "Player not found in room")
    # 被踢出：先把成员卡上的最新数值同步回房间预设卡副本并清空绑定人，
    # 之后进房的玩家才能从他被踢那一刻的数值继续。
    release_preset_for_user(info, target)
    target["status"] = ROOM_MEMBER_REMOVED
    target["is_active"] = False
    target["removed_at"] = _timestamp()
    if target.get("room_role") == ROOM_ROLE_ADMIN:
        target["room_role"] = ROOM_ROLE_MEMBER
    _write_room(room_dir, info)
    # 真正退出 Socket.IO 房间并按观察者清理订阅；否则被移除的浏览器仍会收
    # 房间级地图广播（迷雾房间下可能拿到 KP 视角的全量 state）。
    from trpg_server.socket_events import evict_user_from_room

    evict_user_from_room(room_id, user_id)
    log_room_event(
        room_dir,
        user_action_text(session.get("username"), "移除了房间成员"),
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        用户ID=session.get("user_id"),
        目标用户=user_id,
        房间名=info.get("name"),
    )
    return success_response(_room_summary(info), "Player removed")

@bp.route("/api/rooms/<room_id>/owner", methods=["PUT"])
def transfer_room_owner(room_id):
    """显式移交房主：房主本人或站点管理员把房主交给另一位活跃成员。

    移交后原房主降为普通成员，双方都继续留在房间；目标必须是当前活跃成员，
    不能是自己，也不能是当前房主。
    """
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, _ = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")

    data = request.get_json(silent=True) or {}
    target_user_id = str(data.get("user_id") or "").strip()
    if not target_user_id:
        return error_response("Target user is required", 400, "invalid_target")

    requester_id = str(session["user_id"])
    if target_user_id == requester_id:
        return error_response("Cannot transfer room ownership to yourself", 400, "cannot_transfer_to_self")

    # 与加入/换卡/退出共用同一把占用锁，避免读到并改写中间态。
    with card_binding_lock():
        info = _read_room(room_dir)
        current_owner_id = str(info.get("creator_id") or "")
        if not (_is_elevated() or current_owner_id == requester_id):
            return _denied(room_id)
        if target_user_id == current_owner_id:
            return error_response("Target is already the room owner", 400, "already_room_owner")
        target = _find_member(info, user_id=target_user_id, active_only=True)
        if not target:
            return error_response("Player not found in room", 404, "Player not found in room")
        _assign_room_owner(info, target, previous_user_id=current_owner_id)
        _write_room(room_dir, info)

    log_room_event(
        room_dir,
        user_action_text(session.get("username"), f"把房主移交给了 {target.get('username') or target_user_id}"),
        actor=session.get("username"),
        room_id=info.get("id"),
        logger_=logger,
        用户ID=session.get("user_id"),
        原房主=current_owner_id,
        新房主=target_user_id,
        房间名=info.get("name"),
    )
    _emit_room_members_changed(info.get("id") or room_id)
    return success_response(_room_summary(info), "Room owner transferred")

@bp.route("/api/rooms/<room_id>/leave", methods=["POST"])
def leave_room(room_id):
    """玩家自助退出房间：只移除自己，不放宽房主/管理员的移除权限。

    退出即释放角色卡占用（占用按活跃成员现算）；若还有未归档的待写回改动，
    必须先由前端二次确认再带 ``confirm_pending`` 重试，避免静默丢弃。
    房主未显式移交就退出时，自动移交给加入时间最早的活跃成员；没有其他
    活跃成员时允许退出，房间保留。
    """
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, _ = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")

    data = request.get_json(silent=True) or {}
    confirm_pending = bool(data.get("confirm_pending"))
    user_id = session["user_id"]
    heir = None

    # 与加入/换卡共用同一把占用锁：退出写盘与别处的占用校验串行，避免并发读到中间态。
    with card_binding_lock():
        info = _read_room(room_dir)
        member = _find_member(info, user_id=user_id, active_only=True)
        # 重复退出保持幂等：已经不在房间里时直接按成功返回。
        if not member:
            return success_response({"room_id": info.get("id"), "already_left": True}, "Already left room")

        others = [
            row
            for row in info.get("members", [])
            if _is_active_member(row) and str(row.get("user_id")) != str(user_id)
        ]
        # 房主未显式移交就退出：自动交给加入时间最早的活跃成员，并在房间日志里说明原因。
        if str(info.get("creator_id")) == str(user_id) and others:
            heir = _earliest_active_member(info, exclude_user_id=user_id)
            if heir is not None:
                _assign_room_owner(info, heir, previous_user_id=user_id)

        pending_count = _pending_room_changes(member)
        if pending_count and not confirm_pending:
            return error_response(
                "本房间内的改动尚未归档，退出后不会生效",
                409,
                "pending_changes_unarchived",
                pending_changes=pending_count,
            )

        card_id = card_id_of(member.get("character_card"))
        # 退出房间：把成员卡上的最新数值同步回房间预设卡副本并清空绑定人。
        # 预设卡留在房间里（不带出房间），下一位玩家可以继承这些数值。
        release_preset_for_user(info, member)
        member["status"] = ROOM_MEMBER_REMOVED
        member["is_active"] = False
        member["removed_at"] = _timestamp()
        if member.get("room_role") in {ROOM_ROLE_ADMIN, ROOM_ROLE_OWNER}:
            member["room_role"] = ROOM_ROLE_MEMBER
        _write_room(room_dir, info)

    heir_username = str((heir or {}).get("username") or "")
    # 自助退出同样要让连接离开房间频道，避免退出后仍收到房间动态。
    from trpg_server.socket_events import evict_user_from_room

    evict_user_from_room(room_id, user_id)
    leave_action = (
        f"退出了房间，房主自动移交给加入时间最早的活跃成员 {heir_username}"
        if heir
        else "退出了房间"
    )
    log_room_event(
        room_dir,
        user_action_text(session.get("username"), leave_action),
        actor=session.get("username"),
        room_id=info.get("id"),
        logger_=logger,
        用户ID=user_id,
        房间名=info.get("name"),
        角色卡ID=card_id,
        预设卡ID=preset_card_id_of(member.get("character_card")),
        未归档改动=pending_count,
        新房主=heir_username,
    )
    _emit_room_members_changed(info.get("id") or room_id)
    return success_response(
        {
            "room_id": info.get("id"),
            "pending_changes": pending_count,
            "released_card_id": card_id,
            "owner_transferred_to": str((heir or {}).get("user_id") or "") or None,
        },
        "Left room",
    )

@bp.route("/api/rooms/<room_id>/members/<user_id>/role", methods=["PUT"])
def update_room_member_role(room_id, user_id):
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_manage_members(info):
        return _denied(room_id)
    if str(user_id) == str(info.get("creator_id")):
        return error_response("Room owner role cannot be changed", 400, "Room owner role cannot be changed")

    target = _find_member(info, user_id=user_id, active_only=True)
    if not target:
        return error_response("Player not found in room", 404, "Player not found in room")
    data = request.get_json(silent=True) or {}
    role = data.get("room_role")
    if role not in {ROOM_ROLE_ADMIN, ROOM_ROLE_MEMBER}:
        return error_response("Invalid room role", 400, "Invalid room role")
    target["room_role"] = role
    _write_room(room_dir, info)
    log_room_event(
        room_dir,
        user_action_text(session.get("username"), "更改了房间成员权限"),
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        用户ID=session.get("user_id"),
        目标用户=user_id,
        权限=role,
    )
    return success_response(_room_summary(info), "Room role updated")
