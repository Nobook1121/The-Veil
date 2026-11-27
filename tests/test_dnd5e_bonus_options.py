"""刀 2 收尾：5e「掷骰前可选加值」（祝福 / 神导术）的清单、投掷与选择接口。

可选加值是**玩家显式选中才生效**的一次性加值骰，整条链分三段：

1. :func:`dnd5e_plugin.checks.bonus_options` 只**清点**（不掷骰、不改派生值）；
2. 选中后骰式进 ``CheckRequest.extra["bonus_terms"]``，``roll_outcome`` 真掷并
   写进 ``detail["bonus_dice"]``；``check_service`` 再转成骰桌的额外骰组；
3. 骰桌上的选择走 ``player_roll.apply_bonus_options``，只改结算参数、不动阻塞模型。

覆盖：

a. 没有 ``bonus_terms`` 时逐字回归（没有 terms/optional_bonuses/bonus_dice）；
b. ``bonus_terms=["+1d4"]`` 注入 rng 后 total / detail / summary 精确断言；
c. 非法加值骰式（``abc`` / 空串 / 超长 / 超过 5 条）跳过且不抛；
d. ``bonus_options`` 的 ability/skill/save/attack 四类过滤（Bless + Guidance 样本）；
e. ``flags.midi-qol.optional.*`` 分级为 full，其余子字段仍 stored；
f. ``apply_bonus_options`` 只在 pending 态生效，非 pending 拒绝。

「次数」相关（文件后半段）：已用次数写在卡面、扣减经 ``sheet_updates`` 落盘、长休
清零、短休不清。``count`` 写成时间词（``each-turn`` / ``each-round``）时是**每粒度
1 次**，并在战斗推进（``combat.on_combat_saved`` → ``dnd5e_plugin.bonus_sync``）到
对应粒度时恢复；没配 ``count`` 的加值全程不写键、不扣、不限。

随机数一律注入：``rng`` 在 d20 上回 10、在 d4 上回 3，于是期望值是算术题。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from trpg_server.agents import player_roll
from trpg_server.agents.tools import dice as dice_tools
from trpg_server.plugins import runtime
from trpg_server.plugins.registry import PluginRegistry
from trpg_server.ruleset import builtin_registry, reset_builtin_registry
from trpg_server.ruleset.contracts import CheckRequest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"
DND5E_DIR = PLUGIN_ROOT / "dnd5e"
if str(DND5E_DIR) not in sys.path:
    sys.path.insert(0, str(DND5E_DIR))

from dnd5e_plugin import effect_changes as ec  # noqa: E402

#: 力量 14 → +2；rng 在 d20 上回 10、在其它骰上回 3。
STAT_MODIFIER = 2
D20 = 10
D4 = 3


def _rng(sides: int) -> int:
    return D20 if int(sides) == 20 else D4


def _load_real_plugins() -> PluginRegistry:
    runtime.clear_plugin_runtime()
    reset_builtin_registry()
    return PluginRegistry(PLUGIN_ROOT).load()


@pytest.fixture
def plugins():
    registry = _load_real_plugins()
    yield registry
    runtime.clear_plugin_runtime()
    reset_builtin_registry()


def _plugin():
    return builtin_registry().resolve("dnd5e")


def _effect(
    name: str,
    changes: list[dict],
    *,
    transfer: bool = True,
    disabled: bool = False,
    applied: bool | None = None,
) -> dict:
    entry: dict = {
        "id": f"eff-{name}",
        "name": name,
        "transfer": transfer,
        "disabled": disabled,
        "changes": changes,
    }
    if applied is not None:
        entry["applied"] = applied
    return entry


def _change(key: str, value, mode: int = ec.MODE_ADD) -> dict:
    return {"key": key, "mode": mode, "value": value}


def _card(effects: list[dict] | None = None) -> dict:
    return _plugin().schema.pack(
        {
            "id": "dnd5e-bonus-options",
            "name": "皮普",
            "sheet": {
                "level": 5,
                "class": "牧师",
                "abilities": {"str": 14, "dex": 12, "con": 12, "int": 10, "wis": 15, "cha": 10},
                "hp": {"current": 30, "max": 30},
                "equipment": [],
                "effect_changes": list(effects or []),
            },
        }
    )


def _bless_effect() -> dict:
    """祝福：卡面效果把可选骰式写在 ``bonuses.abilities.check``（掷骰前认领）。"""
    return _effect("祝福", [_change("system.bonuses.abilities.check", "1d4")])


def _guidance_effect(*, count: int = 3) -> dict:
    """神导术：midi-qol 的 ``flags.midi-qol.optional.guidance.*``。"""
    return _effect(
        "神导术",
        [
            _change("flags.midi-qol.optional.guidance.label", "神导术", ec.MODE_OVERRIDE),
            _change("flags.midi-qol.optional.guidance.count", count, ec.MODE_OVERRIDE),
            _change("flags.midi-qol.optional.guidance.check.all", "1d4", ec.MODE_OVERRIDE),
        ],
    )


class FakeContext:
    """只够工具层用的房间上下文：一个成员 + dnd5e 规则集。"""

    def __init__(self, card: dict, room_id: str = "room-bonus", room_dir=None) -> None:
        self.room_dir = room_dir
        self.room_id = room_id
        self.config_dir = None
        self.user_id = "u-pip"
        self.tool_state = {}
        self._card = card

    def room_info(self) -> dict:
        return {
            "id": self.room_id,
            "ruleset_id": "dnd5e",
            "house_rules": {},
            "members": [
                {
                    "user_id": 1,
                    "username": "皮普",
                    "character_card": self._card,
                    "character_state": {},
                }
            ],
        }


def _roll(arguments: dict, card: dict | None = None) -> dict:
    return dice_tools.roll_room_check(arguments, FakeContext(card or _card()), rng=_rng)


def _check_request(**kwargs) -> CheckRequest:
    payload = {"kind": "check", "name": "力量检定", "target": 15}
    payload.update(kwargs)
    return CheckRequest(**payload)


# ---------------------------------------------------------------------------
# a. 没有 bonus_terms 的回归
# ---------------------------------------------------------------------------


def test_without_bonus_terms_nothing_changes(plugins) -> None:
    """没传 ``bonus_terms``：数值、detail、summary、骰桌字段都与旧行为一致。"""
    plugin = _plugin()
    card = _card([_bless_effect()])
    outcome = plugin.checks.roll_outcome(card, _check_request(), rng=_rng)
    assert outcome.total == D20 + STAT_MODIFIER
    assert "bonus_dice" not in outcome.detail
    assert "bonus_notes" not in outcome.detail
    assert outcome.presentation["summary"] == f"力量检定：d20 [{D20}] + {STAT_MODIFIER} = 12，DC 15，失败。"

    result = _roll({"player_name": "皮普", "name": "力量检定", "dc": 15})
    assert result["total"] == 12
    assert result["success"] is False
    # 骰桌只有 d20 一组：可选加值没选中时绝不凭空多出骰组。
    assert "terms" not in result
    assert "optional_bonuses" not in result
    assert "bonus_notes" not in result
    assert result["summary"] == f"力量检定：d20 [{D20}] + {STAT_MODIFIER} = 12，DC 15，失败。"


@pytest.mark.parametrize("empty", [None, []])
def test_empty_bonus_terms_is_identical_to_absent(plugins, empty) -> None:
    """``bonus_terms=None`` / ``[]`` 与完全不传逐字段一致（空值不等于「掷 0」）。"""
    baseline = _roll({"player_name": "皮普", "name": "力量检定", "dc": 15})
    with_empty = _roll({"player_name": "皮普", "name": "力量检定", "dc": 15, "bonus_terms": empty})
    # 整条结果（含 visible_message / metadata）逐字节相同，不只是数值相同。
    assert _json_of(with_empty) == _json_of(baseline)
    assert "terms" not in with_empty
    assert "bonus_notes" not in with_empty


def _json_of(payload: dict) -> str:
    """整条结果序列化：用来断言「某个键根本不存在」（含嵌套）。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


