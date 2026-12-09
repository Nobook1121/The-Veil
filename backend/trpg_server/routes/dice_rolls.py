"""玩家投掷 REST 接口与动画降级日志。"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from flask import Blueprint, request, session

from trpg_server.responses import error_response, success_response
from trpg_server.room_log import log_room_event
from trpg_server.agents.dice_settings import DICE_ANIMATION_LEVELS
from trpg_server.agents import player_roll
from trpg_server.agents.player_roll import result_snapshot
from trpg_server.routes.rooms import (
    ROOM_ROLE_ADMIN,
    ROOM_ROLE_OWNER,
    _can_access,
    _denied,
    _find_member,
    _find_room,
    _is_elevated,
    _require_login,
    _room_permission,
)

bp = Blueprint("dice_rolls", __name__)
logger = logging.getLogger(__name__)

_DEGRADATION_LOCK = threading.Lock()
_DEGRADATION_HITS: dict[str, list[float]] = {}
_DEGRADATION_LIMIT = 30
_DEGRADATION_WINDOW = 60.0
_DEGRADATION_SESSION_SEEN: set[tuple[str, str, str, str]] = set()
_ROLL_RATE_LOCK = threading.Lock()
_ROLL_RATE_HITS: dict[str, list[float]] = {}
_ROLL_RATE_LIMIT = 60
_ROLL_RATE_WINDOW = 60.0


def _roll_rate_limited():
    uid = str(session.get("user_id") or "")
    now = time.monotonic()
    with _ROLL_RATE_LOCK:
        if len(_ROLL_RATE_HITS) > 512:
            for key in [k for k, vals in _ROLL_RATE_HITS.items() if not vals or now - vals[-1] >= _ROLL_RATE_WINDOW]:
                _ROLL_RATE_HITS.pop(key, None)
        hits = [stamp for stamp in _ROLL_RATE_HITS.get(uid, []) if now - stamp < _ROLL_RATE_WINDOW]
        if len(hits) >= _ROLL_RATE_LIMIT:
            _ROLL_RATE_HITS[uid] = hits
            return error_response("投掷请求过于频繁，请稍后再试", 429, "dice.rate_limited")
        hits.append(now)
        _ROLL_RATE_HITS[uid] = hits
    return None


def _can_manage(info: dict[str, Any]) -> bool:
    if _is_elevated() or str(info.get("creator_id")) == str(session.get("user_id")):
        return True
    member = _find_member(info, user_id=session.get("user_id"), active_only=True)
    return _room_permission(member, info) in {ROOM_ROLE_OWNER, ROOM_ROLE_ADMIN}


def _pending_state(room_id: str, request_id: str | None = None) -> dict[str, Any] | None:
    state = player_roll.get_pending(room_id, request_id)
    return state


@bp.route("/api/rooms/<room_id>/secret-roll", methods=["POST"])
def secret_roll(room_id):
    """秘密骰/私骰：任何房间成员都能发起，结果只回给调用者，日志只进 DM 受众。

    与 AI 工具的 ``dice.roll dark=true`` 走同一套 audience="dm" 可见性（见
    room_log 的 filter_room_log_for_viewer 与 socket_events 的定向广播）：
    - 不生成骰卡、不广播骰桌动画；
    - 结果文本写入房间日志但标 ``audience="dm"``，普通玩家读取日志时看不到；
    - 调用者通过本次 HTTP 响应拿到结果（GM 用，玩家私骰同样适用）。
    """
    login_error = _require_login()
    if login_error:
        return login_error
    room_dir, info = _find_room(room_id)
    if not room_dir:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited

    data = request.get_json(silent=True) or {}
    expression = str(data.get("expression") or "").strip()
    if not expression:
        return error_response("dice expression is required", 400, "dice expression is required")

    from trpg_server.agents.tools.dice import roll_dice

    result = roll_dice({"expression": expression})
    if result.get("error"):
        return error_response(result["error"], 400, "invalid dice expression")

    log_room_event(
        room_dir,
        result["summary"],
        source="dice",
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        暗投="是",
        audience="dm",
    )
    return success_response(result, "Secret roll resolved")


@bp.route("/api/rooms/<room_id>/dice-requests", methods=["GET"])
def list_dice_requests(room_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    return success_response({"pending": _pending_state(room_id)}, "Dice request loaded successfully")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>", methods=["GET"])
def get_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    state = _pending_state(room_id, request_id)
    if state is None:
        return error_response("Dice request not found", 404, "Dice request not found")
    return success_response(state, "Dice request loaded successfully")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/roll", methods=["POST"])
def roll_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    result, error = player_roll.resolve_roll(room_id, request_id, session.get("user_id"))
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "forbidden":
        log_room_event(
            _path,
            "非目标玩家尝试投掷",
            actor=session.get("username"),
            room_id=room_id,
            logger_=logger,
            请求ID=request_id,
        )
        return error_response("Only the requested player may roll", 403, "Forbidden")
    if error == "already_rolled":
        return error_response("Dice request already rolled", 409, "Already rolled")
    data = {"request_id": request_id, **_roll_state(room_id, request_id), **result_snapshot(result or {})}
    return success_response(data, "Dice rolled successfully")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/begin", methods=["POST"])
def begin_dice_request(room_id, request_id):
    """物理结果模式：开始动画投掷，生成所有客户端共享的确定性种子。"""
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    payload = request.get_json(silent=True) or {}
    is_reroll = bool(payload.get("reroll"))
    forced = _can_manage(info)
    data, error = player_roll.begin_roll(
        room_id,
        request_id,
        session.get("user_id"),
        reroll=is_reroll,
        force=forced,
    )
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "forbidden":
        return error_response("Only the requested player may roll", 403, "Forbidden")
    if error == "already_rolled":
        return error_response("Dice request already rolled", 409, "Already rolled")
    if error == "not_rolled":
        return error_response("Roll the dice before rerolling", 409, "Not rolled")
    if error == "already_finished":
        return error_response("Dice request already finished", 409, "Already finished")
    if error == "reroll_disabled":
        return error_response("Reroll is disabled in this room", 409, "Reroll disabled")
    if error == "reroll_exhausted":
        return error_response("No rerolls remaining", 409, "Reroll exhausted")
    return success_response(data or {}, "Dice rolling started")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/faces", methods=["POST"])
def submit_dice_faces(room_id, request_id):
    """物理结果模式：客户端上报骰子落定后朝上的面，由服务端完成结算。"""
    login_error = _require_login()
    if login_error:
        return login_error
    path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    payload = request.get_json(silent=True) or {}
    raw_faces = payload.get("faces")
    if raw_faces is None:
        raw_faces = []
    if not isinstance(raw_faces, list):
        return error_response("faces must be a list of integers", 400, "Invalid faces")
    try:
        faces = [int(value) for value in raw_faces]
    except (TypeError, ValueError):
        return error_response("faces must be a list of integers", 400, "Invalid faces")
    if len(faces) > 200:
        return error_response("too many faces", 400, "Invalid faces")
    fallback = bool(payload.get("fallback"))
    forced = _can_manage(info)
    result, error = player_roll.submit_faces(
        room_id,
        request_id,
        session.get("user_id"),
        faces,
        fallback=fallback,
        force=forced,
    )
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "forbidden":
        log_room_event(
            path,
            "非目标玩家尝试上报骰面",
            actor=session.get("username"),
            room_id=room_id,
            logger_=logger,
            请求ID=request_id,
        )
        return error_response("Only the requested player may roll", 403, "Forbidden")
    if error == "invalid_faces":
        return error_response("dice faces do not match the roll plan", 400, "Invalid faces")
    if error == "already_rolled" and result is None:
        return error_response("Dice request already rolled", 409, "Already rolled")
    data = {"request_id": request_id, **_roll_state(room_id, request_id), **result_snapshot(result or {})}
    return success_response(data, "Dice result resolved")


def _roll_state(room_id: str, request_id: str) -> dict[str, Any]:
    """附加当前状态与剩余重投次数，供前端更新按钮。"""
    state = player_roll.get_pending(room_id, request_id)
    if not state:
        return {"state": "finished", "remaining": 0}
    reroll = state.get("reroll") if isinstance(state.get("reroll"), dict) else {}
    return {
        "state": state.get("state"),
        "remaining": reroll.get("remaining", 0),
        "reroll": reroll,
    }


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/options", methods=["POST"])
def select_dice_options(room_id, request_id):
    """掷骰前选择「可选加值」（神导术 +1d4 / 祝福 +1d4）。

    只改这次投掷的结算参数，不推进状态机：选完仍然要投掷（``/begin`` 或
    ``/roll``）。空数组 = 明确选择「不加」。
    """
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    payload = request.get_json(silent=True) or {}
    raw = payload.get("options")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        return error_response("options must be a list of option ids", 400, "Invalid options")
    applied, error = player_roll.apply_bonus_options(
        room_id,
        request_id,
        session.get("user_id"),
        raw,
        force=_can_manage(info),
    )
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "forbidden":
        return error_response("Only the requested player may choose options", 403, "Forbidden")
    if error == "already_rolled":
        return error_response("Dice request already rolled", 409, "Already rolled")
    if error == "unsupported":
        return error_response("This dice request has no optional bonuses", 409, "No options")
    return success_response(
        {"request_id": request_id, "options": applied or [], **_roll_state(room_id, request_id)},
        "Dice options applied",
    )


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/reroll", methods=["POST"])
def reroll_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    result, error = player_roll.reroll(room_id, request_id, session.get("user_id"))
    state = _roll_state(room_id, request_id)
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "forbidden":
        return error_response("Only the requested player may reroll", 403, "Forbidden")
    if error == "not_rolled":
        return error_response("Roll the dice before rerolling", 409, "Not rolled")
    if error == "already_finished":
        return error_response("Dice request already finished", 409, "Already finished")
    if error == "reroll_disabled":
        return error_response("Reroll is disabled in this room", 409, "Reroll disabled")
    if error == "reroll_exhausted":
        return error_response("No rerolls remaining", 409, "Reroll exhausted")
    return success_response({"request_id": request_id, **state, **result_snapshot(result or {})}, "Dice rerolled successfully")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/confirm", methods=["POST"])
def confirm_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    result, error = player_roll.confirm_roll(
        room_id,
        request_id,
        session.get("user_id"),
        operator=str(session.get("username") or ""),
    )
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "forbidden":
        return error_response("Only the requested player may confirm", 403, "Forbidden")
    if error == "not_rolled":
        return error_response("Roll the dice before confirming", 409, "Not rolled")
    data = {"request_id": request_id, "state": "finished", "remaining": 0, "confirmed": True, **result_snapshot(result or {})}
    return success_response(data, "Dice result confirmed")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/complete", methods=["POST"])
def complete_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited
    ok, error = player_roll.complete_roll(room_id, request_id, session.get("user_id"))
    if error == "forbidden":
        return error_response("Only the requested player may complete", 403, "Forbidden")
    # 请求可能已被超时/自动完成清理；对客户端保持幂等。
    return success_response(
        {"request_id": request_id, "completed": ok, **_roll_state(room_id, request_id)},
        "Dice request completed",
    )


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/cancel", methods=["POST"])
def cancel_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_manage(info):
        return _denied(room_id)
    result, error = player_roll.cancel_roll(room_id, request_id, str(session.get("username") or ""))
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "already_rolled":
        return error_response("Dice request already rolled", 409, "Already rolled")
    log_room_event(
        path,
        "取消了等待中的投掷",
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        请求ID=request_id,
    )
    return success_response({"request_id": request_id, "cancelled": True, "summary": (result or {}).get("summary")}, "Dice request cancelled")


@bp.route("/api/rooms/<room_id>/dice-requests/<request_id>/force", methods=["POST"])
def force_dice_request(room_id, request_id):
    login_error = _require_login()
    if login_error:
        return login_error
    _path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_manage(info):
        return _denied(room_id)
    operator = str(session.get("username") or "")
    result, error = player_roll.resolve_roll(room_id, request_id, session.get("user_id"), force=True, operator=operator)
    if error == "not_found":
        return error_response("Dice request not found", 404, "Dice request not found")
    if error == "already_rolled":
        return error_response("Dice request already rolled", 409, "Already rolled")
    data = {
        "request_id": request_id,
        "forced": True,
        "operator": operator,
        "state": "forced",
        "remaining": 0,
        **result_snapshot(result or {}),
    }
    return success_response(data, "Dice request forced")


def _rate_limited(room_id: str) -> bool:
    now = time.time()
    with _DEGRADATION_LOCK:
        hits = [stamp for stamp in _DEGRADATION_HITS.get(room_id, []) if now - stamp < _DEGRADATION_WINDOW]
        if len(hits) >= _DEGRADATION_LIMIT:
            _DEGRADATION_HITS[room_id] = hits
            return True
        hits.append(now)
        _DEGRADATION_HITS[room_id] = hits
        return False


@bp.route("/api/rooms/<room_id>/dice-animation/degraded", methods=["POST"])
def report_dice_degradation(room_id):
    login_error = _require_login()
    if login_error:
        return login_error
    path, info = _find_room(room_id)
    if not info:
        return error_response("Room not found", 404, "Room not found")
    if not _can_access(info):
        return _denied(room_id)
    limited = _roll_rate_limited()
    if limited:
        return limited

    payload = request.get_json(silent=True) or {}
    from_level = str(payload.get("from_level") or "").strip().lower()
    to_level = str(payload.get("to_level") or "").strip().lower()
    if from_level not in DICE_ANIMATION_LEVELS or to_level not in DICE_ANIMATION_LEVELS:
        return error_response("Invalid animation level", 400, "bad_level")
    reason = str(payload.get("reason") or "unknown")[:120]
    scope = "session" if str(payload.get("scope") or "").lower() == "session" else "roll"
    dice = payload.get("dice") if isinstance(payload.get("dice"), dict) else {}

    if scope == "session":
        key = (room_id, from_level, to_level, reason)
        with _DEGRADATION_LOCK:
            if key in _DEGRADATION_SESSION_SEEN:
                return success_response({"logged": False}, "Degradation already reported")
            _DEGRADATION_SESSION_SEEN.add(key)

    if _rate_limited(room_id):
        logger.warning("Dice degradation log rate limit reached for room %s; dropped entry", room_id)
        return success_response({"logged": False}, "Degradation rate limited")

    log_room_event(
        path,
        f"骰子动画降级：{from_level} → {to_level}",
        level="warning",
        source="dice_animation",
        actor=session.get("username"),
        room_id=room_id,
        logger_=logger,
        请求ID=payload.get("request_id"),
        工具=str(payload.get("tool_name") or ""),
        原档位=from_level,
        新档位=to_level,
        原因=reason,
        错误=str(payload.get("error") or "")[:500],
        范围=scope,
        骰子=dice,
    )
    return success_response({"logged": True}, "Degradation reported")
