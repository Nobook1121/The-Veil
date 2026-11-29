"""D&D 5e 角色卡 schema。

存储形态沿用平台约定：公共信封 + ``sheet``。本文件只负责把 5e 必需字段
整理成稳定结构、补齐派生值并给出告警，不负责落盘。
"""

from __future__ import annotations

from typing import Any, Mapping

from dnd5e_plugin.effect_changes import (
    EffectiveSheet,
    annotate_sheet,
    deterministic_formula_number,
    effective_sheet,
)

from dnd5e_plugin.formula import roll_data_from_sheet
from dnd5e_plugin.rules import (
    ABILITY_KEYS,
    ability_key,
    ability_modifier,
    ability_score,
    check_bonus,
    parse_check,
    proficiency_bonus,
    sheet_of,
)

ENVELOPE_FIELDS = (
    "id",
    "public_id",
    "publisher_id",
    "publisher_name",
    "avatar",
    "name",
    "playerId",
    "playerName",
    "isEditable",
    "createdAt",
    "updatedAt",
)

#: 卡面 AC 公式的长度上限（``acFormula``）。卡面输入框也按这个数校验；
#: 超过按「语法不合法」处理（不截断——半条公式算出的数是静默错误）。
AC_FORMULA_MAX_LENGTH = 200

SHEET_FIELDS = (
    "level",
    "class",
    "subclass",
    "race",
    "background",
    "alignment",
    "abilities",
    "proficiencies",
    "hp",
    "armorClass",
    # 手填卡的 AC 公式（如 ``@abilities.dex.mod + 13``）：非空且能求值时
    # 由它决定 AC，``armorClass`` 退化成只读展示值。导入器的卡不写这个键，
    # 行为与加它之前一致。
    "acFormula",
    "speed",
    "initiative",
    "hitDice",
    "equipment",
    "features",
    "spellcasting",
    "notes",
    "xp",
    # 效果引擎载体（FVTT transfer buff）：声明进字段表，前端/校验侧与
    # ``pack()`` 的顶层回填都按同一份口径认这个键。
    "effect_changes",
    # FVTT 物品文档（非装备类：职业/种族/子职/背景/法术/专长）。
    # 键为 item id、值为规范化文档（``convert_actors._item_document``）；
    # 打包时**原样透传**，不参与派生——二次打包不允许丢。
    "item_documents",
)

#: sheet 里「派生快照键 → 它镜像的可编辑键」配对。
#:
#: 这些键不在 ``SHEET_FIELDS`` 里（它们是 ``pack`` 的**输出**，不是输入），
#: 由 ``pack`` 写入、界面不编辑。整份 sheet 提交时核心按这份声明做两件事：
#: 保住没写的快照键（不保就是数据丢失），以及在可编辑键被改动时丢掉旧快照
#: （不丢就是「用户改不动」——``_ac_is_derived_writeback`` 会把恰好等于
#: 旧基值 + 效果加值的手改当成派生回写，``_apply_ability_values`` 则一律
#: 以 ``base_abilities`` 为基准重算）。
SHEET_SNAPSHOT_FIELDS = (
    ("base_ac", "armorClass"),
    ("base_speed", "speed"),
    ("base_abilities", "abilities"),
)

#: 跨房间持久化的 sheet 键：这几个键描述的是**角色本身**的状态，不随房间走。
#:
#: 目前只有「可选加值的已用次数」这一对（键名唯一的定义在
#: :mod:`dnd5e_plugin.checks`，这里只做转述，避免两处各写一遍字面量）：
#: ``count`` 的口径是「一次休整（长休）内能用几次」，换房间重绑卡不该让它回满。
#: 房间快照里仍然是唯一真相（房间内的读写只碰快照），持久卡是跨房间基线，只在
#: 「掷骰扣减 / 长休清空 / 绑卡 / 卡面保存」四个时点单向汇合（窄写，不整份覆盖）。
#:
#: **不要**把房间运行时字段加进来（``hp`` 当前值 / 法术位 ``used`` / ``hit_dice`` /
#: ``attunement``）：它们在房间内有独立真相，持久化只会让两个房间互相打回原形。
#:
#: 键名与 ``checks.OPTIONAL_BONUS_USAGE_KEY`` / ``OPTIONAL_BONUS_RESET_KEY``
#: 相同，但这里**写字面量而不是 import**：``checks`` 依赖 ``trpg_server``，
#: 而 ``schema`` 只依赖插件自身，导入它会让「只加载插件目录」的测试与
#: 打包场景凭空多一条核心依赖。两处一致由测试钉住。
PERSISTENT_SHEET_KEYS = (
    "optional_bonus_used",
    "optional_bonus_reset",
    "optional_bonus_rested_at",
)