# ---------------------------------------------------------------------------
# b. bonus_terms 真掷
# ---------------------------------------------------------------------------


def test_bonus_terms_are_rolled_into_total_and_summary(plugins) -> None:
    plugin = _plugin()
    card = _card()
    outcome = plugin.checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": ["+1d4"]}), rng=_rng
    )
    # 10 + 2 + 3 = 15
    assert outcome.total == D20 + STAT_MODIFIER + D4
    assert outcome.detail["bonus_dice"] == [
        {"label": "1d4", "formula": "1d4", "sides": 4, "value": D4}
    ]
    assert outcome.presentation["summary"] == "力量检定：d20 [10] + 2 + 3（1d4） = 15，DC 15，成功。"
    # 骰子本体仍是那一枚 d20：加值骰不进 base dice（否则优势/大成功判定会被污染）。
    assert outcome.dice == (D20,)
    assert outcome.detail["natural"] == D20


def test_bonus_terms_label_flows_into_summary(plugins) -> None:
    plugin = _plugin()
    outcome = plugin.checks.roll_outcome(
        _card(),
        _check_request(extra={"bonus_terms": [{"formula": "+1d4", "label": "祝福"}]}),
        rng=_rng,
    )
    assert outcome.total == 15
    assert outcome.detail["bonus_dice"][0]["label"] == "祝福"
    assert outcome.presentation["summary"] == "力量检定：d20 [10] + 2 + 3（祝福） = 15，DC 15，成功。"


def test_bonus_terms_reach_the_dice_table(plugins) -> None:
    """工具层：加值骰在骰桌上是一组额外骰（+1d4 直接可见），摘要不重复括号。"""
    result = _roll({"player_name": "皮普", "name": "力量检定", "dc": 15, "bonus_terms": ["+1d4"]})
    assert result["total"] == 15
    assert result["success"] is True
    assert result["terms"] == [
        {"expression": "1d20", "count": 1, "sides": 20, "rolls": [D20], "total": D20},
        {"expression": "1d4", "count": 1, "sides": 4, "rolls": [D4], "total": D4, "label": "1d4"},
    ]
    assert result["optional_bonuses"] == [
        {"label": "1d4", "formula": "1d4", "sides": 4, "value": D4}
    ]
    assert result["summary"] == "力量检定：d20 [10] + 2 + 3（1d4） = 15，DC 15，成功。"


def test_use_optional_ids_resolve_to_formulas(plugins) -> None:
    """``use_optional`` 点名清单里的 id：解析不到的不猜，解析到的才进 bonus_terms。"""
    card = _card([_bless_effect(), _guidance_effect()])
    result = _roll(
        {
            "player_name": "皮普",
            "name": "力量检定",
            "dc": 15,
            "use_optional": ["midi:guidance", "midi:nope"],
        },
        card,
    )
    assert result["total"] == 15
    assert result["optional_bonuses"] == [
        {"label": "神导术", "formula": "1d4", "sides": 4, "value": D4}
    ]
    # 不认识的 id 只记一条说明，不改数值。
    assert result["bonus_notes"] == ["可选加值「midi:nope」不在本次判定的可用清单里，已忽略。"]


def test_dry_run_lists_options_without_rolling(plugins) -> None:
    """``dry_run`` 只回清单：没有 total，也没有任何骰面。"""
    card = _card([_bless_effect(), _guidance_effect()])
    result = dice_tools.execute_roll_dnd5e_check(
        {"player_name": "皮普", "name": "力量检定", "dry_run": True}, FakeContext(card)
    )
    assert result["dry_run"] is True
    assert [item["id"] for item in result["bonus_options"]] == [
        "dice:bonuses.abilities.check",
        "midi:guidance",
    ]
    assert result["summary"] == "力量检定的可选加值：祝福（+1d4）、神导术。玩家选中后才掷（use_optional 或 bonus_terms）。"
    for key in ("total", "rolls", "terms", "success", "visible_message"):
        assert key not in result


# ---------------------------------------------------------------------------
# c. 非法加值骰式：跳过、记说明、绝不抛
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "term",
    ["abc", "", "   ", "1d4+1d4", "1d", "d", "x" * 40, "1d4; DROP TABLE", True, None, 7],
)
def test_illegal_bonus_terms_are_skipped(plugins, term) -> None:
    """非法条目一条条跳过：数值回落成「没有加值」，并留下可读说明。"""
    plugin = _plugin()
    outcome = plugin.checks.roll_outcome(
        _card(), _check_request(extra={"bonus_terms": [term]}), rng=_rng
    )
    assert outcome.total == D20 + STAT_MODIFIER
    assert "bonus_dice" not in outcome.detail
    notes = outcome.detail["bonus_notes"]
    assert isinstance(notes, list) and len(notes) == 1
    assert notes[0].startswith("跳过")


