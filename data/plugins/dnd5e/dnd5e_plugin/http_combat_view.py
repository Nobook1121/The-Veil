"""dnd5e 战斗 HTTP 观察者视图裁剪、待决工作流与 AI DM 交接辅助."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from flask import current_app, request, session

from trpg_server.json_store import read_json

from .http_common import _HttpError, _rank, logger

# ============================================================
# 类 FVTT 5e 战斗自动化与 AI DM 桥接端点
# ============================================================

_AUTOMATION_PRESETS: dict[str, dict[str, Any]] = {
    "balanced": {
        "id": "balanced",
        "label": "半自动（类 FVTT 推荐）",
        "description": "攻击与伤害自动结算；玩家豁免与所有反应弹出中断窗口等待确认。",
        "policy": {
            "attack": {"kp": "auto", "player": "auto", "ai": "auto"},
            "damage": {"kp": "auto", "player": "auto", "ai": "auto"},
            "resolve": {"kp": "auto", "player": "auto", "ai": "auto"},
            "save": {"kp": "auto", "player": "ask", "ai": "ask"},
            "reaction": {"kp": "ask", "player": "ask", "ai": "ask"},
        },
    },
    "fast_auto": {
        "id": "fast_auto",
        "label": "快节奏自动",
        "description": "攻击、伤害与豁免全部自动结算；仅真人玩家反应弹出确认窗口。",
        "policy": {
            "attack": {"kp": "auto", "player": "auto", "ai": "auto"},
            "damage": {"kp": "auto", "player": "auto", "ai": "auto"},
            "resolve": {"kp": "auto", "player": "auto", "ai": "auto"},
            "save": {"kp": "auto", "player": "auto", "ai": "auto"},
            "reaction": {"kp": "auto", "player": "ask", "ai": "auto"},
        },
    },
    "full_auto": {
        "id": "full_auto",
        "label": "极速全自动",
        "description": "全部步骤自动结算，零中断窗口，适合快速推进遭遇。",
        "policy": {
            "attack": {"kp": "auto", "player": "auto", "ai": "auto"},
            "damage": {"kp": "auto", "player": "auto", "ai": "auto"},
            "resolve": {"kp": "auto", "player": "auto", "ai": "auto"},
            "save": {"kp": "auto", "player": "auto", "ai": "auto"},
            "reaction": {"kp": "auto", "player": "auto", "ai": "auto"},
        },
    },
    "manual_table": {
        "id": "manual_table",
        "label": "面团手骰模式",
        "description": "所有角色的豁免与反应均停下询问，交由玩家或 DM 手动拍板。",
        "policy": {
            "attack": {"kp": "auto", "player": "auto", "ai": "auto"},
            "damage": {"kp": "auto", "player": "auto", "ai": "auto"},
            "resolve": {"kp": "auto", "player": "auto", "ai": "auto"},
            "save": {"kp": "ask", "player": "ask", "ai": "ask"},
            "reaction": {"kp": "ask", "player": "ask", "ai": "ask"},
        },
    },
}


class _CombatHttpContext:
    """面向 5e 插件 HTTP 战斗端点的轻量上下文。"""

    def __init__(self, room_dir: Path, room_id: str, *, is_manager: bool = False) -> None:
        from trpg_server.settings import CONFIG_DIR, SCENARIOS_DIR

        self.room_dir = Path(room_dir)
        self.room_id = str(room_id)
        self.config_dir = Path(current_app.config.get("CONFIG_DIR", CONFIG_DIR))
        self.scenarios_dir = Path(current_app.config.get("SCENARIOS_DIR", SCENARIOS_DIR))
        self.tool_state: dict[str, Any] = {}
        self.user_id = str(session.get("user_id") or "")
        self.agent_id = "kp" if is_manager else ""

    def room_info(self) -> dict[str, Any]:
        from trpg_server.house_rules_store import attach_view

        info = read_json(self.room_dir / "info.json", default={})
        return attach_view(info) if isinstance(info, dict) else {}


def _detect_policy_preset(policy: dict[str, Any]) -> str:
    if not policy:
        return "balanced"
    for pid, spec in _AUTOMATION_PRESETS.items():
        target = spec["policy"]
        matched = True
        for step_id, exec_map in target.items():
            cur = policy.get(step_id)
            if not isinstance(cur, dict):
                if pid == "balanced":
                    continue
                matched = False
                break
            for ex, val in exec_map.items():
                if cur.get(ex) and cur.get(ex) != val:
                    matched = False
                    break
            if not matched:
                break
        if matched:
            return pid
    return "custom"


_BOUNDED_DICE_RE = re.compile(r"^\s*(\d{1,2})?d(\d{1,3})\s*([+-]\s*\d{1,3})?\s*$", re.IGNORECASE)
_BOUNDED_FLAT_RE = re.compile(r"^\s*([+-]?\d{1,3})\s*$")


def _json_body_dict() -> dict[str, Any]:
    raw = request.get_json(silent=True)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _HttpError("请求体必须是 JSON 对象。", 400, "dnd5e.invalid_payload")
    return raw


def _parse_int_field(
    value: Any,
    field_name: str,
    *,
    low: int | None = None,
    high: int | None = None,
) -> int:
    if isinstance(value, bool):
        raise _HttpError(f"参数 {field_name} 必须是整数。", 400, "dnd5e.invalid_parameter")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _HttpError(f"参数 {field_name} 必须是整数。", 400, "dnd5e.invalid_parameter") from exc
    if low is not None and parsed < low:
        raise _HttpError(f"参数 {field_name} 不能小于 {low}。", 400, "dnd5e.invalid_parameter")
    if high is not None and parsed > high:
        raise _HttpError(f"参数 {field_name} 不能大于 {high}。", 400, "dnd5e.invalid_parameter")
    return parsed


def _validate_bounded_dice(expr: Any, field_name: str) -> str:
    text = str(expr or "").strip()
    if not text:
        return ""
    flat = _BOUNDED_FLAT_RE.match(text)
    if flat:
        val = int(flat.group(1))
        if val < -100 or val > 100:
            raise _HttpError(f"参数 {field_name} 数值超出允许范围（-100..100）。", 400, "dnd5e.invalid_dice")
        return text
    match = _BOUNDED_DICE_RE.match(text)
    if not match:
        raise _HttpError(f"参数 {field_name} 骰式格式不合法。", 400, "dnd5e.invalid_dice")
    cnt = int(match.group(1) or 1)
    sides = int(match.group(2) or 4)
    fixed = int((match.group(3) or "0").replace(" ", ""))
    if cnt < 1 or cnt > 30 or sides < 1 or sides > 100 or abs(fixed) > 100:
        raise _HttpError(f"参数 {field_name} 超出骰数/面数上限（最多 30d100±100）。", 400, "dnd5e.invalid_dice")
    return text


def _owned_combatant_names(combat: dict[str, Any] | None, viewer_id: str) -> set[str]:
    names: set[str] = set()
    if not isinstance(combat, dict) or not viewer_id:
        return names
    for name, c in (combat.get("combatants") or {}).items():
        if isinstance(c, dict) and c.get("is_player") and str(c.get("user_id") or "") == viewer_id:
            names.add(str(name))
            names.add(str(c.get("name") or name))
    return {n for n in names if n}


def _player_combatant_names(combat: dict[str, Any] | None) -> set[str]:
    names: set[str] = set()
    if not isinstance(combat, dict):
        return names
    for name, c in (combat.get("combatants") or {}).items():
        if isinstance(c, dict) and c.get("is_player"):
            names.add(str(name))
            names.add(str(c.get("name") or name))
    return {n for n in names if n}


def _redact_combat_payload_for_viewer(
    payload: Any,
    *,
    is_manager: bool,
    combat: dict[str, Any] | None = None,
) -> Any:
    """对非房管玩家裁剪战斗返回中的敌方精确 HP/AC/抗性/法术位，避免响应旁路泄密。"""
    if is_manager or not isinstance(payload, dict):
        return payload
    player_names = _player_combatant_names(combat)

    def _is_enemy_name(name: Any) -> bool:
        text = str(name or "").strip()
        return bool(text) and text not in player_names

    def _redact_order(rows: list[Any]) -> list[Any]:
        cleaned: list[Any] = []
        for row in rows:
            if not isinstance(row, dict):
                cleaned.append(row)
                continue
            r_copy = dict(row)
            if not r_copy.get("is_player"):
                for key in ("hp", "max_hp", "ac", "armorClass", "spell_slots", "temp_hp"):
                    if key in r_copy:
                        r_copy[key] = None
            cleaned.append(r_copy)
        return cleaned

    def _scrub_node(node: Any) -> Any:
        if isinstance(node, list):
            return [_scrub_node(item) for item in node]
        if not isinstance(node, dict):
            return node
        out = dict(node)
        if isinstance(out.get("order"), list):
            out["order"] = _redact_order(out["order"])
        target_name = out.get("target")
        enemy_target = _is_enemy_name(target_name)
        if enemy_target and "target_ac" in out:
            out["target_ac"] = None
        if "damage" in out and isinstance(out["damage"], dict) and (enemy_target or not out.get("target")):
            dmg = dict(out["damage"])
            if enemy_target:
                for k in ("hp_before", "hp_after", "resistance", "vulnerability", "immunity", "damage_reduction"):
                    if k in dmg:
                        dmg[k] = None
            out["damage"] = dmg
        if "healing" in out and isinstance(out["healing"], dict) and enemy_target:
            heal = dict(out["healing"])
            for k in ("hp_before", "hp_after"):
                if k in heal:
                    heal[k] = None
            out["healing"] = heal
        if "cues" in out and isinstance(out["cues"], dict) and enemy_target:
            cues = dict(out["cues"])
            for k in ("target_hp_before", "target_hp_after", "target_max_hp"):
                if k in cues:
                    cues[k] = None
            out["cues"] = cues
        for sub_key in ("result", "continuation", "continuation_result", "flow"):
            if isinstance(out.get(sub_key), dict):
                out[sub_key] = _scrub_node(out[sub_key])
        if isinstance(out.get("damage"), list):
            new_dmgs = []
            for row in out["damage"]:
                if isinstance(row, dict) and _is_enemy_name(row.get("target")):
                    rc = dict(row)
                    for k in ("hp_before", "hp_after", "resistance", "vulnerability", "immunity", "damage_reduction"):
                        if k in rc:
                            rc[k] = None
                    new_dmgs.append(rc)
                else:
                    new_dmgs.append(row)
            out["damage"] = new_dmgs
        return out

    return _scrub_node(payload)


def _visible_pending_workflows(room_dir: Path, room_id: str, info: dict[str, Any], *, manager: bool) -> list[dict[str, Any]]:
    from trpg_server.workflows import access as flow_access
    from trpg_server.workflows.engine import WorkflowEngine
    from trpg_server.workflows.model import FLOW_WAITING

    viewer_id = session.get("user_id")
    engine = WorkflowEngine(room_dir, room_id=room_id)
    rows = engine.list(status=FLOW_WAITING, limit=20)
    visible_rows: list[dict[str, Any]] = []
    for flow in rows:
        if not flow_access.flow_visible_to(flow, user_id=viewer_id, manager=manager, info=info):
            continue
        waiting_steps = []
        for step in flow.get("steps") or []:
            if not isinstance(step, dict) or str(step.get("status")) != "waiting":
                continue
            can_decide = manager or flow_access.step_belongs_to(flow, step, user_id=viewer_id, info=info)
            if not can_decide:
                continue
            step_id = str(step.get("id") or "")
            step_kind = "reaction" if step_id.startswith("reaction:") else ("save" if step_id.startswith("save:") else "step")
            candidate = step_id.split(":", 1)[1] if ":" in step_id else ""
            waiting_steps.append(
                {
                    "id": step_id,
                    "kind": step_kind,
                    "candidate": candidate,
                    "label": str(step.get("label") or step_id),
                    "policy": str(step.get("policy") or "ask"),
                }
            )
        if not waiting_steps and not manager:
            continue
        meta = flow.get("metadata") if isinstance(flow.get("metadata"), dict) else {}
        viewer_str = str(viewer_id or "")
        owned_candidates = {
            str(m.get("character_card", {}).get("name") or "")
            for m in (info.get("members") or [])
            if isinstance(m, dict)
            and isinstance(m.get("character_card"), dict)
            and str(m.get("user_id") or "") == viewer_str
        }
        waiting_cands = {str(w.get("candidate") or "") for w in waiting_steps if w.get("candidate")}
        viewer_is_reactor = manager or bool(waiting_cands & owned_candidates)
        meta_out: dict[str, Any] = {
            "attacker": meta.get("attacker"),
            "target": meta.get("target"),
            "weapon": meta.get("weapon"),
            "attack_total": meta.get("attack_total"),
            "critical": meta.get("critical"),
            "spell": meta.get("spell"),
            "slot_level": meta.get("slot_level"),
            "targets": meta.get("targets") or [],
            "save_ability": meta.get("save_ability"),
            "save_dc": meta.get("save_dc"),
        }
        if viewer_is_reactor:
            meta_out["target_ac"] = meta.get("target_ac")
            meta_out["reaction"] = meta.get("reaction")
            meta_out["reaction_options"] = meta.get("reaction_options") or []
        else:
            meta_out["target_ac"] = None
            meta_out["reaction"] = None
            meta_out["reaction_options"] = []
        visible_rows.append(
            {
                "id": flow.get("id"),
                "kind": flow.get("kind"),
                "status": flow.get("status"),
                "initiator": flow.get("initiator"),
                "expires_at": flow.get("expires_at"),
                "steps": waiting_steps,
                "metadata": meta_out,
            }
        )
    return visible_rows


def _emit_combat_chat_messages(room_dir: Path, room_id: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把战桌结算产生的结构化掷骰/数值链消息写入房间历史并实时广播。"""
    import time as _time
    from uuid import uuid4 as _uuid4

    from trpg_server.room_ops.storage import _timestamp, append_message

    saved: list[dict[str, Any]] = []
    socketio = current_app.extensions.get("socketio")
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        content = str(raw.get("content") or "").strip()
        if not content:
            continue
        meta = dict(raw.get("metadata") or {}) if isinstance(raw.get("metadata"), dict) else {}
        msg = {
            "id": str(raw.get("id") or _uuid4().hex),
            "type": str(raw.get("type") or "dice"),
            "sender_id": None,
            "sender_name": str(raw.get("sender_name") or "骰娘"),
            "avatar": "",
            "content": content,
            "time": str(raw.get("time") or _time.strftime("%H:%M")),
            "created_at": str(raw.get("created_at") or _timestamp()),
            "metadata": meta,
        }
        try:
            append_message(room_dir, msg)
        except Exception:  # noqa: BLE001
            logger.debug("dnd5e_combat_append_message_failed", exc_info=True)
        saved.append(msg)
        if socketio is not None:
            try:
                socketio.emit("new_message", {"room_id": room_id, "message": msg}, room=room_id)
                dice_meta = meta.get("dice_roll")
                if isinstance(dice_meta, dict):
                    socketio.emit("combat_dice", {"room_id": room_id, "meta": dice_meta}, room=room_id)
            except Exception:  # noqa: BLE001
                logger.debug("dnd5e_combat_emit_failed", exc_info=True)
    return saved


