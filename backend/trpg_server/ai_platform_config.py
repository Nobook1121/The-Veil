from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from trpg_server.json_store import read_json, write_json_atomic

# ---------------------------------------------------------------------------
# 发送速率限制（每个 provider 一套）
#
# 剧本导入等批量任务会把整篇文档拆成多段并发请求，很容易撞上提供商的每分钟
# 请求数 / 并发数上限（HTTP 429）。这两个字段让管理员按提供商收紧或放宽额度，
# 默认值保守但足以覆盖正常聊天（一次单请求），因此老配置缺字段时行为不变。
# ---------------------------------------------------------------------------
DEFAULT_RATE_LIMIT_PER_MINUTE = 60
DEFAULT_RATE_LIMIT_CONCURRENCY = 4
DEFAULT_RATE_LIMIT_QUEUE = 500
LOCAL_PLACEHOLDER_API_KEY = "lm-studio"


def default_platform_api_key(platform: str, api_key: str | None = None) -> str | None:
    """Return configured API key, or local placeholder for LM Studio when unset."""
    if api_key:
        return api_key
    if str(platform or "").strip().lower() == "lmstudio":
        return LOCAL_PLACEHOLDER_API_KEY
    return api_key

MIN_RATE_LIMIT_PER_MINUTE = 1
MAX_RATE_LIMIT_PER_MINUTE = 10000
MIN_RATE_LIMIT_CONCURRENCY = 1
MAX_RATE_LIMIT_CONCURRENCY = 64
MIN_RATE_LIMIT_QUEUE = 1
MAX_RATE_LIMIT_QUEUE = 5000

# (字段名, 默认值, 最小值, 最大值)：同时用于读取归一与写入夹取。
RATE_LIMIT_FIELDS: tuple[tuple[str, int, int, int], ...] = (
    (
        "rate_limit_per_minute",
        DEFAULT_RATE_LIMIT_PER_MINUTE,
        MIN_RATE_LIMIT_PER_MINUTE,
        MAX_RATE_LIMIT_PER_MINUTE,
    ),
    (
        "rate_limit_concurrency",
        DEFAULT_RATE_LIMIT_CONCURRENCY,
        MIN_RATE_LIMIT_CONCURRENCY,
        MAX_RATE_LIMIT_CONCURRENCY,
    ),
    (
        "rate_limit_queue",
        DEFAULT_RATE_LIMIT_QUEUE,
        MIN_RATE_LIMIT_QUEUE,
        MAX_RATE_LIMIT_QUEUE,
    ),
)