def test_illegal_terms_do_not_break_valid_ones(plugins) -> None:
    result = _roll(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "bonus_terms": ["abc", "+1d4"]}
    )
    assert result["total"] == 15
    assert len(result["terms"]) == 2
    assert result["bonus_notes"] == ["跳过可选加值「abc」：不是合法的骰式（如 1d4）。"]


def test_more_than_five_terms_are_capped(plugins) -> None:
    """一次检定最多 5 条加值骰式：条数上限写死在插件里，超出部分记说明。"""
    result = _roll(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "bonus_terms": ["+1d4"] * 6}
    )
    # 10 + 2 + 5×3（第 6 条被条数上限丢掉）
    assert result["total"] == D20 + STAT_MODIFIER + 5 * D4
    assert len(result["terms"]) == 1 + 5
    assert result["bonus_notes"] == ["可选加值最多 5 条，其余已忽略。"]


def test_empty_string_terms_are_dropped_before_the_roll(plugins) -> None:
    """空串/空白在工具层就被丢掉：既不掷，也不进说明（不算「非法骰式」）。"""
    result = _roll(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "bonus_terms": ["", "  "]}
    )
    assert result["total"] == 12
    assert "terms" not in result
    assert "bonus_notes" not in result


# ---------------------------------------------------------------------------
# d. bonus_options 的四类过滤（Bless + Guidance 样本）
# ---------------------------------------------------------------------------


def _option_ids(card: dict, request: CheckRequest) -> list[str]:
    return [str(item["id"]) for item in _plugin().checks.bonus_options(card, request)]


def test_bonus_options_are_filtered_by_check_kind(plugins) -> None:
    card = _card(
        [
            _bless_effect(),
            _guidance_effect(),
            _effect("守护", [_change("flags.midi-qol.optional.warding.save.all", "1d4", ec.MODE_OVERRIDE)]),
            _effect("打击", [_change("flags.midi-qol.optional.strike.attack.all", "1d6", ec.MODE_OVERRIDE)]),
        ]
    )
    # 属性检定：卡面 bonuses.abilities.check + midi optional 的 check 字段。
    assert _option_ids(card, _check_request(kind="check", name="力量检定")) == [
        "dice:bonuses.abilities.check",
        "midi:guidance",
    ]
    # 技能检定：同一批路径 + skills.<skill>.check；神导术按 skill 归类。
    skill_ids = _option_ids(card, _check_request(kind="check", name="察觉检定"))
    assert skill_ids == ["dice:bonuses.abilities.check", "midi:guidance"]
    skills = {item["id"]: item["kind"] for item in _plugin().checks.bonus_options(card, _check_request(name="察觉检定"))}
    assert skills["midi:guidance"] == "skill"
    # 豁免：只认 bonuses.abilities.save / optional 的 save 字段。
    assert _option_ids(card, _check_request(kind="save", name="敏捷豁免")) == ["midi:warding"]
    # 攻击：只认 bonuses.<kind>.attack / optional 的 attack 字段。
    assert _option_ids(card, _check_request(kind="attack", name="攻击")) == ["midi:strike"]


def test_bonus_options_describe_each_option(plugins) -> None:
    options = _plugin().checks.bonus_options(_card([_bless_effect(), _guidance_effect()]), _check_request())
    assert options[0] == {
        "id": "dice:bonuses.abilities.check",
        "label": "祝福（+1d4）",
        "formula": "1d4",
        "source": "祝福",
        "kind": "check",
        "count": 0,
        # 没配 count 的加值没有次数概念：remaining 恒为 None（不限、不扣）。
        "remaining": None,
    }
    assert options[1] == {
        "id": "midi:guidance",
        "label": "神导术",
        "formula": "1d4",
        "source": "optional.guidance",
        "kind": "check",
        "count": 3,
        "remaining": 3,
    }


def test_bonus_options_skip_inactive_and_plain_effects(plugins) -> None:
    """没激活的效果、非骰式加值都不进清单（可选加值只能是「掷一次才知道」的骰式）。"""
    inactive = _effect("未激活的祝福", [_change("system.bonuses.abilities.check", "1d4")], transfer=False)
    disabled = _effect("关掉的祝福", [_change("system.bonuses.abilities.check", "1d4")], disabled=True)
    flat = _effect("固定加值", [_change("system.bonuses.abilities.check", 2)])
    card = _card([inactive, disabled, flat])
    assert _plugin().checks.bonus_options(card, _check_request()) == []


def test_bonus_options_are_empty_for_unknown_check_names(plugins) -> None:
    """认不出检定名时清单为空：可选加值只出现在它真能生效的判定上。"""
    card = _card([_bless_effect(), _guidance_effect()])
    assert _plugin().checks.bonus_options(card, _check_request(name="皮普")) == []


# ---------------------------------------------------------------------------
# e. flags.midi-qol.optional.* 的分级
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "flags.midi-qol.optional.bless.label",
        "flags.midi-qol.optional.bless.count",
        "flags.midi-qol.optional.bless.activation",
        "flags.midi-qol.optional.bless.check",
        "flags.midi-qol.optional.bless.check.all",
        "flags.midi-qol.optional.bless.save",
        "flags.midi-qol.optional.bless.skill",
        "flags.midi-qol.optional.bless.attack",
    ],
)
def test_optional_flag_paths_are_full_tier(plugins, path) -> None:
    assert ec.classify_path(path)[2] == ec.TIER_FULL


@pytest.mark.parametrize(
    "path",
    ["flags.midi-qol.optional.bless.damage.all", "flags.midi-qol.optional.bless.dnd5e.item"],
)
def test_unconsumed_optional_fields_stay_stored(plugins, path) -> None:
    """其余子字段仍只记录：没有消费方就别假装生效。"""
    assert ec.classify_path(path)[2] == ec.TIER_STORED


