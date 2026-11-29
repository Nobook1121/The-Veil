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

## 重置粒度（``optional.<name>`` 的 ``each-turn`` / ``each-round``）

配了次数的加值还可能是「每回合 / 每轮恢复一次」，不都是「一天用几次」。粒度记在
卡面 ``sheet.optional_bonus_reset = {option id: "turn" | "round"}``（没有记录 =
长休口径），由 :func:`reset_optional_bonus_usage` 在回合 / 轮推进时清零；真扣次数时
（:func:`_consume_optional_usage`）顺手把粒度写进这张旁注表，所以只有**真的用过**
的加值才会有记录。清零点接在 ``combat.on_combat_saved``（唯一同时拿得到推进结果
与房间上下文的钩子），细节见 ``dnd5e_plugin.bonus_sync``。

**``count`` 写成时间词时按「每粒度 1 次」**（:func:`optional_bonus_count`）：
``each-turn`` / ``turn`` / ``each-round`` 读到的是 1 而不是 0——把时间词当 0 会变成
「不限次数」，比上游松。其余时间词（``every`` = 不限、``reaction`` /
``bonusAction`` / ``ItemUses.*`` / ``@{path}``）没有可解析的次数，仍按不限（0）。

**取值从哪来（已按真实数据与上游源码核对，不许猜）**：

- midi-qol 的官方 ``FLAGS.md`` 把 ``optional.<name>.activation`` 定义为「激活条件」
  （一个求值表达式），而把 ``each-turn`` / ``each-round`` / ``turn`` / ``every`` /
  ``reaction`` / ``bonusAction`` / ``ItemUses.*`` / ``ActivityUses.*`` / ``@{path}``
  这些**时间词**列在 ``count`` / ``countAlt`` 的取值表里；
  ``utils.ts`` 的 ``getOptionalCountRemaining`` / ``expirePerTurnBonusActions``
  也只从 ``count``/``countAlt`` 读这些词。
- 本仓库两个真实导入样本（``heroes-to-yuanshan``、``sixianyuchanmian``）里
  ``optional.*`` 只有 ``guidance`` 的 ``label``/``count``/``check.all``/``skill.all``，
  **一个 ``activation`` 都没有**。
- 所以两边都认，谁先出现用谁：``activation``（本仓库/任务约定它写粒度）优先，其次
  ``count`` / ``countAlt`` 上的时间词（上游真正的位置）。

**能落到我们重置时点的只有两个**（其余按长休，理由写在
:data:`_RESET_TURN_TOKENS` 旁边）：``each-turn`` / ``turn`` → 回合推进时清；
``each-round`` → 轮推进时清。

## 跨房间：已用次数写回持久卡

次数原本只落在房间快照里，换房间 / 重新绑卡就从画廊卡重新开始 = 回满次。现在扣减
之后核心会把「该跟随持久卡」的那部分窄写到角色画廊的持久卡
（:func:`persistent_optional_updates` 给出投影，键名由 schema 的
``persistent_sheet_keys()`` 声明）：

- **只持久化长休口径**：``each-turn`` / ``each-round`` 的加值出了战斗就该归零，
  写进持久卡反而会封印到下一次长休；
- 长休清空时两处一起清（房间快照 + 持久卡），否则会出现「长休过但换个房间还是
  已用」的反向封印；
- 绑卡与卡面编辑器保存都以**磁盘持久卡**为准，客户端提交的旧值不算数。

## 房间外恢复：按真实时间

长休只能在房间里做（``room_rest.take_rest`` 需要房间目录与成员），玩家离线 /
不进房间时，长休口径的次数永远不恢复——「次数跨房间保留」之后这个缺口第一次变得
可感知。现在按**真实时间**兜底：

- 长休时把「最后一次长休的时间戳」写进卡面
  ``sheet.optional_bonus_rested_at = <epoch 秒>``（:func:`clear_optional_bonus_usage`
  无条件刷新，哪怕这次一次都没用过）；
- 绑卡时（``room_ops.cards._restore_persistent_sheet_keys``）比对：距上次长休已超过
  **本房间房规的长休时长** → 清空已用次数。阈值不写死，走
  ``rest.REST_PROFILES``（standard 8 小时 / gritty 7 天 / heroic 1 小时），
  对应规则书「休息变体会改变短休 / 长休时长」；
- 时间戳缺失（老卡 / 新卡）**不立刻清空**——第一次绑卡就把次数洗掉等于白送，
  当作「刚刚长休过」，下次长休补上。

