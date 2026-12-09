"""D&D 5e 专属 AI 工具声明与提示词片段。

既有检定工具的实现仍在核心工具表里，本模块只声明「哪些专属工具属于 5e」以及
KP 必须知道的规则口径；插件自有工具（遭遇开战、公式求值）分别由
``encounter.py`` 与本模块的 ``create_tools()`` 提供给插件注册表。核心只负责把
这些片段拼进提示词，不解释任何 5e 语义。
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Mapping

from trpg_server.agents.tools.base import AgentTool

logger = logging.getLogger(__name__)

# 5e 的检定工具复用核心实现，但以独立工具名下发，避免 KP 被 COC7 的百分制口径误导。
DND5E_TOOL_NAMES: tuple[str, ...] = ("dnd5e.roll_check", "dnd5e.start_encounter")

# KP 工具裁剪：百分制/克苏鲁专用工具与 5e 下不应出现的直接改卡入口不下发；
# combat.heal / combat.join 属于通用战斗工具，但对 5e 房间有实际用途，显式补回。
# 注：核心的技能调整工具 id 是 ``character.set_skill``。
DND5E_KP_TOOL_DENY: tuple[str, ...] = (
    "combat.shoot",
    "combat.treat",
    "character.set_attribute",
    "character.set_skill",
    "character.add_item",
    "room.request_interlude",
)
DND5E_KP_TOOL_ALLOW: tuple[str, ...] = ("combat.heal", "combat.join")

# KP 主持口径：由核心拼在通用 KP 提示词之后。
DND5E_KP_PROMPT = """
## 规则集主持口径：D&D 5e（SRD 5.1）

本房间使用 D&D 5e 规则。以下口径优先于通用提示词中与 5e 冲突的部分；
如果看到 COC7、克苏鲁、百分制、理智值（SAN）等字样，一律忽略，不要套用到本房间。

- 属性为力量、敏捷、体质、智力、感知、魅力；检定分为属性检定、豁免检定与技能检定。
- 检定公式：d20 + 属性调整值 + 熟练加值（如适用），与 KP 给出的 DC 比较。
  常见 DC：5 很容易、10 简单、15 中等、20 困难、25 很难、30 几乎不可能。
- 有优势时掷两个 d20 取高，有劣势时取低；优势与劣势同时存在时互相抵消。
- 自然 20 为大成功，自然 1 为大失败；不要使用 d100、成功等级、奖励骰/惩罚骰等 COC7 概念。
- 不要使用 COC7 的属性/技能名，也不要把 CoC7 的理智检定套到 5e 角色上。

### 检定工具

- 需要为房间成员做属性检定、豁免或技能检定时，调用 `dnd5e.roll_check`：
  - `player_name` 填玩家 username 或角色卡姓名；`name` 填检定名，例如“力量检定”、
    “敏捷豁免”、“察觉检定”。
  - `dc` 填本次检定的 DC；`modifier` 用于临时环境加值/减值；`advantage` / `disadvantage`
    按情境传入。
  - 工具会读取角色卡上的属性、豁免熟练与技能熟练，不要自行猜测调整值。
  - 如果 `dnd5e.roll_check` 不可用，可退回 `check.roll_room_check` 并传 `dc`，
    但不要传 COC7 的 difficulty/奖励骰。
- 需要非成员或临时目标的 d20 检定时，可用 `dice.roll` 掷 1d20 后自行加调整值；
  但角色卡相关的检定必须优先走 `dnd5e.roll_check`。
- 不得编造骰点、检定结果、伤害或豁免结果；没有工具结果时不要声称已经完成投骰。

### 地图、位置与遭遇

- 不要根据地图图片自行判断位置、距离或能否通行；地图房间里的位置一律以工具返回为准。
- 读取位置用 `veil-map.get_position`，探测周围环境与出口用 `veil-map.inspect_area`；
  确认某条路线是否可走先用 `veil-map.preview_move`，被拒绝时换路线，不要假设已移动。