def test_optional_records_are_full_in_the_effective_sheet(plugins) -> None:
    """分级不只写在 schema 上：激活的神导术记录本身落 full。"""
    view = ec.effective_sheet(_card([_guidance_effect()])["sheet"])
    records = {record["key"]: record for record in view.records}
    check_record = records["flags.midi-qol.optional.guidance.check.all"]
    assert check_record["tier"] == ec.TIER_FULL
    assert check_record["active"] is True
    # 未被消费的字段仍如实留在 stored 里（同一条效果）。
    stored = ec.effective_sheet(
        _card([_effect("神导术", [_change("flags.midi-qol.optional.guidance.damage.all", "1d4", ec.MODE_OVERRIDE)])])[
            "sheet"
        ]
    )
    assert {record["key"] for record in stored.stored} == {"flags.midi-qol.optional.guidance.damage.all"}


# ---------------------------------------------------------------------------
# f. apply_bonus_options：只改结算参数，且只在 pending 态生效
# ---------------------------------------------------------------------------


def _plan() -> dict:
    return {
        "mode": "standard",
        "expression": "1d20",
        "count": 1,
        "sides": 20,
        "candidates": [],
        "check": None,
        "options": [{"id": "midi:guidance", "label": "神导术", "formula": "1d4"}],
    }


@pytest.fixture
def pending_request(monkeypatch):
    """造一个待投掷请求；返回 ``(room_id, request_id, 选中记录)``，结束时清理。"""
    monkeypatch.setattr(player_roll, "_BROADCASTER", lambda event, payload: None)
    selected: list[list[str]] = []
    created: list[tuple[str, str]] = []

    def make(*, with_callback: bool = True, room_id: str = "room-bonus-f") -> tuple[str, str]:
        def on_bonus_select(ids: list[str]) -> list[dict]:
            selected.append(list(ids))
            return [
                {"id": item, "label": "神导术", "formula": "1d4"}
                for item in ids
            ]

        request_id, error = player_roll.create_roll_request(
            # 请求本身不读角色卡：这一层只测「选择接口」，不需要规则集。
            FakeContext({}, room_id=room_id),
            _plan(),
            lambda: {"summary": "力量检定：d20 [10] + 2 = 12"},
            roller_user_id="u-pip",
            roller_name="皮普",
            tool_name="dnd5e.roll_check",
            on_bonus_select=on_bonus_select if with_callback else None,
        )
        assert error == "" and request_id
        created.append((room_id, request_id))
        return room_id, request_id

    yield make, selected
    for room_id, request_id in created:
        player_roll.cancel_roll(room_id, request_id)


def test_apply_bonus_options_records_the_selection(pending_request) -> None:
    make, selected = pending_request
    room_id, request_id = make()
    applied, error = player_roll.apply_bonus_options(room_id, request_id, "u-pip", ["midi:guidance"])
    assert error == ""
    assert applied == [{"id": "midi:guidance", "label": "神导术", "formula": "1d4"}]
    assert selected == [["midi:guidance"]]
    # 「不加」= 空列表，同样是一次合法选择（结算回默认状态）。
    applied, error = player_roll.apply_bonus_options(room_id, request_id, "u-pip", [])
    assert (applied, error) == ([], "")
    assert selected[-1] == []


def test_apply_bonus_options_rejects_after_the_roll(pending_request) -> None:
    make, _selected = pending_request
    room_id, request_id = make()
    result, error = player_roll.resolve_roll(room_id, request_id, "u-pip")
    assert error == "" and result["summary"] == "力量检定：d20 [10] + 2 = 12"
    # 非 pending（已投掷 / 等待确认）态：拒绝，且不再调用结算闭包。
    applied, error = player_roll.apply_bonus_options(room_id, request_id, "u-pip", ["midi:guidance"])
    assert applied is None
    assert error == "already_rolled"


def test_apply_bonus_options_rejects_unknown_request_and_other_users(pending_request) -> None:
    make, _selected = pending_request
    room_id, request_id = make()
    assert player_roll.apply_bonus_options(room_id, "roll-does-not-exist", "u-pip", []) == (None, "not_found")
    # 只有被点名的投掷者能选；管理员走 force（这里不给）。
    assert player_roll.apply_bonus_options(room_id, request_id, "u-other", ["midi:guidance"]) == (
        None,
        "forbidden",
    )


def test_apply_bonus_options_needs_a_bonus_callback(pending_request) -> None:
    make, _selected = pending_request
    room_id, request_id = make(with_callback=False)
    assert player_roll.apply_bonus_options(room_id, request_id, "u-pip", ["midi:guidance"]) == (
        None,
        "unsupported",
    )


def test_pending_payload_lists_bonus_options(pending_request) -> None:
    """清单随 pending 一起下发：前端据此渲染选项按钮（空数组 = 老流程不变）。"""
    make, _selected = pending_request
    room_id, request_id = make()
    info = player_roll.list_pending(room_id)
    assert [item["request_id"] for item in info] == [request_id]
    state = player_roll.get_pending(room_id, request_id)
    assert state["options"] == [{"id": "midi:guidance", "label": "神导术", "formula": "1d4"}]


# ---------------------------------------------------------------------------
# g. 次数：midi-qol 的 optional.<name>.count（用一次扣一次，长休清零）
# ---------------------------------------------------------------------------
#
# 已用次数记在卡面 ``sheet.optional_bonus_used = {option id: 已用次数}``：清点与
# 扣减都只读卡本身，扣减结果经 ``detail["sheet_updates"]`` 由核心写回房间快照。
# 没配 ``count`` 的加值没有次数概念（remaining 恒为 None、不扣、不限）。


def _tally(card: dict) -> dict:
    """卡面上的「可选加值已用次数」记录（没有记录就是空 dict）。"""
    return dict((card.get("sheet") or {}).get("optional_bonus_used") or {})


def _term(option_id: str, formula: str = "+1d4", label: str = "") -> dict:
    """一条带 option id 的加值骰式（``use_optional`` 解析出来的就是这个形态）。"""
    return {"id": option_id, "formula": formula, "label": label}


def _remaining(card: dict, request: CheckRequest | None = None) -> dict:
    """清单里每一项的 ``remaining``（清单顺序就是 id 顺序，空 dict = 没有可选项）。"""
    options = _plugin().checks.bonus_options(card, request or _check_request())
    return {str(item["id"]): item["remaining"] for item in options}


