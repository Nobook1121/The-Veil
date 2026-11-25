"""D&D 5e 检定与豁免：d20 + 属性调整值 + 熟练加值。

结果统一交给 ``CheckOutcome``；成功等级（自然 1/20、普通成功/失败）只是
插件自定的字符串，核心不比较、不解释。

「可选加值」（神导术 +1d4、祝福 +1d4）走独立通道：

- :func:`bonus_options` 只**清点**本次判定可用的可选加值（不改派生值、不掷骰）；
- 玩家/AI 选中后把骰式放进 ``CheckRequest.extra["bonus_terms"]``，
  :meth:`Dnd5eChecks.roll_outcome` / :meth:`~Dnd5eChecks._roll_attack` 才真掷，
  并把结果写进 ``detail["bonus_dice"]``。没有显式选择就绝不掷——可选加值
  绝不能默认生效。

## 次数（``flags.midi-qol.optional.<name>.count``）

``count`` 是「一次休整内能用几次」。已用次数记在卡面
``sheet.optional_bonus_used = {option id: 已用次数}``（没有记录的加值等于没用过）：

- 清点时按它算出 ``remaining``，用完了的加值不再出现在清单里；
- 真掷时按 option id 扣一次（:func:`_consume_optional_usage`），同一次检定里
  重复勾同一个 id 只扣一次；扣减写成 ``detail["sheet_updates"]``，核心负责落盘；
- 长休把整张记录清零（:func:`clear_optional_bonus_usage`），短休不清。

**没有配置 ``count`` 的加值（``count == 0`` = 不限，含卡面推迟的骰式加值）
永远 ``remaining=None``、不扣、不限**：没有次数概念的加值行为与 1.2.1 逐字一致。
"""

from __future__ import annotations

import random
import re
from typing import Any, Callable, Mapping

from dnd5e_plugin.effect_changes import (
    OPTIONAL_BONUS_PREFIX,
    deferred_dice_bonus,
    effective_sheet,
)
from dnd5e_plugin.rules import (
    ABILITY_KEYS,
    ABILITY_LABELS,
    SKILLS,
    ability_key,
    check_bonus,
    check_label,
    parse_check,
    sheet_of,
)
from trpg_server.ruleset.check_outcome import CheckOutcome
from trpg_server.ruleset.contracts import CheckRequest

#: 一次检定最多接受几条「可选加值骰式」；超出的直接忽略（防误传长列表）。
MAX_BONUS_TERMS = 5
#: 单条加值骰式的长度上限：超过就当成误传的文本，跳过并记 note。
MAX_BONUS_TERM_LENGTH = 24
#: 合法的加值骰式：``1d4`` / ``+1d4`` / ``2d6`` / ``-1d4``（只允许「同面骰」）。
_BONUS_TERM_RE = re.compile(r"[+-]?\s*\d{0,3}\s*d\s*\d{1,4}", re.IGNORECASE)
#: 攻击加值可能落在的四条路径（近战/远程 × 武器/法术）。
_ATTACK_BONUS_KINDS = ("mwak", "rwak", "msak", "rsak")
#: 「可选加值已用次数」的卡面落点：``sheet.optional_bonus_used = {option id: 已用次数}``。
#:
#: 位置选在卡面 ``sheet`` 里（而不是 ``character_state``）的原因：清点与扣减都只
#: 需要卡本身（``bonus_options(card, request)`` / ``roll_outcome(card, request)``），
#: 不需要房间上下文；长休同样拿到的是卡，三处读的是同一份记录。只有配置了
#: ``count`` 的加值才会写进这张表：没有上限的加值永远不扣、不限，也不会出现
#: 多余的键。
OPTIONAL_BONUS_USAGE_KEY = "optional_bonus_used"
#: ``detail`` 里的「卡面字段更新」：规则集声明改了什么，核心只负责落盘。
#: 形态是 ``{sheet 字段: 绝对值}``；与 ``bonus_dice`` / ``bonus_notes`` 同处
#: ``detail``，由 ``check_service`` 透传给工具层写回房间快照。
SHEET_UPDATES_KEY = "sheet_updates"


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _text(value: Any) -> str:
    return str(value or "").strip()


def _fmt_modifier(value: int) -> str:
    return f"+ {value}" if value >= 0 else f"- {abs(value)}"


