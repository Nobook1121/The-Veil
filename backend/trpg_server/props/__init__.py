"""道具工坊（设计稿 ``docs/plans/prop-workshop-design.md`` §7）。

模块划分：

- :mod:`trpg_server.props.registry` 模板扫描与字段校验
- :mod:`trpg_server.props.store` 房间级 Props 存储（index + 单条 spec）
- :mod:`trpg_server.props.policy` 可见性与 ``apply_redaction``（AI / 玩家共用）
- :mod:`trpg_server.props.render` PyMuPDF Story 渲染与缓存

这里只放配置读取与少量再导出，刻意不在包初始化时 import pymupdf：
控制台与测试只需要 ``props_settings`` 时不应该承担渲染依赖的启动成本。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "max_props_per_room": 200,
    "max_field_chars": 4000,
    "image_daily_budget": 20,
    "render_cache_days": 7,
    "ai_draft_enabled": True,
    "auto_prepare_on_import": False,
}

# 房间级开关（房规 key，形状见 room_ops/constants.py 的 ai_kp 组）。
# 判定是「与」而不是「覆盖」：全局关掉时房间永远开不回来。
ROOM_PROPS_SWITCH = "kp_props_enabled"
ROOM_PROPS_SWITCH_VALUES = ("on", "off")
ROOM_PROPS_SWITCH_DEFAULT = "on"


def props_settings(config_dir: str | Path | None = None) -> dict[str, Any]:
    """读取生效配置的 ``[props]`` 段；缺键回落设计稿默认值。"""
    from trpg_server.config import load_settings

    section: dict[str, Any] = {}
    try:
        loaded = load_settings(config_dir).section("props")
        if isinstance(loaded, dict):
            section = dict(loaded)
    except (KeyError, AttributeError):  # pragma: no cover - 老配置目录没有该段
        section = {}
    return {**DEFAULTS, **section}


def room_switch_value(house_rules: Mapping[str, Any] | None) -> str:
    """把房间房规里的道具开关收敛成 ``on`` / ``off``；不认识的取值按默认处理。"""
    rules = house_rules if isinstance(house_rules, Mapping) else {}
    candidate = str(rules.get(ROOM_PROPS_SWITCH) or "").strip().lower()
    return candidate if candidate in ROOM_PROPS_SWITCH_VALUES else ROOM_PROPS_SWITCH_DEFAULT


def props_enabled(
    settings: Mapping[str, Any] | None,
    house_rules: Mapping[str, Any] | None = None,
) -> bool:
    """道具工坊是否对本房间生效。

    - 全局总开关关掉时一定为 ``False``；
    - 全局开、房间开关为 ``off`` 时为 ``False``；
    - 其余（含旧房间没有这一项）为 ``True``。
    """
    if not isinstance(settings, Mapping) or settings.get("enabled", True) is False:
        return False
    return room_switch_value(house_rules) != "off"



def __getattr__(name: str):
    """惰性再导出，避免 ``import trpg_server.props`` 时加载渲染栈。"""
    lazy = {
        "RenderError": (".render", "RenderError"),
        "render_prop": (".render", "render_prop"),
        "render_cached": (".render", "render_cached"),
        "apply_redaction": (".policy", "apply_redaction"),
    }
    if name in lazy:
        module_name, attribute = lazy[name]
        from importlib import import_module

        return getattr(import_module(module_name, __name__), attribute)
    raise AttributeError(name)


__all__ = [
    "DEFAULTS",
    "ROOM_PROPS_SWITCH",
    "ROOM_PROPS_SWITCH_DEFAULT",
    "ROOM_PROPS_SWITCH_VALUES",
    "props_enabled",
    "props_settings",
    "room_switch_value",
]