def _counsel_effect(*, count: int | str | None = None) -> dict:
    """只有 ``check.all`` 的可选加值；``count=None`` 表示没配次数（不限）。

    ``count`` 也可以是 midi-qol 的时间词（``each-turn`` / ``each-round``）。
    """
    changes = [
        _change("flags.midi-qol.optional.counsel.label", "建言", ec.MODE_OVERRIDE),
        _change("flags.midi-qol.optional.counsel.check.all", "1d4", ec.MODE_OVERRIDE),
    ]
    if count is not None:
        changes.append(_change("flags.midi-qol.optional.counsel.count", count, ec.MODE_OVERRIDE))
    return _effect("建言", changes)


# --- a. 没有 count：remaining 为 null、行为不变（回归） -----------------------


def test_option_without_count_reports_null_and_never_depletes(plugins) -> None:
    """没配 count 的加值：``remaining`` 恒为 null，连用三次也不会消失、不扣次数。"""
    card = _card([_counsel_effect(), _bless_effect()])
    assert _remaining(card) == {"dice:bonuses.abilities.check": None, "midi:counsel": None}
    for _ in range(3):
        outcome = _plugin().checks.roll_outcome(
            card,
            _check_request(extra={"bonus_terms": [_term("midi:counsel", label="建言")]}),
            rng=_rng,
        )
        # 加值照旧真掷、加进总值。
        assert outcome.total == D20 + STAT_MODIFIER + D4
        # 没有次数概念的加值不产生任何「卡面字段更新」，也不写卡面。
        assert "sheet_updates" not in outcome.detail
    assert _tally(card) == {}
    assert _remaining(card) == {"dice:bonuses.abilities.check": None, "midi:counsel": None}


def test_option_without_count_keeps_the_old_tool_result(plugins) -> None:
    """走完整工具链：没配 count 时不写卡、结果里也不多出次数相关字段。"""
    result = _roll(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:counsel"]},
        _card([_counsel_effect()]),
    )
    assert result["total"] == 15
    assert "sheet_updates" not in result
    assert result["optional_bonuses"] == [{"label": "建言", "formula": "1d4", "sides": 4, "value": D4}]


# --- b. count=2：连用两次用完，第三次从清单消失 -------------------------------


def test_counted_option_depletes_after_its_uses(plugins) -> None:
    card = _card([_guidance_effect(count=2)])
    assert _remaining(card) == {"midi:guidance": 2}

    first = _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance")]}), rng=_rng
    )
    assert first.total == D20 + STAT_MODIFIER + D4
    assert first.detail["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 1}}
    assert _remaining(card) == {"midi:guidance": 1}

    second = _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance")]}), rng=_rng
    )
    assert second.detail["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 2}}
    # 次数用完：清单里不再有它（玩家勾不到），已用记录留着（长休才清）。
    assert _remaining(card) == {}
    assert _tally(card) == {"midi:guidance": 2}


def test_used_up_option_is_not_offered_by_the_tool(plugins) -> None:
    """用完的加值从清单消失：``use_optional`` 点名它只得到一条说明，不掷。"""
    card = _card([_guidance_effect(count=1)])
    _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance")]}), rng=_rng
    )
    result = _roll(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:guidance"]},
        card,
    )
    assert result["total"] == D20 + STAT_MODIFIER
    assert "terms" not in result
    assert result["bonus_notes"] == ["可选加值「midi:guidance」不在本次判定的可用清单里，已忽略。"]
    # 干跑同样看不到它：清单空 = 这次没有可选加值。
    dry = dice_tools.execute_roll_dnd5e_check(
        {"player_name": "皮普", "name": "力量检定", "dry_run": True}, FakeContext(card)
    )
    assert dry["bonus_options"] == []
    assert dry["summary"] == "力量检定本次没有可选加值。"


# --- c. 同一次检定里重复勾同一个 id 只扣一次 ----------------------------------


def test_same_option_twice_in_one_roll_consumes_once(plugins) -> None:
    card = _card([_guidance_effect(count=3)])
    outcome = _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance"), _term("midi:guidance")]}), rng=_rng
    )
    # 骰式还是各掷一次（两条加值骰都在），但次数只扣 1。
    assert outcome.total == D20 + STAT_MODIFIER + 2 * D4
    assert len(outcome.detail["bonus_dice"]) == 2
    assert outcome.detail["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 1}}
    assert _tally(card) == {"midi:guidance": 1}


def test_skipped_term_does_not_consume_a_use(plugins) -> None:
    """没掷出来的条目不算「用掉」：非法骰式跳过，次数一点不动。"""
    card = _card([_guidance_effect(count=2)])
    outcome = _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance", formula="abc")]}), rng=_rng
    )
    assert outcome.total == D20 + STAT_MODIFIER
    assert "sheet_updates" not in outcome.detail
    assert outcome.detail["bonus_notes"]
    assert _tally(card) == {}
    assert _remaining(card) == {"midi:guidance": 2}


def test_attack_rolls_consume_the_same_counter(plugins) -> None:
    """攻击掷骰走同一条扣减：id 一样，次数也一起减。"""
    card = _card(
        [
            _effect(
                "打击",
                [
                    _change("flags.midi-qol.optional.strike.attack.all", "1d6", ec.MODE_OVERRIDE),
                    _change("flags.midi-qol.optional.strike.count", 2, ec.MODE_OVERRIDE),
                ],
            )
        ]
    )
    request = CheckRequest(kind="attack", name="攻击", target=15)
    assert _remaining(card, request) == {"midi:strike": 2}
    outcome = _plugin().checks.roll_outcome(
        card,
        CheckRequest(
            kind="attack",
            name="攻击",
            target=15,
            extra={"bonus_terms": [_term("midi:strike", formula="+1d6")]},
        ),
        rng=_rng,
    )
    assert outcome.kind == "attack"
    assert outcome.detail["sheet_updates"] == {"optional_bonus_used": {"midi:strike": 1}}
    assert _remaining(card, request) == {"midi:strike": 1}


# --- d. 长休清零、短休不清 ----------------------------------------------------


def _holder() -> dict:
    return {"name": "皮普", "hp": 5, "max_hp": 30, "effects": []}