def _is_dice_formula(value: Any) -> bool:
    """是不是「掷一次才知道结果」的骰式（``1d4`` / ``+1d4`` / ``2d6``）。"""
    text = _text(value)
    return bool(text) and len(text) <= MAX_BONUS_TERM_LENGTH and bool(_BONUS_TERM_RE.fullmatch(text))


def _bonus_scope(request: CheckRequest) -> tuple[dict[str, str] | None, str]:
    """本次判定的作用范围：返回 ``(parsed, 分类)``，分类是 check/skill/save/attack。"""
    kind = _text(request.kind).casefold()
    if kind == "attack":
        return None, "attack"
    extra = request.extra if isinstance(request.extra, Mapping) else {}
    parsed = parse_check(request.name)
    if parsed is None and kind in {"save", "saving_throw"}:
        ability = ability_key(extra.get("ability") or request.name)
        if ability:
            parsed = {"kind": "save", "ability": ability}
    if parsed is None:
        return None, ""
    if str(parsed.get("kind") or "") == "save":
        return parsed, "save"
    if parsed.get("skill"):
        return parsed, "skill"
    return parsed, "check"


def _bonus_paths(parsed: Mapping[str, str] | None, scope: str) -> list[tuple[str, str]]:
    """本次判定可能命中的骰式加值路径 → ``[(路径, 分类), …]``。

    与 :meth:`EffectiveSheet.check_bonus` / ``save_bonus`` / ``attack_bonus``
    读的是同一批路径：技能检定同时认属性级加值（技能检定本来就是属性检定）。
    """
    if scope == "attack":
        return [(f"bonuses.{kind}.attack", "attack") for kind in _ATTACK_BONUS_KINDS]
    ability = _text((parsed or {}).get("ability")).casefold()
    if scope == "save":
        paths = ["bonuses.abilities.save", "bonuses.abilities.saving_throw"]
        if ability:
            paths += [
                f"bonuses.abilities.save.{ability}",
                f"bonuses.abilities.saving_throw.{ability}",
                f"abilities.{ability}.save.bonus",
            ]
        return [(path, "save") for path in paths]
    skill = _text((parsed or {}).get("skill")).casefold().replace(" ", "-").replace("_", "-")
    rows: list[tuple[str, str]] = [
        ("bonuses.abilities.check", "check"),
        ("bonuses.abilities.ability_check", "check"),
    ]
    if ability:
        rows += [
            (f"bonuses.abilities.check.{ability}", "check"),
            (f"bonuses.abilities.ability_check.{ability}", "check"),
            (f"abilities.{ability}.check.bonus", "check"),
        ]
    if skill:
        rows += [
            (f"bonuses.skills.{skill}.check", "skill"),
            (f"skills.{skill}.bonus", "skill"),
        ]
    return rows


def _optional_fields(scope: str) -> tuple[str, ...]:
    """midi-qol ``optional.<name>`` 里与本次判定相关的字段（按优先级）。"""
    if scope == "save":
        return ("save",)
    if scope == "skill":
        # 技能检定先看 ``skill``，再退回通用的 ``check``（midi-qol 两者都认）。
        return ("skill", "check")
    if scope == "attack":
        return ("attack",)
    return ("check",)


def _optional_formula(value: Any, ability: str = "", skill: str = "") -> str:
    """``optional.<name>.<field>`` 的值 → 骰式串（支持 ``{all/str/perception: …}``）。"""
    if isinstance(value, Mapping):
        for key in (skill, ability, "all", "any", "*"):
            if key and key in value:
                text = _text(value[key])
                if text:
                    return text
        return ""
    return _text(value)


def _set_nested(target: dict[str, Any], parts: list[str], value: Any) -> None:
    """``["check","all"] + "1d4"`` → ``{"check": {"all": "1d4"}}``（先写的优先）。"""
    cursor = target
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor.setdefault(parts[-1], value)


