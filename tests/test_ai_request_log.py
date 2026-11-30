"""AI 请求原文日志：完整留存、脱敏边界、模式/保留期/体积上限与容错。"""

import json
import pathlib
from datetime import date, timedelta

import trpg_server.agents.ai_request_log as ai_request_log
from trpg_server.agents.ai_request_log import cleanup_expired, record_ai_request
from trpg_server.agents.turn_pipeline import _post_ai_request

LONG_BODY = "玩家说：" + "门后传来潮湿的回声。" * 500  # 5000+ 字，用于验证不截断


def _payload(content=LONG_BODY):
    return {
        "model": "model-a",
        "messages": [
            {"role": "system", "content": "你是 KP。"},
            {"role": "user", "content": content},
        ],
        "tools": [{"type": "function", "function": {"name": "room.get_room_snapshot"}}],
        "metadata": {"room_id": "r-1", "api_key": "sk-should-not-appear"},
    }


def _read_records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _fresh_state():
    ai_request_log._reset_process_state()


def test_record_keeps_full_request_and_response_text(tmp_path):
    _fresh_state()
    response_data = {
        "choices": [{"message": {"content": "完整回复"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }
    path = record_ai_request(
        tmp_path,
        turn_id="turn-1",
        step=2,
        room_id="r-1",
        thread_id="t-1",
        user_id=7,
        role="kp",
        platform="openai",
        model="model-a",
        url="https://example.test/v1/chat/completions",
        payload=_payload(),
        tools=_payload()["tools"],
        status_code=200,
        raw_text=json.dumps(response_data, ensure_ascii=False),
        data=response_data,
        usage=response_data["usage"],
        latency_ms=1234.5,
        retries=2,
        error=None,
    )

    assert path == tmp_path / "ai-requests" / f"{date.today().isoformat()}.jsonl"
    records = _read_records(path)
    assert len(records) == 1
    item = records[0]
    # 字段齐全：关联 / 请求 / 响应 / 用量 / 异常。
    for key in (
        "request_id", "turn_id", "step", "room_id", "thread_id", "user_id", "role",
        "platform", "model", "url", "payload", "tools",
        "status_code", "raw_text", "data", "finish_reason",
        "usage", "latency_ms", "retries", "error",
    ):
        assert key in item, f"缺少字段 {key}"
    assert len(item["request_id"]) == 32
    assert item["turn_id"] == "turn-1"
    assert item["step"] == 2
    assert item["room_id"] == "r-1"
    assert item["user_id"] == 7
    assert item["role"] == "kp"
    assert item["platform"] == "openai"
    assert item["model"] == "model-a"
    # 正文原样：5000 字一字不少，且不是「解析后的 choices」而是原始响应文本。
    assert item["payload"]["messages"][1]["content"] == LONG_BODY
    assert len(item["payload"]["messages"][1]["content"]) == len(LONG_BODY)
    assert item["raw_text"] == json.dumps(response_data, ensure_ascii=False)
    assert item["data"]["choices"][0]["message"]["content"] == "完整回复"
    assert item["finish_reason"] == "stop"
    assert item["usage"] == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    assert item["retries"] == 2
    assert item["error"] is None


def test_record_redacts_credentials_but_not_body(tmp_path):
    _fresh_state()
    path = record_ai_request(
        tmp_path,
        headers={"Authorization": "Bearer secret"},
        payload={**_payload("正文"), "api_key": "sk-live-1234"},
    )

    item = _read_records(path)[0]
    assert item["headers"] == ai_request_log.REDACTED
    assert item["payload"]["api_key"] == ai_request_log.REDACTED
    # 正文（messages）一律原样，不做打码也不做截断。
    assert item["payload"]["messages"][1]["content"] == "正文"


def test_disabled_writes_nothing(tmp_path):
    _fresh_state()
    result = record_ai_request(tmp_path, payload=_payload(), enabled=False)

    assert result is None
    assert not (tmp_path / "ai-requests").exists()


def test_errors_only_records_failures_only(tmp_path):
    _fresh_state()
    assert record_ai_request(tmp_path, payload=_payload(), mode="errors_only", status_code=200) is None

    path = record_ai_request(
        tmp_path,
        payload=_payload(),
        mode="errors_only",
        status_code=500,
        raw_text='{"error": "boom"}',
        error="AI 平台请求失败（HTTP 500）",
    )
    records = _read_records(path)
    assert len(records) == 1
    assert records[0]["status_code"] == 500
    assert records[0]["error"]
    assert records[0]["raw_text"] == '{"error": "boom"}'


def test_expired_files_are_cleaned_on_first_write(tmp_path):
    _fresh_state()
    directory = tmp_path / "ai-requests"
    directory.mkdir(parents=True, exist_ok=True)
    today = date.today()
    stale = directory / f"{(today - timedelta(days=30)).isoformat()}.jsonl"
    recent = directory / f"{(today - timedelta(days=1)).isoformat()}.jsonl"
    stale.write_text('{"keep": "me"}\n', encoding="utf-8")
    recent.write_text('{"keep": "me"}\n', encoding="utf-8")

    record_ai_request(tmp_path, payload=_payload(), retention_days=7)

    assert not stale.exists(), "超过保留天数的文件应被清理"
    assert recent.exists(), "保留期内的文件不能删"
    assert (directory / f"{today.isoformat()}.jsonl").exists()


def test_cleanup_expired_respects_retention_window(tmp_path):
    directory = tmp_path / "ai-requests"
    directory.mkdir(parents=True, exist_ok=True)
    today = date(2024, 5, 20)
    for offset in (8, 7, 3):
        (directory / f"{(today - timedelta(days=offset)).isoformat()}.jsonl").write_text("", encoding="utf-8")

    removed = cleanup_expired(directory, 7, today=today)

    assert [path.name for path in removed] == ["2024-05-12.jsonl"]
    assert not (directory / "2024-05-12.jsonl").exists()


def test_daily_size_cap_stops_writing_and_warns(tmp_path, monkeypatch, caplog):
    _fresh_state()
    path = record_ai_request(tmp_path, payload=_payload("第一条"))
    size = path.stat().st_size

    # 把上限压到「刚好放不下下一条」，模拟单日 200MB 触顶。
    monkeypatch.setattr(ai_request_log, "MAX_DAILY_BYTES", size + 10)
    _fresh_state()
    caplog.set_level("WARNING", logger="trpg_server.agents.ai_request_log")

    assert record_ai_request(tmp_path, payload=_payload("第二条")) is None
    assert record_ai_request(tmp_path, payload=_payload("第三条")) is None

    assert path.stat().st_size == size, "触顶后文件不能再增长"
    assert len(_read_records(path)) == 1
    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert any("上限" in message for message in warnings), warnings


def test_write_failure_does_not_raise(tmp_path, monkeypatch, caplog):
    _fresh_state()

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    caplog.set_level("WARNING")
    monkeypatch.setattr(pathlib.Path, "open", boom)

    assert record_ai_request(tmp_path, payload=_payload()) is None


def test_write_failure_still_returns_response(monkeypatch, tmp_path, caplog):
    """日志落盘失败时请求本身必须照常返回。"""
    _fresh_state()  # 写失败告警是进程内去重的，先清掉上一个用例的标记

    class FakeResponse:
        ok = True
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "照常回复"}, "finish_reason": "stop"}]}

    monkeypatch.setattr("trpg_server.routes.chat.requests.post", lambda *args, **kwargs: FakeResponse())

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    caplog.set_level("WARNING")
    requester = _post_ai_request(
        "https://example.test/chat",
        {"Authorization": "Bearer secret"},
        log_dir=tmp_path,
        log_context={"room_id": "r-1", "user_id": 1, "role": "kp"},
    )
    monkeypatch.setattr(pathlib.Path, "open", boom)

    response = requester(_payload())

    assert response["choices"][0]["message"]["content"] == "照常回复"
    assert any("日志写入失败" in record.getMessage() for record in caplog.records)


