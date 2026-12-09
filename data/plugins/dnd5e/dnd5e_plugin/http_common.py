"""dnd5e 插件 HTTP 路由共享鉴权与房间上下文辅助。"""

from __future__ import annotations

import logging
from typing import Any

from flask import current_app, session

from trpg_server.responses import error_response
from trpg_server.room_access import can_access, find_room, is_elevated
from trpg_server.room_rules import (
    RuleOperationError,
    member_card,
    resolve_member,
    resolve_rule_id,
)

logger = logging.getLogger("dnd5e_plugin.http")
_OWNER_ROLES = {"owner", "admin"}


def _member_is_active(member: Any) -> bool:
    if not isinstance(member, dict):
        return False
    if member.get("is_active", True) is False:
        return False
    if str(member.get("status") or "").strip().lower() == "removed":
        return False
    return True


def _rank(info: dict[str, Any]) -> int:
    user_id = str(session.get("user_id") or "")
    if is_elevated():
        return 2
    if user_id and user_id == str(info.get("creator_id") or ""):
        return 2
    for member in info.get("members") or []:
        if not _member_is_active(member):
            continue
        if str(member.get("user_id") or "") != user_id:
            continue
        if str(member.get("room_role") or "").strip().lower() in _OWNER_ROLES:
            return 2
    return 0


def _room_or_error(room_id: str):
    room_dir, info = find_room(room_id)
    if not info:
        return None, None, error_response("房间不存在。", 404, "room.not_found")
    if not can_access(info, session.get("user_id"), session.get("role", "USER")):
        return None, None, error_response("你不在这个房间里。", 403, "room.access_denied")
    ruleset_id = resolve_rule_id(info, scenarios_dir=current_app.config.get("SCENARIOS_DIR"))
    if ruleset_id != "dnd5e":
        return None, None, error_response(
            "当前房间的规则集不是 D&D 5e。", 400, "dnd5e.ruleset_mismatch"
        )
    return room_dir, info, None


def _member_for(info: dict[str, Any], target: Any) -> dict[str, Any]:
    try:
        return resolve_member(
            info,
            target,
            actor_id=session.get("user_id"),
            actor_rank=_rank(info),
            fallback_to_actor=not str(target or "").strip(),
        )
    except RuleOperationError as exc:
        raise _HttpError(exc.message, exc.status, exc.code) from exc


def _card_for(info: dict[str, Any], target: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    member = _member_for(info, target)
    try:
        card = member_card(member)
    except RuleOperationError as exc:
        raise _HttpError(exc.message, exc.status, exc.code) from exc
    return member, card


class _HttpError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "dnd5e.error") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code



def _login_error():
    """登录校验（与核心路由同款文案与错误码）。"""
    if "user_id" in session:
        return None
    return error_response("Please login first", 401, "Not logged in")