def _optional_entries(view: Any) -> dict[str, dict[str, Any]]:
    """把 midi-qol ``optional.<name>.*`` 的**生效**记录拼回 ``{name: {字段: 值}}``。

    ``optional.bless.check.all`` 拼成 ``{"check": {"all": "1d4"}}``；整条
    ``optional.<name>`` 是对象时直接把对象里的字段并进来。只收 ``active``
    的记录——没激活的效果不提供可选加值。
    """
    prefix = OPTIONAL_BONUS_PREFIX
    entries: dict[str, dict[str, Any]] = {}
    for record in getattr(view, "records", []) or []:
        key = _text(record.get("key"))
        if not record.get("active") or not key.startswith(prefix):
            continue
        name, _sep, field = key[len(prefix) :].partition(".")
        if not name:
            continue
        entry = entries.setdefault(name, {})
        value = record.get("value")
        if not field:
            # 整条 ``optional.<name>`` 是一个对象时，字段都写在值里。
            if isinstance(value, Mapping):
                for raw_field, raw_value in value.items():
                    _set_nested(entry, [part for part in str(raw_field).split(".") if part], raw_value)
            continue
        _set_nested(entry, [part for part in field.split(".") if part], value)
    return entries


def _usage_store(card: Any) -> Any:
    """「已用次数」的读取落点：卡面 ``sheet`` 是映射就用它，否则退回卡顶层。

    与 :func:`rules.sheet_of` 的合并口径一致（``sheet`` 优先、顶层回填），所以
    手工把 ``optional_bonus_used`` 写在卡顶层的旧卡也读得到。
    """
    if not isinstance(card, Mapping):
        return None
    sheet = card.get("sheet")
    return sheet if isinstance(sheet, Mapping) else card


def _writable_usage_store(card: Any) -> dict[str, Any] | None:
    """可写的落点；卡片是只读映射时返回 ``None``（扣减照算，落盘交给调用方）。"""
    store = _usage_store(card)
    return store if isinstance(store, dict) else None