def test_requester_records_success_and_failure(monkeypatch, tmp_path):
    calls = []

    class FakeResponse:
        def __init__(self, ok, status_code, body):
            self.ok = ok
            self.status_code = status_code
            self._body = body
            self.text = json.dumps(body, ensure_ascii=False)

        def json(self):
            return self._body

    def fake_post(base_url, headers, json, timeout):
        calls.append(json)
        if len(calls) == 1:
            return FakeResponse(True, 200, {
                "choices": [{"message": {"content": "好的"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            })
        return FakeResponse(False, 429, {"error": {"message": "rate limited"}})

    monkeypatch.setattr("trpg_server.routes.chat.requests.post", fake_post)
    _fresh_state()
    requester = _post_ai_request(
        "https://example.test/chat",
        {"Authorization": "Bearer secret"},
        log_dir=tmp_path,
        log_context={"turn_id": "turn-9", "room_id": "r-1", "user_id": 3, "role": "kp"},
        log_options={"enabled": True, "mode": "all", "retention_days": 7},
    )

    requester(_payload("第一次"))
    try:
        requester(_payload("第二次"))
    except RuntimeError as exc:
        assert "429" in str(exc)
    else:  # pragma: no cover - 失败请求必须抛出
        raise AssertionError("失败响应必须抛出 RuntimeError")

    records = _read_records(tmp_path / "ai-requests" / f"{date.today().isoformat()}.jsonl")
    assert len(records) == 2, "每次模型调用单独一条"

    ok_record, failed_record = records
    assert ok_record["status_code"] == 200
    assert ok_record["error"] is None
    assert ok_record["turn_id"] == "turn-9"
    assert ok_record["room_id"] == "r-1"
    assert ok_record["user_id"] == 3
    assert ok_record["role"] == "kp"
    assert ok_record["finish_reason"] == "stop"
    assert ok_record["usage"]["total_tokens"] == 7
    assert ok_record["latency_ms"] is not None
    assert ok_record["payload"]["messages"][1]["content"] == "第一次"

    assert failed_record["status_code"] == 429
    assert failed_record["error"] and "429" in failed_record["error"]
    assert "rate limited" in failed_record["raw_text"]
    assert failed_record["data"] is None
    assert failed_record["payload"]["messages"][1]["content"] == "第二次"


def test_request_log_options_follow_runtime_config():
    from dataclasses import replace

    from trpg_server.agents.turn_pipeline import _request_log_options
    from trpg_server.config.schema import AIRuntimeConfig

    default = AIRuntimeConfig()
    assert _request_log_options(default) == {"enabled": True, "mode": "all", "retention_days": 7}

    custom = replace(
        default,
        ai_request_log_enabled=False,
        ai_request_log_mode="errors_only",
        ai_request_log_retention_days=3,
    )
    assert _request_log_options(custom) == {"enabled": False, "mode": "errors_only", "retention_days": 3}


def test_step_context_is_read_when_the_record_is_written(monkeypatch, tmp_path):
    """``step`` 传可调用对象：工具循环每轮都会刷新，写入时才取值。"""

    class FakeResponse:
        ok = True
        status_code = 200
        text = '{"choices": [{"message": {"content": "ok"}}]}'

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr("trpg_server.routes.chat.requests.post", lambda *args, **kwargs: FakeResponse())
    _fresh_state()
    tool_state = {"agent_request_rounds": 1}
    requester = _post_ai_request(
        "https://example.test/chat",
        {"Authorization": "Bearer secret"},
        log_dir=tmp_path,
        log_context={"step": lambda: tool_state.get("agent_request_rounds")},
    )

    requester(_payload("第一轮"))
    tool_state["agent_request_rounds"] = 2
    requester(_payload("第二轮"))

    records = _read_records(tmp_path / "ai-requests" / f"{date.today().isoformat()}.jsonl")
    assert [record["step"] for record in records] == [1, 2]


def test_requester_logs_retry_count(monkeypatch, tmp_path):
    import requests

    from trpg_server.agents import http_retry

    attempts = []

    class FakeResponse:
        ok = True
        status_code = 200
        text = '{"choices": [{"message": {"content": "ok"}}]}'

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(http_retry, "send_gate", lambda *args, **kwargs: _NullContext())

    def flaky(base_url, headers, json, timeout):
        attempts.append(timeout)
        if len(attempts) == 1:
            raise requests.exceptions.Timeout("interrupted")
        return FakeResponse()

    monkeypatch.setattr("trpg_server.routes.chat.requests.post", flaky)
    _fresh_state()
    requester = _post_ai_request(
        "https://example.test/chat",
        {"Authorization": "Bearer secret"},
        timeout=10,
        max_retries=2,
        log_dir=tmp_path,
    )

    requester(_payload("重试"))

    record = _read_records(tmp_path / "ai-requests" / f"{date.today().isoformat()}.jsonl")[0]
    assert record["status_code"] == 200
    assert record["retries"] == 1


class _NullContext:
    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        return False