- 移动棋子用 `veil-map.move_token`（`cell_x/cell_y` 或 `direction` + `steps`）。
  地图房间内不要用 `narrative.move_to_location` 改变位置。
- 移动成功后若返回 `poi_events`，需要内容时再调用 `narrative.get_poi`；
  进入新地图用 `narrative.travel_to`，它会同时切换叙事位置与地图场景。
- 兴趣点配置了遭遇且 KP/剧本决定开战时，调用 `dnd5e.start_encounter`；
  遭遇默认不自动开战，未调用工具就不得描述战斗已经发生。

### 战斗、法术与效果（类 FVTT 自动化闭环）

- 战斗标准闭环：`combat.start` / `dnd5e.start_encounter` 开战 → `dnd5e.combat_options` 查看当前行动者可用武器、法术、战术动作、职业特性与距离 → 执行行动 → 处理待决反应/豁免窗口 → 电影化描写 → `combat.next` 推进回合 → `combat.end` 结束战斗。
- 武器攻击用 `combat.attack`（支持 `slot`、`advantage`/`disadvantage`、`two_handed`、`offhand`、`flanking`、`cover`、`sneak_attack`、`reckless`、`smite_slot`、`bonus_dice_formula`、`extra_damage_dice`、`range_distance_ft`、`ranged_in_melee`）。命中后若返回 `status="awaiting_reaction"`（护盾术 / 直觉闪避 / 吸收元素 / 招架），**必须先暂停伤害描写**，向对应角色说明攻击总值 vs AC 与可用反应，或用 `reaction.resolve` 结算后再继续描写。
- 战术动作与职业特性用 `dnd5e.tactical_action`：支持标准 5e 动作（`dodge` 回避、`dash` 疾走、`disengage` 撤离、`help` 协助、`hide` 躲藏、`grapple` 擒抱、`escape_grapple` 挣脱、`shove` 推倒/推开、`ready` 预备、`stand_up` 起身、`stabilize` 稳定伤势、`use_item` 饮用药水/用物品）以及职业特性（`second_wind` 回气、`action_surge` 动作如潮、`rage` 狂暴、`reckless_attack` 鲁莽攻击、`lay_on_hands` 圣疗、`bardic_inspiration` 诗人激励、`flurry_of_blows`/`patient_defense`/`step_of_the_wind`、`channel_divinity`）。
- 法术使用 `spell.list` / `spell.cast`（支持 `slot_level` 升环与 `advantage`/`disadvantage`）/ `spell.concentration`；施法中的反制法术（支持 ≥3 环升环）与豁免待决窗口由 `workflow.*` / `reaction.*` 推进。
- 区域效果使用 `area.*`，状态与持续时间使用 `effect.*` 与 `scene.advance`。
- **战桌已结算铁律**：当玩家消息带有 `[战桌已结算]` 或【5e 战况简报】已列出某次动作结果时，该次投骰、伤害、法术位与 HP 变更**已由服务端权威落盘**——**严禁**对同一次行动再次调用 `combat.attack`、`spell.cast` 或 `dnd5e.tactical_action` 重复掷骰！你只需基于真实数值与体感标签做富有画面感的描写；若玩家刚结束回合且当前行动者变为 NPC/怪物，请立即替 NPC/怪物执行它的战术回合（善用怪物特性如群聚战术 Pack Tactics、灵巧逃脱 Nimble Escape、多重攻击 Multiattack、推撞/协助/掩体，而非机械平砍），再调用 `combat.next` 交给下一位玩家。
- **战斗代入感与选择性指引**：
  - 描写必须紧扣工具结果与体感：未命中写护甲偏转、格挡或险险闪避；护盾术弹开写半透明奥术力场炸裂；首次进入半血以下（`became_bloodied`）写出血污、喘息或招式凌乱；暴击与击倒写出感官冲击与战场声响；**不要把敌方精确剩余 HP 直接念给玩家**，改用定性体态（完好/轻伤/血染重创/摇摇欲坠）。
  - 轮到玩家行动且房间允许行动建议时，结合地形、敌人姿态与剩余行动经济（如附赠动作未用、可推倒/回避/协助/饮药/偷袭/升环），用 `room.suggest_actions` 给出 3-4 条**不同战术维度**的选项（攻击之外包含防御/位移/控制/职业特性/环境互动）。