DERIVED_KEYS = (
    "maxHp",
    "armorClass",
    "proficiencyBonus",
    "initiative",
    "passivePerception",
    "spellSaveDC",
    "spellAttackBonus",
)

CARD_DERIVED_KEYS = DERIVED_KEYS

SECTIONS = (
    {
        "key": "identity",
        "title_i18n": "sheet.dnd5e.identity",
        "layout": "grid",
        "fields": [
            {"key": "level", "type": "integer", "label_i18n": "sheet.dnd5e.level", "min": 1, "max": 20, "required": True},
            {"key": "class", "type": "string", "label_i18n": "sheet.dnd5e.class", "required": True},
            {"key": "subclass", "type": "string", "label_i18n": "sheet.dnd5e.subclass"},
            {"key": "race", "type": "string", "label_i18n": "sheet.dnd5e.race"},
            {"key": "background", "type": "string", "label_i18n": "sheet.dnd5e.background"},
            {"key": "alignment", "type": "string", "label_i18n": "sheet.dnd5e.alignment"},
            {"key": "xp", "type": "integer", "label_i18n": "sheet.dnd5e.xp", "min": 0},
        ],
    },
    {
        "key": "abilities",
        "title_i18n": "sheet.dnd5e.abilities",
        "layout": "grid",
        "fields": [
            {"key": key, "type": "integer", "label_i18n": f"sheet.dnd5e.ability.{key}", "min": 1, "max": 30}
            for key in ABILITY_KEYS
        ],
    },
    {
        "key": "proficiencies",
        "title_i18n": "sheet.dnd5e.proficiencies",
        "layout": "grid",
        "fields": [
            {"key": "saves", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.saves"},
            {"key": "skills", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.skills"},
            {"key": "expertise", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.expertise"},
            {"key": "armor", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.armor"},
            {"key": "weapons", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.weapons"},
            {"key": "tools", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.tools"},
            {"key": "languages", "type": "string_list", "label_i18n": "sheet.dnd5e.proficiencies.languages"},
        ],
    },
    {
        "key": "combat",
        "title_i18n": "sheet.dnd5e.combat",
        "layout": "grid",
        "fields": [
            {"key": "hp", "type": "resource", "label_i18n": "sheet.dnd5e.hp"},
            {"key": "armorClass", "type": "derived", "label_i18n": "sheet.dnd5e.armor_class", "read_only": True},
            # 高级可选项：写了公式就由公式算 AC，``armorClass`` 变成只读展示值。
            {
                "key": "acFormula",
                "type": "string",
                "label_i18n": "sheet.dnd5e.ac_formula",
                "read_only": False,
                "max": AC_FORMULA_MAX_LENGTH,
                "detail": {
                    "placeholder": "@abilities.dex.mod + 13",
                    "deterministic_only": True,
                },
            },
            {"key": "speed", "type": "integer", "label_i18n": "sheet.dnd5e.speed", "min": 0},
            {"key": "initiative", "type": "derived", "label_i18n": "sheet.dnd5e.initiative", "read_only": True},
            {"key": "hitDice", "type": "string", "label_i18n": "sheet.dnd5e.hit_dice"},
        ],
    },
    {
        "key": "spellcasting",
        "title_i18n": "sheet.dnd5e.spellcasting",
        "layout": "grid",
        "fields": [
            {"key": "spellcasting", "type": "json", "label_i18n": "sheet.dnd5e.spellcasting_profile"},
            {"key": "spellSaveDC", "type": "derived", "label_i18n": "sheet.dnd5e.spell_save_dc", "read_only": True},
            {"key": "spellAttackBonus", "type": "derived", "label_i18n": "sheet.dnd5e.spell_attack", "read_only": True},
        ],
    },
    {
        "key": "inventory",
        "title_i18n": "sheet.dnd5e.inventory",
        "layout": "list",
        "fields": [
            {"key": "equipment", "type": "table", "label_i18n": "sheet.dnd5e.equipment"},
            {"key": "features", "type": "string_list", "label_i18n": "sheet.dnd5e.features"},
            {"key": "notes", "type": "text", "label_i18n": "sheet.dnd5e.notes"},
        ],
    },
)

_RESOURCE_SLOTS = (
    {
        "kind": "hp",
        "state": "current_hp",
        "mirror": "currentHp",
        "mirror_aliases": ("current_hp",),
        "cap_state": "max_hp",
        "cap_derived": "maxHp",
        "cap_min": 0,
        # HP 归零是 5e 的濒死触发点；核心只报事件，状态转换仍由 combat 处理。
        "thresholds": [{"at": 0, "when": "below", "event": "zero_hp"}],
    },
)


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _bounded(value: Any, minimum: int, maximum: int, fallback: int) -> int:
    number = _as_int(value, fallback)
    return max(minimum, min(maximum, number))


def _strings(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def _normalize_abilities(value: Any) -> dict[str, int]:
    source = value if isinstance(value, Mapping) else {}
    result: dict[str, int] = {}
    for raw_key, raw_value in source.items():
        key = ability_key(raw_key)
        if key and key not in result:
            result[key] = _bounded(raw_value, 1, 30, 10)
    for key in ABILITY_KEYS:
        result.setdefault(key, 10)
    return result


def _normalize_proficiencies(value: Any) -> dict[str, list[str]]:
    source = value if isinstance(value, Mapping) else {}
    result: dict[str, list[str]] = {}
    for key in ("saves", "skills", "expertise", "armor", "weapons", "tools", "languages"):
        result[key] = _strings(source.get(key))
    # 兼容常见的复数写法。
    if not result["saves"]:
        result["saves"] = _strings(source.get("savingThrows"))
    return result


def _normalize_hp(value: Any, stored: Mapping[str, Any]) -> dict[str, int]:
    source = value if isinstance(value, Mapping) else {}
    maximum = max(
        1,
        _as_int(
            source.get("max", source.get("maxHp", stored.get("maxHp", stored.get("max_hp")))),
            1,
        ),
    )
    current = _bounded(
        source.get("current", source.get("currentHp", stored.get("currentHp", stored.get("current_hp")))),
        0,
        maximum,
        maximum,
    )
    temporary = max(0, _as_int(source.get("temp", source.get("tempHp", stored.get("tempHp"))), 0))
    return {"current": current, "max": maximum, "temp": temporary}


def _ac_formula(sheet: Mapping[str, Any]) -> dict[str, Any]:
    """卡面 ``acFormula`` → 结算结论（:data:`AC_FORMULA_MAX_LENGTH` 上限内求值）。

    返回 ``{"formula": 原文, "value": int|None, "reason": ""|"empty"|"dice"|"formula"}``：

    - ``value`` 有值 → **公式决定基础 AC**（手填的 ``armorClass`` 降级为展示值）；
    - ``reason`` 非空 → 回退手填 ``armorClass``，从不抛异常：
      ``empty`` 没写公式、``dice`` 含骰式（派生阶段不掷）、``formula`` 语法错 /
      引用不存在的路径 / 结果不是数字 / 超过长度上限。

    求值口径与效果引擎共用 :func:`~dnd5e_plugin.effect_changes.deterministic_formula_number`
    （内部走 :mod:`dnd5e_plugin.formula`，子集不在这里另扩一份）。

    **幂等**：公式求值时不读卡面 ``armorClass``（见 :func:`_formula_roll_data`）。
    派生会把公式结果写回 ``armorClass``（展示用），若允许公式读自己，
    ``@attributes.ac.value + 1`` 这种写法会每打包一次涨 1——同一张卡两次
    ``derive`` / ``pack`` 就不再一致。
    """
    raw = sheet.get("acFormula")
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return {"formula": "", "value": None, "reason": "empty"}
    if len(text) > AC_FORMULA_MAX_LENGTH:
        # 超长不截断：半条公式可能语法合法却算错数，比「公式不生效」更难发现。
        return {"formula": text, "value": None, "reason": "formula"}
    number, failure = deterministic_formula_number(text, _formula_roll_data(sheet))
    return {"formula": text, "value": number, "reason": failure}


def _formula_roll_data(sheet: Mapping[str, Any]) -> dict[str, Any]:
    """``acFormula`` 求值用的 roll data。

    ``sheet["armorClass"]`` 由派生写回，值是**公式结果**（或公式不生效时的
    手填值），公式不能再读它——否则 ``@attributes.ac.value + 1`` 每打包一次
    涨 1，幂等就没了。所以这里把它换成**无甲口径** ``10 + 敏捷调整值``：
    它是确定值、与公式无关，``10 + dex.mod`` 恰好等于「没写公式时的默认 AC」。

    其余路径（``@abilities.*``、``@level``、``@prof``、``@attributes.hp.*``、
    ``@attributes.movement.*``）原样透传——与效果引擎共用
    :func:`~dnd5e_plugin.formula.roll_data_from_sheet` 的同一份口径。
    """
    data = roll_data_from_sheet(sheet)
    attributes = data.get("attributes")
    if isinstance(attributes, dict):
        attributes["ac"] = {"value": 10 + _dex_modifier(sheet)}
    return data


def _ac_value(value: Any) -> int | None:
    """卡面 AC 类字段 → 非负整数；缺席 / 脏数据一律 ``None``（不猜数）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _armor_class(sheet: Mapping[str, Any], effects: EffectiveSheet | None = None) -> int:
    """基础 AC（效果引擎末端加值之前）。

    优先级：``acFormula``（能求值则决定 AC）> ``base_ac`` 快照 > 手填
    ``armorClass`` > 10 + 敏捷调整值。

    这里刻意**先**看公式再看 ``armorClass``：派生会把算出来的 AC 写回
    ``sheet["armorClass"]``（见 :meth:`Dnd5eCharacterSchema.pack`），所以
    ``armorClass`` 恒为「有值」，把公式判在它后面就永远不生效。

    ``base_ac`` 是 ``pack`` / ``derive`` 写进卡面的**基础值快照**，和
    ``base_speed`` / ``base_abilities`` 同级（纯派生镜像键，不在字段表里、
    不进 schema 版本）。没有它，卡面只有一个 ``armorClass``，无法区分「用户
    手填的 AC」和「上一次派生写回去的 AC」——而后者已经含过 ``ac.bonus`` /
    ``ac.cover``，再当基础值算一遍就是二次叠加。

    快照与卡面不一致时按**回写识别**判定（见 :func:`_ac_is_derived_writeback`）：
    先用快照重算一遍，卡面值恰等于重算结果 → 判为派生回写、继续用快照；
    否则判为手改、以卡面为准。
    """
    formula = _ac_formula(sheet)
    if formula["value"] is not None:
        return max(0, int(formula["value"]))
    face = _ac_value(sheet.get("armorClass"))
    stored = _ac_value(sheet.get("base_ac"))
    if stored is not None:
        if face is None or face == stored:
            return stored
        if _ac_is_derived_writeback(sheet, stored, face, effects):
            return stored
        return face
    if face is not None:
        return face
    return 10 + ability_modifier(ability_score(sheet, "dex"))


def _ac_is_derived_writeback(
    sheet: Mapping[str, Any],
    stored: int,
    face: int,
    effects: EffectiveSheet | None = None,
) -> bool:
    """卡面 ``armorClass`` 是不是「把派生值写回卡面」而不是用户手改。

    ``stored`` 是 ``base_ac`` 快照，``face`` 是卡面现值。相等的情形由调用方
    先处理掉；这里只判不相等的两种解释：

    - 用快照重算（快照过一遍效果引擎）恰好等于卡面值 → 卡面只是上一次
      派生的回写，基础值仍是快照；
    - 否则是用户手改 → 以卡面为准（``pack`` 会顺手把快照刷新成新值）。

    **已知代价**：如果外部同时改了效果、又把旧的派生值写回卡面，重算结果会
    不等于卡面值，这里只能判成「手改」并采纳那个旧派生值——那一轮 AC 会少
    掉新效果的加值（下一次 ``pack`` 起才稳定）。要分辨它得记住「上次是哪个
    效果集合」，代价（多一个快照键 + 迁移）比误判本身更贵，所以记在这里。
    """
    view = effects if effects is not None else effective_sheet(sheet)
    if view.empty:
        return False
    return _ac_with_effects(sheet, view, stored) == face


def _dex_modifier(sheet: Mapping[str, Any]) -> int:
    return ability_modifier(ability_score(sheet, "dex"))


def _ac_with_effects(sheet: Mapping[str, Any], view: EffectiveSheet, base: int) -> int:
    """基础 AC 过一遍效果引擎（末端加值档）。

    公式生效时按 ``explicit=True`` 交给效果引擎：基础值已经包含公式结果，
    效果侧只负责末端加值档（``ac.bonus`` / ``ac.cover`` / ``ac.min``）——
    效果自带的 ``attributes.ac.formula`` 不能反过来覆盖卡面公式。
    """
    formula = _ac_formula(sheet)
    explicit = sheet.get("armorClass") is not None or formula["value"] is not None
    return view.armor_class(base, explicit=explicit, dex_mod=_dex_modifier(sheet))


def _effective_armor_class(
    sheet: Mapping[str, Any],
    effects: EffectiveSheet | None = None,
    *,
    base: int | None = None,
) -> int:
    """基础 AC → 效果引擎处理后的 AC（无效果时与原实现完全一致）。

    ``base`` 由调用方传入时直接沿用（``pack`` 先算一次基础 AC 写进
    ``sheet["armorClass"]``，顶层镜像必须用同一个数，否则「公式引用
    ``@attributes.ac.value``」这类写法会在一次打包里被求值两次）。

    基础值取自 :func:`_armor_class`（含 ``base_ac`` 快照与回写识别），效果侧
    只负责末端加值档（``ac.bonus`` / ``ac.cover`` / ``ac.min``）。
    """
    view = effects if effects is not None else effective_sheet(sheet)
    if base is None:
        base = _armor_class(sheet, view)
    if view.empty:
        return base
    return _ac_with_effects(sheet, view, base)


def _proficiency(sheet: Mapping[str, Any], effects: EffectiveSheet | None) -> int:
    """等级 → 熟练加值（效果引擎的 ``system.attributes.prof`` 参与）。"""
    return effects.proficiency_bonus(sheet.get("level", 1)) if effects is not None else proficiency_bonus(
        sheet.get("level", 1)
    )


def _spellcasting(sheet: Mapping[str, Any], effects: EffectiveSheet | None = None) -> dict[str, Any]:
    profile = sheet.get("spellcasting")
    profile = dict(profile) if isinstance(profile, Mapping) else {}
    ability = ability_key(profile.get("ability"))
    if not ability:
        return {}
    bonus = _proficiency(sheet, effects) + ability_modifier(ability_score(sheet, ability))
    dc_bonus = 0
    if effects is not None and not effects.empty:
        bonus += effects.spell_attack_bonus()
        dc_bonus = effects.spell_save_dc_bonus()
    return {
        "ability": ability,
        "spellSaveDC": 8 + bonus + dc_bonus,
        "spellAttackBonus": bonus,
    }


class Dnd5eCharacterSchema:
    """5e 角色卡结构声明、打包与派生。"""

    ruleset_id = "dnd5e"
    ruleset_version = "5.1"
    schema_version = 1
    envelope_fields = ENVELOPE_FIELDS
    sheet_fields = SHEET_FIELDS
    attribute_keys = ABILITY_KEYS
    resource_keys = ("hp",)
    derived_keys = DERIVED_KEYS
    sections = SECTIONS

    def status_groups(self) -> list[dict[str, Any]]:
        return []

    def extension_namespaces(self) -> tuple[str, ...]:
        return ()

    def default_extensions(self) -> dict[str, dict[str, Any]]:
        return {}

    def normalize_extensions(self, raw: Any) -> dict[str, Any]:
        return dict(raw) if isinstance(raw, Mapping) else {}

    def derived_card_keys(self) -> tuple[str, ...]:
        return CARD_DERIVED_KEYS

    def sheet_snapshot_fields(self) -> tuple[tuple[str, str], ...]:
        """``(快照键, 可编辑键)`` 配对；核心按它决定保存合并时快照的去留。"""
        return SHEET_SNAPSHOT_FIELDS

    def persistent_sheet_keys(self) -> tuple[str, ...]:
        """跨房间持久化的 sheet 键；核心只在这几个键上窄写、并以磁盘为准。"""
        return PERSISTENT_SHEET_KEYS

    def resource_slots(self) -> list[dict[str, Any]]:
        return [dict(slot) for slot in _RESOURCE_SLOTS]

    def pack(self, stored: Mapping[str, Any]) -> dict[str, Any]:
        """整理成信封 + sheet，并把房间结算需要的值镜像到顶层。"""
        data = dict(stored or {})
        raw_sheet = data.get("sheet")
        sheet = dict(raw_sheet) if isinstance(raw_sheet, Mapping) else {}
        for key in SHEET_FIELDS:
            if key not in sheet and key in data:
                sheet[key] = data[key]
        # 效果引擎的载体：``effect_changes`` 已在 SHEET_FIELDS 里，写在顶层
        # （导入卡/手工补丁）时上面那轮回填已并进 sheet；这里只做形态归一，
        # 非列表一律视为「没有效果」，不让脏数据进派生计算。
        if "effect_changes" in sheet and not isinstance(sheet["effect_changes"], list):
            sheet.pop("effect_changes")
        sheet["level"] = _bounded(sheet.get("level", data.get("level")), 1, 20, 1)
        sheet["abilities"] = _normalize_abilities(
            sheet.get("abilities") or sheet.get("attributes") or data.get("abilities")
        )
        sheet["proficiencies"] = _normalize_proficiencies(sheet.get("proficiencies"))
        raw_hp = sheet.get("hp") if isinstance(sheet.get("hp"), Mapping) else {}
        raw_current_hp = raw_hp.get("current")
        sheet["hp"] = _normalize_hp(sheet.get("hp"), {**data, **sheet})
        sheet["speed"] = max(0, _as_int(sheet.get("speed"), 30))
        sheet["xp"] = max(0, _as_int(sheet.get("xp"), 0))
        # ``acFormula`` 只收字符串：空串等于「没有公式」直接删键，非字符串
        # （导入器/第三方写入的脏数据）同样视为没有公式。长度上限不在这里
        # 截断——超限的原文留着，卡面才能把「公式太长」指给用户改。
        raw_formula = sheet.get("acFormula")
        if isinstance(raw_formula, str):
            formula_text = raw_formula.strip()
            if formula_text:
                sheet["acFormula"] = formula_text
            else:
                sheet.pop("acFormula", None)
        else:
            sheet.pop("acFormula", None)
        # 效果引擎的计算视图：先取视图，再写 ``sheet.armorClass``——镜像里
        # 存的始终是**基础值**（含护甲），效果加值只进顶层派生镜像，
        # 否则下次 pack 会把加值当基础值再叠一次。
        effects = effective_sheet(sheet)
        # 卡面效果页签按分级分组：每条 change 带 ``applied``（full/stored/
        # unsupported）+ ``active`` + ``reason``。没有效果的卡不做任何改写。
        sheet = annotate_sheet(sheet, effects)
        sheet = self._apply_ability_values(sheet, effects)
        sheet["proficiencies"]["languages"] = effects.merged_languages(
            sheet["proficiencies"]["languages"]
        )
        base_speed = _as_int(sheet.get("base_speed"), _as_int(sheet.get("speed"), 30))
        base_speeds = sheet.get("base_speeds") if isinstance(sheet.get("base_speeds"), Mapping) else {}
        speeds = (
            effects.speeds(base_speed, 30, base_speeds)
            if not effects.empty
            else {"walk": base_speed}
        )
        # walk 继续落单一速度字段（卡面/战斗者读 speed_ft），分速另存；
        # 原始速度记 ``base_speed``，二次打包从它重算（否则效果会叠两次）。
        sheet["speed"] = int(speeds.get("walk", base_speed))
        if sheet["speed"] != base_speed:
            sheet["base_speed"] = base_speed
        else:
            sheet.pop("base_speed", None)
        raw_speeds = {
            key: value
            for key, value in (sheet.get("speeds") or {}).items()
            if key != "walk" and isinstance(value, (int, float))
        } if isinstance(sheet.get("speeds"), Mapping) else {}
        if not effects.empty and raw_speeds:
            # 效果前的原始分速，供二次打包从它重算。
            sheet["base_speeds"] = dict(base_speeds or raw_speeds)
        if len(speeds) > 1:
            # 分速（fly/swim/climb/burrow/jump）：只列有值的模式，卡面按此渲染。
            sheet["speeds"] = speeds
        else:
            sheet.pop("speeds", None)
        prof = effects.proficiency_bonus(sheet["level"])
        if prof != proficiency_bonus(sheet["level"]):
            # 熟练加值被效果改过才写进卡面（前端据此显示，不再按等级反推）。
            sheet["proficiency_bonus"] = prof
        else:
            sheet.pop("proficiency_bonus", None)
        # 基础 AC 算一次就够：``sheet["armorClass"]``（卡面/二次打包的输入镜像）
        # 与顶层 ``data["armorClass"]``（含末端加值的展示值）分属两个口径，
        # 但基础值必须是同一个数——否则公式里写 ``@attributes.ac.value``
        # 会在一次打包内被求值两次。
        base_ac = _armor_class(sheet, effects)
        effective_ac = _effective_armor_class(sheet, effects, base=base_ac)
        sheet["armorClass"] = base_ac
        # ``base_ac``：效果**生效前**的基础 AC 快照（与 ``base_speed`` /
        # ``base_abilities`` 同一类纯派生镜像键，不进 ``SHEET_FIELDS``、
        # 不动 schema 版本）。
        #
        # 为什么需要它：卡面只有 ``armorClass`` 一个数字，而它同时承担「用户
        # 手填的输入」和「上次派生的输出」两种角色。派生值里已经含过
        # ``ac.bonus`` / ``ac.cover``，一旦它被当成手填值再算一遍，AC 每次
        # 打包涨一次（回写卡面 / ``derive(derive(x))`` 都是这条路径）。留下
        # 基础值快照，下一次打包才有东西可与卡面比对，进而区分「回写」与
        # 「手改」（判定规则见 :func:`_ac_is_derived_writeback`）。
        #
        # 只有「有效值 ≠ 基础值」才记：效果不碰 AC 时不留键，没有效果的卡
        # 输出与加这个键之前逐字节一致。
        if effective_ac != base_ac:
            sheet["base_ac"] = base_ac
        else:
            sheet.pop("base_ac", None)
        sheet.setdefault("equipment", [])
        sheet.setdefault("features", [])
        if not isinstance(sheet.get("equipment"), list):
            sheet["equipment"] = []
        # 物品文档透传：``equipment[].item``（装备行的规范化文档）与
        # ``sheet.item_documents``（非装备条目）都不参与派生，但要**原样**
        # 活着走出二次打包——装备行本身已是 dict 副本，这里只兜住
        # ``item_documents`` 的形态（非映射一律视为「没有文档」，不让脏数据
        # 进卡面；条目内容不做任何裁剪，上限由导入器负责）。
        documents = sheet.get("item_documents")
        if documents is None:
            sheet.pop("item_documents", None)
        elif isinstance(documents, Mapping):
            sheet["item_documents"] = {
                str(key): dict(value) if isinstance(value, Mapping) else value
                for key, value in documents.items()
            }
        else:
            sheet.pop("item_documents", None)
        # 首次打包时按职业表补一份法术位，卡面无需等第一次施法才出现法术位。
        # 已存在的 slots（含 used）优先保留，避免覆盖房间内消耗。
        from dnd5e_plugin.spells import spell_slots_from_sheet

        slots = spell_slots_from_sheet(sheet)
        if slots:
            casting = dict(sheet.get("spellcasting") or {}) if isinstance(sheet.get("spellcasting"), Mapping) else {}
            existing = casting.get("slots")
            if not isinstance(existing, Mapping) or not existing:
                casting["slots"] = slots
            sheet["spellcasting"] = casting

        data["rulesetId"] = self.ruleset_id
        data["rulesetVersion"] = self.ruleset_version
        data["rulesetSchemaVersion"] = self.schema_version
        data["sheet"] = sheet

        hp = sheet["hp"]
        max_hp = effects.max_hp(hp["max"])
        # 效果把上限抬高/压低后，当前 HP 以**原始值**为准再夹取（
        # ``_normalize_hp`` 只按基础上限夹过一次，不能让 30/24 这种组合被
        # 提前压到 24）。
        current_hp = _as_int(raw_current_hp, hp["current"])
        # ``system.attributes.hp.value``（override）直接当当前生命值；结果夹在
        # [0, maxHp]，房间/角色卡读顶层镜像时不会读到越界值。
        override_hp = effects.hp_value() if not effects.empty else None
        if override_hp is not None:
            current_hp = override_hp
        current_hp = max(0, min(max_hp, current_hp))
        data["level"] = sheet["level"]
        data["class"] = str(sheet.get("class") or "")
        data["race"] = str(sheet.get("race") or "")
        data["maxHp"] = max_hp
        data["currentHp"] = current_hp
        data["tempHp"] = hp["temp"]
        # 顶层镜像沿用同一份结论（见上面 ``base_ac`` 那段）：再算一次等于把
        # 效果加值在一轮打包里重复求值，AC 会与写入 ``base_ac`` 的那个数脱钩。
        data["armorClass"] = effective_ac
        data["proficiencyBonus"] = effects.proficiency_bonus(sheet["level"]) if not effects.empty else proficiency_bonus(
            sheet["level"]
        )
        data["initiative"] = ability_modifier(ability_score(sheet, "dex")) + effects.initiative_bonus
        data["passivePerception"] = self._passive_perception(sheet, effects)
        spell = _spellcasting(sheet, effects)
        if spell:
            data["spellSaveDC"] = spell["spellSaveDC"]
            data["spellAttackBonus"] = spell["spellAttackBonus"]
        return data

    @staticmethod
    def _apply_ability_values(sheet: Mapping[str, Any], effects: EffectiveSheet) -> dict[str, Any]:
        """把 ``system.abilities.*.value`` 并进卡面属性值，原始值留 ``base_abilities``。

        卡面显示合并后的值（AC/先攻/HP/豁免/攻击/DC 全从它派生）；原始值放在
        ``base_abilities``，二次打包时以它为基准重算——否则效果会被当成基础值
        再叠一遍。效果撤掉后回退到原始值并清掉这个键。
        """
        stored_base = sheet.get("base_abilities")
        stored_base = (
            _normalize_abilities(stored_base) if isinstance(stored_base, Mapping) and stored_base else None
        )
        current = _normalize_abilities(sheet.get("abilities"))
        base = stored_base if stored_base is not None else current
        merged = effects.merged_abilities(base)
        result = dict(sheet)
        if merged != base:
            result["base_abilities"] = dict(base)
            result["abilities"] = dict(merged)
        elif stored_base is not None:
            result["abilities"] = dict(base)
            result.pop("base_abilities", None)
        return result

    def validate(self, sheet: Mapping[str, Any]) -> list[str]:
        data = sheet if isinstance(sheet, Mapping) else {}
        warnings: list[str] = []
        level = _as_int(data.get("level"), 0)
        if not 1 <= level <= 20:
            warnings.append("level must be between 1 and 20")
        abilities = data.get("abilities")
        if not isinstance(abilities, Mapping):
            warnings.append("missing abilities")
        else:
            for key in ABILITY_KEYS:
                if key not in abilities:
                    warnings.append(f"missing ability: {key}")
        hp = data.get("hp")
        if not isinstance(hp, Mapping):
            warnings.append("missing hp")
        return warnings

    def derive(self, sheet: Mapping[str, Any]) -> dict[str, Any]:
        """重算派生值；输入可以是完整卡，也可以只是 sheet。"""
        data = dict(sheet or {})
        source = sheet_of(data)
        level = _bounded(source.get("level"), 1, 20, 1)
        result = dict(data)
        effects = effective_sheet(source)
        # 属性值合并：派生（AC/先攻/被动/DC/HP）一律用合并后的属性值；
        # 卡面同步写出合并值 + ``base_abilities``（没有属性值效果时不动）。
        merged = self._apply_ability_values(source, effects)
        if merged.get("abilities") != source.get("abilities") or "base_abilities" in merged:
            source = merged
            result["abilities"] = merged["abilities"]
            if "base_abilities" in merged:
                result["base_abilities"] = merged["base_abilities"]
            else:
                result.pop("base_abilities", None)
        result["maxHp"] = effects.max_hp(_normalize_hp(source.get("hp"), source)["max"])
        base_ac = _armor_class(source, effects)
        effective_ac = _effective_armor_class(source, effects, base=base_ac)
        result["armorClass"] = effective_ac
        # 裸 sheet 输入（没有 ``sheet`` 子字典）时 ``result`` 本身就是那张卡面，
        # 派生值会落进 ``armorClass``。记一份 ``base_ac`` 基础值，下一次
        # ``derive(derive(x))`` 才有东西可回写识别——否则第二遍把已含加值的
        # 派生值当手填值，AC 每次涨一次（与 ``pack`` 同一口径）。
        #
        # 完整卡输入不写：``sheet_of`` 优先读子字典，顶层镜像不参与重算，
        # 没有累加风险，多一个键只会污染卡的顶层镜像。
        if not isinstance(data.get("sheet"), Mapping):
            if effective_ac != base_ac:
                result["base_ac"] = base_ac
            else:
                result.pop("base_ac", None)
        result["proficiencyBonus"] = _proficiency(source, effects)
        result["initiative"] = ability_modifier(ability_score(source, "dex")) + effects.initiative_bonus
        result["passivePerception"] = self._passive_perception(source, effects)
        result["attributeCap"] = 30
        spell = _spellcasting(source, effects)
        if spell:
            result["spellSaveDC"] = spell["spellSaveDC"]
            result["spellAttackBonus"] = spell["spellAttackBonus"]
        return result

    @staticmethod
    def _passive_perception(sheet: Mapping[str, Any], effects: EffectiveSheet | None = None) -> int:
        parsed = parse_check("perception") or {"kind": "skill", "skill": "perception", "ability": "wis"}
        proficiency = None if effects is None or effects.empty else effects.proficiency_bonus(sheet.get("level", 1))
        bonus, _detail = check_bonus(sheet, parsed, proficiency=proficiency)
        if effects is not None and not effects.empty:
            bonus += effects.check_bonus(parsed.get("ability"), parsed.get("skill"))
        return 10 + bonus
