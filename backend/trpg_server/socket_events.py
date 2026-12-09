import logging
import threading
import time
from typing import Any, cast

from flask import current_app, request, session
from flask_socketio import disconnect, emit, join_room, leave_room

from trpg_server.logging_config import user_action_text
from trpg_server.room_access import ROOM_MEMBER_REMOVED, can_access, find_room
from trpg_server.room_log import log_room_event, set_room_log_broadcaster
from trpg_server.security import (
    USER_ROOM_MEMBERSHIP_KEY,
    is_socket_user_online,
    is_user_in_room,
    session_is_current,
)

logger = logging.getLogger(__name__)

# 客户端播放反馈去重：同一房间、同一曲目、同一原因在 120 秒内只写一条房间日志。
_MUSIC_REPORT_SEEN: dict[str, float] = {}
_MUSIC_REPORT_LOCK = threading.Lock()

# 记录每个用户当前加入的 Socket.IO 房间，便于断线时通知相关房间刷新成员在线状态。
# 常量定义在 security 中（房间内在线/自动存档判定也要读它），这里直接复用避免重复。


def _membership_store():
    return current_app.config.setdefault(USER_ROOM_MEMBERSHIP_KEY, {})


def forget_user_room(room_id: str, user_id: Any) -> set[str]:
    """从进程内房间订阅记录中移除该用户；返回需要服务端退房的 sid 集合。"""
    membership = _membership_store()
    user_key = str(user_id or "")
    entry = membership.get(user_key)
    sids: set[str] = set()
    if isinstance(entry, dict):
        for sid, rooms in list(entry.items()):
            if not isinstance(rooms, set):
                continue
            if room_id in rooms:
                rooms.discard(room_id)
                sids.add(str(sid))
            if not rooms:
                entry.pop(sid, None)
        if not entry:
            membership.pop(user_key, None)
    elif isinstance(entry, set):
        entry.discard(room_id)
        if not entry:
            membership.pop(user_key, None)
    return sids


def evict_user_from_room(room_id: str, user_id: Any) -> int:
    """成员被移除/主动退出后，真正让他离开该房间的 Socket.IO 频道。

    只靠 HTTP 写盘不够：浏览器连接仍会留在 ``room:<id>`` 里继续收房间广播。
    这里做两件事：
    1. 对该用户在本房间的每个 sid 调用服务端 ``leave_room``，并清理进程内的
       订阅记录（迷雾视图按观察者实时计算，没有额外的用户级缓存需要清理）；
    2. 给该用户推一条 ``room_evicted``，让前端主动断开/清理本地房间状态。

    返回成功退房的 sid 数量。进程重启前的旧连接没有 membership 记录时无法
    定位 sid，但 ``room_evicted`` 仍会送达，由客户端兜底退出。
    """
    room_key = str(room_id or "")
    if not room_key:
        return 0
    sids = forget_user_room(room_key, user_id)
    socketio = current_app.extensions.get("socketio")
    if socketio is None:
        return 0
    moved = 0
    for sid in sids:
        try:
            socketio.server.leave_room(sid, room_key, namespace="/")
            moved += 1
        except Exception:  # noqa: BLE001 - 单个连接失败不影响清理其余连接
            logger.warning(
                "socket_evict_failed room=%s user=%s sid=%s",
                room_key,
                user_id,
                sid,
                exc_info=True,
            )
    try:
        socketio.emit(
            "room_evicted",
            {"room_id": room_key},
            room=f"user:{user_id}",
        )
    except Exception:  # noqa: BLE001 - 推送失败不能影响成员移除
        logger.warning(
            "socket_evict_notify_failed room=%s user=%s",
            room_key,
            user_id,
            exc_info=True,
        )
    return moved


