"""dnd5e 类 FVTT 5e 战斗自动化 HTTP 路由（options/policy/action）."""

from __future__ import annotations

import time
import uuid
from typing import Any

from flask import Blueprint, request, session

from trpg_server.responses import error_response, success_response
from trpg_server.room_access import is_elevated

from .http_combat_view import (
    _AUTOMATION_PRESETS,
    _CombatHttpContext,
    _build_ai_dm_handoff,
    _detect_policy_preset,
    _emit_combat_chat_messages,
    _json_body_dict,
    _options_response_payload,
    _parse_int_field,
    _redact_combat_payload_for_viewer,
    _validate_bounded_dice,
)
from .http_common import _HttpError, _login_error, _rank, _room_or_error


def register_combat_routes(bp: Blueprint) -> tuple[Any, Any, Any]:
    """将 5e 战斗路由注册到共享蓝图，保持既有 endpoint 名称不变。"""

    @bp.route("/rooms/<room_id>/combat/options", methods=["GET"])
    def combat_options(room_id: str):
        """类 FVTT 战斗行动面板实时载荷（玩家看不到敌方精确 HP）。"""
        login_error = _login_error()
        if login_error:
            return login_error
        room_dir, info, denied = _room_or_error(room_id)
        if denied:
            return denied
        actor_override = str(request.args.get("actor") or "").strip()
        return success_response(
            _options_response_payload(room_dir, room_id, info, actor_override=actor_override),
            "D&D 5e combat options",
        )


    @bp.route("/rooms/<room_id>/combat/policy", methods=["GET", "POST"])
    def combat_policy(room_id: str):
        """读取或切换房间的 FVTT 自动化策略预设（POST 仅 DM 可用）。"""
        login_error = _login_error()
        if login_error:
            return login_error
        room_dir, info, denied = _room_or_error(room_id)
        if denied:
            return denied
        from trpg_server.workflows.engine import WorkflowEngine

        engine = WorkflowEngine(room_dir, room_id=room_id)
        if request.method == "GET":
            cur = engine.policy()
            return success_response(
                {
                    "policy": cur,
                    "preset": _detect_policy_preset(cur),
                    "presets": list(_AUTOMATION_PRESETS.values()),
                },
                "Combat automation policy",
            )
        if _rank(info) < 2:
            return error_response("只有房主/DM 可以修改自动化策略。", 403, "dnd5e.dm_only")
        try:
            body = _json_body_dict()
        except _HttpError as exc:
            return error_response(exc.message, exc.status, exc.code)
        preset_id = str(body.get("preset") or "").strip().lower()
        overrides = body.get("policy")
        if preset_id:
            spec = _AUTOMATION_PRESETS.get(preset_id)
            if spec is None:
                return error_response(f"未知的自动化预设：{preset_id}", 400, "dnd5e.invalid_preset")
            overrides = spec["policy"]
        if not isinstance(overrides, dict):
            return error_response("请提供 preset 或 policy 对象。", 400, "dnd5e.invalid_policy")
        try:
            merged = engine.set_policy(overrides)
        except ValueError as exc:
            return error_response(str(exc), 400, "dnd5e.invalid_policy")
        return success_response(
            {
                "policy": merged,
                "preset": _detect_policy_preset(merged),
                "presets": list(_AUTOMATION_PRESETS.values()),
            },
            "Combat automation policy updated",
        )


    @bp.route("/rooms/<room_id>/combat/action", methods=["POST"])
    def combat_action(room_id: str):
        """执行一次服务端权威的 D&D 5e 战斗动作并返回 AI DM 叙事交接信息。"""
        login_error = _login_error()
        if login_error:
            return login_error
        room_dir, info, denied = _room_or_error(room_id)
        if denied:
            return denied
        from dnd5e_plugin.combat_actions import (
            _cell_distance_ft,
            class_id_of,
            execute_class_feature,
            execute_tactical_action,
            level_of,
            record_pending_narration,
        )
        from dnd5e_plugin.tools import _map_token_positions, _persist_consumed_equipment
        from trpg_server.agents.tools import combat_api
        from trpg_server.agents.tools import spells as spell_tools
        from trpg_server.room_clock import room_lock
        from trpg_server.room_mode import ai_kp_enabled
        from trpg_server.workflows import access as flow_access
        from trpg_server.workflows.engine import WorkflowEngine

        try:
            body = _json_body_dict()
        except _HttpError as exc:
            return error_response(exc.message, exc.status, exc.code)
        kind = str(body.get("kind") or body.get("type") or "").strip().lower()
        if not kind:
            return error_response("缺少 kind（attack/spell/tactical/feature/reaction/save/end_turn/end_combat/start_combat）。", 400, "dnd5e.missing_kind")

        manager = _rank(info) >= 2
        viewer_id = str(session.get("user_id") or "")
        ai_on = bool(ai_kp_enabled(info))
        context = _CombatHttpContext(room_dir, room_id, is_manager=manager)

        # 快速开战（仅 DM）
        if kind == "start_combat":
            if not manager:
                return error_response("只有房主/DM 可以发起战斗。", 403, "dnd5e.dm_only")
            participants = body.get("participants")
            if not isinstance(participants, list) or not participants:
                return error_response("请提供至少一名参战者（participants）。", 400, "dnd5e.missing_participants")
            res = combat_api.start_combat(
                {"participants": participants, "surprised": body.get("surprised") or []},
                context,
            )
            if res.get("error"):
                return error_response(str(res["error"]), 400, "dnd5e.combat_error")
            summary = str(res.get("summary") or "战斗开始！")
            _emit_combat_chat_messages(room_dir, room_id, [{"type": "system", "sender_name": "战斗", "content": summary}])
            return success_response(
                {
                    "result": res,
                    "options": _options_response_payload(room_dir, room_id, info),
                    "ai_dm_handoff": _build_ai_dm_handoff(kind="start_combat", summary=summary, ai_enabled=ai_on),
                },
                "Combat started",
            )

        # 反应 / 豁免提交（不要求当前回合属于自己，由工作流鉴权精确控制）
        if kind in {"reaction", "save"}:
            flow_id = str(body.get("flow_id") or "").strip()
            step_id = str(body.get("step_id") or "").strip()
            if not flow_id or not step_id:
                return error_response("缺少 flow_id 或 step_id。", 400, "workflow.missing_step")
            engine = WorkflowEngine(room_dir, room_id=room_id)
            flow_obj = engine.get(flow_id)
            if not flow_obj:
                if not manager:
                    return error_response(flow_access.FORBIDDEN, 403, flow_access.FORBIDDEN)
                return error_response("工作流不存在。", 404, "workflow.not_found")
            matched_step = next(
                (st for st in (flow_obj.get("steps") or []) if isinstance(st, dict) and str(st.get("id")) == step_id),
                None,
            )
            if matched_step is None:
                if not manager:
                    return error_response(flow_access.FORBIDDEN, 403, flow_access.FORBIDDEN)
                return error_response("工作流步骤不存在。", 404, "workflow.step_not_found")
            allowed_step, step_code, step_msg = flow_access.authorize_step(
                flow_obj,
                matched_step,
                user_id=viewer_id,
                agent_id="",
                manager=manager,
                info=info,
            )
            if not allowed_step:
                return error_response(step_msg, 403, step_code)

            decision = body.get("decision")
            must_server_roll = kind == "save" and (
                not manager
                or decision == "roll"
                or (isinstance(decision, dict) and str(decision.get("decision") or "").lower() == "roll")
            )
            if must_server_roll:
                # 服务端替该目标权威掷豁免骰（非 DM 玩家不得自报豁免成功）！
                meta = flow_obj.get("metadata") if isinstance(flow_obj.get("metadata"), dict) else {}
                target_name = step_id.split(":", 1)[1] if ":" in step_id else ""
                combat = combat_api.load_combat(context) or {}
                target_obj = combat_api.resolve_combatant(combat, target_name) if combat else None
                ability = str(meta.get("save_ability") or "dex").strip().lower()
                try:
                    dc = int(meta.get("save_dc") or 10)
                except (TypeError, ValueError):
                    dc = 10
                from dnd5e_plugin.checks import Dnd5eChecks
                from dnd5e_plugin.effects import card_of, save_advantage, save_modifiers
                from trpg_server.ruleset.contracts import CheckRequest

                auto_f, s_dis = save_modifiers(target_obj, ability) if target_obj else (False, False)
                s_adv = save_advantage(target_obj, ability) if target_obj else False
                card = combat_api.player_card(target_obj, context) if target_obj else None
                outcome = Dnd5eChecks().roll_outcome(
                    card or (card_of(target_obj) if target_obj else {"name": target_name, "sheet": {}}),
                    CheckRequest(
                        kind="save",
                        name=f"{ability}豁免",
                        target=dc,
                        extra={"ability": ability, "auto_fail": auto_f, "advantage": s_adv, "disadvantage": s_dis},
                    ),
                    combat_api.roll_die,
                )
                decision = {
                    "decision": "success" if outcome.success else "fail",
                    "success": bool(outcome.success),
                    "total": outcome.total,
                    "dice": list(outcome.dice),
                    "degree": outcome.degree,
                    "detail": dict(outcome.detail),
                    "presentation": dict(outcome.presentation),
                    "summary": str((outcome.presentation or {}).get("summary") or ""),
                }
            sub = engine.submit(
                flow_id,
                step_id,
                decision=decision if decision is not None else {"decision": "none"},
                idempotency_key=str(body.get("idempotency_key") or ""),
                actor=str(session.get("username") or ""),
                actor_user_id=viewer_id,
                is_manager=manager,
            )
            if sub.get("error"):
                status_code = 403 if sub.get("code") == "workflow.forbidden" else 409
                return error_response(str(sub["error"]), status_code, str(sub.get("code") or "workflow.error"))
            flow_after = sub.get("flow") if isinstance(sub.get("flow"), dict) else {}
            cont = flow_after.get("continuation_result") if isinstance(flow_after.get("continuation_result"), dict) else {}
            summary = str(cont.get("summary") or (decision.get("summary") if isinstance(decision, dict) else "") or "已提交待决决定。")
            msgs: list[dict[str, Any]] = []
            if isinstance(cont.get("direct_messages"), list):
                msgs.extend(cont["direct_messages"])
            elif summary and str(flow_after.get("status")) == "completed":
                from trpg_server.agents.tools.combat_chain import attack_chain

                chain = attack_chain(cont) if cont.get("attack_mode") == "d20" else None
                msgs.append(
                    {
                        "type": "dice",
                        "sender_name": "战斗结算",
                        "content": summary,
                        "metadata": {**({"combat_log": chain} if chain else {})},
                    }
                )
            if msgs:
                _emit_combat_chat_messages(room_dir, room_id, msgs)
            awaiting_next = [
                str(s.get("id")).split(":", 1)[1]
                for s in (flow_after.get("steps") or [])
                if isinstance(s, dict) and s.get("status") == "waiting" and ":" in str(s.get("id") or "")
            ]
            combat_for_redact = combat_api.load_combat(context)
            if str(flow_after.get("status")) == "completed":
                c_saved: dict[str, Any] | None = None
                with room_lock(room_dir):
                    c_after = combat_api.load_combat(context)
                    if c_after:
                        record_pending_narration(
                            c_after,
                            {
                                "kind": kind,
                                "summary": summary,
                                "cues": cont.get("cues") or {},
                                "attacker": cont.get("attacker") or cont.get("caster") or "",
                                "target": cont.get("target") or "",
                                "damage": (cont.get("damage") or {}).get("effective", 0) if isinstance(cont.get("damage"), dict) else 0,
                                "hit": bool(cont.get("success")) if "success" in cont else not bool(cont.get("countered")),
                                "shield_used": bool(cont.get("shield_used")),
                                "countered": bool(cont.get("countered")),
                            },
                        )
                        combat_api.save_combat(context, c_after, defer_post_hooks=True)
                        c_saved = c_after
                if c_saved is not None:
                    combat_api.broadcast_and_run_combat_hooks(context, c_saved)
                    combat_for_redact = c_saved
            resp_data = {
                "result": sub,
                "continuation": cont,
                "options": _options_response_payload(room_dir, room_id, info),
                "ai_dm_handoff": _build_ai_dm_handoff(
                    kind=kind,
                    summary=summary,
                    ai_enabled=ai_on,
                    cues=cont.get("cues") if isinstance(cont.get("cues"), dict) else None,
                    awaiting=awaiting_next,
                ),
            }
            return success_response(
                _redact_combat_payload_for_viewer(resp_data, is_manager=manager, combat=combat_for_redact),
                "Decision submitted",
            )

        combat_now = combat_api.load_combat(context)
        if not combat_now:
            return error_response("当前没有进行中的战斗。", 409, "dnd5e.no_combat")

        if kind == "end_combat":
            if not manager:
                return error_response("只有房主/DM 可以结束战斗。", 403, "dnd5e.dm_only")
            res = combat_api.end_combat({"reason": str(body.get("reason") or "")}, context)
            summary = str(res.get("summary") or "战斗已结束。")
            _emit_combat_chat_messages(room_dir, room_id, [{"type": "system", "sender_name": "战斗", "content": summary}])
            return success_response(
                {
                    "result": res,
                    "options": _options_response_payload(room_dir, room_id, info),
                    "ai_dm_handoff": _build_ai_dm_handoff(kind="end_combat", summary=summary, ai_enabled=ai_on),
                },
                "Combat ended",
            )

        order = combat_now.get("order") or []
        turn = int(combat_now.get("turn") or 0)
        current_name = str(order[turn]) if 0 <= turn < len(order) else ""
        current_obj = combat_api.resolve_combatant(combat_now, current_name) if current_name else None
        current_owner = str((current_obj or {}).get("user_id") or "")
        is_own_turn = bool(current_owner) and current_owner == viewer_id
        is_npc_turn = not bool((current_obj or {}).get("is_player"))

        if kind in {"end_turn", "next_turn"}:
            if not (is_own_turn or (manager and (is_npc_turn or kind == "next_turn")) or is_elevated()):
                return error_response("当前不是你的回合。", 403, "dnd5e.not_your_turn")
            res = combat_api.next_turn({}, context)
            if res.get("error"):
                return error_response(str(res["error"]), 400, "dnd5e.combat_error")
            summary = str(res.get("summary") or f"回合推进至 {res.get('current')}。")
            next_name = str(res.get("current") or "")
            next_order = res.get("order") if isinstance(res.get("order"), list) else []
            next_entry = next((r for r in next_order if isinstance(r, dict) and r.get("name") == next_name), None)
            next_is_npc = bool(next_entry and not next_entry.get("is_player"))
            return success_response(
                _redact_combat_payload_for_viewer(
                    {
                        "result": res,
                        "options": _options_response_payload(room_dir, room_id, info),
                        "ai_dm_handoff": _build_ai_dm_handoff(
                            kind="end_turn",
                            summary=summary,
                            ai_enabled=ai_on,
                            next_actor=next_name,
                            next_is_npc=next_is_npc,
                            round_no=int(res.get("round") or 1),
                        ),
                    },
                    is_manager=manager,
                    combat=combat_now,
                ),
                "Turn advanced",
            )

        # 攻击 / 施法 / 战术动作 / 职业特性权限校验
        req_actor = str(body.get("actor") or current_name).strip()
        slot_param = str(body.get("slot") or "action").strip().lower()
        matched_oa_idx: int | None = None
        if kind == "attack" and slot_param == "reaction":
            # 借机攻击允许持有反应的角色在非自己回合触发（非 DM 须命中服务端登记的 OA 触发且限近战）
            actor_obj = combat_api.resolve_combatant(combat_now, req_actor)
            if actor_obj is None:
                return error_response(f"战斗中找不到行动者“{req_actor}”。", 400, "dnd5e.unknown_actor")
            if not manager and str(actor_obj.get("user_id") or "") != viewer_id:
                return error_response("你只能操作自己的角色。", 403, "dnd5e.forbidden")
            if not manager:
                target_req = str(body.get("target") or "").strip()
                oa_rows = combat_now.get("pending_opportunity_attacks") or []
                for idx, oa in enumerate(oa_rows):
                    if not isinstance(oa, dict):
                        continue
                    if str(oa.get("attacker") or "").casefold() != str(actor_obj.get("name") or req_actor).casefold():
                        continue
                    oa_tgt = str(oa.get("target") or "").strip()
                    if oa_tgt and target_req and oa_tgt.casefold() != target_req.casefold():
                        continue
                    matched_oa_idx = idx
                    break
                if matched_oa_idx is None:
                    return error_response("当前没有可用的借机攻击机会。", 409, "dnd5e.no_opportunity_attack")
                req_weapon = str(body.get("weapon") or "").strip()
                if req_weapon:
                    for atk in actor_obj.get("attacks") or []:
                        if not isinstance(atk, dict):
                            continue
                        if req_weapon.casefold() in {
                            str(atk.get("id") or "").casefold(),
                            str(atk.get("name") or "").casefold(),
                        }:
                            if str(atk.get("kind") or "melee").strip().lower() == "ranged":
                                return error_response("借机攻击必须使用近战武器或徒手攻击。", 400, "dnd5e.melee_required")
                            break
        else:
            if req_actor != current_name and not manager:
                return error_response("当前不是你的回合。", 409, "dnd5e.not_your_turn")
            actor_obj = combat_api.resolve_combatant(combat_now, req_actor)
            if actor_obj is None:
                return error_response(f"战斗中找不到行动者“{req_actor}”。", 400, "dnd5e.unknown_actor")
            if not manager and str(actor_obj.get("user_id") or "") != viewer_id:
                return error_response("当前不是你的回合。", 403, "dnd5e.not_your_turn")

        if kind == "attack":
            target_name = str(body.get("target") or "").strip()
            if not target_name:
                return error_response("请选择攻击目标。", 400, "dnd5e.missing_target")
            positions = _map_token_positions(room_dir, viewer_user_id=viewer_id, manager=manager)
            apos = positions.get(req_actor) or positions.get(req_actor.casefold())
            tpos = positions.get(target_name) or positions.get(target_name.casefold())
            actor_card_atk = combat_api.player_card(actor_obj, context)
            if manager:
                atk_args: dict[str, Any] = {
                    "attacker": req_actor,
                    "target": target_name,
                    "weapon": str(body.get("weapon") or "").strip(),
                    "slot": slot_param or "action",
                    "advantage": bool(body.get("advantage")),
                    "disadvantage": bool(body.get("disadvantage")),
                    "two_handed": bool(body.get("two_handed")),
                    "offhand": bool(body.get("offhand")),
                    "flanking": bool(body.get("flanking")),
                    "cover": str(body.get("cover") or "none").strip(),
                    "sneak_attack": bool(body.get("sneak_attack")),
                    "reckless": bool(body.get("reckless")),
                    "consume_use": bool(body.get("consume_use")),
                    "consume_inspiration": bool(body.get("consume_inspiration")),
                    "request_id": str(body.get("request_id") or "").strip(),
                }
                try:
                    if body.get("smite_slot") not in (None, "", 0):
                        atk_args["smite_slot"] = _parse_int_field(body["smite_slot"], "smite_slot", low=1, high=9)
                    if body.get("bonus_dice_formula"):
                        atk_args["bonus_dice_formula"] = _validate_bounded_dice(body["bonus_dice_formula"], "bonus_dice_formula")
                    if body.get("extra_damage_dice"):
                        atk_args["extra_damage_dice"] = _validate_bounded_dice(body["extra_damage_dice"], "extra_damage_dice")
                    if body.get("range_distance_ft") is not None:
                        atk_args["range_distance_ft"] = _parse_int_field(body["range_distance_ft"], "range_distance_ft", low=0, high=2000)
                except _HttpError as exc:
                    return error_response(exc.message, exc.status, exc.code)
            else:
                # 非 DM 玩家：优势/夹击/掩体/鲁莽/距离/额外骰由服务端规则与状态派生，不采信前端篡改
                can_reckless = (
                    bool(body.get("reckless"))
                    and class_id_of(actor_obj, actor_card_atk) == "barbarian"
                    and level_of(actor_obj, actor_card_atk) >= 2
                )
                actor_side = str(actor_obj.get("side") or ("player" if actor_obj.get("is_player") else "enemy"))
                ally_near_target = False
                if tpos:
                    from dnd5e_plugin.combat_actions import diagonal_rule_of

                    diag_rule_tmp = diagonal_rule_of(room_info=info)
                    ally_near_target = any(
                        isinstance(other, dict)
                        and oname != req_actor
                        and not other.get("dead")
                        and not other.get("unconscious")
                        and str(other.get("side") or ("player" if other.get("is_player") else "enemy")) == actor_side
                        and (positions.get(oname) or positions.get(oname.casefold())) is not None
                        and _cell_distance_ft(
                            tpos,
                            positions.get(oname) or positions.get(oname.casefold()),
                            5,
                            diagonal_rule=diag_rule_tmp,
                        ) <= 5
                        for oname, other in (combat_now.get("combatants") or {}).items()
                    )
                from dnd5e_plugin.effects import attack_modifiers

                target_obj_chk = combat_api.resolve_combatant(combat_now, target_name)
                srv_mods = attack_modifiers(actor_obj, target_obj_chk or {}, ranged=False)
                allow_sneak = bool(body.get("sneak_attack")) and (
                    ally_near_target or srv_mods.get("advantage") or can_reckless
                )
                atk_args = {
                    "attacker": req_actor,
                    "target": target_name,
                    "weapon": str(body.get("weapon") or "").strip(),
                    "slot": slot_param or "action",
                    "advantage": False,
                    "disadvantage": bool(body.get("disadvantage")),
                    "two_handed": bool(body.get("two_handed")),
                    "offhand": bool(body.get("offhand")),
                    "flanking": False,
                    "cover": "none",
                    "sneak_attack": allow_sneak,
                    "reckless": can_reckless,
                    "consume_use": False,
                    "consume_inspiration": bool(body.get("consume_inspiration")),
                    "request_id": str(body.get("request_id") or "").strip(),
                }
                try:
                    if body.get("smite_slot") not in (None, "", 0):
                        atk_args["smite_slot"] = _parse_int_field(body["smite_slot"], "smite_slot", low=1, high=9)
                except _HttpError as exc:
                    return error_response(exc.message, exc.status, exc.code)
            # 自动从 veil-map 读取棋子距离与近战威胁
            if apos and tpos and ("range_distance_ft" not in atk_args):
                from dnd5e_plugin.combat_actions import diagonal_rule_of

                diag_rule = diagonal_rule_of(room_info=info)
                atk_args["range_distance_ft"] = _cell_distance_ft(apos, tpos, 5, diagonal_rule=diag_rule)
                actor_side = str(actor_obj.get("side") or ("player" if actor_obj.get("is_player") else "enemy"))
                threatened = any(
                    isinstance(other, dict)
                    and oname != req_actor
                    and not other.get("dead")
                    and not other.get("unconscious")
                    and str(other.get("side") or ("player" if other.get("is_player") else "enemy")) != actor_side
                    and (positions.get(oname) or positions.get(oname.casefold())) is not None
                    and _cell_distance_ft(
                        apos,
                        positions.get(oname) or positions.get(oname.casefold()),
                        5,
                        diagonal_rule=diag_rule,
                    ) <= 5
                    for oname, other in (combat_now.get("combatants") or {}).items()
                )
                if threatened:
                    atk_args["ranged_in_melee"] = True
            res = combat_api.attack_combatant(atk_args, context)
            if res.get("error"):
                return error_response(str(res["error"]), 400, str(res.get("code") or "dnd5e.attack_failed"))
            vis = res.get("visible_message")
            if isinstance(vis, dict):
                _emit_combat_chat_messages(room_dir, room_id, [vis])
            elif res.get("status") == "awaiting_reaction" and res.get("summary"):
                _emit_combat_chat_messages(
                    room_dir, room_id, [{"type": "system", "sender_name": "反应窗口", "content": str(res["summary"])}]
                )
            summary = str(res.get("summary") or "")
            combat_after_atk: dict[str, Any] | None = combat_now
            if res.get("status") != "awaiting_reaction" or matched_oa_idx is not None:
                c_saved_atk: dict[str, Any] | None = None
                with room_lock(room_dir):
                    c_after = combat_api.load_combat(context)
                    if c_after:
                        if matched_oa_idx is not None and isinstance(c_after.get("pending_opportunity_attacks"), list):
                            oas = c_after["pending_opportunity_attacks"]
                            if 0 <= matched_oa_idx < len(oas):
                                oas.pop(matched_oa_idx)
                        if res.get("status") != "awaiting_reaction":
                            record_pending_narration(
                                c_after,
                                {
                                    "kind": "attack",
                                    "attacker": req_actor,
                                    "target": target_name,
                                    "weapon": str(res.get("weapon") or ""),
                                    "hit": bool(res.get("success")),
                                    "critical": bool(res.get("critical")),
                                    "damage": (res.get("damage") or {}).get("effective", 0) if isinstance(res.get("damage"), dict) else 0,
                                    "damage_type": (res.get("damage") or {}).get("damage_type", "") if isinstance(res.get("damage"), dict) else "",
                                    "summary": summary,
                                    "cues": res.get("cues") or {},
                                },
                            )
                        combat_api.save_combat(context, c_after, defer_post_hooks=True)
                        c_saved_atk = c_after
                if c_saved_atk is not None:
                    combat_api.broadcast_and_run_combat_hooks(context, c_saved_atk)
                    combat_after_atk = c_saved_atk
            resp_atk = {
                "result": {k: v for k, v in res.items() if k != "visible_message"},
                "options": _options_response_payload(room_dir, room_id, info),
                "ai_dm_handoff": _build_ai_dm_handoff(
                    kind="attack",
                    summary=summary,
                    ai_enabled=ai_on,
                    cues=res.get("cues") if isinstance(res.get("cues"), dict) else None,
                    awaiting=res.get("awaiting") if res.get("status") == "awaiting_reaction" else None,
                ),
            }
            return success_response(
                _redact_combat_payload_for_viewer(resp_atk, is_manager=manager, combat=combat_after_atk),
                "Attack resolved",
            )

        if kind == "spell":
            spell_id = str(body.get("spell") or "").strip()
            if not spell_id:
                return error_response("请选择要施放的法术。", 400, "dnd5e.missing_spell")
            targets = body.get("targets")
            if isinstance(targets, str):
                targets = [targets] if targets.strip() else []
            elif not isinstance(targets, list):
                single = str(body.get("target") or "").strip()
                targets = [single] if single else []
            sp_args: dict[str, Any] = {
                "caster": req_actor,
                "spell": spell_id,
                "targets": targets,
                "advantage": bool(body.get("advantage")) if manager else False,
                "disadvantage": bool(body.get("disadvantage")),
                "request_id": str(body.get("request_id") or "").strip(),
            }
            if body.get("slot_level") not in (None, ""):
                try:
                    sp_args["slot_level"] = _parse_int_field(body["slot_level"], "slot_level", low=0, high=9)
                except _HttpError as exc:
                    return error_response(exc.message, exc.status, exc.code)
            sec_targets = body.get("secondary_targets")
            if isinstance(sec_targets, list) and sec_targets:
                sp_args["secondary_targets"] = [str(item).strip() for item in sec_targets if str(item or "").strip()]
            res = spell_tools.cast_spell(sp_args, context)
            if res.get("error"):
                return error_response(str(res["error"]), 400, str(res.get("code") or "dnd5e.spell_failed"))
            dmsgs = res.get("direct_messages") if isinstance(res.get("direct_messages"), list) else []
            summary = str(res.get("summary") or f"{req_actor} 施放 {spell_id}。")
            if dmsgs:
                _emit_combat_chat_messages(room_dir, room_id, dmsgs)
            else:
                _emit_combat_chat_messages(
                    room_dir,
                    room_id,
                    [
                        {
                            "type": "system" if res.get("status") in {"awaiting_reaction", "awaiting_save"} else "dice",
                            "sender_name": "施法中断" if res.get("status") in {"awaiting_reaction", "awaiting_save"} else "法术结算",
                            "content": summary,
                        }
                    ],
                )
            awaiting = res.get("awaiting") if res.get("status") in {"awaiting_reaction", "awaiting_save"} else None
            combat_after_sp: dict[str, Any] | None = combat_now
            if not awaiting:
                dmg_rows = [r for r in (res.get("damage") or []) if isinstance(r, dict)]
                heal_rows = [r for r in (res.get("healing") or []) if isinstance(r, dict)]
                c_saved_sp: dict[str, Any] | None = None
                with room_lock(room_dir):
                    c_after = combat_api.load_combat(context)
                    if c_after:
                        record_pending_narration(
                            c_after,
                            {
                                "kind": "spell",
                                "attacker": req_actor,
                                "target": targets[0] if targets else req_actor,
                                "spell": spell_id,
                                "damage": sum(int(r.get("effective", r.get("amount", 0)) or 0) for r in dmg_rows),
                                "healing": sum(int(r.get("healed", r.get("amount", 0)) or 0) for r in heal_rows),
                                "damage_type": str((dmg_rows[0] if dmg_rows else {}).get("damage_type") or ""),
                                "summary": summary,
                                "cues": res.get("cues") or {},
                            },
                        )
                        combat_api.save_combat(context, c_after, defer_post_hooks=True)
                        c_saved_sp = c_after
                if c_saved_sp is not None:
                    combat_api.broadcast_and_run_combat_hooks(context, c_saved_sp)
                    combat_after_sp = c_saved_sp
            resp_sp = {
                "result": {k: v for k, v in res.items() if k != "direct_messages"},
                "options": _options_response_payload(room_dir, room_id, info),
                "ai_dm_handoff": _build_ai_dm_handoff(
                    kind="spell",
                    summary=summary,
                    ai_enabled=ai_on,
                    cues=res.get("cues") if isinstance(res.get("cues"), dict) else None,
                    awaiting=awaiting,
                ),
            }
            return success_response(
                _redact_combat_payload_for_viewer(resp_sp, is_manager=manager, combat=combat_after_sp),
                "Spell cast resolved",
            )

        if kind in {"tactical", "feature"}:
            c_saved_tac: dict[str, Any] | None = None
            with room_lock(room_dir):
                combat = combat_api.load_combat(context)
                if not combat:
                    return error_response("当前没有进行中的战斗。", 409, "dnd5e.no_combat")
                order_l = combat.get("order") or []
                turn_l = int(combat.get("turn") or 0)
                cur_name_l = str(order_l[turn_l]) if 0 <= turn_l < len(order_l) else ""
                req_actor_l = str(body.get("actor") or cur_name_l).strip()
                if req_actor_l != cur_name_l and not manager:
                    return error_response("当前不是你的回合。", 409, "dnd5e.not_your_turn")
                actor = combat_api.resolve_combatant(combat, req_actor_l)
                if actor is None:
                    return error_response(f"战斗中找不到行动者“{req_actor_l}”。", 400, "dnd5e.unknown_actor")
                if not manager and str(actor.get("user_id") or "") != viewer_id:
                    return error_response("当前不是你的回合。", 403, "dnd5e.not_your_turn")
                target_name = str(body.get("target") or "").strip()
                target = combat_api.resolve_combatant(combat, target_name) if target_name else None
                if target_name and target is None:
                    return error_response(f"战斗中找不到目标“{target_name}”。", 400, "dnd5e.unknown_target")
                actor_card = combat_api.player_card(actor, context)
                target_card = combat_api.player_card(target, context) if target else None
                settings = combat_api.combat_settings(context, info)
                ruleset = combat_api.combat_ruleset(combat, settings)
                if kind == "feature":
                    fid = str(body.get("feature") or body.get("id") or "").strip()
                    try:
                        amt = _parse_int_field(body["amount"], "amount", low=1, high=1000) if body.get("amount") not in (None, "") else None
                    except _HttpError as exc:
                        return error_response(exc.message, exc.status, exc.code)
                    res = execute_class_feature(
                        combat,
                        actor,
                        fid,
                        target=target,
                        amount=amt,
                        mode=str(body.get("mode") or ""),
                        actor_card=actor_card,
                        rng=combat_api.roll_die,
                    )
                else:
                    aid = str(body.get("action") or body.get("id") or "").strip()
                    res = execute_tactical_action(
                        combat,
                        actor,
                        aid,
                        target=target,
                        mode=str(body.get("mode") or ""),
                        trigger=str(body.get("trigger") or ""),
                        readied_action=str(body.get("readied_action") or ""),
                        item=str(body.get("item") or ""),
                        slot=str(body.get("slot") or ""),
                        allow_bonus_override=manager,
                        actor_card=actor_card,
                        target_card=target_card,
                        effects_engine=getattr(ruleset, "effects", None),
                        rng=combat_api.roll_die,
                    )
                if res.get("error"):
                    return error_response(str(res["error"]), 400, "dnd5e.action_failed")
                summary = str(res.get("summary") or "")
                if summary:
                    combat_api.append_log(combat, summary, context)
                if actor.get("is_player"):
                    combat_api.persist_player_state(context, actor)
                    if isinstance(res.get("consumed_item"), dict) and isinstance(actor_card, dict):
                        _persist_consumed_equipment(room_dir, actor, actor_card)
                if target is not None and target is not actor and target.get("is_player"):
                    combat_api.persist_player_state(context, target)
                heal_amt = (res.get("healing") or {}).get("amount", 0) if isinstance(res.get("healing"), dict) else 0
                record_pending_narration(
                    combat,
                    {
                        "id": f"tac-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}",
                        "kind": kind,
                        "action": res.get("feature") or res.get("action") or "",
                        "attacker": req_actor_l,
                        "target": str((target or actor).get("name") or req_actor_l),
                        "healing": heal_amt,
                        "hit": bool(res.get("success", True)),
                        "summary": summary,
                        "cues": res.get("cues") or {},
                    },
                )
                combat_api.save_combat(context, combat, defer_post_hooks=True)
                c_saved_tac = combat
            if c_saved_tac is not None:
                combat_api.broadcast_and_run_combat_hooks(context, c_saved_tac)
            if summary:
                _emit_combat_chat_messages(
                    room_dir,
                    room_id,
                    [{"type": "dice" if (res.get("roll") or res.get("contest") or res.get("healing")) else "system", "sender_name": "战术动作" if kind == "tactical" else "职业特性", "content": summary}],
                )
            resp_tac = {
                "result": res,
                "options": _options_response_payload(room_dir, room_id, info),
                "ai_dm_handoff": _build_ai_dm_handoff(
                    kind=kind,
                    summary=summary,
                    ai_enabled=ai_on,
                    cues=res.get("cues") if isinstance(res.get("cues"), dict) else None,
                ),
            }
            return success_response(
                _redact_combat_payload_for_viewer(resp_tac, is_manager=manager, combat=c_saved_tac),
                "Action resolved",
            )

        return error_response(f"不支持的动作类型：{kind}", 400, "dnd5e.unsupported_kind")

    return combat_options, combat_policy, combat_action