def _build_ai_dm_handoff(
    *,
    kind: str,
    summary: str,
    ai_enabled: bool,
    cues: dict[str, Any] | None = None,
    awaiting: list[str] | None = None,
    next_actor: str = "",
    next_is_npc: bool = False,
    round_no: int = 1,
) -> dict[str, Any]:
    """构造交给 AI DM 的结构化叙事交接文案（带 [战桌已结算] 防重骰标记）。"""
    cue_map = cues if isinstance(cues, dict) else {}
    impact = str(cue_map.get("impact_label") or "").strip()
    tags = [str(t) for t in (cue_map.get("flavor_tags") or []) if str(t).strip()]
    cue_note = f"（体感：{impact}" + (f"，标签：{'/'.join(tags[:4])}" if tags else "") + "）" if impact else ""

    if kind == "end_turn":
        if next_is_npc and next_actor:
            prompt = (
                f"[战桌已结算] {summary} 现在进入第 {round_no} 轮，轮到 NPC/怪物【{next_actor}】行动。"
                "请勿重复结算上一位玩家已完成的动作；请立即结合【5e 战况简报】与怪物特性，调用战斗/战术工具执行"
                f"【{next_actor}】的战术回合并做电影化描写，完成后推进到下一位行动者。"
            )
            return {"prompt": prompt, "auto_narrate": bool(ai_enabled), "next_is_npc": True}
        prompt = (
            f"[战桌已结算] {summary} 轮到【{next_actor}】行动。请用简短的战场过渡句承接局势，"
            "提示当前威胁与可用战术机会（勿重复掷骰）。"
        )
        return {"prompt": prompt, "auto_narrate": False, "next_is_npc": False}

    if awaiting:
        prompt = (
            f"[战桌已结算] {summary} 流程已暂停等待 {'、'.join(awaiting)} 做出反应/豁免决定。"
            "请营造千钧一发的瞬间感并询问对应角色是否使用反应或掷豁免（暂勿结算伤害、勿重复发起攻击）。"
        )
        return {"prompt": prompt, "auto_narrate": bool(ai_enabled), "next_is_npc": False}

    prompt = (
        f"[战桌已结算] {summary}{cue_note} "
        "以上骰点、伤害与资源已由服务端权威结算，请勿重复调用攻击/施法/战术工具；"
        "请直接基于该结果进行富有代入感的电影化战斗描写（勿向玩家念出敌方精确剩余 HP，改用体态描写）。"
    )
    return {"prompt": prompt, "auto_narrate": bool(ai_enabled), "next_is_npc": False}