用真实时间而不是游戏内时间：游戏时钟只活在房间里（还要房规开关），玩家离线时它
根本不走；真实时间才是「玩家离开了一晚上」唯一现成的度量。
"""

from __future__ import annotations

import random
import re
import time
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
#: 「可选加值的重置粒度」的卡面落点：``sheet.optional_bonus_reset = {option id: 粒度}``。
#:
#: 与已用次数分开存（而不是把 ``optional_bonus_used`` 的值扩成对象）的原因：老卡
#: 上那一列全是纯数字，混两种形态会让每个读取方都要先判类型；分一张表则两边各自
#: 干净——老数据完全不受影响，新数据只多一条旁注。没有记录的加值等于「长休口径」。
OPTIONAL_BONUS_RESET_KEY = "optional_bonus_reset"
#: 「最后一次长休的时间戳」的卡面落点：``sheet.optional_bonus_rested_at = <epoch 秒>``。
#:
#: 为什么需要它：长休只能在房间里做（``room_rest.take_rest`` 要房间目录 + 成员），
#: 玩家离线 / 不进房间时次数永远不恢复。用**真实时间**而不是游戏内时间——
#: 游戏时只存在于房间里（``room_clock`` 还需要房规开关），玩家离线时它根本不走；
#: 真实时间才是「玩家离开了一晚上」这件事唯一现成的度量。阈值取房规的长休时长
#: （``rest.REST_PROFILES``，standard 8 小时 / gritty 7 天 / heroic 1 小时）。
OPTIONAL_BONUS_RESTED_AT_KEY = "optional_bonus_rested_at"
#: 重置粒度：回合推进时清（``each-turn`` / ``turn``）。
RESET_TURN = "turn"
#: 重置粒度：轮推进时清（``each-round``）。
RESET_ROUND = "round"
#: 时间词 → 我们的重置时点。**只有这两个真的落到时点**：
#:
#: - ``each-turn`` / ``turn``：midi-qol 在每次换手时清掉 ``used`` 标记；我们对应
#:   「该角色回合结束」；
#: - ``each-round``：换轮时清；我们对应「轮结束」。
#:
#: 其余出现在 ``count`` / ``activation`` 上的取值**没有对应时点**，按长休处理：
#: ``each-save`` / ``each-check`` / ``each-attack``（按事件恢复，我们还没有
#: 「每次豁免/检定/攻击」这种事件重置点）、``every``（本来就是不限次数）、
#: ``reaction`` / ``bonusAction``（绑定反应/附赠动作额度，不是时间）、
#: ``ItemUses.*`` / ``ActivityUses.*`` / ``@{path}``（绑定物品/活动/字段消耗）。
#: 长休兜底只会**少恢复**不会多给，属于我们敢选的保守方向。
_RESET_TURN_TOKENS = frozenset({"each-turn", "turn"})
_RESET_ROUND_TOKENS = frozenset({"each-round"})
#: 时间词 → 我们的重置粒度。只收**两种真的落到时点**的词；``every``（不限）与
#: 绑定物品/活动/字段的取值不在表里，读到它们就当没有粒度（按长休口径）。
_RESET_TOKEN_SCOPES = {
    **{token: RESET_TURN for token in _RESET_TURN_TOKENS},
    **{token: RESET_ROUND for token in _RESET_ROUND_TOKENS},
}
#: 声明粒度时按这个顺序找：``activation`` 优先（本仓库/任务约定），其次 ``count``
#: / ``countAlt``（midi-qol 上游 FLAGS.md 与 utils.ts 里时间词真正的位置）。
_RESET_TOKEN_FIELDS = ("activation", "count", "countalt", "count_alt")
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


def _entry_field(entry: Mapping[str, Any], name: str) -> Any:
    """按字段名取 ``optional.<name>.*`` 上的值（大小写不敏感）。

    导入的包里有 ``countAlt`` 这种驼峰的写法，也有 ``count_alt`` 这种下划线的；
    差一个大小写就当成「没配次数」会把有上限的加值读成不限，所以这里按
    casefold 比对。
    """
    if name in entry:
        return entry[name]
    wanted = name.casefold()
    for key, value in entry.items():
        if _text(key).casefold() == wanted:
            return value
    return None


def optional_bonus_count(entry: Mapping[str, Any]) -> int:
    """``optional.<name>.count`` → 可用次数（0 = 不限）。

    数字原样；**时间词按「每粒度 1 次」**（``each-turn`` / ``turn`` /
    ``each-round``）——上游的这类取值就是「这个粒度内只能用一次」，读成 0 会变成
    「不限次数」，比上游松。其它时间词（``every`` = 不限、``reaction`` /
    ``bonusAction`` / ``ItemUses.*`` / ``ActivityUses.*`` / ``@{path}``）解析不出
    次数，仍按不限处理（0），与没配 ``count`` 的加值同一条路。
    """
    raw = _entry_field(entry, "count")
    if isinstance(raw, bool):
        return 0
    if _text(raw).casefold() in _RESET_TOKEN_SCOPES:
        return 1
    return max(0, _as_int(raw, 0))


def optional_bonus_scope(entry: Mapping[str, Any]) -> str:
    """``optional.<name>`` 声明的**重置粒度**：``"turn"`` / ``"round"`` / ``""``。

    ``""`` = 没有声明（按长休口径，不该被回合/轮推进清掉）。
    """
    for field in _RESET_TOKEN_FIELDS:
        scope = _RESET_TOKEN_SCOPES.get(_text(_entry_field(entry, field)).casefold())
        if scope:
            return scope
    return ""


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
    重置粒度的旁注（``optional_bonus_reset``）跟着已用次数一起清：没有次数的
    加值没有「多久恢复一次」可言，留着只会让卡面越积越多。
    """
    store = _writable_usage_store(card)
    if store is None:
        return 0
    usage = optional_bonus_usage(card)
    # 时间戳**无条件**刷新，哪怕这次没有已用次数：长休本身是「恢复点」，
    # 绑定/保存时按它判断「离开多久了」。这里提前 return 会让「一次没用过就长休」
    # 的卡永远缺时间戳，绑卡时又得靠兜底规则猜。
    store[OPTIONAL_BONUS_RESTED_AT_KEY] = int(time.time())
    if not usage:
        return 0
    store.pop(OPTIONAL_BONUS_USAGE_KEY, None)
    store.pop(OPTIONAL_BONUS_RESET_KEY, None)
    return len(usage)


