"""KP 回复评价：玩家给「单条 KP 回复」打分的存储与聚合。

每个房间在自身目录下维护 ``feedback.json``：

.. code-block:: json

    {
      "messages": {
        "<message_id>": {
          "labels": {"<user_id>": "too_long", "<user_id2>": "just_right"},
          "updated_at": "..."
        }
      },
      "recent": [{"message_id": "...", "label": "...", "user_id": "...", "at": "..."}]
    }

约定：

- 同一玩家对同一条回复只保留一个评价，后写覆盖；``label`` 为空表示取消评价。
- ``recent`` 只留最近 ``RECENT_LIMIT`` 条，同一 ``(message_id, user_id)`` 只保留最新一条，
  取消评价时对应条目被移除，因此它可以直接当作「最近反馈」读。
- 这是「给这条回复」打分的纠偏信号：不参与骰子、规则、角色卡结算，也不写回
  ``messages.json`` / ``state.json``。
- 并发写与 :mod:`trpg_server.room_usage` 同一做法：模块级 ``RLock`` 串行化读改写。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from trpg_server.json_store import read_json
from trpg_server.json_store import write_json_atomic

FEEDBACK_FILENAME = "feedback.json"

# 四个评价标签：太长 / 太短 / 跑题 / 正好。
FEEDBACK_LABELS = ("too_long", "too_short", "off_script", "just_right")

# 只有 KP 的叙事回复可以被评价；系统/骰点/玩家/触发器消息都不参与。
RATEABLE_MESSAGE_TYPE = "kp"

RECENT_LIMIT = 50

# 纠偏注入只看「最近 3 轮」的反馈，最多展开 2 条提示。
RECENT_ROUNDS = 3

RECENT_DIRECTIVE_LIMIT = 2

# 房间设置里的「回复反馈」汇总默认只看最近 20 条评价。
SUMMARY_LIMIT = 20

# 汇总建议：按优先级从上到下取第一条命中的规则（太长 > 跑题 > 太短）。
SUMMARY_SUGGESTION_RULES = (("too_long", 0.5), ("off_script", 0.3), ("too_short", 0.3))

SUMMARY_SUGGESTIONS = {
    "too_long": "太长占比偏高，可把叙述浓度调到简洁",
    "off_script": "跑题占比偏高，可把剧本忠实度调高",
    "too_short": "太短占比偏高，可把叙述浓度调高",
}

# 前端按 key 取本地化文案；``suggestion`` 本身保留中文原文，EN 端用这个 key 覆盖。
SUMMARY_SUGGESTION_KEYS = {
    "too_long": "room.feedback.suggestion.too_long",
    "off_script": "room.feedback.suggestion.off_script",
    "too_short": "room.feedback.suggestion.too_short",
}

_LOCK = threading.RLock()


def feedback_file(room_dir: Path) -> Path:
    return Path(room_dir) / FEEDBACK_FILENAME


def empty_feedback() -> dict[str, Any]:
    return {"messages": {}, "recent": []}


def empty_counts() -> dict[str, int]:
    return {label: 0 for label in FEEDBACK_LABELS}


def normalize_label(value: Any) -> str:
    """把入参收敛成合法标签；空值/非法值返回空串（空串 = 取消评价）。"""
    candidate = str(value or "").strip().lower()
    return candidate if candidate in FEEDBACK_LABELS else ""


def is_valid_label(value: Any) -> bool:
    return str(value or "").strip().lower() in FEEDBACK_LABELS


def _normalize_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    message_id = str(raw.get("message_id") or "").strip()
    label = normalize_label(raw.get("label"))
    if not message_id or not label:
        return None
    return {
        "message_id": message_id,
        "label": label,
        "user_id": str(raw.get("user_id") or "").strip(),
        "at": str(raw.get("at") or ""),
    }


def _normalize(raw: Any) -> dict[str, Any]:
    data = empty_feedback()
    if not isinstance(raw, dict):
        return data
    raw_messages = raw.get("messages")
    if isinstance(raw_messages, dict):
        for message_id, item in raw_messages.items():
            if not isinstance(item, dict):
                continue
            labels = item.get("labels")
            if not isinstance(labels, dict):
                continue
            cleaned = {}
            for user_id, label in labels.items():
                normalized = normalize_label(label)
                if normalized:
                    cleaned[str(user_id)] = normalized
            if not cleaned:
                continue
            data["messages"][str(message_id)] = {
                "labels": cleaned,
                "updated_at": str(item.get("updated_at") or ""),
            }
    raw_recent = raw.get("recent")
    if isinstance(raw_recent, list):
        for entry in raw_recent:
            normalized_entry = _normalize_entry(entry)
            if normalized_entry is not None:
                data["recent"].append(normalized_entry)
        data["recent"] = data["recent"][-RECENT_LIMIT:]
    return data


def load_feedback(room_dir: Path) -> dict[str, Any]:
    """读取房间评价文件；文件不存在或损坏时返回空结构。"""
    if not room_dir:
        return empty_feedback()
    try:
        raw = read_json(feedback_file(room_dir), default={})
    except Exception:  # noqa: BLE001 - 评价文件损坏不应影响主流程
        raw = {}
    return _normalize(raw)


def counts_for(feedback: dict[str, Any], message_id: str) -> dict[str, int]:
    """聚合某条消息的四个标签计数。"""
    counts = empty_counts()
    entry = (feedback.get("messages") or {}).get(str(message_id)) or {}
    for label in (entry.get("labels") or {}).values():
        normalized = normalize_label(label)
        if normalized:
            counts[normalized] += 1
    return counts


def message_feedback_view(room_dir: Path, message_id: str, user_id: Any) -> dict[str, Any]:
    """返回给前端的视图：当前用户的选择 + 四个标签的聚合计数。"""
    feedback = load_feedback(room_dir)
    entry = (feedback.get("messages") or {}).get(str(message_id)) or {}
    mine = str((entry.get("labels") or {}).get(str(user_id)) or "")
    return {
        "message_id": str(message_id),
        "label": mine,
        "counts": counts_for(feedback, message_id),
    }


def feedback_summary(room_dir: Path, limit: int = SUMMARY_LIMIT) -> dict[str, Any]:
    """房间级「回复反馈」汇总：只统计最近 ``limit`` 条评价。

    Args:
        room_dir: 房间目录。
        limit: 统计窗口（条数），会被收敛到 ``1..RECENT_LIMIT``。

    Returns:
        形如 ``{"total", "counts", "recent", "suggestion"}`` 的汇总；
        ``suggestion`` 在没有任何倾向时是空串（前端据此不渲染提示行）。
    """
    try:
        window = int(limit)
    except (TypeError, ValueError):
        window = SUMMARY_LIMIT
    window = max(1, min(RECENT_LIMIT, window))
    data = load_feedback(room_dir)
    recent = list(data.get("recent") or [])[-window:]
    counts = empty_counts()
    for entry in recent:
        label = normalize_label(entry.get("label"))
        if label:
            counts[label] += 1
    total = len(recent)
    preferred = ""
    for label, threshold in SUMMARY_SUGGESTION_RULES:
        if total and counts[label] / total >= threshold:
            preferred = label
            break
    return {
        "total": total,
        "counts": counts,
        "recent": [
            {"label": normalize_label(entry.get("label")), "at": str(entry.get("at") or "")}
            for entry in recent
        ],
        "suggestion": SUMMARY_SUGGESTIONS.get(preferred, ""),
        # 附加字段：前端在 EN 等非中文 locale 下用它取本地化文案。
        "suggestion_key": SUMMARY_SUGGESTION_KEYS.get(preferred, ""),
    }


def _recent_without(recent: list[dict[str, Any]], message_id: str, user_id: str) -> list[dict[str, Any]]:
    return [
        entry
        for entry in recent
        if not (
            str(entry.get("message_id") or "") == message_id
            and str(entry.get("user_id") or "") == user_id
        )
    ]


def _write_feedback(room_dir: Path, data: dict[str, Any]) -> None:
    write_json_atomic(feedback_file(room_dir), _normalize(data))


def set_message_feedback(room_dir: Path, message_id: str, user_id: Any, label: Any, *, at: str | None = None) -> dict[str, Any]:
    """写入/覆盖/取消一条评价，返回写入后的视图。

    Args:
        room_dir: 房间目录。
        message_id: 被评价的消息 id。
        user_id: 评价者（服务端会话里的 user_id）。
        label: ``too_long`` / ``too_short`` / ``off_script`` / ``just_right``；
            ``""`` / ``None`` 表示取消自己的评价。
        at: 时间字符串，缺省取当前时间（便于测试注入固定值）。

    Returns:
        形如 ``{"message_id", "label", "counts"}`` 的视图。
    """
    normalized_label = normalize_label(label)
    message_key = str(message_id)
    user_key = str(user_id)
    stamp = at or time.strftime("%Y-%m-%d %H:%M:%S")
    with _LOCK:
        data = load_feedback(room_dir)
        messages = data["messages"]
        entry = messages.get(message_key) or {"labels": {}, "updated_at": ""}
        labels = dict(entry.get("labels") or {})
        recent = _recent_without(data.get("recent") or [], message_key, user_key)
        if normalized_label:
            labels[user_key] = normalized_label
            recent.append(
                {
                    "message_id": message_key,
                    "label": normalized_label,
                    "user_id": user_key,
                    "at": stamp,
                }
            )
        else:
            labels.pop(user_key, None)
        if labels:
            messages[message_key] = {"labels": labels, "updated_at": stamp}
        else:
            messages.pop(message_key, None)
        data["recent"] = recent[-RECENT_LIMIT:]
        _write_feedback(room_dir, data)
        return {
            "message_id": message_key,
            "label": normalized_label,
            "counts": counts_for(_normalize(data), message_key),
        }


def find_message(room_dir: Path, message_id: str) -> dict[str, Any] | None:
    """在房间消息里按 id 找到一条消息；找不到返回 ``None``。"""
    if not room_dir or not message_id:
        return None
    try:
        messages = read_json(Path(room_dir) / "messages.json", default=[])
    except Exception:  # noqa: BLE001 - 消息文件短暂不可读时视作不存在
        return None
    if not isinstance(messages, list):
        return None
    target = str(message_id)
    for message in messages:
        if isinstance(message, dict) and str(message.get("id") or "") == target:
            return message
    return None


def is_rateable(message: Any) -> bool:
    """只有 KP 的叙事回复可评；系统/骰点/玩家/触发器消息一律不可评。"""
    if not isinstance(message, dict):
        return False
    return str(message.get("type") or "") == RATEABLE_MESSAGE_TYPE


def _kp_message_ids(messages: Any, rounds: int) -> list[str]:
    if not isinstance(messages, list):
        return []
    ids = [
        str(message.get("id"))
        for message in messages
        if isinstance(message, dict)
        and str(message.get("type") or "") == RATEABLE_MESSAGE_TYPE
        and message.get("id")
    ]
    return ids[-max(1, int(rounds)) :] if ids else []


def recent_feedback_labels(
    room_dir: Path,
    messages: Any,
    *,
    rounds: int = RECENT_ROUNDS,
    limit: int = RECENT_DIRECTIVE_LIMIT,
) -> list[str]:
    """取本房间「最近 ``rounds`` 条 KP 回复」上出现过的反馈标签。

    Args:
        room_dir: 房间目录。
        messages: 房间消息列表（``messages.json`` 的内容）。
        rounds: 只统计最近多少条 KP 回复；更早的反馈不再生效。
        limit: 最多返回多少个标签，最新的在前。

    Returns:
        去重后的标签列表；没有任何反馈时返回空列表（调用方据此零注入）。
    """
    kp_ids = _kp_message_ids(messages, rounds)
    if not kp_ids:
        return []
    wanted = set(kp_ids)
    data = load_feedback(room_dir)
    labels: list[str] = []
    for entry in reversed(list(data.get("recent") or [])):
        if str(entry.get("message_id") or "") not in wanted:
            continue
        label = normalize_label(entry.get("label"))
        if not label or label in labels:
            continue
        labels.append(label)
        if len(labels) >= limit:
            return labels
    if labels:
        return labels
    # ``recent`` 只留 50 条：老房间的评价若已被挤出，按 ``updated_at`` 回退到 messages 表。
    entries = [
        (str((data["messages"][message_id] or {}).get("updated_at") or ""), message_id)
        for message_id in kp_ids
        if message_id in data.get("messages", {})
    ]
    for _, message_id in sorted(entries, reverse=True):
        for label in (data["messages"][message_id].get("labels") or {}).values():
            normalized = normalize_label(label)
            if not normalized or normalized in labels:
                continue
            labels.append(normalized)
            if len(labels) >= limit:
                return labels
    return labels


FEEDBACK_DIRECTIVE_HEADER = "【玩家反馈（最近）】"

FEEDBACK_DIRECTIVE_LINES = {
    # 篇幅纠偏按「自然段 + 每段句数」说，不能再说「几个块」：块=自然段，
    # 「一块只推进一个信息单元」是旧的拆条口径，会把段落重新压成一句一条。
    "too_long": "有回复被标记为「太长」：本轮压到 1–2 个自然段（每段 3–5 句），只保留推进剧情必需的信息。",
    "too_short": "有回复被标记为「太短」：本轮写到 2–3 个自然段（每段 3–6 句），补足玩家能感知的细节，但每段仍然只推进一件事。",
    "off_script": "有回复被标记为「跑题」：本轮严格回到当前场景原文与已写明的线索，不要新增可调查对象。",
    "just_right": "有回复被标记为「正好」：保持上一轮的篇幅与忠实度，不要主动改变节奏。",
}

FEEDBACK_DIRECTIVE_NOTE = "（以上只用于调整你这一轮的写法，不要在叙事里提及反馈这件事。）"


def build_feedback_directive(labels: Any, *, limit: int = RECENT_DIRECTIVE_LIMIT) -> str:
    """把反馈标签拼成一小段纠偏提示；无标签时返回空串（零注入）。

    Args:
        labels: 标签列表，最新的在前。
        limit: 最多展开几条（默认 2），避免提示词膨胀。

    Returns:
        多行中文提示，可直接放进动态系统段落（不属于可缓存静态前缀）。
    """
    picked: list[str] = []
    for label in labels or []:
        normalized = normalize_label(label)
        if normalized and normalized not in picked:
            picked.append(normalized)
        if len(picked) >= limit:
            break
    if not picked:
        return ""
    lines = [FEEDBACK_DIRECTIVE_HEADER]
    lines.extend(f"- {FEEDBACK_DIRECTIVE_LINES[label]}" for label in picked)
    lines.append(FEEDBACK_DIRECTIVE_NOTE)
    return "\n".join(lines)
