"""AI 用量与缓存汇总：只读地聚合「AI 请求原文日志」。

面板要回答三个问题——今天调了多少次、缓存命中率多少、大概花了多少钱。前两个的
原始数据在 :mod:`trpg_server.agents.ai_request_log` 写的
``<LOGS_DIR>/ai-requests/YYYY-MM-DD.jsonl``：一行一次模型调用，带 ``usage``（上游原样
返回的用量字典）、``platform`` / ``model`` / ``latency_ms`` / ``status_code`` / ``room_id``。

本模块只做聚合，不写任何文件、不改日志格式，也不依赖 Flask 上下文；日志目录不存在
（新装站点）时返回零值而不是报错。单日文件可能上百 MB，因此按行流式读取，不把整份
文件读进内存。

口径说明：

* ``cache_hit_rate`` 是 **0-1 的比例**（``cached_tokens / prompt_tokens``），不是百分数；
  与 :func:`trpg_server.agents.telemetry.calculate_cache_hit_rate`（返回 0-100）不同——
  这里按汇总后的总命中比例算，避免本地命中（token 全 0）稀释平均值；
* ``failed`` 是 ``requests`` 的子集（``status_code >= 400`` 或记录里带 ``error``）；
  失败调用通常没有 usage，因此 token 自然为 0，但仍计入请求次数；
* ``by_model`` 按 ``platform/model`` 分组，缺字段时用 ``unknown`` 占位；
* ``days`` 是窗口内每天一条的分项（按日期升序），``days`` 参数取窗口长度，
  1 表示只看今天。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterator

from trpg_server.agents.ai_request_log import DATE_FILE_RE, requests_dir

# 面板只做「最近几天」的即时观察，窗口上限与日志保留期（7 天）保持同一量级，
# 免得读一堆即将被清理的文件。
DEFAULT_SUMMARY_DAYS = 1
MIN_SUMMARY_DAYS = 1
MAX_SUMMARY_DAYS = 7

UNKNOWN_MODEL_KEY = "unknown"


def normalize_days(value: Any, *, default: int = DEFAULT_SUMMARY_DAYS) -> int:
    """把 ``days`` 参数夹到 1-7；非法值回落到 ``default``。"""
    try:
        days = int(value)
    except (TypeError, ValueError):
        return clamp_days(default)
    return clamp_days(days)


def clamp_days(days: int) -> int:
    return max(MIN_SUMMARY_DAYS, min(MAX_SUMMARY_DAYS, int(days)))


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _extract_usage_counts(usage: Any) -> tuple[int, int, int]:
    """从一条记录的 ``usage`` 里取 ``(prompt, completion, cached)``。

    各厂商字段命名不统一：OpenAI 走 ``prompt_tokens`` + ``prompt_tokens_details
    .cached_tokens``，Anthropic 风格走 ``input_tokens`` / ``cache_read_input_tokens``，
    DeepSeek 走顶层 ``prompt_cache_hit_tokens``。逐个探测而不是用 ``or`` 串起来，
    否则合法的 ``0`` 会被当成「没有值」穿透到下一个字段。
    """
    if not isinstance(usage, dict):
        return 0, 0, 0
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    if not isinstance(details, dict):
        details = {}
    prompt_raw = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion_raw = usage.get("completion_tokens", usage.get("output_tokens"))
    prompt = _as_int(prompt_raw)
    if prompt_raw is None:
        # 少数端点只给命中/未命中拆分，没有 prompt_tokens，需要自己还原。
        hit = usage.get("prompt_cache_hit_tokens")
        miss = usage.get("prompt_cache_miss_tokens")
        if hit is not None or miss is not None:
            prompt = _as_int(hit) + _as_int(miss)
    cached = 0
    for candidate in (
        details.get("cached_tokens"),
        usage.get("cached_tokens"),
        usage.get("prompt_cache_hit_tokens"),
        details.get("cache_read_input_tokens"),
        usage.get("cache_read_input_tokens"),
    ):
        if candidate is None:
            continue
        cached = _as_int(candidate)
        break
    # 命中不可能超过输入；上游偶有回报错位，这里夹一下，避免命中率 > 100%。
    cached = min(cached, prompt)
    return prompt, _as_int(completion_raw), cached


def _is_failed(record: dict[str, Any]) -> bool:
    if record.get("error"):
        return True
    status = record.get("status_code")
    if status in (None, ""):
        return False
    try:
        return int(status) >= 400
    except (TypeError, ValueError):
        return False


def _model_key(record: dict[str, Any]) -> str:
    platform = str(record.get("platform") or "").strip() or UNKNOWN_MODEL_KEY
    model = str(record.get("model") or "").strip() or UNKNOWN_MODEL_KEY
    if platform == UNKNOWN_MODEL_KEY and model == UNKNOWN_MODEL_KEY:
        return UNKNOWN_MODEL_KEY
    return f"{platform}/{model}"


def window_days(days: Any = DEFAULT_SUMMARY_DAYS, *, today: date | None = None) -> list[date]:
    """窗口内的日期（升序，含今天）：``days=1`` 只有今天，``days=7`` 是今天往前 6 天。"""
    span = normalize_days(days)
    end = today or date.today()
    return [end - timedelta(days=offset) for offset in range(span - 1, -1, -1)]


def iter_log_files(log_dir: str | Path | None, days: Any = DEFAULT_SUMMARY_DAYS) -> Iterator[tuple[date, Path]]:
    """按日期升序产出窗口内存在的 ``*.jsonl``；目录不存在时什么都不产出。"""
    if log_dir in (None, ""):
        return
    directory = requests_dir(log_dir)
    try:
        if not directory.is_dir():
            return
    except OSError:
        return
    wanted = set(window_days(days))
    entries: list[tuple[date, Path]] = []
    for path in directory.glob("*.jsonl"):
        match = DATE_FILE_RE.match(path.name)
        if not match:
            continue
        try:
            day = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if day in wanted:
            entries.append((day, path))
    entries.sort(key=lambda item: item[0])
    for day, path in entries:
        yield day, path


def iter_records(path: Path) -> Iterator[dict[str, Any]]:
    """逐行流式读一个日志文件，跳过坏行 / 非对象行。

    以 ``errors="replace"`` 打开：被手工编辑或写了一半的文件可能含非法字节，
    那不该让整块面板报错。
    """
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(item, dict):
                yield item


def _empty_bucket() -> dict[str, Any]:
    return {
        "requests": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "failed": 0,
        "_latency_total": 0.0,
        "_latency_count": 0,
    }


def _accumulate(bucket: dict[str, Any], record: dict[str, Any]) -> None:
    prompt, completion, cached = _extract_usage_counts(record.get("usage"))
    bucket["requests"] += 1
    bucket["prompt_tokens"] += prompt
    bucket["cached_tokens"] += cached
    bucket["completion_tokens"] += completion
    if _is_failed(record):
        bucket["failed"] += 1
    latency = record.get("latency_ms")
    if latency not in (None, ""):
        bucket["_latency_total"] += max(0.0, _as_float(latency))
        bucket["_latency_count"] += 1


def _hit_rate(bucket: dict[str, Any]) -> float:
    prompt = bucket["prompt_tokens"]
    if not prompt:
        return 0.0
    return round(bucket["cached_tokens"] / prompt, 4)


def _avg_latency(bucket: dict[str, Any]) -> int:
    count = bucket["_latency_count"]
    if not count:
        return 0
    return int(round(bucket["_latency_total"] / count))


def _public_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    """去掉内部累加字段，补上派生指标。"""
    return {
        "requests": bucket["requests"],
        "prompt_tokens": bucket["prompt_tokens"],
        "cached_tokens": bucket["cached_tokens"],
        "completion_tokens": bucket["completion_tokens"],
        "failed": bucket["failed"],
        "cache_hit_rate": _hit_rate(bucket),
        "avg_latency_ms": _avg_latency(bucket),
    }


def summarize_ai_usage(
    log_dir: str | Path | None,
    *,
    days: Any = DEFAULT_SUMMARY_DAYS,
    room_id: str | None = None,
) -> dict[str, Any]:
    """汇总最近 ``days`` 天的 AI 调用（可选按房间过滤）。

    ``log_dir`` 是 ``LOGS_DIR``（本函数内部再拼 ``ai-requests/``）；目录或文件不存在、
    单行损坏都只影响对应行，不会抛异常。返回结构见模块文档。
    """
    span = normalize_days(days)
    target_room = str(room_id) if room_id not in (None, "") else None
    total = _empty_bucket()
    per_day: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}

    for day, path in iter_log_files(log_dir, span):
        day_key = day.isoformat()
        day_bucket = per_day.setdefault(day_key, _empty_bucket())
        for record in iter_records(path):
            if target_room is not None and str(record.get("room_id") or "") != target_room:
                continue
            _accumulate(day_bucket, record)
            _accumulate(total, record)
            model_bucket = by_model.setdefault(
                _model_key(record),
                {"requests": 0, "prompt_tokens": 0, "cached_tokens": 0},
            )
            prompt, _completion, cached = _extract_usage_counts(record.get("usage"))
            model_bucket["requests"] += 1
            model_bucket["prompt_tokens"] += prompt
            model_bucket["cached_tokens"] += cached

    summary = _public_bucket(total)
    summary["by_model"] = {key: dict(value) for key, value in sorted(by_model.items())}
    summary["days"] = [
        {"day": day_key, **_public_bucket(per_day[day_key])}
        for day_key in sorted(per_day)
    ]
    summary["window_days"] = span
    return summary
