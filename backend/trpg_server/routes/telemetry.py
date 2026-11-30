from __future__ import annotations

from flask import Blueprint, current_app, request

from trpg_server.agents.telemetry import load_daily_ai_usage
from trpg_server.agents.usage_report import normalize_days, summarize_ai_usage
from trpg_server.responses import success_response
from trpg_server.security import require_permission_node
from trpg_server.settings import LOGS_DIR


bp = Blueprint("telemetry", __name__)


@bp.route("/api/telemetry/ai/daily", methods=["GET"])
@require_permission_node("settings.ai_models")
def get_daily_ai_usage():
    log_dir = current_app.config.get("LOGS_DIR", LOGS_DIR)
    day = request.args.get("day") or None
    return success_response(data=load_daily_ai_usage(log_dir, day=day))


@bp.route("/api/admin/ai-usage", methods=["GET"])
@require_permission_node("settings.ai_models")
def get_admin_ai_usage():
    """全站点「AI 用量与缓存」汇总（所有房间），口径同房间级 ``/ai-usage``。

    数据源是 AI 请求原文日志；只支持最近 1-7 天，超出范围按边界夹紧，不报错。
    """
    log_dir = current_app.config.get("LOGS_DIR", LOGS_DIR)
    days = normalize_days(request.args.get("days"))
    return success_response(summarize_ai_usage(log_dir, days=days))