def register_socket_events(socketio):
    # 每次 create_app 都会通过 init_app 重建底层 server，因此事件必须重新绑定；
    # 已注册标记会让第二个 app（测试/多实例）丢失全部 Socket 处理器。
    # 房间日志实时广播：新增条目推送给房间内在线用户，驱动内嵌 Web 控制台。
    # audience="dm" 的条目（暗投/秘密骰）只推给房主与房管，不广播给普通玩家。
    def _broadcast_room_log(room_id, entry):
        payload = {"room_id": room_id, "type": "append", "entry": entry}
        if str(entry.get("audience") or "all") == "dm":
            _, info = find_room(room_id)
            dm_ids = []
            if info:
                creator_id = str(info.get("creator_id") or "")
                for member in info.get("members") or []:
                    if not isinstance(member, dict):
                        continue
                    if member.get("is_active", True) is False or member.get("status") == ROOM_MEMBER_REMOVED:
                        continue
                    uid = member.get("user_id")
                    if uid is None:
                        continue
                    if str(uid) == creator_id or member.get("room_role") in ("owner", "admin"):
                        dm_ids.append(uid)
            for uid in dm_ids:
                socketio.emit("room_console_log", payload, room=f"user:{uid}")
            return
        socketio.emit("room_console_log", payload, room=room_id)

    set_room_log_broadcaster(_broadcast_room_log)

    # 玩家投掷：广播待投掷请求、结果、取消与强制结算。
    from trpg_server.agents import player_roll

    player_roll.register_broadcaster(
        lambda event, payload: socketio.emit(event, payload, room=payload.get("room_id"))
    )

    # 战斗轮面板：战斗状态每次落盘后广播；dnd5e 活跃战斗按观察者裁剪敌方精确数值。
    from trpg_server.agents.tools import combat
    from trpg_server.combat.settings import resolve_settings

    def _redact_combat_payload_for_player(payload: dict[str, Any]) -> dict[str, Any]:
        out = dict(payload)
        order = payload.get("order")
        if not isinstance(order, list):
            return out
        redacted_order: list[Any] = []
        for item in order:
            if not isinstance(item, dict):
                redacted_order.append(item)
                continue
            is_ally = bool(item.get("is_player")) or str(item.get("side") or "").strip().lower() in ("player", "ally")
            if is_ally:
                redacted_order.append(item)
            else:
                cleaned = dict(item)
                for hidden_key in ("hp", "max_hp", "temp_hp", "ac", "armor", "spell_slots"):
                    cleaned.pop(hidden_key, None)
                redacted_order.append(cleaned)
        out["order"] = redacted_order
        return out

    def _broadcast_combat(event: str, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        room_id = str(payload.get("room_id") or "").strip()
        if not room_id:
            return
        if event != "combat_updated" or not payload.get("active"):
            socketio.emit(event, payload, room=room_id)
            return
        _room_dir, info = find_room(room_id)
        if not isinstance(info, dict):
            socketio.emit(event, payload, room=room_id)
            return
        if str(resolve_settings(info).ruleset_id or "").strip().lower() != "dnd5e":
            socketio.emit(event, payload, room=room_id)
            return
        creator_id = str(info.get("creator_id") or "").strip()
        seen_uids: set[str] = set()
        player_payload: dict[str, Any] | None = None
        for member in info.get("members") or []:
            if not isinstance(member, dict):
                continue
            if member.get("is_active", True) is False or member.get("status") == ROOM_MEMBER_REMOVED:
                continue
            uid = member.get("user_id")
            if uid is None:
                continue
            uid_key = str(uid).strip()
            if not uid_key or uid_key in seen_uids:
                continue
            seen_uids.add(uid_key)
            is_mgr = (bool(creator_id) and uid_key == creator_id) or member.get("room_role") in ("owner", "admin")
            if is_mgr:
                socketio.emit(event, payload, room=f"user:{uid}")
            else:
                if player_payload is None:
                    player_payload = _redact_combat_payload_for_player(payload)
                socketio.emit(event, player_payload, room=f"user:{uid}")
        if creator_id and creator_id not in seen_uids:
            socketio.emit(event, payload, room=f"user:{creator_id}")

    combat.register_broadcaster(_broadcast_combat)

    from trpg_server.workflows import access as flow_access, engine as workflow_engine

    def _broadcast_workflow(event: str, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        room_id = str(payload.get("room_id") or "").strip()
        if not room_id:
            return
        room_dir, info = find_room(room_id)
        if room_dir is None or not isinstance(info, dict):
            return
        flow_id = str(payload.get("flow_id") or "").strip()
        if not flow_id:
            return
        flow = workflow_engine.WorkflowEngine(room_dir, room_id=room_id).get(flow_id, expire=False)
        if not isinstance(flow, dict):
            return
        creator_id = str(info.get("creator_id") or "").strip()
        steps = [s for s in (flow.get("steps") or []) if isinstance(s, dict)]
        steps_by_id = {str(s.get("id") or ""): s for s in steps}
        seen_uids: set[str] = set()
        for member in info.get("members") or []:
            if not isinstance(member, dict):
                continue
            if member.get("is_active", True) is False or member.get("status") == ROOM_MEMBER_REMOVED:
                continue
            uid = member.get("user_id")
            if uid is None:
                continue
            uid_key = str(uid).strip()
            if not uid_key or uid_key in seen_uids:
                continue
            seen_uids.add(uid_key)
            is_mgr = (bool(creator_id) and uid_key == creator_id) or member.get("room_role") in ("owner", "admin")
            if not flow_access.flow_visible_to(flow, user_id=uid, manager=is_mgr, info=info):
                continue
            if is_mgr:
                socketio.emit(event, payload, room=f"user:{uid}")
                continue
            owns_reaction = any(
                str(st.get("id") or "").startswith(flow_access.REACTION_PREFIX)
                and flow_access.step_belongs_to(flow, st, user_id=uid, info=info)
                for st in steps
            )
            filtered = dict(payload)
            filtered["awaiting"] = [
                a
                for a in (payload.get("awaiting") or [])
                if isinstance(a, dict)
                and str(a.get("id") or "") in steps_by_id
                and flow_access.step_belongs_to(flow, steps_by_id[str(a.get("id") or "")], user_id=uid, info=info)
            ]
            if not owns_reaction:
                filtered["reaction"] = None
                filtered["reaction_options"] = []
                filtered.pop("target_ac", None)
            socketio.emit(event, filtered, room=f"user:{uid}")
        if creator_id and creator_id not in seen_uids:
            socketio.emit(event, payload, room=f"user:{creator_id}")

    workflow_engine.register_broadcaster(_broadcast_workflow)

    # 沉浸系统：配乐导演指令与配图结果都按房间广播，只有房间内客户端可见。
    # 道具投递带 audience 时逐用户推送，避免部分揭示的内容被非收件人收到。
    from trpg_server.immersive import register_broadcaster as register_immersive_broadcaster

    def _emit_immersive(event, payload, audience=None):
        if audience:
            for user_id in audience:
                socketio.emit(event, payload, room=f"user:{user_id}")
            return
        socketio.emit(event, payload, room=payload.get("room_id"))

    register_immersive_broadcaster(_emit_immersive)

    def _room_membership():
        return current_app.config.setdefault(USER_ROOM_MEMBERSHIP_KEY, {})

    def _add_room_for_socket(user_key, sid, room_id):
        """membership 按 socket 记录，避免多标签页互相覆盖。"""
        membership = _room_membership()
        entry = membership.get(user_key)
        if not isinstance(entry, dict):
            entry = {}
            membership[user_key] = entry
        entry.setdefault(sid, set()).add(room_id)

    def _remove_room_for_socket(user_key, sid, room_id):
        membership = _room_membership()
        entry = membership.get(user_key)
        if isinstance(entry, dict):
            rooms = entry.get(sid)
            if isinstance(rooms, set):
                rooms.discard(room_id)
                if not rooms:
                    entry.pop(sid, None)
            if not entry:
                membership.pop(user_key, None)
            return
        # 兼容旧结构：按用户维护的房间集合。
        if isinstance(entry, set):
            entry.discard(room_id)
            if not entry:
                membership.pop(user_key, None)

    def _drop_socket_rooms(user_key, sid, was_active):
        membership = _room_membership()
        entry = membership.get(user_key)
        if isinstance(entry, dict):
            rooms = entry.pop(sid, set())
            if not entry:
                membership.pop(user_key, None)
            return set(rooms)
        # 兼容旧结构：新连接已接管时，旧连接的断开不应把用户标记为离线。
        return set(membership.pop(user_key, set())) if was_active else set()

    def _room_presence_payload(room_id, info):
        """按真实连接状态统计房间在线人数（只算已进入房间且 socket 在线的活跃成员）。"""
        members = [member for member in (info or {}).get("members") or [] if isinstance(member, dict)]
        total = 0
        online = 0
        ai_players = 0
        for member in members:
            if member.get("is_active", True) is False or member.get("status") == ROOM_MEMBER_REMOVED:
                continue
            # AI 玩家没有真实连接，不计入「在线玩家」分母，单独统计。
            if member.get("is_ai_player"):
                ai_players += 1
                continue
            total += 1
            user_id = member.get("user_id")
            if user_id is None:
                continue
            if is_socket_user_online(user_id) and is_user_in_room(user_id, room_id):
                online += 1
        return {
            "room_id": room_id,
            "online_count": online,
            "member_count": total,
            "ai_player_count": ai_players,
        }

    def _notify_room_presence(room_id):
        """推送给能看到该房间的用户：公开房间全员可见，私人房间仅房间成员。"""
        _, info = find_room(room_id)
        if not info:
            return
        payload = _room_presence_payload(room_id, info)
        if str(info.get("visibility") or "").strip().lower() == "public":
            socketio.emit("room_presence_changed", payload)
            return
        for member in info.get("members") or []:
            if not isinstance(member, dict):
                continue
            if member.get("is_active", True) is False or member.get("status") == ROOM_MEMBER_REMOVED:
                continue
            user_id = member.get("user_id")
            if user_id is not None:
                socketio.emit("room_presence_changed", payload, room=f"user:{user_id}")

    def _notify_room_members_changed(room_id):
        # 广播「成员列表已变化」：客户端据此重新拉取房间，刷新在线状态与角色配色。
        if room_id:
            socketio.emit("room_members_changed", {"room_id": room_id}, room=room_id)
            # 房间列表（不在房间内）收不到上面的房间内广播，这里额外推送在线人数。
            _notify_room_presence(room_id)

    def _session_is_current():
        return session_is_current()

    def _replace_active_socket():
        active_sockets = current_app.config.setdefault("ACTIVE_SOCKET_SESSIONS", {})
        user_key = str(session["user_id"])
        previous_sid = active_sockets.get(user_key)
        # flask_socketio 握手时把 sid 注入 flask.request，但 Flask 的类型声明里没有该属性。
        if previous_sid and previous_sid != cast(Any, request).sid:
            socketio.emit("session_expired", room=f"user:{user_key}", namespace="/")
        active_sockets[user_key] = cast(Any, request).sid

    @socketio.on("connect")
    def handle_connect():
        if not _session_is_current():
            emit("session_expired")
            disconnect()
            return False
        _replace_active_socket()
        join_room(f"user:{session['user_id']}")
        logger.debug("WebSocket client connected user_id=%s", session.get("user_id"))

    @socketio.on("disconnect")
    def handle_disconnect():
        if "user_id" in session:
            user_key = str(session["user_id"])
            sid = cast(Any, request).sid
            active_sockets = current_app.config.setdefault("ACTIVE_SOCKET_SESSIONS", {})
            was_active = active_sockets.get(user_key) == sid
            if was_active:
                active_sockets.pop(user_key, None)
            # 只清理这个连接加入的房间；同一用户的其他标签页仍在线时，
            # 用户依旧算在房间内，不会在右侧栏被误判为离线。
            for room_id in _drop_socket_rooms(user_key, sid, was_active):
                _notify_room_members_changed(room_id)
        logger.debug("WebSocket client disconnected")

    @socketio.on("join_room")
    def handle_join_room(data):
        if not _session_is_current():
            emit("session_expired")
            disconnect()
            return

        payload = data if isinstance(data, dict) else {}
        room_id = str(payload.get("room_id") or "").strip()
        if not room_id:
            emit("room_error", {"code": "room_required", "message": "缺少房间 ID"})
            return

        room_dir, info = find_room(room_id)
        if room_dir is None or not can_access(info, session.get("user_id"), session.get("role", "USER")):
            # 不暴露房间是否存在，统一拒绝；避免任意登录用户进入他人的实时通道。
            emit("room_error", {"code": "room_access_denied", "message": "无法进入该房间"})
            return

        join_room(room_id)
        _add_room_for_socket(str(session["user_id"]), cast(Any, request).sid, room_id)
        log_room_event(
            message=user_action_text(session.get("username"), "加入了房间"),
            actor=session.get("username"),
            room_id=room_id,
            rooms_dir=current_app.config.get("ROOMS_DIR"),
            logger_=logger,
            用户ID=session.get("user_id"),
        )
        # 用户刚上线/进入房间，通知房间内其他人刷新成员列表。
        _notify_room_members_changed(room_id)
        # 补发当前配乐：带上共享播放位置，新进入的玩家与其他人在同一处，
        # 而不是从 cue 开头重听（emit 默认只发给当前连接）。
        try:
            from trpg_server.immersive.music import current_payload

            payload = current_payload(room_dir, room_id)
            if payload:
                emit("immersive_music", payload)
        except Exception:  # noqa: BLE001 - 补发失败不能影响进房
            logger.debug("immersive music resync failed", exc_info=True)

    @socketio.on("leave_room")
    def handle_leave_room(data):
        if not _session_is_current():
            emit("session_expired")
            disconnect()
            return

        payload = data if isinstance(data, dict) else {}
        room_id = str(payload.get("room_id") or "").strip()
        if not room_id:
            return
        user_id = session.get("user_id")
        was_in_room = is_user_in_room(user_id, room_id)
        leave_room(room_id)
        if user_id is not None:
            _remove_room_for_socket(str(user_id), cast(Any, request).sid, room_id)
        if was_in_room:
            log_room_event(
                message=user_action_text(session.get("username"), "离开了房间"),
                actor=session.get("username"),
                room_id=room_id,
                rooms_dir=current_app.config.get("ROOMS_DIR"),
                logger_=logger,
                用户ID=user_id,
            )
            _notify_room_members_changed(room_id)

    @socketio.on("send_message")
    def handle_send_message(data):
        if not _session_is_current():
            emit("session_expired")
            disconnect()
            return

        payload = data if isinstance(data, dict) else {}
        room_id = str(payload.get("room_id") or "").strip()
        # 只允许在当前已加入的房间内发言；缺省不再广播到所有在线用户。
        if room_id and is_user_in_room(session.get("user_id"), room_id):
            socketio.emit("new_message", payload, room=room_id, include_self=False)

    @socketio.on("typing")
    def handle_typing(data):
        if not _session_is_current():
            emit("session_expired")
            disconnect()
            return

        payload = data if isinstance(data, dict) else {}
        room_id = str(payload.get("room_id") or "").strip()
        if room_id and is_user_in_room(session.get("user_id"), room_id):
            socketio.emit("user_typing", payload, room=room_id, include_self=False)

    @socketio.on("immersive_music_report")
    def handle_immersive_music_report(data):
        """接收客户端的播放反馈（交叉淡化完成 / 加载失败），写入房间控制台。"""
        if not _session_is_current():
            emit("session_expired")
            disconnect()
            return

        payload = data if isinstance(data, dict) else {}
        room_id = str(payload.get("room_id") or "").strip()
        if not room_id or not is_user_in_room(session.get("user_id"), room_id):
            return
        event = str(payload.get("event") or "").strip().lower()
        if event not in {"crossfade_done", "load_failed", "play_failed"}:
            return
        track_key = str(payload.get("track_key") or "")[:160]
        title = str(payload.get("title") or track_key or "-")[:160]
        artist = str(payload.get("artist") or "未知作者")[:160]
        reason = str(payload.get("reason") or "")[:160]

        dedupe_key = f"{room_id}|{event}|{track_key}|{reason}"
        now = time.time()
        with _MUSIC_REPORT_LOCK:
            if now - _MUSIC_REPORT_SEEN.get(dedupe_key, 0.0) < 120:
                return
            _MUSIC_REPORT_SEEN[dedupe_key] = now
            if len(_MUSIC_REPORT_SEEN) > 512:
                cutoff = now - 3600
                for key in [name for name, stamp in _MUSIC_REPORT_SEEN.items() if stamp < cutoff]:
                    _MUSIC_REPORT_SEEN.pop(key, None)

        rooms_dir = current_app.config.get("ROOMS_DIR")
        details: dict[str, Any] = {"track_key": track_key}
        if event == "crossfade_done":
            seconds = payload.get("seconds")
            if isinstance(seconds, (int, float)):
                details["seconds"] = round(float(seconds), 1)
            log_room_event(
                room_id=room_id,
                rooms_dir=rooms_dir,
                message=f"交叉淡化完成：{title} — {artist}",
                level="info",
                actor="配乐引擎",
                source="immersive",
                **details,
            )
            return
        label = "加载失败" if event == "load_failed" else "播放失败"
        log_room_event(
            room_id=room_id,
            rooms_dir=rooms_dir,
            message=f"外链曲目{label}：{title} — {artist}（{reason or '未知原因'}）",
            level="warning",
            actor="配乐引擎",
            source="immersive",
            reason=reason,
            **details,
        )