def test_long_rest_clears_usage_and_short_rest_keeps_it(plugins) -> None:
    rest = _plugin().rest
    card = _card([_guidance_effect(count=2)])
    _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance")]}), rng=_rng
    )
    assert _tally(card) == {"midi:guidance": 1}

    # 短休不清：midi-qol 的 count 是「一次休整」的口径，而 5e 的休整 = 长休。
    rest.short_rest(_holder(), card, hit_dice=1, rng=lambda sides: 1, settings={})
    assert _tally(card) == {"midi:guidance": 1}
    assert _remaining(card) == {"midi:guidance": 1}

    outcome = rest.long_rest(_holder(), card, rng=lambda sides: 1, settings={})
    assert "optional_bonus_used" not in (card.get("sheet") or {})
    assert outcome["optional_bonus_reset"] == 1
    assert outcome["notes"][1] == "皮普 的长休可选加值次数已恢复（1 项）。"
    assert _remaining(card) == {"midi:guidance": 2}


def test_long_rest_without_usage_keeps_the_old_outcome(plugins) -> None:
    """卡上从来没有次数记录：长休的返回值里不多出任何键（回归）。"""
    card = _card([_bless_effect()])
    outcome = _plugin().rest.long_rest(_holder(), card, rng=lambda sides: 1, settings={})
    assert "optional_bonus_reset" not in outcome
    assert outcome["notes"] == ["皮普 长休：HP 5→30，恢复 0 颗生命骰。"]


# --- e. 扣减真的写回卡面（重新取卡仍是扣过的） --------------------------------


class RoomContext:
    """带房间目录的上下文：``room_info()`` 每次都从 ``info.json`` 重读一份快照。

    这正是真实现场的样子（``AgentRequestContext.room_info`` 每次读盘），于是
    「扣减有没有落盘」在这里可验证：不写回就必然读回满血的那个版本。
    """

    def __init__(self, room_dir: Path, room_id: str = "room-bonus-usage") -> None:
        self.room_dir = room_dir
        self.room_id = room_id
        self.config_dir = None
        self.user_id = 1
        self.tool_state = {}

    def room_info(self) -> dict:
        from trpg_server import room_rules

        return room_rules.load_room_info(self.room_dir)


def _room(tmp_path: Path, card: dict) -> RoomContext:
    from trpg_server import room_rules

    info = {
        "id": "room-bonus-usage",
        "ruleset_id": "dnd5e",
        "house_rules": {},
        "members": [
            {
                "user_id": 1,
                "username": "皮普",
                "character_card": card,
                "character_state": {},
                "is_active": True,
            }
        ],
    }
    room_rules.save_room_info(tmp_path, info)
    return RoomContext(tmp_path)


def _stored_card(tmp_path: Path) -> dict:
    """从磁盘重新读卡（模拟「下次读卡」）。"""
    from trpg_server import room_rules

    return room_rules.load_room_info(tmp_path)["members"][0]["character_card"]


def test_usage_is_written_back_to_the_room_card(plugins, tmp_path) -> None:
    card = _card([_guidance_effect(count=2)])
    context = _room(tmp_path, card)

    result = dice_tools.roll_room_check(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:guidance"]},
        context,
        rng=_rng,
    )
    assert result["total"] == D20 + STAT_MODIFIER + D4
    assert result["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 1}}

    # 重新取卡：扣减真的写回卡面，而不是只改了那次读到的临时副本。
    assert _tally(_stored_card(tmp_path)) == {"midi:guidance": 1}
    assert _remaining(_stored_card(tmp_path)) == {"midi:guidance": 1}

    # 第二次用掉最后一次：清单里没有它了，卡面记着「已用两次」。
    second = dice_tools.roll_room_check(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:guidance"]},
        context,
        rng=_rng,
    )
    assert second["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 2}}
    assert _tally(_stored_card(tmp_path)) == {"midi:guidance": 2}
    assert _remaining(_stored_card(tmp_path)) == {}

    # 第三次：清单空，点名也掷不出加值，卡面不再变化。
    third = dice_tools.roll_room_check(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:guidance"]},
        context,
        rng=_rng,
    )
    assert third["total"] == D20 + STAT_MODIFIER
    assert "sheet_updates" not in third
    assert _tally(_stored_card(tmp_path)) == {"midi:guidance": 2}


def test_long_rest_clears_the_persisted_usage(plugins, tmp_path) -> None:
    """长休后重新读卡：已用次数清零（房间快照被长休落盘刷新）。"""
    from trpg_server import room_rest, room_rules

    card = _card([_guidance_effect(count=2)])
    _room(tmp_path, card)
    _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance")]}), rng=_rng
    )
    # 插件自己落了卡面，但还没落盘：磁盘上仍是干净的。
    assert _tally(_stored_card(tmp_path)) == {}

    info = room_rules.load_room_info(tmp_path)
    info["members"][0]["character_card"] = card
    room_rules.save_room_info(tmp_path, info)
    assert _tally(_stored_card(tmp_path)) == {"midi:guidance": 1}

    row = room_rest.take_rest(tmp_path, room_rules.load_room_info(tmp_path), kind="long")["members"][0]
    # 房间层的休息结果是通用字段 + 说明；清零这件事在说明里如实交代。
    assert "皮普 的长休可选加值次数已恢复（1 项）。" in row["notes"]
    assert _tally(_stored_card(tmp_path)) == {}
    assert _remaining(_stored_card(tmp_path)) == {"midi:guidance": 2}


# ---------------------------------------------------------------------------
# 重置粒度：``count`` 写成时间词（each-turn / each-round）
#
# 接在 ``combat.on_combat_saved`` 上（核心每次战斗落盘都会调），清零点读的卡面字段
# 只有 ``optional_bonus_used`` / ``optional_bonus_reset``。战斗快照里只有**当前**
# ``round`` / ``turn``，没有「上一位置」，所以插件在房间目录记一份进度
# （``plugins/dnd5e/optional-bonus-progress.json``）来比对边界。
# ---------------------------------------------------------------------------


def _worded_effect(name: str, word: str, *, label: str = "") -> dict:
    """``count`` 写成时间词的可选加值（``each-turn`` / ``each-round``）。"""
    title = label or name
    return _effect(
        title,
        [
            _change(f"flags.midi-qol.optional.{name}.label", title, ec.MODE_OVERRIDE),
            _change(f"flags.midi-qol.optional.{name}.count", word, ec.MODE_OVERRIDE),
            _change(f"flags.midi-qol.optional.{name}.check.all", "1d4", ec.MODE_OVERRIDE),
        ],
    )


def _used(card: dict, used: dict, resets: dict | None = None) -> dict:
    """直接在卡面写下「已用次数」（+ 粒度旁注），省掉掷骰那一段。"""
    card["sheet"]["optional_bonus_used"] = dict(used)
    if resets is not None:
        card["sheet"]["optional_bonus_reset"] = dict(resets)
    return card


def _granularity(card: dict) -> dict:
    """卡面上的粒度旁注（没有记录就是空 dict）。"""
    return dict((card.get("sheet") or {}).get("optional_bonus_reset") or {})


def _combat_snapshot(round_no: int, turn: int, *, combat_id: str = "combat-1") -> dict:
    """最小可用的战斗快照：一个玩家（皮普）+ 一个怪物（Goblin）。"""
    order = ["皮普", "Goblin"]
    combatants = {
        "皮普": {"name": "皮普", "is_player": True, "side": "player", "user_id": 1},
        "Goblin": {"name": "Goblin", "is_player": False, "side": "enemy"},
    }
    return {
        "active": True,
        "id": combat_id,
        "round": round_no,
        "turn": turn,
        "order": order,
        "combatants": combatants,
        "ruleset": "dnd5e",
        "log": [],
    }


def _save(round_no: int, turn: int, context, *, combat_id: str = "combat-1") -> None:
    """走真实接线点：``on_combat_saved``（核心每次战斗落盘都会调用它）。"""
    _plugin().combat.on_combat_saved(
        _combat_snapshot(round_no, turn, combat_id=combat_id), context=context
    )


# --- a. each-turn：跨回合（非跨轮）恢复 --------------------------------------


def test_each_turn_scope_restores_when_a_turn_ends(plugins, tmp_path) -> None:
    card = _used(
        _card([_worded_effect("counsel", "each-turn", label="建言")]),
        {"midi:counsel": 1},
        {"midi:counsel": "turn"},
    )
    context = _room(tmp_path, card)

    # 这场战斗的第一次落盘：没有上一次位置可比，只记起点、不清卡。
    _save(1, 0, context)
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}

    # 换人（同在第 1 轮）：有人结束过回合 → 每回合的加值恢复。
    _save(1, 1, context)
    assert _tally(_stored_card(tmp_path)) == {}
    assert _granularity(_stored_card(tmp_path)) == {}
    # 恢复之后清单里又有了（每回合 1 次）。
    assert _remaining(_stored_card(tmp_path)) == {"midi:counsel": 1}