def optional_bonus_usage(card: Any) -> dict[str, int]:
    """卡面上记着的「可选加值已用次数」：``{option id: 已用次数}``。

    没有记录（或记录是脏数据）就是空 dict；任意非零整数按已用次数读，
    负数/非数字一律当 0，避免脏卡把加值卡死。
    """
    store = _usage_store(card)
    raw = store.get(OPTIONAL_BONUS_USAGE_KEY) if isinstance(store, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    usage: dict[str, int] = {}
    for key, value in raw.items():
        option_id = _text(key)
        used = max(0, _as_int(value, 0))
        if option_id and used:
            usage[option_id] = used
    return usage


def clear_optional_bonus_usage(card: Any) -> int:
    """长休：把卡面上的「已用次数」清零，返回清掉的条目数。

    短休**不清**（5e 的短休只回生命骰与部分法术位；midi-qol 的次数也是按长休
    重置的「一次休整」口径）。卡是只读映射时什么也不做，返回 0。
    """
    store = _writable_usage_store(card)
    if store is None:
        return 0
    usage = optional_bonus_usage(card)
    if not usage:
        return 0
    store.pop(OPTIONAL_BONUS_USAGE_KEY, None)
    return len(usage)


def _consume_optional_usage(
    card: Mapping[str, Any],
    request: CheckRequest,
    option_ids: Any,
) -> dict[str, Any]:
    """按本次检定真掷出来的 option id 扣一次次数，返回要写回卡面的字段更新。

    - 只扣**配置了 count** 的加值：没有上限的加值（含卡面推迟的骰式加值）
      永远不扣，``option id → count`` 表里没有它就跳过；
    - 同一次检定里同一个 id 只扣一次（重复勾选不重复消耗）；
    - 已用次数按上限夹取，不会因为脏卡（已用 > 上限）继续往上加；
    - 返回的是**绝对值** ``{OPTIONAL_BONUS_USAGE_KEY: {id: 已用次数}}``：核心按
      它整字段写回房间快照，重复落盘不会叠加扣减。

    返回空 dict 表示这次没有扣任何东西（老路径逐字不变）。
    """
    wanted: list[str] = []
    for raw in option_ids if isinstance(option_ids, (list, tuple)) else [option_ids]:
        option_id = _text(raw)
        if option_id and option_id not in wanted:
            wanted.append(option_id)
    if not wanted:
        return {}
    limits = _optional_limits(card, request)
    if not limits:
        return {}
    usage = optional_bonus_usage(card)
    consumed: dict[str, int] = {}
    for option_id in wanted:
        limit = limits.get(option_id, 0)
        if limit <= 0:
            continue
        consumed[option_id] = min(limit, usage.get(option_id, 0) + 1)
    if not consumed:
        return {}
    merged = {**usage, **consumed}
    store = _writable_usage_store(card)
    if store is not None:
        # 就地写回传入的卡面：同一次调用里再清点（bonus_options）立刻能看见扣减。
        store[OPTIONAL_BONUS_USAGE_KEY] = dict(merged)
    return {OPTIONAL_BONUS_USAGE_KEY: dict(merged)}


def bonus_options(card: Mapping[str, Any], request: CheckRequest) -> list[dict[str, Any]]:
    """本次检定/攻击可用的「可选骰式加值」（神导术 / 祝福这类）。

    每项 ``{id, label, formula, source, kind, count, remaining}``：

    - ``id``：稳定标识，工具层用它在 ``use_optional`` 里点名（→ formula）；
    - ``formula``：骰式原文（如 ``1d4``），选中后由 :meth:`roll_outcome`
      通过 ``extra["bonus_terms"]`` 真掷；
    - ``count``：可用次数上限（midi-qol 的 ``count``，没有就是 0 = 不限）；
    - ``remaining``：还剩几次（配置了 ``count`` 才有；不限时是 ``None``）。
      次数已经用完的加值**不再出现在清单里**，玩家也就勾不到。

    这是**只读清点**：不动派生值、不掷骰。可选加值绝不自动生效——没有玩家/
    AI 显式选中就不会出现在 ``bonus_terms`` 里。
    """
    usage = optional_bonus_usage(card)
    options: list[dict[str, Any]] = []
    for item in _collect_options(card, request):
        count = max(0, _as_int(item.get("count"), 0))
        remaining: int | None = None
        if count:
            remaining = max(0, count - usage.get(str(item.get("id")), 0))
            if remaining <= 0:
                continue
        options.append({**item, "remaining": remaining})
    return options


def _optional_limits(card: Mapping[str, Any], request: CheckRequest) -> dict[str, int]:
    """本次判定里**带次数上限**的可选加值 → ``{id: count}``（不论是否已用完）。

    扣减要用它判断「这个 id 到底有没有次数概念」：不限次数的加值不该被扣。
    """
    limits: dict[str, int] = {}
    for item in _collect_options(card, request):
        count = max(0, _as_int(item.get("count"), 0))
        if count:
            limits[str(item.get("id"))] = count
    return limits


def _collect_options(card: Mapping[str, Any], request: CheckRequest) -> list[dict[str, Any]]:
    """清点本次判定可能的可选加值（不扣次数、不按剩余次数过滤）。

    两个来源：

    1. 卡面效果里被推迟的骰式加值（``system.bonuses.abilities.check = "1d4"``），
       按本次判定的 ability/skill/save/attack 过滤；
    2. ``flags.midi-qol.optional.<name>.{label,count,activation,check}``。
    """
    parsed, scope = _bonus_scope(request)
    if not scope:
        return []
    ability = _text((parsed or {}).get("ability")).casefold()
    skill = _text((parsed or {}).get("skill")).casefold().replace(" ", "-").replace("_", "-")
    view = effective_sheet(sheet_of(card))
    options: list[dict[str, Any]] = []

    for path, category in _bonus_paths(parsed, scope):
        for _matched, record in deferred_dice_bonus(view, [path]):
            formula = _text(record.get("value"))
            if not _is_dice_formula(formula):
                continue
            effect = _text(record.get("effect")) or "效果"
            options.append(
                {
                    "id": f"dice:{path}",
                    "label": f"{effect}（+{formula.lstrip('+')}）",
                    "formula": formula.lstrip("+"),
                    "source": effect,
                    "kind": category,
                    "count": 0,
                }
            )

    for name, entry in _optional_entries(view).items():
        formula = ""
        for field in _optional_fields(scope):
            formula = _optional_formula(entry.get(field), ability=ability, skill=skill)
            if _is_dice_formula(formula):
                break
            formula = ""
        if not formula:
            continue
        options.append(
            {
                "id": f"midi:{name}",
                "label": _text(entry.get("label")) or f"{name}（+{formula.lstrip('+')}）",
                "formula": formula.lstrip("+"),
                "source": f"optional.{name}",
                "kind": scope,
                "count": max(0, _as_int(entry.get("count"), 0)),
            }
        )

    return _dedupe_options(options)


def _dedupe_options(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同 formula 同 source 只留一条（同一效果的多个路径不重复弹按钮）。"""
    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, Any]] = []
    for item in options:
        key = (str(item.get("formula") or "").casefold(), str(item.get("source") or "").casefold())
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _roll_bonus_terms(
    terms: Any,
    sheet: Mapping[str, Any],
    roll_data: Mapping[str, Any] | None,
    roller: Callable[[int], int],
) -> tuple[list[dict[str, Any]], list[str], int, list[str]]:
    """把玩家选中的加值骰式真掷出来：返回 ``(明细, 说明, 加值合计, 用掉的 id)``。

    条目可以写成 ``"+1d4"`` 或 ``{"id": "midi:guidance", "formula": "+1d4",
    "label": "神导术"}``；非法/求值失败/超长的条目**跳过并记一条 note**，绝不
    让整次检定失败。第四个返回值只收**真的掷出来**的那些条目的 ``id``——
    被跳过的条目没生效，也就不该扣次数（没带 id 的手写骰式同样不收）。
    """
    if terms is None:
        return [], [], 0, []
    if isinstance(terms, str):
        terms = [terms]
    if not isinstance(terms, (list, tuple)):
        return [], ["可选加值（bonus_terms）必须是骰式列表，已忽略。"], 0, []
    try:
        from dnd5e_plugin import formula as _formula
        from dnd5e_plugin.formula import roll_data_from_sheet

        context = dict(roll_data or {}) or roll_data_from_sheet(sheet)
    except Exception:  # noqa: BLE001 - 公式模块缺席时按「跳过」处理
        return [], ["可选加值无法求值：公式模块不可用。"], 0, []

    details: list[dict[str, Any]] = []
    notes: list[str] = []
    rolled_ids: list[str] = []
    total = 0
    for index, raw in enumerate(list(terms)[:MAX_BONUS_TERMS]):
        label = ""
        option_id = ""
        value: Any = raw
        if isinstance(raw, Mapping):
            label = _text(raw.get("label"))
            option_id = _text(raw.get("id"))
            value = raw.get("formula")
        if isinstance(value, bool) or not isinstance(value, str):
            notes.append(f"跳过第 {index + 1} 条可选加值：不是骰式字符串。")
            continue
        term = value.strip()
        if not _is_dice_formula(term):
            notes.append(f"跳过可选加值「{term[:MAX_BONUS_TERM_LENGTH]}」：不是合法的骰式（如 1d4）。")
            continue
        result = _formula.evaluate(term.lstrip("+"), context, rng=roller)
        if not result.get("ok"):
            notes.append(f"跳过可选加值「{term}」：{result.get('error') or '求值失败'}。")
            continue
        number = result.get("value")
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            notes.append(f"跳过可选加值「{term}」：结果不是数字。")
            continue
        dice = (result.get("rolls") or [{}])[0]
        dice = dice if isinstance(dice, Mapping) else {}
        details.append(
            {
                "label": label or term.lstrip("+"),
                "formula": _text(dice.get("formula")) or term.lstrip("+"),
                "sides": _as_int(dice.get("sides"), 0),
                "value": int(number),
            }
        )
        if option_id:
            rolled_ids.append(option_id)
        total += int(number)
    if len(terms) > MAX_BONUS_TERMS:
        notes.append(f"可选加值最多 {MAX_BONUS_TERMS} 条，其余已忽略。")
    return details, notes, total, rolled_ids


def _fmt_bonus_dice(items: list[dict[str, Any]]) -> str:
    """加值骰的展示串：``" + 3（神导术）"``；没有加值时是空串（旧输出不变）。"""
    return "".join(
        f" {_fmt_modifier(_as_int(item.get('value')))}（{_text(item.get('label')) or _text(item.get('formula'))}）"
        for item in items
    )


class Dnd5eChecks:
    ruleset_id = "dnd5e"

    def target_bounds(self) -> tuple[int | None, int | None]:
        """DC 的合理范围；核心只用于输入校验。"""
        return 0, 40

    def is_known_check_name(self, check_name: str) -> bool:
        return parse_check(check_name) is not None

    def lookup_target(self, card: Mapping[str, Any], name: str) -> int | None:
        """旧百分制入口不适用；5e 的目标值是 DC，由调用方显式传入。"""
        return None

    def bonus_options(self, card: Mapping[str, Any], request: CheckRequest) -> list[dict[str, Any]]:
        """掷骰前的「可选加值」清单（能力入口，转调模块级 :func:`bonus_options`）。

        工具层按 ``getattr(checks, "bonus_options", None)`` 取这个能力；只有本类
        声明了它，``dnd5e.roll_check`` 才能把神导术/祝福这类加值摆给玩家选。
        只清点、不掷骰、不改派生值；带 ``count`` 的加值按卡面上的已用次数
        给出 ``remaining``，用完了的不再列出（次数只在这里读，落盘由核心负责）。
        """
        return bonus_options(card, request)

    def list_check_names(self, card: Mapping[str, Any]) -> list[str]:
        names = [f"{ABILITY_LABELS[key]}检定" for key in ABILITY_KEYS]
        names += [f"{ABILITY_LABELS[key]}豁免" for key in ABILITY_KEYS]
        names += [f"{SKILLS[key][1]}检定" for key in SKILLS]
        return names

    def display_name(self, card: Mapping[str, Any], check_name: str) -> str:
        parsed = parse_check(check_name)
        return check_label(parsed) if parsed else str(check_name or "")

    def player_name_check_message(self, check_name: str) -> str:
        return f"“{check_name}”是玩家或角色名；请填写检定名（如 力量/察觉/敏捷豁免）。"

    def unknown_check_message(self, check_name: str) -> str:
        return f"“{check_name}”不是 5e 认可的检定或豁免名。"

    def roll_outcome(
        self,
        card: Mapping[str, Any],
        request: CheckRequest,
        rng: Callable[[int], int] | None = None,
    ) -> CheckOutcome:
        kind = str(request.kind or "").strip().lower()
        if kind == "attack":
            return self._roll_attack(card, request, rng)
        parsed = parse_check(request.name)
        if parsed is None and kind in {"save", "saving_throw"}:
            ability = ability_key((request.extra or {}).get("ability") or request.name)
            if ability:
                parsed = {"kind": "save", "ability": ability}
        if parsed is None:
            raise ValueError(f"未知的检定名：{request.name}")
        sheet = sheet_of(card)
        extra = dict(request.extra or {})
        dc = _as_int(request.target if request.target is not None else extra.get("dc"), 10)
        # 效果引擎：路径式加值与 d20 模式（无效果时 view 为空，下面两行不产生任何变化）。
        effects = effective_sheet(sheet)
        effect_modifier = 0
        effect_mode = 0
        proficiency = None
        if not effects.empty:
            # 属性值合并（abilities.*.value）：检定/豁免的调整值从合并后的值算。
            sheet = effects.merged_sheet(sheet)
            proficiency = effects.proficiency_bonus(sheet.get("level", 1))
            effect_modifier = effects.check_bonus(parsed.get("ability"), parsed.get("skill"))
            kind_of_check = "save" if str(parsed.get("kind")) == "save" else "check"
            # midi-qol 的 advantage/disadvantage.ability.* 也在这里并进 d20 模式。
            effect_mode = effects.roll_mode(parsed.get("ability"), "save" if kind_of_check == "save" else "check")
            if kind_of_check == "save":
                effect_modifier += effects.save_bonus(parsed.get("ability"))
        advantage = bool(extra.get("advantage") or extra.get("adv")) or effect_mode > 0
        disadvantage = bool(extra.get("disadvantage") or extra.get("dis")) or effect_mode < 0
        if advantage and disadvantage:
            advantage = disadvantage = False

        roller = rng or (lambda sides: random.randint(1, sides))
        dice = [int(roller(20))]
        if advantage or disadvantage:
            dice.append(int(roller(20)))
        natural = max(dice) if advantage else min(dice) if disadvantage else dice[0]

        modifier, detail = check_bonus(
            sheet,
            parsed,
            extra_modifier=effect_modifier + _as_int(request.modifier, 0),
        )
        if effect_modifier:
            # 只在真有时附加键：无效果时 detail 与旧实现逐字节一致。
            detail["effect_modifier"] = effect_modifier
        # 可选加值：只有玩家/AI 显式选中（``extra["bonus_terms"]``）才真掷。
        # 没有这个键时 ``bonus_total`` 恒为 0，下面所有输出与旧实现一致。
        bonus_dice, bonus_notes, bonus_total, bonus_ids = _roll_bonus_terms(
            extra.get("bonus_terms"),
            sheet,
            getattr(effects, "roll_data", None),
            roller,
        )
        if bonus_dice:
            detail["bonus_dice"] = bonus_dice
        if bonus_notes:
            detail["bonus_notes"] = bonus_notes
        # 次数扣减：只有配置了 count 的加值才会写进这张表，核心按它落盘到卡面。
        usage_update = _consume_optional_usage(card, request, bonus_ids)
        if usage_update:
            detail[SHEET_UPDATES_KEY] = usage_update
        total = natural + modifier + bonus_total
        auto_fail = bool(extra.get("auto_fail"))
        if auto_fail:
            degree = "auto_failure"
            success = False
        elif natural == 20:
            degree = "critical_success"
            success = True
        elif natural == 1:
            degree = "critical_failure"
            success = False
        else:
            success = total >= dc
            degree = "success" if success else "failure"

        label = check_label(parsed)
        result_text = {
            "critical_success": "大成功",
            "success": "成功",
            "failure": "失败",
            "critical_failure": "大失败",
            "auto_failure": "自动失败",
        }[degree]
        summary = (
            f"{label}：d20 [{natural}] {_fmt_modifier(modifier)}{_fmt_bonus_dice(bonus_dice)}"
            f" = {total}，DC {dc}，{result_text}。"
        )
        detail.update(
            {
                "natural": natural,
                "dc": dc,
                "dice": list(dice),
                "kept": natural,
                "advantage": advantage,
                "disadvantage": disadvantage,
                "modifier": modifier,
                "label": label,
                "auto_fail": auto_fail,
            }
        )
        return CheckOutcome(
            ruleset_id=self.ruleset_id,
            kind=str(parsed.get("kind") or request.kind or "check"),
            dice=tuple(dice),
            total=total,
            target=dc,
            margin=total - dc,
            degree=degree,
            success=success,
            detail=detail,
            presentation={
                "mode": "d20",
                "label": label,
                "rolls_text": ", ".join(str(item) for item in dice),
                "summary": summary,
                "dc": dc,
                "degree": degree,
            },
        )

    def _roll_attack(
        self,
        card: Mapping[str, Any],
        request: CheckRequest,
        rng: Callable[[int], int] | None = None,
    ) -> CheckOutcome:
        """法术/远程攻击：d20 + 加值 vs AC；核心只拿到 ``CheckOutcome``。"""
        extra = dict(request.extra or {})
        ac = _as_int(request.target if request.target is not None else extra.get("ac"), 10)
        modifier = _as_int(request.modifier, 0)
        advantage = bool(extra.get("advantage") or extra.get("adv"))
        disadvantage = bool(extra.get("disadvantage") or extra.get("dis"))
        if advantage and disadvantage:
            advantage = disadvantage = False
        roller = rng or (lambda sides: random.randint(1, sides))
        dice = [int(roller(20))]
        if advantage or disadvantage:
            dice.append(int(roller(20)))
        natural = max(dice) if advantage else min(dice) if disadvantage else dice[0]
        # 攻击同样支持可选加值（祝福 +1d4）：没有 bonus_terms 时行为不变。
        bonus_dice, bonus_notes, bonus_total, bonus_ids = _roll_bonus_terms(
            extra.get("bonus_terms"),
            sheet_of(card),
            None,
            roller,
        )
        total = natural + modifier + bonus_total
        if natural == 20:
            degree = "critical_success"
            success = True
        elif natural == 1:
            degree = "critical_failure"
            success = False
        else:
            success = total >= ac
            degree = "hit" if success else "miss"
        label = str(extra.get("label") or "法术攻击")
        result_text = "暴击" if natural == 20 else ("命中" if success else "未命中")
        summary = (
            f"{label}：d20 [{natural}] {_fmt_modifier(modifier)}{_fmt_bonus_dice(bonus_dice)}"
            f" = {total}，AC {ac}，{result_text}。"
        )
        detail = {
            "natural": natural,
            "ac": ac,
            "dice": list(dice),
            "kept": natural,
            "modifier": modifier,
            "advantage": advantage,
            "disadvantage": disadvantage,
            "label": label,
        }
        if bonus_dice:
            detail["bonus_dice"] = bonus_dice
        if bonus_notes:
            detail["bonus_notes"] = bonus_notes
        usage_update = _consume_optional_usage(card, request, bonus_ids)
        if usage_update:
            detail[SHEET_UPDATES_KEY] = usage_update
        return CheckOutcome(
            ruleset_id=self.ruleset_id,
            kind="attack",
            dice=tuple(dice),
            total=total,
            target=ac,
            margin=total - ac,
            degree=degree,
            success=success,
            detail=detail,
            presentation={
                "mode": "d20",
                "label": label,
                "rolls_text": ", ".join(str(item) for item in dice),
                "summary": summary,
                "ac": ac,
                "degree": degree,
            },
        )