def optional_bonus_reset(card: Any) -> dict[str, str]:
    """卡面上记着的「重置粒度」：``{option id: "turn" | "round"}``。

    没有记录（老卡 / 没声明粒度的加值）就是空 dict，一律按长休口径处理。
    脏值（既不 ``turn`` 也不 ``round``）同样当没有记录——宁可按长休，
    也不擅自提前恢复。
    """
    store = _usage_store(card)
    raw = store.get(OPTIONAL_BONUS_RESET_KEY) if isinstance(store, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    resets: dict[str, str] = {}
    for key, value in raw.items():
        option_id = _text(key)
        scope = _text(value).casefold()
        if option_id and scope in (RESET_TURN, RESET_ROUND):
            resets[option_id] = scope
    return resets


def reset_optional_bonus_usage(
    card: Any,
    *,
    turn_ended: bool = False,
    round_ended: bool = False,
) -> int:
    """回合 / 轮推进时按粒度清掉「已用次数」，返回清掉的条目数。

    - ``turn_ended`` 清 ``each-turn`` / ``turn`` 那批（该角色回合结束）；
    - ``round_ended`` 清 ``each-round`` 那批（轮结束）。

    只清**记了对应粒度**的加值：没配 ``count`` 的加值根本不在已用表里，老数据
    （纯数字已用次数、没有粒度旁注）一律按长休口径，这里一条都不会碰。
    卡是只读映射时什么也不做，返回 0。
    """
    if not (turn_ended or round_ended):
        return 0
    store = _writable_usage_store(card)
    if store is None:
        return 0
    usage = optional_bonus_usage(card)
    if not usage:
        return 0
    resets = optional_bonus_reset(card)
    scopes: set[str] = set()
    if turn_ended:
        scopes.add(RESET_TURN)
    if round_ended:
        scopes.add(RESET_ROUND)
    cleared = [option_id for option_id in usage if resets.get(option_id) in scopes]
    if not cleared:
        return 0
    remaining = {key: value for key, value in usage.items() if key not in cleared}
    # 粒度旁注只服务「还在表里的已用次数」：清掉的条目连旁注一起收走。
    remaining_resets = {key: value for key, value in resets.items() if key in remaining}
    if remaining:
        store[OPTIONAL_BONUS_USAGE_KEY] = remaining
    else:
        store.pop(OPTIONAL_BONUS_USAGE_KEY, None)
    if remaining_resets:
        store[OPTIONAL_BONUS_RESET_KEY] = remaining_resets
    else:
        store.pop(OPTIONAL_BONUS_RESET_KEY, None)
    return len(cleared)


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
    - 声明了粒度的加值顺手把粒度写进旁注表 ``OPTIONAL_BONUS_RESET_KEY``
      （「多久恢复一次」只在真的用过之后才有意义，也才不会给没用过的加值平白
      多写一个键）；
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
    scopes = _option_resets(card, request, consumed)
    annotations = _merge_reset_annotations(card, scopes, merged)
    store = _writable_usage_store(card)
    if store is not None:
        # 就地写回传入的卡面：同一次调用里再清点（bonus_options）立刻能看见扣减。
        store[OPTIONAL_BONUS_USAGE_KEY] = dict(merged)
        if annotations:
            store[OPTIONAL_BONUS_RESET_KEY] = dict(annotations)
    updates: dict[str, Any] = {OPTIONAL_BONUS_USAGE_KEY: dict(merged)}
    if annotations:
        updates[OPTIONAL_BONUS_RESET_KEY] = dict(annotations)
    return updates


def persistent_optional_updates(updates: Mapping[str, Any]) -> dict[str, Any]:
    """把一次卡面更新投影成「该跟随跨房间持久卡」的那部分。

    ``updates`` 就是 :func:`_consume_optional_usage` 返回的整份更新（绝对值）。
    过滤口径是**重置粒度**：只有长休口径的加值跨房间有意义——
    ``each-turn`` / ``each-round`` 是「这一回合 / 这一轮恢复」，出了这场战斗本来
    就该归零，把它们写进持久卡反而会在长休之前一直封印。

    返回 ``{卡面键: 值}``，``None`` 表示持久卡上应当**删掉**这个键（长休清空后
    持久卡不该留一个空 dict）。没有长休口径的记录时返回 ``{键: None}``，让持久卡
    跟着房间快照一起干净——这次扣减只碰了回合/轮口径的加值时由调用方决定要不要
    调用本函数（``_consume_optional_usage`` 返回空 dict 时整条链就不存在）。
    """
    usage = updates.get(OPTIONAL_BONUS_USAGE_KEY)
    if not isinstance(usage, Mapping):
        return {}
    resets = updates.get(OPTIONAL_BONUS_RESET_KEY)
    resets = resets if isinstance(resets, Mapping) else {}
    turnish = (RESET_TURN, RESET_ROUND)
    kept = {
        str(option_id): used
        for option_id, used in usage.items()
        if resets.get(str(option_id)) not in turnish
    }
    persistent: dict[str, Any] = {OPTIONAL_BONUS_USAGE_KEY: dict(kept) if kept else None}
    kept_resets = {option_id: resets[option_id] for option_id in kept if option_id in resets}
    if kept_resets:
        persistent[OPTIONAL_BONUS_RESET_KEY] = kept_resets
    elif not kept:
        persistent[OPTIONAL_BONUS_RESET_KEY] = None
    return persistent


def optional_bonus_rested_at(card: Any) -> int | None:
    """卡面上「最后一次长休」的时间戳（epoch 秒）；没有记录 / 形态不对 → ``None``。

    ``None`` 的语义是「不知道多久没休过了」，由调用方决定怎么兜底（绑卡时当作
    刚刚休过，见 :func:`refresh_optional_bonus_after_long_rest_away`）。
    """
    sheet = sheet_of(card) if card is not None else {}
    raw = sheet.get(OPTIONAL_BONUS_RESTED_AT_KEY) if isinstance(sheet, Mapping) else None
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def refresh_optional_bonus_after_long_rest_away(
    card: Any,
    long_rest_seconds: int,
    *,
    now: int | None = None,
) -> dict[str, Any] | None:
    """按真实时间判断「离开期间是否有过一次长休」，返回要落盘的更新（原地不改卡）。

    ``long_rest_seconds`` 由调用方按房规给出（``rest.REST_PROFILES`` 的
    ``long_rest_minutes`` × 60），所以三档休息变体各用各的时长，不是写死 8 小时。

    返回 ``{卡面键: 值}``（``None`` = 删键），三种情况：

    - **时间戳缺失** → 刷新成「现在」，**不清次数**。第一次绑卡就把已用次数洗掉
      等于白送；当作刚刚休过，下次长休补上真实时间。
    - **已超过阈值** → 清空已用次数与粒度旁注，并把时间戳推到「现在」（否则每次
      绑卡都会重复判成「该恢复了」，而且时间戳停在很久以前会一直触发）。
    - **还没到** → ``None``（什么都不用写）。

    只碰长休口径的记录：粒度旁注里是 ``turn`` / ``round`` 的条目没有持久意义
    （出了战斗本来就归零），这里顺带清掉是安全的，但它们的次数本来也不该出现在
    持久卡上（见 :func:`persistent_optional_updates`）。
    """
    stamp = int(now if now is not None else time.time())
    previous = optional_bonus_rested_at(card)
    if previous is None:
        return {OPTIONAL_BONUS_RESTED_AT_KEY: stamp}
    if stamp - previous < max(0, int(long_rest_seconds)):
        return None
    updates: dict[str, Any] = {OPTIONAL_BONUS_RESTED_AT_KEY: stamp}
    if optional_bonus_usage(card):
        updates[OPTIONAL_BONUS_USAGE_KEY] = None
        updates[OPTIONAL_BONUS_RESET_KEY] = None
    return updates


def _merge_reset_annotations(
    card: Mapping[str, Any],
    scopes: Mapping[str, str],
    merged: Mapping[str, int],
) -> dict[str, str]:
    """扣减后要落盘的粒度旁注：老记录里还有效的 + 这次用掉的那些。

    只留**还在已用表里**的 id：条目被长休/推进清掉后，旁注跟着失效。没有声明
    粒度的加值不进这张表（老路径不会因为这个特性多出任何键）。
    """
    annotations = {key: scope for key, scope in optional_bonus_reset(card).items() if key in merged}
    for option_id, scope in scopes.items():
        if scope and option_id in merged:
            annotations[option_id] = scope
    return annotations


def _option_resets(
    card: Mapping[str, Any],
    request: CheckRequest,
    limit: Mapping[str, int] | None = None,
) -> dict[str, str]:
    """本次判定里声明了重置粒度的可选加值 → ``{id: "turn" | "round"}``。

    与 :func:`_optional_limits` 同一批来源（:func:`_collect_options`），所以清单里
    勾得到的加值一定有对应的粒度记录。``limit`` 给了就只留这批 id。
    """
    resets: dict[str, str] = {}
    for item in _collect_options(card, request):
        option_id = str(item.get("id"))
        if limit is not None and option_id not in limit:
            continue
        scope = _text(item.get("reset"))
        if scope:
            resets[option_id] = scope
    return resets


def bonus_options(card: Mapping[str, Any], request: CheckRequest) -> list[dict[str, Any]]:
    """本次检定/攻击可用的「可选骰式加值」（神导术 / 祝福这类）。

    每项 ``{id, label, formula, source, kind, count, remaining}``：

    - ``id``：稳定标识，工具层用它在 ``use_optional`` 里点名（→ formula）；
    - ``formula``：骰式原文（如 ``1d4``），选中后由 :meth:`roll_outcome`
      通过 ``extra["bonus_terms"]`` 真掷；
    - ``count``：可用次数上限（midi-qol 的 ``count``，没有就是 0 = 不限；
      写成时间词（``each-turn`` / ``each-round``）时按「每粒度 1 次」读成 1）；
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
        # ``reset`` 是内部粒度标记，不在公开清单里露出来（骰桌/前端不认识它）。
        entry = {key: value for key, value in item.items() if key != "reset"}
        entry["remaining"] = remaining
        options.append(entry)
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
                "count": optional_bonus_count(entry),
                # 重置粒度（"turn" / "round" / ""）：只给扣减与清零点看，不进
                # 公开清单（``bonus_options`` 会把它摘掉）。
                "reset": optional_bonus_scope(entry),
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

    def persistent_sheet_updates(self, updates: Mapping[str, Any]) -> dict[str, Any]:
        """一次卡面更新里「该跟随跨房间持久卡」的部分（能力入口）。

        核心在掷骰扣减落盘之后按它窄写角色画廊里的持久卡：只带走长休口径的
        加值，``each-turn`` / ``each-round`` 的留在房间里。见
        :func:`persistent_optional_updates`。
        """
        return persistent_optional_updates(updates)

    def away_long_rest_updates(
        self,
        card: Any,
        long_rest_seconds: int,
        *,
        now: int | None = None,
    ) -> dict[str, Any] | None:
        """绑卡时按「离开期间的长休」给出的卡面更新（能力入口）。

        长休只能在房间里做，玩家离线时次数永远不恢复；核心在绑卡时调用本方法，
        由插件决定阈值口径与清哪些键。见
        :func:`refresh_optional_bonus_after_long_rest_away`。
        """
        return refresh_optional_bonus_after_long_rest_away(
            card, long_rest_seconds, now=now
        )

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