# --- b. each-round：只在跨轮时恢复，跨回合不恢复 ------------------------------


def test_each_round_scope_restores_only_when_the_round_changes(plugins, tmp_path) -> None:
    card = _used(
        _card(
            [
                _worded_effect("counsel", "each-turn", label="建言"),
                _worded_effect("ward", "each-round", label="护佑"),
            ]
        ),
        {"midi:counsel": 1, "midi:ward": 1},
        {"midi:counsel": "turn", "midi:ward": "round"},
    )
    context = _room(tmp_path, card)
    _save(1, 0, context)
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1, "midi:ward": 1}

    # 跨回合不跨轮：只清 turn 档，round 档原样留着。
    _save(1, 1, context)
    assert _tally(_stored_card(tmp_path)) == {"midi:ward": 1}
    assert _granularity(_stored_card(tmp_path)) == {"midi:ward": "round"}

    # 跨轮：round 档恢复，旁注跟着条目一起收走。
    _save(2, 0, context)
    assert _tally(_stored_card(tmp_path)) == {}
    assert _granularity(_stored_card(tmp_path)) == {}
    assert _remaining(_stored_card(tmp_path)) == {"midi:counsel": 1, "midi:ward": 1}


# --- c. 没声明时间词：长休才清（回归） ----------------------------------------


def test_usage_without_a_declared_granularity_survives_advance(plugins, tmp_path) -> None:
    card = _used(_card([_guidance_effect(count=2)]), {"midi:guidance": 1})
    context = _room(tmp_path, card)
    for round_no, turn in ((1, 0), (1, 1), (2, 0)):
        _save(round_no, turn, context)

    # 没有粒度旁注 = 长休口径：回合/轮推进一条都不碰。
    assert _tally(_stored_card(tmp_path)) == {"midi:guidance": 1}
    assert _granularity(_stored_card(tmp_path)) == {}
    assert _remaining(_stored_card(tmp_path)) == {"midi:guidance": 1}

    stored = _stored_card(tmp_path)
    outcome = _plugin().rest.long_rest(_holder(), stored, rng=lambda sides: 1, settings={})
    assert outcome["optional_bonus_reset"] == 1
    assert _tally(stored) == {}
    assert _remaining(stored) == {"midi:guidance": 2}


# --- d. 老数据：optional_bonus_used 是纯数字 ----------------------------------