- 规则依据优先调用 `knowledge.search_ruleset` 与 `content.search`；不要凭记忆编造 5e 规则原文。
- 角色卡、房间状态、剧本数据和工具返回结果优先于你的记忆；记忆与房间数据冲突时以房间数据为准。
""".strip()

# 提示词片段：每条独立成句，由核心按顺序拼进「规则集判定口径」段落。
PROMPT_FRAGMENTS = (
    "战斗外施放带持续时间的法术（含仪式与专注）后，效果只在时间推进时到期；"
    "需要让效果过期时调用 scene.advance 推进分钟数，不要假定它会自动消失。",
    "仪式施法只在战斗外可用，不消耗法术位，但额外耗时 10 分钟；"
    "施法后需要对齐游戏时间时，用 scene.advance 或房间时钟推进。",
    "战斗外专注因受伤需要检定时，调用 spell.concentration 并传入 damage，"
    "由规则集计算 DC；主动解除专注用 action=break。",
    "战斗外的法术位、HP 与专注都记录在角色状态里；施法前可用 spell.list 查看剩余法术位。",
)


class Dnd5eTools:
    ruleset_id = "dnd5e"

    def tool_names(self) -> tuple[str, ...]:
        return DND5E_TOOL_NAMES

    def kp_tool_policy(self) -> dict[str, tuple[str, ...]]:
        """KP 工具 allow/deny；核心只执行声明，不写 5e 分支。"""
        return {"deny": DND5E_KP_TOOL_DENY, "allow": DND5E_KP_TOOL_ALLOW}

    def prompt_fragments(self) -> list[str]:
        return list(PROMPT_FRAGMENTS)

    def role_prompt(self, role_id: str) -> str:
        return DND5E_KP_PROMPT if str(role_id or "").strip().lower() == "kp" else ""

    def workflow_tool_names(self) -> tuple[str, ...]:
        """5e 的自动化工具入口；CoC7 不声明，因此不会下发。"""
        from trpg_server.agents.tools.areas import AREA_TOOL_NAMES
        from trpg_server.agents.tools.concentration import CONCENTRATION_TOOL_NAMES
        from trpg_server.agents.tools.reactions import REACTION_TOOL_NAMES
        from trpg_server.agents.tools.workflow import WORKFLOW_TOOL_NAMES

        return (
            *WORKFLOW_TOOL_NAMES,
            *AREA_TOOL_NAMES,
            *CONCENTRATION_TOOL_NAMES,
            *REACTION_TOOL_NAMES,
        )

    def site_agent_profile(self) -> dict:
        """网站 Agent 的 5e 能力与提示词由本插件提供，核心只按规则集分派。"""
        from dnd5e_plugin.site_agent import site_agent_profile

        return site_agent_profile()


# ---------------------------------------------------------------- 公式求值工具

#: 允许从工具参数直接注入的上下文键（其余的过滤掉，避免把任意 JSON 灌进求值器）。
FORMULA_CONTEXT_KEYS: tuple[str, ...] = ("level", "abilities", "attributes", "bonuses", "prof")

FORMULA_EVAL_DESCRIPTION = (
    "安全求值 D&D 5e 公式字符串（FVTT 公式字段、骰式与 @ 引用），只做算术与投骰，不能执行任意代码。"
    "适用场景："
    "① 导入的 FVTT 数据里出现 max(30, 30 + @bonuses.speed)、1d6 + @abilities.str.mod 这类公式字段，"
    "需要算出当前角色上的实际数值；"
    "② 玩家问「这个加值/伤害/AC 是怎么算出来的」，需要逐项代入角色卡数据并给出投骰明细；"
    "③ 需要临时结算一条骰式（2d6+3、1d8 + @abilities.dex.mod）而不想建战斗。"
    "用法：formula 填公式原文；character_id 填房间内绑定的角色卡 id，"
    "工具会从该卡 sheet 取 level/prof/abilities/attributes 等 roll data；"
    "也可以直接给 context（键限 level/abilities/attributes/bonuses/prof）覆盖个别数值。"
    "支持：数字/字符串/布尔、+ - * / // %、比较、and or not、括号、一元负号、"
    "骰式 NdM（如 1d6、2d6、d20）、@path.to.value 引用、"
    "函数 max/min/floor/ceil/round/abs/clamp/sign/if(cond,a,b)。"
    "不支持属性访问代码、下标、lambda、推导式、f-string、__import__/open 等任何 Python 能力；"
    "越界或未知引用会返回可读错误。骰点由工具真实投出，不要自己编造点数。"
)

FORMULA_EVAL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "formula": {
            "type": "string",
            "description": (
                "公式原文，例如 \"1d6 + @abilities.str.mod\"、\"max(30, 30 + 10)\"、"
                "\"2 * @level\"、\"clamp(@abilities.dex.mod, 0, 5)\"。"
            ),
        },
        "character_id": {
            "type": "string",
            "description": (
                "可选。房间成员绑定的角色卡 id；给了就从该卡 sheet 生成 roll data"
                "（level/prof/abilities/attributes），不必手工传数值。"
            ),
        },
        "context": {
            "type": "object",
            "description": (
                "可选。直接给定 roll data，只接受 level/abilities/attributes/bonuses/prof 五个键；"
                "与 character_id 同时给时，标量键覆盖角色卡算出的值。"
            ),
            "properties": {
                "level": {"type": "integer", "description": "角色等级。"},
                "prof": {"type": "integer", "description": "熟练加值。"},
                "abilities": {
                    "type": "object",
                    "description": "属性分值，如 {\"str\": 16, \"dex\": 14}；@abilities.dex.mod 会自动按 (值-10)//2 补。",
                },
                "attributes": {
                    "type": "object",
                    "description": "派生数值，如 {\"prof\": 2, \"hp\": {\"value\": 20, \"max\": 24}}。",
                },
                "bonuses": {
                    "type": "object",
                    "description": "效果/物品加值，如 {\"speed\": 10, \"abilities\": {\"save\": 1}}。",
                },
            },
        },
    },
    "required": ["formula"],
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _character_card(context: Any, character_id: str) -> dict[str, Any] | None:
    """按 id 在房间成员绑定的角色卡里找卡；找不到返回 None（不读盘外数据）。"""
    if not character_id:
        return None
    room_info = getattr(context, "room_info", None)
    info = room_info() if callable(room_info) else room_info
    members = (info or {}).get("members") if isinstance(info, Mapping) else None
    for member in members if isinstance(members, list) else []:
        if not isinstance(member, Mapping):
            continue
        card = member.get("character_card")
        if not isinstance(card, Mapping):
            continue
        known = {
            _text(card.get("id")),
            _text(member.get("character_id")),
            _text(member.get("characterCardId")),
        }
        if character_id in known:
            return dict(card)
    return None


def _explicit_context(arguments: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """取参数里的 context，只保留白名单键；第二项表示是否给了非法类型。"""
    raw = arguments.get("context")
    if raw is None:
        return {}, True
    if not isinstance(raw, Mapping):
        return {}, False
    return {key: raw[key] for key in FORMULA_CONTEXT_KEYS if key in raw}, True


def _evaluate_formula(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """``dnd5e.formula_eval`` 的处理函数：装配 roll data 后交给 ``formula.evaluate``。"""
    from dnd5e_plugin import formula as formula_module

    formula_text = arguments.get("formula")
    if not isinstance(formula_text, str) or not formula_text.strip():
        return {
            "ok": False,
            "code": "dnd5e.formula_required",
            "error": "请提供要计算的公式（formula），例如 1d6 + @abilities.str.mod。",
        }
    explicit, context_ok = _explicit_context(arguments)
    if not context_ok:
        return {
            "ok": False,
            "code": "dnd5e.context_invalid",
            "error": "context 必须是对象，只接受 level/abilities/attributes/bonuses/prof 五个键。",
        }

    roll_data: dict[str, Any] = {}
    source = "context" if explicit else "none"
    character_id = _text(arguments.get("character_id"))
    if character_id:
        card = _character_card(context, character_id)
        if card is None:
            return {
                "ok": False,
                "code": "dnd5e.character_not_found",
                "error": (
                    f"房间成员里找不到角色卡「{character_id}」；"
                    "请确认 id 属于本房间绑定的卡，或改用 context 直接给数值。"
                ),
            }
        from dnd5e_plugin.rules import sheet_of

        roll_data.update(formula_module.roll_data_from_sheet(sheet_of(card)))
        source = "character"
    if explicit:
        roll_data.update(explicit)
        source = "character+context" if source == "character" else "context"

    result = formula_module.evaluate(formula_text, roll_data)
    if result.get("ok"):
        result["context_source"] = source
        if character_id:
            result["character_id"] = character_id
    return result


FORMULA_EVAL_TOOL = AgentTool(
    name="dnd5e.formula_eval",
    description=FORMULA_EVAL_DESCRIPTION,
    parameters=FORMULA_EVAL_PARAMETERS,
    handler=_evaluate_formula,
    # 与既有插件工具同一口径：只在 dnd5e 房间下发（KP 与 AI 玩家共用规则集门闸）。
    rulesets=("dnd5e",),
)


def _run_tactical_action_tool(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """``dnd5e.tactical_action``：执行标准 5e 战术动作或职业战斗特性。"""
    from dnd5e_plugin.combat_actions import (
        execute_class_feature,
        execute_tactical_action,
        record_pending_narration,
    )
    from trpg_server.agents.tools import combat_api
    from trpg_server.room_clock import room_lock

    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return {"error": "缺少房间上下文"}

    saved_combat: dict[str, Any] | None = None

    def _run() -> dict[str, Any]:
        nonlocal saved_combat
        combat = combat_api.load_combat(context)
        if not combat:
            return {"error": "当前没有进行中的战斗，请先开战。"}
        order = combat.get("order") or []
        turn = int(combat.get("turn") or 0)
        default_actor = order[turn] if 0 <= turn < len(order) else ""
        actor_name = _text(arguments.get("actor") or default_actor)
        actor = combat_api.resolve_combatant(combat, actor_name)
        if actor is None:
            return {"error": f"战斗中找不到行动者“{actor_name}”。"}
        target_name = _text(arguments.get("target"))
        target = combat_api.resolve_combatant(combat, target_name) if target_name else None
        if target_name and target is None:
            return {"error": f"战斗中找不到目标“{target_name}”。"}
        actor_card = combat_api.player_card(actor, context)
        target_card = combat_api.player_card(target, context) if target else None
        settings = combat_api.combat_settings(context)
        ruleset = combat_api.combat_ruleset(combat, settings)
        feature_id = _text(arguments.get("feature"))
        action_id = _text(arguments.get("action"))
        if feature_id:
            res = execute_class_feature(
                combat,
                actor,
                feature_id,
                target=target,
                mode=_text(arguments.get("mode")),
                amount=arguments.get("amount"),
                actor_card=actor_card,
                rng=combat_api.roll_die,
            )
        elif action_id:
            res = execute_tactical_action(
                combat,
                actor,
                action_id,
                target=target,
                mode=_text(arguments.get("mode")),
                trigger=_text(arguments.get("trigger")),
                readied_action=_text(arguments.get("readied_action")),
                item=_text(arguments.get("item")),
                slot=_text(arguments.get("slot")),
                actor_card=actor_card,
                target_card=target_card,
                effects_engine=getattr(ruleset, "effects", None),
                rng=combat_api.roll_die,
            )
        else:
            return {"error": "请提供 action（战术动作）或 feature（职业特性）。"}
        if res.get("error"):
            return res
        summary = str(res.get("summary") or "")
        if summary:
            combat_api.append_log(combat, summary, context)
        if actor.get("is_player"):
            combat_api.persist_player_state(context, actor)
            if isinstance(res.get("consumed_item"), Mapping) and isinstance(actor_card, Mapping):
                _persist_consumed_equipment(context.room_dir, actor, actor_card)
        if target is not None and target is not actor and target.get("is_player"):
            combat_api.persist_player_state(context, target)
        record_pending_narration(
            combat,
            {
                "kind": "feature" if feature_id else "tactical",
                "action": feature_id or action_id,
                "actor": str(actor.get("name") or ""),
                "target": str(target.get("name") or "") if target else "",
                "summary": summary,
                "healing": (res.get("healing") or {}).get("amount", 0) if isinstance(res.get("healing"), Mapping) else 0,
                "cues": res.get("cues") or {},
            },
        )
        combat_api.save_combat(context, combat, defer_post_hooks=True)
        saved_combat = combat
        return {**combat_api.combat_summary_state(combat), **res}

    with room_lock(room_dir):
        out = _run()
    if saved_combat is not None and not out.get("error"):
        combat_api.broadcast_and_run_combat_hooks(context, saved_combat)
    return out


def _combat_options_tool(arguments: dict[str, Any], context: Any) -> dict[str, Any]:
    """``dnd5e.combat_options``：读取指定角色/当前行动者的 FVTT 行动面板数据。"""
    from dnd5e_plugin.combat_actions import build_combat_options
    from trpg_server.agents.tools import combat_api
    from trpg_server.workflows import access as flow_access
    from trpg_server.workflows.engine import WorkflowEngine
    from trpg_server.workflows.model import FLOW_WAITING

    room_dir = getattr(context, "room_dir", None)
    if not room_dir:
        return {"error": "缺少房间上下文"}
    combat = combat_api.load_combat(context)
    if not combat:
        return {"active": False, "summary": "当前没有进行中的战斗。"}
    order = combat.get("order") or []
    turn = int(combat.get("turn") or 0)
    default_actor = order[turn] if 0 <= turn < len(order) else ""
    actor_name = _text(arguments.get("actor") or default_actor)
    actor = combat_api.resolve_combatant(combat, actor_name)
    settings = combat_api.combat_settings(context)
    ruleset = combat_api.combat_ruleset(combat, settings)
    is_dm = str(getattr(context, "agent_id", "") or "").strip().lower() == "kp"
    viewer_uid = str(getattr(context, "user_id", "") or "")
    positions = _map_token_positions(room_dir, viewer_user_id=viewer_uid, manager=is_dm)
    waiting = WorkflowEngine(room_dir).list(status=FLOW_WAITING, limit=10)
    info = flow_access.load_room_info(room_dir) if not is_dm else None
    visible_workflows: list[dict[str, Any]] = []
    for f in waiting:
        if not is_dm and not flow_access.flow_visible_to(f, user_id=viewer_uid, manager=False, info=info):
            continue
        meta = dict(f.get("metadata") or {})
        if not is_dm:
            owns_reaction = any(
                isinstance(s, Mapping)
                and str(s.get("id") or "").startswith(flow_access.REACTION_PREFIX)
                and flow_access.step_belongs_to(f, s, user_id=viewer_uid, info=info)
                for s in (f.get("steps") or [])
            )
            if not owns_reaction:
                meta.pop("reaction", None)
                meta.pop("reaction_options", None)
                meta.pop("target_ac", None)
        visible_workflows.append(
            {
                "id": f.get("id"),
                "kind": f.get("kind"),
                "initiator": f.get("initiator"),
                "metadata": meta,
                "steps": [
                    {"id": s.get("id"), "label": s.get("label"), "status": s.get("status")}
                    for s in (f.get("steps") or [])
                    if isinstance(s, Mapping) and s.get("status") == "waiting"
                ],
            }
        )
    return build_combat_options(
        combat,
        actor,
        actor_card=combat_api.player_card(actor, context) if actor else None,
        is_manager=is_dm,
        viewer_user_id=viewer_uid,
        ruleset=ruleset,
        settings=settings,
        token_positions=positions,
        pending_workflows=visible_workflows,
    )


def _persist_consumed_equipment(
    room_dir: Any,
    combatant: Mapping[str, Any],
    actor_card: Mapping[str, Any],
) -> None:
    """把消耗品数量扣减写回房间成员角色卡，避免重新加载后物品复原。"""
    if not room_dir or not isinstance(actor_card, Mapping):
        return
    src_sheet = actor_card.get("sheet") if isinstance(actor_card.get("sheet"), Mapping) else None
    if src_sheet is None or "equipment" not in src_sheet:
        return
    from trpg_server.room_rules import load_room_info, save_room_info

    info = load_room_info(room_dir)
    members = info.get("members") if isinstance(info.get("members"), list) else []
    target_uid = str(combatant.get("user_id") or "")
    target_name = _text(combatant.get("name")).casefold()
    updated = False
    for member in members:
        if not isinstance(member, dict):
            continue
        m_uid = str(member.get("user_id") or "")
        m_card = member.get("character_card")
        m_name = _text((m_card or {}).get("name") if isinstance(m_card, Mapping) else "").casefold()
        if target_uid and m_uid != target_uid:
            continue
        if not target_uid and m_name != target_name:
            continue
        if isinstance(m_card, dict):
            m_sheet = m_card.setdefault("sheet", {})
            if isinstance(m_sheet, dict):
                eq_src = src_sheet.get("equipment")
                m_sheet["equipment"] = copy.deepcopy(eq_src)
                updated = True
                break
    if updated:
        save_room_info(room_dir, info)


def _map_token_positions(
    room_dir: Any,
    *,
    viewer_user_id: str | None = None,
    manager: bool = True,
) -> dict[str, tuple[int, int]]:
    """经公开服务表读 veil-map 棋子格坐标；插件缺席返回空字典（不跨插件 import）。"""
    try:
        from trpg_server.plugins.runtime import get_service

        svc = get_service("veil-map", "map_service")
        if svc is None:
            return {}
        pos_reader = getattr(svc, "token_positions", None)
        if callable(pos_reader):
            positions = pos_reader(room_dir, viewer_user_id=viewer_user_id, manager=manager)
            return dict(positions) if isinstance(positions, Mapping) else {}
        reader = getattr(svc, "get_map", None) or getattr(svc, "load_map", None) or getattr(svc, "snapshot", None)
        if not callable(reader):
            return {}
        data = reader(room_dir)
        tokens = data.get("tokens") if isinstance(data, Mapping) else None
        out: dict[str, tuple[int, int]] = {}
        for tok in tokens if isinstance(tokens, list) else []:
            if not isinstance(tok, Mapping):
                continue
            cx = tok.get("cell_x")
            cy = tok.get("cell_y")
            if cx is None or cy is None:
                continue
            coord = (int(cx), int(cy))
            for key in (tok.get("combatant_name"), tok.get("combatant"), tok.get("name")):
                text = _text(key)
                if text:
                    out[text] = coord
                    out[text.casefold()] = coord
        return out
    except Exception:  # noqa: BLE001
        logger.debug("dnd5e map token position lookup failed", exc_info=True)
        return {}


TACTICAL_ACTION_TOOL = AgentTool(
    name="dnd5e.tactical_action",
    description=(
        "执行 D&D 5e 标准战术动作或职业战斗特性（扣行动槽/特性次数、掷对抗检定、施加状态与回血）。"
        "战术动作 action 可选：dodge(回避)、dash(疾走)、disengage(撤离)、help(协助)、hide(躲藏)、"
        "grapple(擒抱)、escape_grapple(挣脱擒抱)、shove(推撞，配合 mode=prone/push)、ready(预备，配合 trigger/readied_action)、"
        "stand_up(起身)、stabilize(稳定伤势)、use_item(使用药水/物品，配合 item)。"
        "职业特性 feature 可选：second_wind(回气)、action_surge(动作如潮)、rage(狂暴)、"
        "reckless_attack(鲁莽攻击)、lay_on_hands(圣疗，配合 amount)、bardic_inspiration(诗人激励)、"
        "flurry_of_blows(疾风连击)、patient_defense(坚忍防御)、step_of_the_wind(疾行如风)、channel_divinity(引导神力)。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "actor": {"type": "string", "description": "行动者名称，省略取当前回合角色"},
            "action": {
                "type": "string",
                "enum": [
                    "dodge", "dash", "disengage", "help", "hide",
                    "grapple", "escape_grapple", "shove", "ready",
                    "stand_up", "stabilize", "use_item", "drink_potion",
                ],
                "description": "标准 5e 战术动作 id（与 feature 二选一）",
            },
            "feature": {
                "type": "string",
                "enum": [
                    "second_wind", "action_surge", "rage", "reckless_attack",
                    "lay_on_hands", "bardic_inspiration", "flurry_of_blows",
                    "patient_defense", "step_of_the_wind", "channel_divinity",
                ],
                "description": "职业战斗特性 id（与 action 二选一）",
            },
            "target": {"type": "string", "description": "目标名称（协助/擒抱/推撞/稳定/圣疗/激励等）"},
            "mode": {"type": "string", "enum": ["prone", "push"], "description": "shove 的模式：推倒或推开 5 尺"},
            "slot": {"type": "string", "enum": ["action", "bonus_action"], "description": "灵巧动作/灵巧逃脱/饮药可选 bonus_action"},
            "trigger": {"type": "string", "description": "ready 预备动作的触发条件"},
            "readied_action": {"type": "string", "description": "ready 预备动作的待命行为"},
            "item": {"type": "string", "description": "use_item 要使用的物品/药水名"},
            "amount": {"type": "integer", "minimum": 1, "description": "lay_on_hands 圣疗消耗点数"},
        },
    },
    handler=_run_tactical_action_tool,
    rulesets=("dnd5e",),
)

COMBAT_OPTIONS_TOOL = AgentTool(
    name="dnd5e.combat_options",
    description=(
        "查询当前 D&D 5e 战斗中指定角色（默认当前回合角色）的完整可用行动清单："
        "剩余行动经济、武器/额外攻击、已知法术与法术位、标准战术动作可用性、职业特性次数、"
        "消耗品、目标距离与体态档位、以及等待中的反应/豁免窗口。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "actor": {"type": "string", "description": "角色名，省略取当前回合角色"},
        },
    },
    handler=_combat_options_tool,
    rulesets=("dnd5e",),
)


def create_tools() -> list[AgentTool]:
    """本模块提供的插件工具。"""
    return [FORMULA_EVAL_TOOL, TACTICAL_ACTION_TOOL, COMBAT_OPTIONS_TOOL]


__all__ = [
    "COMBAT_OPTIONS_TOOL",
    "DND5E_KP_PROMPT",
    "DND5E_KP_TOOL_ALLOW",
    "DND5E_KP_TOOL_DENY",
    "DND5E_TOOL_NAMES",
    "Dnd5eTools",
    "FORMULA_CONTEXT_KEYS",
    "FORMULA_EVAL_TOOL",
    "TACTICAL_ACTION_TOOL",
    "create_tools",
]