def parse_rate_limit_int(value: Any) -> int | None:
    """把配置里的原始值解析成整数；``None``/布尔/非数字/NaN 返回 ``None``。

    ``None`` 表示「不是一个可用的数值」——调用方据此回退默认值（读取侧）或
    直接丢掉该字段（写入侧，让运行时继续用默认值）。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number)


def clamp_rate_limit(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    """解析并夹取到 ``[minimum, maximum]``；无法解析时回退 ``default``。"""
    parsed = parse_rate_limit_int(value)
    if parsed is None:
        return default
    return max(minimum, min(maximum, parsed))


def platform_rate_limit(config: dict[str, Any] | None) -> dict[str, int]:
    """返回该平台生效的限流设置（缺失/非法字段回退默认值）。

    字段优先取 ``config`` 段（与 ``timeout`` 等发送参数放在一起），同时兼容写在
    平台配置顶层的旧写法，两种位置都能读到。
    """
    section = config.get("config") if isinstance(config, dict) else None
    section = section if isinstance(section, dict) else {}
    resolved: dict[str, int] = {}
    for key, default, minimum, maximum in RATE_LIMIT_FIELDS:
        raw = section[key] if key in section else (config.get(key) if isinstance(config, dict) else None)
        resolved[key] = clamp_rate_limit(raw, default=default, minimum=minimum, maximum=maximum)
    return resolved


def apply_rate_limit_fields(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """写入前的校验与夹取：把限流字段归一后放回 ``config`` 段。

    - 数值超出范围按边界夹取（例如 1..10000）；
    - 无法解析为数字的值直接丢弃该字段，运行时回退默认值；
    - 顶层同名键一并收进 ``config`` 段，避免两处并存时行为取决于读取顺序。
    """
    if not isinstance(config, dict):
        return config
    section = config.get("config")
    section = section if isinstance(section, dict) else {}
    for key, _default, minimum, maximum in RATE_LIMIT_FIELDS:
        had_top_level = key in config
        top_value = config.pop(key, None)
        if had_top_level:
            # 顶层与 config 段同时出现时，以顶层（本次提交的值）为准。
            present, raw = True, top_value
        else:
            present, raw = key in section, section.get(key)
        if not present:
            continue
        parsed = parse_rate_limit_int(raw)
        if parsed is None:
            section.pop(key, None)
            continue
        section[key] = max(minimum, min(maximum, parsed))
    if section:
        config["config"] = section
    return config


def _platform_config_copy(config: dict[str, Any] | None) -> dict[str, Any]:
    return deepcopy(config) if isinstance(config, dict) else {}


def platform_load_order(config: dict[str, Any] | None) -> float | None:
    """读取平台的显式加载顺序（``order``）；缺失或非法时返回 ``None``。"""
    if not isinstance(config, dict):
        return None
    order = config.get("order")
    if isinstance(order, bool) or not isinstance(order, (int, float)):
        return None
    return float(order)


def ordered_platform_paths(platform_dir: Path) -> list[Path]:
    """返回平台配置文件列表，按显式 ``order`` 升序；无 ``order`` 的排在其后并按文件名。

    ``order`` 由管理员在前端拖动排序后写入各平台配置，决定「已启用平台」的加载顺序：
    先加载 order 最小的启用平台，请求失败时再按序回退到下一个。
    ``default-request.json`` 是模型请求模板而非平台配置，始终排除。
    """
    if not platform_dir.exists():
        return []

    paths = [path for path in platform_dir.glob("*.json") if path.name != "default-request.json"]

    def _sort_key(path: Path):
        order = platform_load_order(read_json(path, default={}))
        return (0, order, path.name) if order is not None else (1, 0.0, path.name)

    return sorted(paths, key=_sort_key)


def split_platform_config(config: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    public_config = _platform_config_copy(config)
    config_section = public_config.get("config")
    if not isinstance(config_section, dict):
        return public_config, None

    api_key = config_section.pop("api_key", None)
    if api_key in (None, ""):
        return public_config, None

    return public_config, {"api_key": str(api_key)}


def merge_platform_config(
    public_config: dict[str, Any] | None,
    secret_config: dict[str, Any] | None,
) -> dict[str, Any]:
    merged_config = _platform_config_copy(public_config)
    if not isinstance(secret_config, dict):
        return merged_config

    api_key = secret_config.get("api_key")
    if api_key in (None, ""):
        return merged_config

    config_section = merged_config.setdefault("config", {})
    if isinstance(config_section, dict):
        config_section["api_key"] = str(api_key)
    return merged_config


def load_public_platform_config(public_path: Path, secret_path: Path | None = None) -> dict[str, Any]:
    raw_config = read_json(public_path, default={})
    public_config, secret_config = split_platform_config(raw_config)

    if secret_path and secret_config:
        write_json_atomic(secret_path, secret_config)
        write_json_atomic(public_path, public_config)
    elif raw_config != public_config:
        write_json_atomic(public_path, public_config)

    return public_config


def load_platform_config(public_path: Path, secret_path: Path | None = None) -> dict[str, Any]:
    public_config = load_public_platform_config(public_path, secret_path)
    secret_config = read_json(secret_path, default={}) if secret_path and secret_path.exists() else {}
    return merge_platform_config(public_config, secret_config)


def save_platform_config(
    public_path: Path,
    secret_path: Path | None,
    config: dict[str, Any] | None,
) -> dict[str, Any]:
    public_config, secret_config = split_platform_config(config)
    write_json_atomic(public_path, public_config)
    if secret_path:
        existing_secret = read_json(secret_path, default={}) if secret_path.exists() else {}
        if secret_config is None and isinstance(existing_secret, dict):
            existing_api_key = existing_secret.get("api_key")
            if existing_api_key not in (None, ""):
                secret_config = {"api_key": str(existing_api_key)}
        if secret_config is not None:
            write_json_atomic(secret_path, secret_config)
    return public_config