def test_legacy_numeric_usage_reads_and_consumes(plugins) -> None:
    card = _card([_guidance_effect(count=3)])
    # 老卡：纯数字（历史数据里还有字符串形态），没有粒度旁注。
    card["sheet"]["optional_bonus_used"] = {"midi:guidance": "1"}
    assert _remaining(card) == {"midi:guidance": 2}

    outcome = _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:guidance")]}), rng=_rng
    )
    assert outcome.total == D20 + STAT_MODIFIER + D4
    assert outcome.detail["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 2}}
    assert _tally(card) == {"midi:guidance": 2}
    # 没声明粒度就不该凭空多出旁注键。
    assert _granularity(card) == {}


# --- e. 没有 count 的加值全程不受推进影响（回归） ----------------------------


def test_option_without_count_is_untouched_by_combat_advance(plugins, tmp_path) -> None:
    card = _card([_counsel_effect()])
    context = _room(tmp_path, card)
    for round_no, turn in ((1, 0), (1, 1), (2, 0)):
        _save(round_no, turn, context)

    sheet = _stored_card(tmp_path)["sheet"]
    assert "optional_bonus_used" not in sheet
    assert "optional_bonus_reset" not in sheet
    assert _remaining(_stored_card(tmp_path)) == {"midi:counsel": None}


# --- f. 时间词 = 每粒度 1 次（收紧：之前被读成 0 = 不限） --------------------


def test_time_word_count_is_one_use_per_granularity(plugins) -> None:
    card = _card([_worded_effect("counsel", "each-turn", label="建言")])
    # 收紧前：``"each-turn"`` 被 _as_int 读成 0 → remaining None（不限次数）。
    assert _remaining(card) == {"midi:counsel": 1}

    first = _plugin().checks.roll_outcome(
        card, _check_request(extra={"bonus_terms": [_term("midi:counsel", label="建言")]}), rng=_rng
    )
    assert first.total == D20 + STAT_MODIFIER + D4
    # 扣减顺手记下粒度：清零点据此知道「什么时候恢复」。
    assert first.detail["sheet_updates"] == {
        "optional_bonus_used": {"midi:counsel": 1},
        "optional_bonus_reset": {"midi:counsel": "turn"},
    }
    assert _tally(card) == {"midi:counsel": 1}
    assert _granularity(card) == {"midi:counsel": "turn"}
    # 每回合 1 次：本回合内清单里没有它了。
    assert _remaining(card) == {}

    blocked = _roll(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:counsel"]},
        card,
    )
    assert blocked["total"] == D20 + STAT_MODIFIER
    assert blocked["bonus_notes"] == ["可选加值「midi:counsel」不在本次判定的可用清单里，已忽略。"]
    assert _tally(card) == {"midi:counsel": 1}


def test_direct_terms_cannot_exceed_the_per_granularity_cap(plugins) -> None:
    """绕过工具层直接塞 terms 也扣不过上限（每粒度 1 次）。"""
    card = _card([_worded_effect("counsel", "each-turn", label="建言")])
    request = _check_request(extra={"bonus_terms": [_term("midi:counsel", label="建言")]})
    _plugin().checks.roll_outcome(card, request, rng=_rng)
    second = _plugin().checks.roll_outcome(card, request, rng=_rng)
    # 骰式照掷（与既有 count 行为一致），但已用次数停在 1，不会累加到 2。
    assert second.total == D20 + STAT_MODIFIER + D4
    assert _tally(card) == {"midi:counsel": 1}



# --- 真实战斗推进：接线确实生效，且同一回合内不重复恢复 ----------------------


def test_real_combat_advance_restores_a_per_turn_option(plugins, tmp_path, monkeypatch) -> None:
    from trpg_server.agents.tools import combat as combat_tools

    card = _card([_worded_effect("counsel", "each-turn", label="建言")])
    # 高敏让玩家先攻在前：这样第一次 next_turn 只换人、不跨轮。
    card["sheet"]["abilities"]["dex"] = 20
    context = _room(tmp_path, card)
    monkeypatch.setattr(combat_tools, "_roller", lambda sides: 10 if sides == 20 else 3)

    used = dice_tools.roll_room_check(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:counsel"]},
        context,
        rng=_rng,
    )
    assert used["total"] == D20 + STAT_MODIFIER + D4
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}

    started = combat_tools.start_combat(
        {
            "participants": [
                "皮普",
                {"name": "Goblin", "monster_id": "goblin", "is_npc": True, "side": "enemy"},
            ]
        },
        context,
    )
    assert "error" not in started, started
    state = combat_tools._load_combat(context)
    assert state["order"][state["turn"]] == "皮普"
    # 开战那次落盘只记位置：还没人结束回合，次数仍在。
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}

    combat_tools.next_turn({}, context)
    state = combat_tools._load_combat(context)
    assert state["round"] == 1
    assert state["order"][state["turn"]] == "Goblin"
    # 皮普 的回合结束 → 每回合的加值恢复（卡面写回 info.json）。
    assert _tally(_stored_card(tmp_path)) == {}
    assert _remaining(_stored_card(tmp_path)) == {"midi:counsel": 1}

    # 同一回合内再落盘（不推进）：不会把刚用掉的那一次又退回去。
    again = dice_tools.roll_room_check(
        {"player_name": "皮普", "name": "力量检定", "dc": 15, "use_optional": ["midi:counsel"]},
        context,
        rng=_rng,
    )
    assert again["total"] == D20 + STAT_MODIFIER + D4
    spent = combat_tools.spend_combat_action(
        {"actor": "皮普", "slot": "movement", "amount": 5}, context
    )
    assert "error" not in spent, spent
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}


def test_combat_saved_without_room_context_changes_nothing(plugins) -> None:
    """拿不到房间上下文（``context=None``）时钩子照旧安全退出。"""
    _plugin().combat.on_combat_saved(_combat_snapshot(1, 0), context=None)


def test_map_lock_combat_save_defers_the_reset(plugins, tmp_path) -> None:
    """地图持锁的落盘（``skip_combat_map_sync``）不写卡，下一次正常落盘补上。"""
    from types import SimpleNamespace

    card = _used(
        _card([_worded_effect("counsel", "each-turn", label="建言")]),
        {"midi:counsel": 1},
        {"midi:counsel": "turn"},
    )
    context = _room(tmp_path, card)
    _save(1, 0, context)

    locked = SimpleNamespace(room_dir=tmp_path, room_id="room-bonus-usage", skip_combat_map_sync=True)
    _plugin().combat.on_combat_saved(_combat_snapshot(1, 1), context=locked)
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}

    _save(1, 1, context)
    assert _tally(_stored_card(tmp_path)) == {}


def test_new_combat_primes_instead_of_clearing(plugins, tmp_path) -> None:
    """换一场战斗（新 combat id）只记起点：不拿上一场的位置去清这一场的卡。"""
    card = _used(
        _card([_worded_effect("counsel", "each-turn", label="建言")]),
        {"midi:counsel": 1},
        {"midi:counsel": "turn"},
    )
    context = _room(tmp_path, card)
    _save(3, 1, context, combat_id="combat-old")
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}

    _save(1, 0, context, combat_id="combat-new")
    assert _tally(_stored_card(tmp_path)) == {"midi:counsel": 1}

    _save(1, 1, context, combat_id="combat-new")
    assert _tally(_stored_card(tmp_path)) == {}
