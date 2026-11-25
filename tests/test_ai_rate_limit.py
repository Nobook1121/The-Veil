"""AI 发送速率限制：令牌桶、并发闸门、队列上限、按 provider 分桶与配置读写。

这里覆盖三层：
1. :mod:`trpg_server.agents.rate_limit` 的限流原语（令牌桶 / 并发 / 排队上限 / 分桶）；
2. 传输层 :func:`trpg_server.agents.http_retry.post_with_retry` 的闸门接线；
3. ``/api/config/aiplatform/<platform>`` 的写入夹取与读取回落默认值。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from trpg_server.agents import rate_limit
from trpg_server.agents.http_retry import post_with_retry
from trpg_server.agents.rate_limit import (
    AIQueueFullError,
    AIRateLimitTimeout,
    RateLimitSettings,
    send_gate,
    settings_for_provider,
    settings_from_platform_config,
)
from trpg_server.ai_platform_config import (
    DEFAULT_RATE_LIMIT_CONCURRENCY,
    DEFAULT_RATE_LIMIT_PER_MINUTE,
    DEFAULT_RATE_LIMIT_QUEUE,
    apply_rate_limit_fields,
    platform_rate_limit,
)


@pytest.fixture(autouse=True)
def _clean_rate_limit_state():
    rate_limit.reset()
    yield
    rate_limit.reset()


def _provider_row(provider: str) -> dict:
    for row in rate_limit.snapshot():
        if row["provider"] == provider:
            return row
    raise AssertionError(f"provider not tracked: {provider}")


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------------------
# 配置归一
# ---------------------------------------------------------------------------


def test_missing_fields_fall_back_to_conservative_defaults():
    resolved = platform_rate_limit({"config": {"base_url": "https://example.test/v1"}})

    assert resolved["rate_limit_per_minute"] == DEFAULT_RATE_LIMIT_PER_MINUTE == 60
    assert resolved["rate_limit_concurrency"] == DEFAULT_RATE_LIMIT_CONCURRENCY == 4
    assert resolved["rate_limit_queue"] == DEFAULT_RATE_LIMIT_QUEUE == 500


def test_out_of_range_values_are_clamped_and_garbage_falls_back():
    clamped = platform_rate_limit(
        {"config": {"rate_limit_per_minute": 999999, "rate_limit_concurrency": 0}}
    )
    assert clamped["rate_limit_per_minute"] == 10000
    assert clamped["rate_limit_concurrency"] == 1

    garbage = platform_rate_limit(
        {"config": {"rate_limit_per_minute": "每秒都发", "rate_limit_concurrency": None}}
    )
    assert garbage["rate_limit_per_minute"] == DEFAULT_RATE_LIMIT_PER_MINUTE
    assert garbage["rate_limit_concurrency"] == DEFAULT_RATE_LIMIT_CONCURRENCY


def test_top_level_fields_are_accepted_for_backward_compatibility():
    # 旧写法把字段写在平台配置顶层；两种位置都要能读到。
    resolved = platform_rate_limit({"rate_limit_per_minute": 12, "rate_limit_concurrency": 3})
    assert resolved["rate_limit_per_minute"] == 12
    assert resolved["rate_limit_concurrency"] == 3


def test_apply_rate_limit_fields_clamps_and_drops_garbage():
    config = {
        "config": {"base_url": "https://example.test/v1"},
        "rate_limit_per_minute": 0,
        "rate_limit_concurrency": "abc",
    }

    apply_rate_limit_fields(config)

    # 顶层键统一收进 config 段：数值夹取到下限，非数字直接丢弃（运行时回退默认）。
    assert "rate_limit_per_minute" not in config
    assert "rate_limit_concurrency" not in config
    assert config["config"]["rate_limit_per_minute"] == 1
    assert "rate_limit_concurrency" not in config["config"]


def test_settings_for_provider_reads_platform_file_and_defaults_when_absent(tmp_path: Path):
    platform_dir = tmp_path / "aiplatform"
    platform_dir.mkdir()
    (platform_dir / "alpha.json").write_text(
        json.dumps({"config": {"rate_limit_per_minute": 10, "rate_limit_concurrency": 2}}),
        encoding="utf-8",
    )

    alpha = settings_for_provider("alpha", platform_dir=platform_dir)
    assert alpha == RateLimitSettings(per_minute=10, concurrency=2, queue_limit=DEFAULT_RATE_LIMIT_QUEUE)

    # 没有配置文件的 provider（以及没有 provider id 的请求）用默认额度。
    assert settings_for_provider("beta", platform_dir=platform_dir) == RateLimitSettings()
    assert settings_for_provider(None, platform_dir=platform_dir) == RateLimitSettings()


def test_settings_from_platform_config_ignores_broken_values():
    assert settings_from_platform_config(None) == RateLimitSettings()
    assert settings_from_platform_config({"config": {"rate_limit_queue": "x"}}) == RateLimitSettings()


# ---------------------------------------------------------------------------
# 令牌桶 / 并发 / 队列上限
# ---------------------------------------------------------------------------


def test_token_bucket_allows_a_full_minute_burst_then_waits():
    settings = RateLimitSettings(per_minute=120, concurrency=8, queue_limit=50)

    started = time.monotonic()
    for _ in range(settings.per_minute):
        with send_gate("bucket", settings=settings):
            pass
    burst_elapsed = time.monotonic() - started

    # 一分钟额度内的请求全部立即放行（不排队），正常聊天因此几乎无感。
    assert burst_elapsed < 0.5
    assert _provider_row("bucket")["available_tokens"] < 1.0

    # 第 N+1 个请求开始排队：这里给它 50ms 的等待上限，超时应抛可读错误。
    started = time.monotonic()
    with pytest.raises(AIRateLimitTimeout) as excinfo:
        with send_gate("bucket", settings=settings, max_wait=0.05):
            pass
    assert time.monotonic() - started >= 0.04
    assert "排队超时" in str(excinfo.value)


def test_token_bucket_refills_and_admits_again():
    settings = RateLimitSettings(per_minute=120, concurrency=8, queue_limit=50)
    for _ in range(settings.per_minute):
        with send_gate("refill", settings=settings):
            pass

    started = time.monotonic()
    with send_gate("refill", settings=settings, max_wait=5.0):
        pass
    elapsed = time.monotonic() - started

    # 120 次/分钟 → 每秒补 2 个令牌，补回 1 个约需 0.5 秒。
    assert 0.3 <= elapsed <= 3.0


def test_concurrency_cap_limits_simultaneous_requests():
    settings = RateLimitSettings(per_minute=600, concurrency=2, queue_limit=50)
    lock = threading.Lock()
    active = 0
    peak = 0

    def worker() -> None:
        nonlocal active, peak
        with send_gate("concurrent", settings=settings):
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert peak == 2
    assert all(not thread.is_alive() for thread in threads)
    assert _provider_row("concurrent")["in_flight"] == 0


def test_queue_limit_raises_readable_error_instead_of_piling_up():
    settings = RateLimitSettings(per_minute=600, concurrency=1, queue_limit=2)
    holding = threading.Event()
    release_holder = threading.Event()

    def holder() -> None:
        with send_gate("full", settings=settings):
            holding.set()
            release_holder.wait(10)

    holder_thread = threading.Thread(target=holder, daemon=True)
    holder_thread.start()
    assert holding.wait(5)

    waiters = [threading.Thread(target=_occupy, args=(settings,), daemon=True) for _ in range(2)]
    for waiter in waiters:
        waiter.start()
    assert _wait_until(lambda: _provider_row("full")["waiting"] == 2), rate_limit.snapshot()

    try:
        with pytest.raises(AIQueueFullError) as excinfo:
            with send_gate("full", settings=settings):
                pass
    finally:
        release_holder.set()
        for waiter in waiters:
            waiter.join(10)
        holder_thread.join(10)

    message = str(excinfo.value)
    assert "等待中的 AI 请求过多" in message
    assert "调高" in message
    assert _provider_row("full")["waiting"] == 0
    assert _provider_row("full")["in_flight"] == 0


def _occupy(settings: RateLimitSettings) -> None:
    with send_gate("full", settings=settings):
        pass


def test_providers_are_isolated_from_each_other():
    settings = RateLimitSettings(per_minute=3, concurrency=4, queue_limit=10)
    for _ in range(3):
        with send_gate("provider-a", settings=settings):
            pass

    with pytest.raises(AIRateLimitTimeout):
        with send_gate("provider-a", settings=settings, max_wait=0.05):
            pass

    # 另一个 provider 的额度不受影响：立刻放行。
    started = time.monotonic()
    with send_gate("provider-b", settings=settings):
        pass
    assert time.monotonic() - started < 0.05


def test_abort_during_queue_wait_stops_waiting():
    settings = RateLimitSettings(per_minute=1, concurrency=4, queue_limit=10)
    with send_gate("abort", settings=settings):
        pass

    with pytest.raises(AIRateLimitTimeout) as excinfo:
        with send_gate("abort", settings=settings, abort_check=lambda: True):
            pass
    assert "手动终止" in str(excinfo.value)


def test_snapshot_reports_limits_and_counters():
    settings = RateLimitSettings(per_minute=30, concurrency=3, queue_limit=20)
    with send_gate("snapshot", settings=settings):
        row = _provider_row("snapshot")
        assert row["in_flight"] == 1
        assert row["per_minute"] == 30
        assert row["concurrency"] == 3
        assert row["queue_limit"] == 20
    assert _provider_row("snapshot")["in_flight"] == 0


# ---------------------------------------------------------------------------
# 传输层接线
# ---------------------------------------------------------------------------


class _OkResponse:
    ok = True
    status_code = 200

    def json(self):
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}


class _ConcurrencyRecorder:
    """假 requester：记录同时在途的请求数，用来验证闸门真的限住了并发。"""

    def __init__(self, delay: float = 0.05) -> None:
        self.delay = delay
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = 0

    def __call__(self, url, *, headers=None, json=None, timeout=None):
        with self.lock:
            self.active += 1
            self.calls += 1
            self.peak = max(self.peak, self.active)
        time.sleep(self.delay)
        with self.lock:
            self.active -= 1
        return _OkResponse()


def _write_platform(platform_dir: Path, provider: str, **config) -> None:
    platform_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "platform": provider,
        "name": provider.upper(),
        "enabled": True,
        "config": {"base_url": f"https://{provider}.test/v1", "timeout": 30, **config},
        "models": [{"id": f"{provider}-model", "name": "m", "enabled": True}],
    }
    (platform_dir / f"{provider}.json").write_text(json.dumps(payload), encoding="utf-8")


def test_transport_layer_queues_requests_above_the_concurrency_cap(tmp_path: Path, monkeypatch):
    platform_dir = tmp_path / "aiplatform"
    _write_platform(platform_dir, "slow provider", rate_limit_per_minute=600, rate_limit_concurrency=2)
    monkeypatch.setattr(rate_limit, "default_platform_dir", lambda: platform_dir)

    recorder = _ConcurrencyRecorder()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            post_with_retry(
                "https://slow.test/v1/chat/completions",
                headers={"Content-Type": "application/json"},
                payload={"model": "m", "messages": []},
                timeout=30,
                max_retries=0,
                post=recorder,
                label="test",
                platform="slow provider",
            )
        except BaseException as exc:  # noqa: BLE001 - 线程内异常要带回主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)

    assert not errors
    assert recorder.calls == 6
    assert recorder.peak <= 2, f"同一 provider 的并发超过了上限：{recorder.peak}"
    assert _provider_row("slow provider")["in_flight"] == 0


def test_transport_layer_without_platform_config_uses_defaults(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(rate_limit, "default_platform_dir", lambda: tmp_path / "aiplatform")
    recorder = _ConcurrencyRecorder(delay=0.0)

    response = post_with_retry(
        "https://api.test/v1/chat/completions",
        headers={},
        payload={"model": "m", "messages": []},
        timeout=30,
        max_retries=0,
        post=recorder,
    )

    assert response.ok
    assert recorder.calls == 1
    assert _provider_row(rate_limit.DEFAULT_PROVIDER_KEY)["per_minute"] == DEFAULT_RATE_LIMIT_PER_MINUTE


# ---------------------------------------------------------------------------
# 配置路由：写入夹取 / 读回 / 生效
# ---------------------------------------------------------------------------


class _FakeAdminUserManager:
    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": "admin", "role": "ADMIN"}


def _build_app(tmp_path: Path):
    from trpg_server.app_factory import create_app

    config_dir = tmp_path / "config"
    platform_dir = config_dir / "aiplatform"
    secret_dir = tmp_path / "runtime" / "config" / "aiplatform"
    _write_platform(platform_dir, "deepseek")

    app = create_app(
        {
            "TESTING": True,
            "USER_MANAGER": _FakeAdminUserManager(),
            "CONFIG_DIR": config_dir,
            "AI_PLATFORM_DIR": platform_dir,
            "AI_PLATFORM_SECRET_DIR": secret_dir,
        }
    )
    return app, platform_dir


def _admin_client(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session["user_id"] = 1
        session["username"] = "admin"
        session["role"] = "ADMIN"
        session["session_token"] = "token"
        session["csrf_token"] = "csrf"
    return client


def _platform_payload(**config):
    return {
        "platform": "deepseek",
        "name": "DeepSeek",
        "description": "AI service",
        "icon": "",
        "enabled": True,
        "config": {
            "base_url": "https://api.deepseek.com/v1",
            "timeout": 30,
            **config,
        },
        "models": [{"id": "deepseek-chat", "name": "DeepSeek Chat", "enabled": True}],
    }


def test_config_route_clamps_rate_limit_on_save(tmp_path: Path):
    app, platform_dir = _build_app(tmp_path)
    client = _admin_client(app)

    response = client.post(
        "/api/config/aiplatform/deepseek",
        json=_platform_payload(rate_limit_per_minute=999999, rate_limit_concurrency=999),
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200

    saved = json.loads((platform_dir / "deepseek.json").read_text(encoding="utf-8"))
    assert saved["config"]["rate_limit_per_minute"] == 10000
    assert saved["config"]["rate_limit_concurrency"] == 64

    # 读回即生效：限流器按该文件解析额度。
    settings = settings_for_provider("deepseek", platform_dir=platform_dir)
    assert settings.per_minute == 10000
    assert settings.concurrency == 64


def test_config_route_drops_invalid_rate_limit_values(tmp_path: Path):
    app, platform_dir = _build_app(tmp_path)
    client = _admin_client(app)

    response = client.post(
        "/api/config/aiplatform/deepseek",
        json=_platform_payload(rate_limit_per_minute="每分钟很多次"),
        headers={"X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 200

    saved = json.loads((platform_dir / "deepseek.json").read_text(encoding="utf-8"))
    assert "rate_limit_per_minute" not in saved["config"]
    # 非法/缺失 → 运行时回退默认额度。
    assert settings_for_provider("deepseek", platform_dir=platform_dir).per_minute == 60


def test_config_route_reads_saved_rate_limit_and_snapshot_endpoint(tmp_path: Path):
    app, platform_dir = _build_app(tmp_path)
    client = _admin_client(app)

    client.post(
        "/api/config/aiplatform/deepseek",
        json=_platform_payload(rate_limit_per_minute=30, rate_limit_concurrency=2),
        headers={"X-CSRF-Token": "csrf"},
    )

    listed = client.get("/api/config/aiplatform")
    assert listed.status_code == 200
    platforms = listed.get_json()["data"]["platforms"]
    deepseek = next(item for item in platforms if item["platform"] == "deepseek")
    assert deepseek["config"]["rate_limit_per_minute"] == 30
    assert deepseek["config"]["rate_limit_concurrency"] == 2

    snapshot = client.get("/api/config/aiplatform/rate-limit")
    assert snapshot.status_code == 200
    data = snapshot.get_json()["data"]
    assert data["defaults"]["rate_limit_per_minute"] == DEFAULT_RATE_LIMIT_PER_MINUTE
    assert data["defaults"]["rate_limit_concurrency"] == DEFAULT_RATE_LIMIT_CONCURRENCY
    assert isinstance(data["providers"], list)
