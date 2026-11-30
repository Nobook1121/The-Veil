"""CoC7 角色卡导入能力声明（``character_import``）。

本模块只做「声明 + 分发」，解析实现在 :mod:`trpg_server.ruleset.coc7.xlsx_import`：

- ``json``：站内角色卡 JSON。**核心保留格式**，插件声明它只是让界面把 JSON
  列在 CoC7 这一组下；真正的解析 / 校验仍在核心 ``character_card_io``，行为不变。
- ``coc7-xlsx``：中文 CoC7 Excel 人物卡模板（.xlsx），由本插件解析成站内角色卡。

解析器统一签名 ``parse(raw: bytes, filename: str = "") -> dict``，返回站内角色卡
（运行时形状）的 dict；失败抛 :class:`~.xlsx_import.XlsxCardError`，由路由层转 400。
"""

from __future__ import annotations

from typing import Any

from trpg_server.ruleset.coc7.xlsx_import import XlsxCardError, parse_coc7_xlsx

RULESET_ID = "coc7"

# 站内角色卡 JSON：核心保留格式 id，这里只声明展示信息（实际解析在核心）。
FORMAT_JSON = {"id": "json", "label": "站内角色卡 JSON", "suffixes": [".json"]}
# CoC7 Excel 人物卡：由本插件解析（零第三方依赖）。
FORMAT_XLSX = {
    "id": "coc7-xlsx",
    "label": "CoC7 Excel 人物卡",
    "suffixes": [".xlsx", ".xlsm"],
    "parser": parse_coc7_xlsx,
}

FORMATS: tuple[dict[str, Any], ...] = (FORMAT_JSON, FORMAT_XLSX)

# 解析器会产出、但不在核心卡面规格白名单里的规则自有顶层字段。
# ``creditRating`` 是 CoC7 的一等卡面值（信用评级技能 / 幕间信用事件都读它），
# 核心的导入规格表里没有它，因此由插件显式声明「请原样保留」。
PRESERVED_FIELDS: tuple[str, ...] = ("creditRating",)


def declaration() -> dict[str, Any]:
    """插件 ``character_import`` 能力声明。"""
    return {
        "formats": [dict(item) for item in FORMATS],
        "parser": parse_coc7_xlsx,
        "preserved_fields": PRESERVED_FIELDS,
    }


__all__ = ["FORMATS", "FORMAT_JSON", "FORMAT_XLSX", "PRESERVED_FIELDS", "XlsxCardError", "declaration", "parse_coc7_xlsx"]
