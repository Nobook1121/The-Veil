"""AI 请求原文日志：把每次模型调用的完整请求体与返回体单独落盘。

主日志（``logging_config`` 里 5MB × 5 的轮转文件）只记业务事件，AI 请求/响应原文
仅在 ``ai.debug_mode`` 打开时输出，且很快会被后续业务日志冲掉。排查「模型到底看到了
什么、又原样返回了什么」时这段原文必不可少，因此这里另开一条通道：

* 目录：``<LOGS_DIR>/ai-requests/YYYY-MM-DD.jsonl``（与用量日志
  :func:`trpg_server.agents.telemetry._usage_path` 共用同一个 ``LOGS_DIR``，
  不另立数据根），一行一次模型调用，``ensure_ascii=False`` 便于直接 grep 中文；
* 正文原样保存：只把 ``headers``/``api_key`` 一类凭据字段整值打码，**不做长度截断**；
* 单日文件上限 :data:`MAX_DAILY_BYTES`（200MB），触顶后停止写入并 warning 一次；
* 超过 ``ai_request_log_retention_days`` 天的 ``*.jsonl`` 在进程内首次写入时清理一次；
* 写入全程容错：日志失败绝不影响请求本身，异常只 warning。

一次玩家发言通常有 3-5 次模型调用（工具循环），每次调用单独一行；``turn_id`` 与
``step`` 用于把它们串回同一回合。该日志含玩家对话原文，仅建议保存在本机。
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from trpg_server.config.secret_keys import is_sensitive_key

logger = logging.getLogger(__name__)

# 子目录名与文件名格式；日期前缀也用作保留期清理的判断依据。
DIR_NAME = "ai-requests"
DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")

# 记录模式：all（每次调用都记）/ errors_only（只记失败的那次）。
MODE_ALL = "all"
MODE_ERRORS_ONLY = "errors_only"
MODES = (MODE_ALL, MODE_ERRORS_ONLY)

DEFAULT_RETENTION_DAYS = 7
RETENTION_MIN_DAYS = 1
RETENTION_MAX_DAYS = 30

# 单日文件上限。正常使用（一天几十上百次调用 × 每次几十 KB）远低于此；只有异常放大
# （循环报错、超大剧本导入）才会触顶，那时停写比把磁盘写满更重要。
MAX_DAILY_BYTES = 200 * 1024 * 1024

# 凭据类字段整值替换成该掩码；正文（messages/choices/工具结果）一律原样。
REDACTED = "<redacted>"
# ``headers`` 不在 ``secret_keys`` 的后缀清单里（它不是「密钥」而是「装密钥的容器」），
# 但整个头字典里通常只有 Authorization，直接整块打码最安全。
_REDACTED_CONTAINER_KEYS = frozenset({"headers"})

_write_lock = threading.Lock()
# 进程内标记：过期文件清理每个目录只做一次，避免每次写入都扫目录。
_cleanup_done: set[str] = set()
# 触顶 / 写失败告警去重，避免一个卡死的循环刷爆主日志。
_quota_warned: set[str] = set()
_write_failure_warned = False


def normalize_mode(mode: Any) -> str:
    """归一化记录模式；未知取值回落到 ``all``（宁可多记，不要悄悄丢）。"""
    text = str(mode or "").strip().lower()
    return text if text in MODES else MODE_ALL


def normalize_retention_days(value: Any) -> int:
    """归一化保留天数到 1-30；非法值回落到默认 7 天。"""
    try:
        days = int(value)
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS
    return max(RETENTION_MIN_DAYS, min(RETENTION_MAX_DAYS, days))


def requests_dir(log_dir: str | Path) -> Path:
    return Path(log_dir) / DIR_NAME


def daily_path(log_dir: str | Path, day: date | None = None) -> Path:
    return requests_dir(log_dir) / f"{(day or date.today()).isoformat()}.jsonl"


def resolve_log_dir() -> Path | None:
    """主日志目录：优先取 Flask 应用配置里的 ``LOGS_DIR``。

    不在应用上下文里（例如纯函数单测）时返回 ``None``，调用方据此跳过写入，
    避免把测试数据写进真实数据目录。
    """
    try:
        from flask import current_app, has_app_context

        from trpg_server.settings import LOGS_DIR
    except Exception:  # pragma: no cover - 缺 Flask/配置时的兜底
        return None
    if not has_app_context():
        return None
    try:
        return Path(current_app.config.get("LOGS_DIR", LOGS_DIR))
    except Exception:  # pragma: no cover - 应用配置损坏时不影响请求
        return None


def _is_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    if key.strip().lower() in _REDACTED_CONTAINER_KEYS:
        return True
    return is_sensitive_key(key)


def redact(value: Any) -> Any:
    """递归打码凭据字段；其余内容（含正文）原样返回。"""
    if isinstance(value, dict):
        return {
            key: REDACTED if _is_sensitive_key(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def _optional(value: Any) -> Any:
    """空字符串统一成 ``None``，避免同一字段出现两种「没有」。"""
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return value


def _status_failed(status_code: Any) -> bool:
    try:
        return int(status_code) >= 400
    except (TypeError, ValueError):
        return False


def extract_finish_reason(data: Any, fallback: Any = None) -> Any:
    """从响应体里取结束原因；chat/completions 与 Responses 两种形状都认。"""
    if fallback not in (None, ""):
        return fallback
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict) and first.get("finish_reason"):
            return first["finish_reason"]
    for key in ("finish_reason", "stop_reason"):
        if data.get(key):
            return data[key]
    incomplete = data.get("incomplete_details")
    if isinstance(incomplete, dict) and incomplete.get("reason"):
        return incomplete["reason"]
    return None


def _file_day(path: Path) -> date | None:
    match = DATE_FILE_RE.match(path.name)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            return None
    try:
        return date.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def cleanup_expired(
    directory: str | Path,
    retention_days: Any = DEFAULT_RETENTION_DAYS,
    *,
    today: date | None = None,
) -> list[Path]:
    """删除超过保留天数的 ``*.jsonl``，返回被删掉的文件列表。

    判断依据优先取文件名里的日期（本模块自己写的格式），名字不符合格式时回落到
    mtime，这样手工改名过的文件也能被清理。
    """
    target = Path(directory)
    if not target.is_dir():
        return []
    keep_days = normalize_retention_days(retention_days)
    cutoff = (today or date.today()) - timedelta(days=keep_days)
    removed: list[Path] = []
    for path in sorted(target.glob("*.jsonl")):
        file_day = _file_day(path)
        if file_day is None or file_day >= cutoff:
            continue
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            logger.warning("AI 请求原文日志删除过期文件失败：%s", path)
    if removed:
        logger.info("AI 请求原文日志清理了 %s 个过期文件（保留 %s 天）", len(removed), keep_days)
    return removed


def _cleanup_once(directory: Path, retention_days: Any) -> None:
    """进程内首次写入时清理一次过期文件（调用方已持有写锁）。"""
    key = str(directory)
    if key in _cleanup_done:
        return
    _cleanup_done.add(key)
    try:
        cleanup_expired(directory, retention_days)
    except Exception:  # noqa: BLE001 - 清理失败不影响写入
        logger.warning("AI 请求原文日志清理过期文件失败：%s", directory, exc_info=True)


def _has_room(path: Path, addition: int) -> bool:
    """按字节估算是否还在单日上限内；触顶时 warning 一次（调用方已持有写锁）。"""
    limit = MAX_DAILY_BYTES
    if limit <= 0:
        _warn_quota(path, limit)
        return False
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    if size + addition <= limit:
        return True
    _warn_quota(path, limit)
    return False


def _warn_quota(path: Path, limit: int) -> None:
    key = str(path)
    if key in _quota_warned:
        return
    _quota_warned.add(key)
    logger.warning(
        "AI 请求原文日志已达单日上限 %s 字节（%s），今日后续调用不再写入原文日志；"
        "清理该文件或调小请求量后重启即可恢复",
        limit,
        path,
    )


def _warn_write_failure(exc: BaseException) -> None:
    global _write_failure_warned
    if _write_failure_warned:
        return
    _write_failure_warned = True
    logger.warning("AI 请求原文日志写入失败（不影响请求本身）：%s", exc)


def _append_line(path: Path, line: str) -> None:
    """唯一的落盘动作（测试用它模拟磁盘写失败）。"""
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


def build_record(
    *,
    request_id: Any = None,
    turn_id: Any = None,
    step: Any = None,
    room_id: Any = None,
    thread_id: Any = None,
    user_id: Any = None,
    role: Any = None,
    platform: Any = None,
    model: Any = None,
    url: Any = None,
    payload: Any = None,
    tools: Any = None,
    status_code: Any = None,
    raw_text: Any = None,
    data: Any = None,
    finish_reason: Any = None,
    usage: Any = None,
    latency_ms: Any = None,
    retries: Any = 0,
    error: Any = None,
    now: datetime | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """构造一条记录：字段恒在（缺省 ``None``），便于下游按列解析。

    ``extra`` 里的键会原样并入记录（值同样经脱敏），供调用方追加临时字段
    （例如 ``headers``——整块打码后保存，便于确认请求头没被改写）。
    """
    moment = now or datetime.now()
    record = {
        "timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3],
        "day": moment.date().isoformat(),
        # ---- 关联 ----
        "request_id": str(request_id) if request_id else uuid4().hex,
        "turn_id": _optional(turn_id),
        "step": _optional(step),
        "room_id": _optional(room_id),
        "thread_id": _optional(thread_id),
        "user_id": _optional(user_id),
        "role": _optional(role),
        # ---- 请求 ----
        "platform": _optional(platform),
        "model": _optional(model),
        "url": _optional(url),
        "payload": payload,
        "tools": tools,
        # ---- 响应 ----
        "status_code": status_code,
        "raw_text": raw_text,
        "data": data if isinstance(data, dict) else None,
        "finish_reason": extract_finish_reason(data, finish_reason),
        # ---- 用量与异常 ----
        "usage": usage,
        "latency_ms": latency_ms,
        "retries": int(retries or 0),
        "error": _optional(error),
    }
    for key, value in extra.items():
        record.setdefault(key, value)
    return record


def record_ai_request(
    log_dir: str | Path | None = None,
    *,
    enabled: bool = True,
    mode: Any = MODE_ALL,
    retention_days: Any = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
    **fields: Any,
) -> Path | None:
    """写一条 AI 请求原文记录，返回写入的文件路径（未写入时 ``None``）。

    ``fields`` 见 :func:`build_record`。任何异常都只 warning，绝不向调用方抛出——
    这条日志是用来排查问题的，不能反过来把请求弄挂。
    """
    if not enabled:
        return None
    failed = bool(fields.get("error")) or _status_failed(fields.get("status_code"))
    if normalize_mode(mode) == MODE_ERRORS_ONLY and not failed:
        return None

    try:
        base = log_dir if log_dir is not None else resolve_log_dir()
        if base is None:
            logger.debug("AI 请求原文日志跳过：没有可用的日志目录")
            return None
        moment = now or datetime.now()
        directory = requests_dir(base)
        path = directory / f"{moment.date().isoformat()}.jsonl"
        record = build_record(now=moment, **fields)
        line = json.dumps(redact(record), ensure_ascii=False, default=str) + "\n"
        payload_bytes = len(line.encode("utf-8"))
        with _write_lock:
            _cleanup_once(directory, retention_days)
            if not _has_room(path, payload_bytes):
                return None
            directory.mkdir(parents=True, exist_ok=True)
            _append_line(path, line)
        return path
    except Exception as exc:  # noqa: BLE001 - 日志失败不能影响请求
        _warn_write_failure(exc)
        return None


def _reset_process_state() -> None:
    """清空进程内标记（清理/告警去重）。仅供测试使用。"""
    global _write_failure_warned
    with _write_lock:
        _cleanup_done.clear()
        _quota_warned.clear()
        _write_failure_warned = False
