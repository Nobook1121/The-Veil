"""D&D 5e 角色卡导入能力声明（``character_import``）——本批次只做占位。

本次范围内 5e 的角色卡来源不做解析（Foundry dnd5e actor JSON、官方角色卡 PDF
等留待后续批次），但**接口先通**：核心按 ``ruleset.capabilities.character_import_*``
发现格式、按格式 id 路由解析器，这里登记的就是「站内角色卡 JSON」这一条。

``json`` 是核心保留格式：它的解析与校验仍在核心 ``character_card_io``（按卡的
``rulesetId`` 走 ``Dnd5eCharacterSchema`` 的信封 + 原样兼容口径），插件只声明
展示信息。后续加 5e 专属格式时，在 ``FORMATS`` 里追加一条即可，核心无需改动。
"""

from __future__ import annotations

from typing import Any

RULESET_ID = "dnd5e"

# 站内角色卡 JSON：核心保留格式 id，这里只声明展示信息（实际解析在核心）。
FORMAT_JSON = {"id": "json", "label": "站内角色卡 JSON", "suffixes": [".json"]}

FORMATS: tuple[dict[str, Any], ...] = (FORMAT_JSON,)

# 5e 目前没有「核心白名单之外」的解析器产出字段（未来的解析器再加）。
PRESERVED_FIELDS: tuple[str, ...] = ()


def declaration() -> dict[str, Any]:
    """插件 ``character_import`` 能力声明（当前只有 JSON 占位）。"""
    return {
        "formats": [dict(item) for item in FORMATS],
        "preserved_fields": PRESERVED_FIELDS,
    }


__all__ = ["FORMATS", "FORMAT_JSON", "PRESERVED_FIELDS", "RULESET_ID", "declaration"]
