"""AI 用量与缓存汇总：聚合口径、坏行容错、房间与天数过滤。"""

import json
from datetime import date, timedelta

from trpg_server.agents.usage_report import normalize_days, summarize_ai_usage


def _today() -> date:
    return date.today()


def _record(**fields):
    return fields


def _write_day(log_dir, day: date, records, *, extra_lines=()):
    """把记录写进 ``ai-requests/YYYY-MM-DD.jsonl``；``extra_lines`` 原样追加（造坏行）。"""
    directory = log_dir / "ai-requests"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{day.isoformat()}.jsonl"
    lines = [json.dumps(item, ensure_ascii=False) for item in records]
    lines.extend(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _build_logs(tmp_path):
    today = _today()
    yesterday = today - timedelta(days=1)
    stale = today - timedelta(days=8)
    _write_day(
        tmp_path,
        today,
        [
            # OpenAI 风格：cached_tokens 在 prompt_tokens_details 里。
            _record(
                room_id="r-1", platform="openai", model="model-a", status_code=200, latency_ms=3000,
                usage={"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 800}},
            ),
            # DeepSeek 风格：命中 token 在顶层字段。
            _record(
                room_id="r-1", platform="openai", model="model-a", status_code=200, latency_ms=1000,
                usage={"prompt_tokens": 500, "completion_tokens": 50, "prompt_cache_hit_tokens": 100},
            ),
            # 失败调用：有 usage 但 HTTP 5xx，计入 requests 与 failed。
            _record(
                room_id="r-2", platform="deepseek", model="model-b", status_code=500, latency_ms=2000,
                usage={"prompt_tokens": 200, "completion_tokens": 20, "cached_tokens": 0},
            ),
            # 没有 usage 的成功调用：算一次请求、token 全 0。
            _record(room_id="r-1", platform="openai", model="model-a", status_code=200, latency_ms=1000),
        ],
        extra_lines=[
            '{"broken": ',  # 截断的 JSON
            "",  # 空行
            "[1, 2, 3]",  # 合法 JSON 但不是对象
            "null",
        ],
    )
    _write_day(
        tmp_path,
        yesterday,
        [
            _record(
                room_id="r-1", platform="openai", model="model-a", status_code=200, latency_ms=100,
                usage={"prompt_tokens": 100, "completion_tokens": 10, "cached_tokens": 50},
            ),
            # Anthropic 风格：input_tokens / cache_read_input_tokens。
            _record(
                room_id="r-3", platform="anthropic", model="claude", status_code=200, latency_ms=500,
                usage={"input_tokens": 400, "output_tokens": 40, "cache_read_input_tokens": 100},
            ),
        ],
    )
    # 窗口外（8 天前）：days<=7 时不应被读到。
    _write_day(
        tmp_path,
        stale,
        [
            _record(
                room_id="r-1", platform="openai", model="model-a", status_code=200, latency_ms=999,
                usage={"prompt_tokens": 9999, "completion_tokens": 999, "cached_tokens": 9999},
            )
        ],
    )
    return today, yesterday, stale


def test_summary_aggregates_tokens_and_hit_rate(tmp_path):
    _build_logs(tmp_path)

    summary = summarize_ai_usage(tmp_path, days=2, room_id=None)

    # 坏行、空行、非对象行全部跳过：只有 6 次真实调用。
    assert summary["requests"] == 6
    assert summary["prompt_tokens"] == 1700 + 500
    assert summary["cached_tokens"] == 900 + 150
    assert summary["completion_tokens"] == 170 + 50
    assert summary["failed"] == 1
    # 命中率是 0-1 的比例，按汇总后的 cached/prompt 计算。
    assert summary["cache_hit_rate"] == round(1050 / 2200, 4)
    # 延迟只对有 latency_ms 的调用取平均：(3000+1000+2000+1000+100+500)/6
    assert summary["avg_latency_ms"] == 1267


def test_summary_groups_by_platform_and_model(tmp_path):
    _build_logs(tmp_path)

    summary = summarize_ai_usage(tmp_path, days=2)

    by_model = summary["by_model"]
    assert set(by_model) == {"openai/model-a", "deepseek/model-b", "anthropic/claude"}
    assert by_model["openai/model-a"] == {"requests": 4, "prompt_tokens": 1600, "cached_tokens": 950}
    assert by_model["deepseek/model-b"] == {"requests": 1, "prompt_tokens": 200, "cached_tokens": 0}
    assert by_model["anthropic/claude"] == {"requests": 1, "prompt_tokens": 400, "cached_tokens": 100}


def test_summary_filters_by_room(tmp_path):
    _build_logs(tmp_path)

    summary = summarize_ai_usage(tmp_path, days=2, room_id="r-1")

    assert summary["requests"] == 4
    assert summary["prompt_tokens"] == 1600
    assert summary["cached_tokens"] == 950
    assert summary["completion_tokens"] == 160
    assert summary["failed"] == 0
    assert summary["cache_hit_rate"] == round(950 / 1600, 4)
    assert summary["avg_latency_ms"] == 1275
    # 其它房间的模型不应出现在分组里。
    assert set(summary["by_model"]) == {"openai/model-a"}


def test_summary_respects_day_window(tmp_path):
    today, yesterday, stale = _build_logs(tmp_path)

    one_day = summarize_ai_usage(tmp_path, days=1)
    assert one_day["requests"] == 4
    assert one_day["prompt_tokens"] == 1700
    assert [item["day"] for item in one_day["days"]] == [today.isoformat()]
    assert one_day["days"][0]["requests"] == 4

    two_days = summarize_ai_usage(tmp_path, days=2)
    assert [item["day"] for item in two_days["days"]] == [yesterday.isoformat(), today.isoformat()]
    assert two_days["days"][0]["requests"] == 2
    assert two_days["days"][1]["requests"] == 4

    # 8 天前的文件在所有允许的窗口里都不该被统计（days 上限 7）。
    for days in (1, 7, 99):
        summary = summarize_ai_usage(tmp_path, days=days)
        assert summary["prompt_tokens"] < 9999
        assert stale.isoformat() not in [item["day"] for item in summary["days"]]


def test_summary_returns_zeros_when_logs_missing(tmp_path):
    summary = summarize_ai_usage(tmp_path / "no-such-dir", days=1)

    assert summary["requests"] == 0
    assert summary["prompt_tokens"] == 0
    assert summary["cached_tokens"] == 0
    assert summary["completion_tokens"] == 0
    assert summary["failed"] == 0
    assert summary["cache_hit_rate"] == 0.0
    assert summary["avg_latency_ms"] == 0
    assert summary["by_model"] == {}
    assert summary["days"] == []


def test_summary_ignores_unrelated_files(tmp_path):
    directory = tmp_path / "ai-requests"
    directory.mkdir(parents=True)
    (directory / "notes.txt").write_text("ignore me", encoding="utf-8")
    (directory / "not-a-date.jsonl").write_text('{"room_id": "r-1"}\n', encoding="utf-8")

    summary = summarize_ai_usage(tmp_path, days=1)

    assert summary["requests"] == 0
    assert summary["days"] == []


def test_normalize_days_clamps_to_supported_window():
    assert normalize_days(1) == 1
    assert normalize_days("3") == 3
    assert normalize_days(0) == 1
    assert normalize_days(-5) == 1
    assert normalize_days(99) == 7
    assert normalize_days(None) == 1
    assert normalize_days("abc") == 1