def _options_response_payload(room_dir: Path, room_id: str, info: dict[str, Any], *, actor_override: str = "") -> dict[str, Any]:
    from dnd5e_plugin.combat_actions import build_combat_options
    from dnd5e_plugin.tools import _map_token_positions
    from trpg_server.agents.tools import combat_api
    from trpg_server.room_mode import ai_kp_enabled
    from trpg_server.workflows.engine import WorkflowEngine

    manager = _rank(info) >= 2
    viewer_id = str(session.get("user_id") or "")
    context = _CombatHttpContext(room_dir, room_id, is_manager=manager)
    combat = combat_api.load_combat(context)
    ai_on = bool(ai_kp_enabled(info))
    policy = WorkflowEngine(room_dir, room_id=room_id).policy()
    preset = _detect_policy_preset(policy)
    if not combat:
        return {
            "active": False,
            "order": [],
            "pending_workflows": [],
            "is_manager": manager,
            "ai_kp_enabled": ai_on,
            "policy": policy,
            "policy_preset": preset,
            "presets": list(_AUTOMATION_PRESETS.values()),
            "can_act": False,
            "can_end_turn": False,
            "actor": None,
        }
    order = combat.get("order") or []
    turn = int(combat.get("turn") or 0)
    current_name = str(order[turn]) if 0 <= turn < len(order) else ""
    actor = None
    if actor_override and manager:
        actor = combat_api.resolve_combatant(combat, actor_override)
    if actor is None and not manager:
        for c in (combat.get("combatants") or {}).values():
            if isinstance(c, dict) and c.get("is_player") and str(c.get("user_id") or "") == viewer_id:
                actor = c
                break
    if actor is None and manager and current_name:
        actor = combat_api.resolve_combatant(combat, current_name)
    settings = combat_api.combat_settings(context, info)
    ruleset = combat_api.combat_ruleset(combat, settings)
    payload = build_combat_options(
        combat,
        actor,
        actor_card=combat_api.player_card(actor, context) if actor else None,
        is_manager=manager,
        viewer_user_id=viewer_id,
        ruleset=ruleset,
        settings=settings,
        token_positions=_map_token_positions(room_dir, viewer_user_id=viewer_id, manager=manager),
        pending_workflows=_visible_pending_workflows(room_dir, room_id, info, manager=manager),
        ai_kp_enabled=ai_on,
        policy=policy,
    )
    payload["policy_preset"] = preset
    payload["presets"] = list(_AUTOMATION_PRESETS.values())
    return payload
