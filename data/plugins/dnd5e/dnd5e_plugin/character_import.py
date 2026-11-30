"""D&D 5e 角色卡导入能力声明（``character_import``）——当前标记为**暂不支持**。

5e 的真卡来源（Foundry dnd5e actor JSON、官方角色卡 PDF 等）还没有解析器；此前
这里只登记 ``json`` 一条，前端切到 D&D5e 时就会显示「可以导入 JSON」，等于给用户
一个能用的错觉。因此声明里带上 ``available: False`` + ``unavailable_reason``：
``GET /api/character-import/formats`` 原样透传，导入界面据此把格式下拉与选文件
按钮全部置灰，并把原因显示出来（不静默隐藏）。

``json`` 仍然是核心保留格式：解析与校验在核心 ``character_card_io``（按卡的
``rulesetId`` 走 ``Dnd5eCharacterSchema`` 的信封 + 原样兼容口径）。等 5e 专属解析
落地时，在 ``FORMATS`` 里追加一条、并把 ``AVAILABLE`` 改回 ``True`` 即可。
"""

from __future__ import annotations

from typing import Any

RULESET_ID = "dnd5e"

# 站内角色卡 JSON：核心保留格式 id，这里只声明展示信息（实际解析在核心）。
FORMAT_JSON = {"id": "json", "label": "站内角色卡 JSON", "suffixes": [".json"]}

FORMATS: tuple[dict[str, Any], ...] = (FORMAT_JSON,)

# 5e 目前没有「核心白名单之外」的解析器产出字段（未来的解析器再加）。
PRESERVED_FIELDS: tuple[str, ...] = ()

# 可用性标记：False 表示「本规则集的角色卡导入还没做」，不是「格式列表为空」。
# 界面仍然列出规则集与格式，但全部置灰并展示 ``UNAVAILABLE_REASON``。
AVAILABLE = False
UNAVAILABLE_REASON = "D&D 5e 的角色卡导入还没做：目前只支持站内 JSON，Foundry/PDF 卡解析在后续版本。"


def declaration() -> dict[str, Any]:
    """插件 ``character_import`` 能力声明（JSON 占位 + 暂不支持标记）。"""
    return {
        "formats": [dict(item) for item in FORMATS],
        "preserved_fields": PRESERVED_FIELDS,
        "available": AVAILABLE,
        "unavailable_reason": UNAVAILABLE_REASON,
    }


__all__ = [
    "AVAILABLE",
    "FORMATS",
    "FORMAT_JSON",
    "PRESERVED_FIELDS",
    "RULESET_ID",
    "UNAVAILABLE_REASON",
    "declaration",
]
