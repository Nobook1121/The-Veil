"""AI 请求发送速率限制：令牌桶（每分钟 N 次）+ 并发闸门（同时最多 M 个在途）。

为什么需要：剧本导入会把整篇剧本拆成多段并发请求，短时间内向同一家提供商发出
几十个请求，很容易撞上它的每分钟请求数 / 并发上限（HTTP 429）。429 属于「提供商
明确要求退避」，靠重试只能让整批任务一起抖；在传输层入口提前削峰更稳。

两条约束同时生效：

1. **令牌桶**：每秒补充 ``per_minute / 60`` 个令牌，桶容量等于 ``per_minute``
   （允许一开始就把这一分钟的额度用完，正常聊天一次单请求完全无感）。
2. **并发闸门**：同时在途的请求不超过 ``concurrency`` 个。

超出的请求**排队等待**（阻塞，不丢弃、不报错），等待最长 :data:`MAX_WAIT_SECONDS`；
排队人数超过 ``queue_limit`` 时立刻抛 :class:`AIQueueFullError`，避免无限堆积吃内存。
所有状态按 provider id 分桶：不同提供商的额度互不影响。

限流只是「提前削峰」，429 的重试/退避逻辑仍由 :mod:`trpg_server.agents.http_retry`
负责，两者叠加使用。

线程安全：导入走 ``ThreadPoolExecutor``、聊天走 Flask 请求线程，都会并发进入这里，
因此每个桶用一把 ``Condition`` 保护，等待用 ``wait()`` 而非忙等。

配置来源：平台配置文件里的 ``rate_limit_per_minute`` / ``rate_limit_concurrency``
（``rate_limit_queue`` 可选），缺失或非法时用 :mod:`trpg_server.ai_platform_config`
里的默认值。每次进入闸门都会重新读配置，所以设置页保存后立即生效，无需重启。
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from trpg_server.ai_platform_config import (
    DEFAULT_RATE_LIMIT_CONCURRENCY,
    DEFAULT_RATE_LIMIT_PER_MINUTE,
    DEFAULT_RATE_LIMIT_QUEUE,
    platform_rate_limit,
)
from trpg_server.json_store import read_json

logger = logging.getLogger(__name__)

# 没有 provider id 的请求（连通性测试、探针等）共用同一个桶。
DEFAULT_PROVIDER_KEY = "default"

# 排队等待上限：超过即抛异常，避免一个卡住的提供商把线程池全部占满。
MAX_WAIT_SECONDS = 600.0

# 等「并发槽位」时的保底轮询间隔：正常情况下 release() 会 notify_all 唤醒，
# 这里只是兜底，避免任何 notify 丢失导致长时间空等。
_SLOT_POLL_SECONDS = 0.2


class AIQueueFullError(RuntimeError):
    """等待中的 AI 请求过多（超过队列上限）。"""


class AIRateLimitTimeout(RuntimeError):
    """排队等待速率限制额度超时（队列过长或额度被设得过低）。"""


@dataclass(frozen=True)
class RateLimitSettings:
    """一个 provider 的限流设置。"""

    per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE
    concurrency: int = DEFAULT_RATE_LIMIT_CONCURRENCY
    queue_limit: int = DEFAULT_RATE_LIMIT_QUEUE


def settings_from_platform_config(config: Mapping[str, Any] | None) -> RateLimitSettings:
    """从平台配置（已合并的 dict）解析限流设置；缺失/非法字段回退默认。"""
    resolved = platform_rate_limit(dict(config) if isinstance(config, Mapping) else None)
    return RateLimitSettings(
        per_minute=resolved["rate_limit_per_minute"],
        concurrency=resolved["rate_limit_concurrency"],
        queue_limit=resolved["rate_limit_queue"],
    )


def default_platform_dir() -> Path:
    """解析平台配置目录：优先 Flask 上下文里的 ``AI_PLATFORM_DIR``，否则用配置目录。"""
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            explicit = current_app.config.get("AI_PLATFORM_DIR")
            if explicit:
                return Path(explicit)
            config_dir = current_app.config.get("CONFIG_DIR")
            if config_dir:
                return Path(config_dir) / "aiplatform"
    except Exception:  # noqa: BLE001 - 无 Flask/无上下文时退回文件系统默认值
        logger.debug("rate_limit: 无法从 Flask 上下文解析平台目录", exc_info=True)
    from trpg_server.config.paths import resolve_config_dir

    return Path(resolve_config_dir(None)) / "aiplatform"


def settings_for_provider(
    provider: str | None,
    *,
    platform_dir: str | Path | None = None,
) -> RateLimitSettings:
    """读取某个 provider 生效的限流设置（文件缺失/损坏一律回退默认值）。"""
    key = provider_key(provider)
    if key == DEFAULT_PROVIDER_KEY:
        return RateLimitSettings()
    directory = Path(platform_dir) if platform_dir else default_platform_dir()
    try:
        config = read_json(directory / f"{key}.json", default=None)
    except (OSError, ValueError):
        logger.debug("rate_limit: 读取平台配置失败 provider=%s", key, exc_info=True)
        return RateLimitSettings()
    if not isinstance(config, dict):
        return RateLimitSettings()
    return settings_from_platform_config(config)


def provider_key(provider: str | None) -> str:
    """归一 provider id：空值落到共享的 ``default`` 桶。"""
    key = str(provider or "").strip()
    return key or DEFAULT_PROVIDER_KEY


class _ProviderState:
    """单个 provider 的桶状态：令牌、在途数、排队数。所有字段由 ``cond`` 保护。"""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.settings: RateLimitSettings | None = None
        self.tokens = 0.0
        self.refilled_at = time.monotonic()
        self.in_flight = 0
        self.waiting = 0
        self.admitted = 0

    # -- 内部：都在持锁状态下调用 -------------------------------------------
    def _apply_settings(self, settings: RateLimitSettings) -> None:
        if self.settings == settings:
            return
        first_time = self.settings is None
        self.settings = settings
        # 首次使用按配置额度装满桶（允许一次性用完这一分钟的额度）；之后收紧
        # 额度时把多余的令牌截断，放宽额度则等补充逻辑自然涨上来。
        self.tokens = float(settings.per_minute) if first_time else min(
            self.tokens, float(settings.per_minute)
        )
        self.refilled_at = time.monotonic()

    def _refill(self, now: float) -> None:
        settings = self.settings
        if settings is None:
            return
        elapsed = now - self.refilled_at
        if elapsed <= 0:
            return
        rate = settings.per_minute / 60.0
        self.tokens = min(float(settings.per_minute), self.tokens + elapsed * rate)
        self.refilled_at = now

    def _next_wait(self, settings: RateLimitSettings, remaining: float) -> float:
        if self.in_flight >= settings.concurrency:
            return min(remaining, _SLOT_POLL_SECONDS)
        rate = max(settings.per_minute / 60.0, 1e-6)
        missing = max(0.0, 1.0 - self.tokens)
        return min(remaining, max(0.005, missing / rate))

    # -- 对外 ---------------------------------------------------------------
    def acquire(
        self,
        settings: RateLimitSettings,
        *,
        max_wait: float,
        abort_check: Callable[[], bool] | None = None,
        label: str = "",
    ) -> None:
        """取一个发送额度：能立刻发就返回，否则阻塞排队。"""
        with self.cond:
            if self.waiting >= settings.queue_limit:
                raise AIQueueFullError(
                    f"当前等待中的 AI 请求过多（{self.waiting} 个在排队，上限 "
                    f"{settings.queue_limit} 个，{self.in_flight} 个在途），"
                    "请稍后重试或调高提供商「每分钟请求上限 / 并发请求上限」。"
                )
            self.waiting += 1
            try:
                started = time.monotonic()
                deadline = started + max(0.0, max_wait)
                while True:
                    now = time.monotonic()
                    self._apply_settings(settings)
                    self._refill(now)
                    if self.tokens >= 1.0 and self.in_flight < settings.concurrency:
                        self.tokens -= 1.0
                        self.in_flight += 1
                        self.admitted += 1
                        return
                    if abort_check is not None and abort_check():
                        raise AIRateLimitTimeout(
                            "AI 请求已被手动终止自动重试（排队等待发送时中止）"
                        )
                    remaining = deadline - now
                    if remaining <= 0:
                        raise AIRateLimitTimeout(
                            f"AI 请求排队超时：已等待约 {now - started:.1f} 秒仍未能发出"
                            f"（排队 {self.waiting} 个、在途 {self.in_flight} 个，"
                            f"限额 {settings.per_minute} 次/分钟、并发 {settings.concurrency}），"
                            "请稍后重试或调高提供商限额。"
                        )
                    self.cond.wait(self._next_wait(settings, remaining))
            finally:
                self.waiting -= 1

    def release(self) -> None:
        """归还并发槽位并唤醒排队者。"""
        with self.cond:
            if self.in_flight > 0:
                self.in_flight -= 1
            self.cond.notify_all()

    def snapshot(self) -> dict[str, Any]:
        with self.cond:
            settings = self.settings or RateLimitSettings()
            return {
                "per_minute": settings.per_minute,
                "concurrency": settings.concurrency,
                "queue_limit": settings.queue_limit,
                "in_flight": self.in_flight,
                "waiting": self.waiting,
                "admitted": self.admitted,
                "available_tokens": round(self.tokens, 2),
            }


_REGISTRY_LOCK = threading.Lock()
_STATES: dict[str, _ProviderState] = {}


def _state_for(provider: str | None) -> _ProviderState:
    key = provider_key(provider)
    with _REGISTRY_LOCK:
        state = _STATES.get(key)
        if state is None:
            state = _ProviderState()
            _STATES[key] = state
        return state


@contextmanager
def send_gate(
    provider: str | None = None,
    *,
    settings: RateLimitSettings | None = None,
    platform_dir: str | Path | None = None,
    max_wait: float = MAX_WAIT_SECONDS,
    abort_check: Callable[[], bool] | None = None,
    label: str = "",
) -> Iterator[None]:
    """发送闸门：进入时取额度（必要时排队），退出时归还并发槽位。

    ``settings`` 可显式指定（测试或已知平台配置时），否则按 ``provider`` 读取平台
    配置；``abort_check`` 用于在排队期间响应管理员的「中止自动重试」。
    """
    resolved = settings if settings is not None else settings_for_provider(
        provider, platform_dir=platform_dir
    )
    state = _state_for(provider)
    state.acquire(resolved, max_wait=max_wait, abort_check=abort_check, label=label)
    try:
        yield
    finally:
        state.release()


def snapshot() -> list[dict[str, Any]]:
    """当前各 provider 的队列/在途情况，用于设置页或排查「请求被排队了」。"""
    with _REGISTRY_LOCK:
        states = list(_STATES.items())
    rows: list[dict[str, Any]] = []
    for key, state in states:
        row = {"provider": key}
        row.update(state.snapshot())
        rows.append(row)
    return sorted(rows, key=lambda item: str(item["provider"]))


def reset(provider: str | None = None) -> None:
    """丢弃限流状态（测试用）：不传参数时清空所有 provider。"""
    with _REGISTRY_LOCK:
        if provider is None:
            _STATES.clear()
            return
        _STATES.pop(provider_key(provider), None)
