"""KP 触发器目录注入与自动揭示（都在「服务端事实」这一侧）。

两个出口：

- :func:`build_trigger_directive`：把当前地点的触发器整理成一段给 KP 看的目录
  （id + 名字 + 命中方式），让模型知道「能用工具取到什么」，而不是凭空发明线索。
- :func:`auto_reveal_triggers`：进入地点 / 拿到物品 / 检定成功这三类硬条件由服务端
  自己判定并揭示，不依赖模型的自觉；软条件（自然语言备注、关键词、线索、时钟、
  NPC 态度）只进目录，仍由 KP 用 ``trigger.request`` 取。

房间房规
========

- ``kp_context_injection``：``full`` / ``lean`` / ``off``。``off`` 是「完全回到旧行为」
  的逃生舱——目录不注入、自动揭示也不执行，提示词与行为逐字回到引入本模块之前。
- ``kp_trigger_auto``：``on`` / ``off``。只关自动揭示，目录照旧注入。

本模块不读配置、不取时间、不读文件：房规与运行态都由调用方传入，同一组入参
产出同一段文本 / 同一批揭示结果。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from trpg_server.agents.kp_narration import resolve_kp_narration_settings
from trpg_server.agents.narrative.logger import log_event
from trpg_server.agents.narrative.publisher import publish_hits

KP_TRIGGER_AUTO_LEVELS = ("on", "off")

DEFAULT_KP_TRIGGER_AUTO = "on"

# 目录档位：复用 `kp_context_injection` 的三档语义，不从别的开关再派生一套。
TRIGGER_DIRECTIVE_LEVELS = ("full", "lean", "off")

# 目录条目上限：目录每轮都进提示词，触发器多的剧本不能把输入 token 撑爆。
TRIGGER_DIRECTIVE_LIMIT = 40

# 自动揭示在消息元数据里的 `reveal_source`，与手动/工具触发的来源区分开。
AUTO_REVEAL_SOURCE = "auto"

_AUTO_HINTS = {
    "enter": "进入本地点时自动揭示",
    "item": "拿到对应物品后自动揭示",
    "check": "检定成功后自动揭示",
}

_BINDING_HINTS = {
    "manual": "玩家做出对应动作时用 trigger.request 取",
    "interaction": "对象互动检定成功后用 trigger.request 取",
    "clue": "线索揭示后用 trigger.request 取",
    "npc": "NPC 状态变化后用 trigger.request 取",
    "event": "事件发生后用 trigger.request 取",
    "clock": "时钟到达阈值后用 trigger.request 取",
}

_FULL_HEADER = (
    "【触发器目录】（玩家看不到这一段。下面登记的是本地点可用的资料与线索；"
    "未登记的不要凭空发明）"
)

_LEAN_HEADER = "【触发器目录·精简】（只有 id 与名字，玩家看不到这一段）"

_FULL_FOOTER = (
    "说明：标注「自动揭示」的条目由系统在条件满足时直接发给玩家，不需要你调用工具；"
    "其余条目只能在条件成立后调用 trigger.request(trigger_id) 取，被拒说明条件未满足，"
    "不得改写为已触发，也不得把未取到的内容当已知事实叙述。"
)

_AUTO_OFF_FOOTER = (
    "说明：自动揭示已关闭，所有条目都要在条件成立后自行用 trigger.request(trigger_id) 取；"
    "被拒说明条件未满足，不得改写为已触发。"
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_choice(value: Any, levels: tuple[str, ...], default: str) -> str:
    candidate = _text(value).lower()
    return candidate if candidate in levels else default


def resolve_kp_trigger_settings(house_rules: Any) -> dict[str, Any]:
    """把房间房规解析成「目录档位 + 是否自动揭示」。

    ``kp_context_injection == "off"`` 时自动揭示也被强制关掉：那个档位承诺的是
    「完全回到旧行为」，只关一半会留下没人预期的副作用。

    Args:
        house_rules: 房间 house_rules（扁平视图）；``None`` 或非字典按未配置处理。

    Returns:
        ``{"context": "full"|"lean"|"off", "auto": bool}``。
    """
    rules = house_rules if isinstance(house_rules, dict) else {}
    narration = resolve_kp_narration_settings(rules)
    level = _normalize_choice(narration.get("context_injection"), TRIGGER_DIRECTIVE_LEVELS, "full")
    choice = _normalize_choice(rules.get("kp_trigger_auto"), KP_TRIGGER_AUTO_LEVELS, DEFAULT_KP_TRIGGER_AUTO)
    return {"context": level, "auto": level != "off" and choice == "on"}


def fired_trigger_ids(narrative: Any) -> set[str]:
    """已揭示过的触发器 id 集合（读运行态 ``trigger_fires``，不读触发器正文）。"""
    state = narrative if isinstance(narrative, Mapping) else {}
    fires = state.get("trigger_fires")
    if not isinstance(fires, Mapping):
        return set()
    result: set[str] = set()
    for key, entry in fires.items():
        identifier = _text(key)
        if not identifier:
            continue
        if isinstance(entry, Mapping) and _int(entry.get("count"), 0) <= 0:
            continue
        result.add(identifier)
    return result


def _relevant_here(spec: Mapping[str, Any], location_id: str | None) -> bool:
    """进入类触发器只在它所属地点出现；其余绑定没有地点语义，一律保留。"""
    binding = spec.get("binding") if isinstance(spec.get("binding"), Mapping) else {}
    if _text(binding.get("kind")) != "enter":
        return True
    expected = _text(binding.get("location_id"))
    if not expected or not location_id:
        return True
    return expected == _text(location_id)


def _hint(spec: Mapping[str, Any], *, fired: bool, auto_enabled: bool) -> str:
    if fired and spec.get("once", True):
        return "已揭示（不要重复请求）"
    if spec.get("needs_review"):
        return "条件未结构化，需要人工判断；不确定就不要揭示"
    auto_kind = _text(spec.get("auto_kind"))
    if spec.get("auto") and auto_kind:
        if not auto_enabled:
            return "条件成立后自行用 trigger.request 取（自动揭示已关闭）"
        return _AUTO_HINTS.get(auto_kind, "条件成立时自动揭示")
    binding = spec.get("binding") if isinstance(spec.get("binding"), Mapping) else {}
    return _BINDING_HINTS.get(_text(binding.get("kind")), "条件满足后用 trigger.request 取")


def build_trigger_directive(
    specs: Iterable[Mapping[str, Any]] | None,
    *,
    level: str = "full",
    auto: bool = True,
    fired_ids: Iterable[str] | None = None,
    location_id: str | None = None,
    limit: int = TRIGGER_DIRECTIVE_LIMIT,
) -> str:
    """把归一化后的触发器拼成给 KP 看的目录表。

    触发器正文、附件、条件里的具体线索都不进目录：目录只回答「有什么、怎么取」，
    正文只能通过 ``trigger.request`` 拿，避免模型提前把没解锁的内容说出去。

    Args:
        specs: ``narrative/triggers.py`` 归一化后的触发器列表。
        level: ``full``（带命中方式）/ ``lean``（只有 id 与名字）/ ``off``（不注入）。
        auto: 自动揭示是否开启；关闭时限目文案改成「自己用工具取」，不说谎。
        fired_ids: 已揭示的触发器 id，用于标注「不要重复请求」。
        location_id: 当前地点；用于过滤不属于这里的进入类触发器。
        limit: 目录条目上限，超出时截断并附一行说明。

    Returns:
        多行中文文本；``off``、未知档位或没有可用触发器时返回空串，
        调用方据此保持旧提示词逐字不变。
    """
    choice = _text(level).lower()
    if choice not in ("full", "lean"):
        return ""
    fired = {str(item) for item in (fired_ids or ()) if _text(item)}
    kept = [
        spec
        for spec in (specs or ())
        if isinstance(spec, Mapping)
        and spec.get("enabled", True)
        and _text(spec.get("id"))
        and _relevant_here(spec, location_id)
    ]
    if not kept:
        return ""
    kept.sort(key=lambda spec: (-_int(spec.get("priority"), 0), _text(spec.get("id"))))
    cap = max(1, _int(limit, TRIGGER_DIRECTIVE_LIMIT))
    visible = kept[:cap]
    lines = [_LEAN_HEADER if choice == "lean" else _FULL_HEADER]
    for spec in visible:
        identifier = _text(spec.get("id"))
        label = _text(spec.get("label")) or identifier
        if choice == "lean":
            lines.append(f"- {identifier}｜{label}")
        else:
            lines.append(f"- {identifier}｜{label}｜{_hint(spec, fired=identifier in fired, auto_enabled=auto)}")
    if len(kept) > len(visible):
        lines.append(f"（另有 {len(kept) - len(visible)} 条未列出，需要时用 trigger.request 按 id 取）")
    if choice == "full":
        lines.append(_FULL_FOOTER if auto else _AUTO_OFF_FOOTER)
    return "\n".join(lines)


def auto_reveal_reason(spec: Mapping[str, Any] | None, evidence: Mapping[str, Any] | None = None) -> str:
    """把命中的服务端证据压成一行「因为什么」。

    形状固定为 ``enter:<地点>`` / ``item:<物品>`` / ``check:<技能>=<结果>``，
    日志与消息元数据都用它回答「因为什么命中哪一条」。
    """
    data = evidence if isinstance(evidence, Mapping) else {}
    source = spec if isinstance(spec, Mapping) else {}
    kind = _text(data.get("auto_kind")) or _text(source.get("auto_kind"))
    if kind == "item":
        target = _text(data.get("item"))
        return f"item:{target}" if target else "item"
    if kind == "check":
        skill = _text(data.get("skill"))
        result = _text(data.get("result")) or "success"
        return f"check:{skill}={result}" if skill else f"check:{result}"
    if kind == "enter":
        where = _text(data.get("location_id"))
        suffix = "(first_time)" if data.get("first_time") else ""
        return f"enter:{where}{suffix}" if where else "enter"
    return kind or "auto"


def auto_reveal_triggers(
    runtime: Any,
    *,
    location_id: str | None = None,
    first_time: bool | None = None,
    pc: str | None = None,
    audience: str = "player",
) -> dict[str, Any]:
    """按服务端事实自动揭示触发器，并把消息交给调用方并入 ``direct_messages``。

    只揭示硬条件（``auto_kind`` 为 ``enter`` / ``item`` / ``check``）的触发器；
    求值、一次性、冷却与可见性全部复用 ``TriggerResolver``，这里不重复实现判定。

    Args:
        runtime: ``NarrativeRuntime``（需要 ``resolver`` / ``record_batch`` / ``narrative``）。
        location_id: 当前地点；缺省取运行态位置。
        first_time: 本轮是否是首次进入该地点；``None`` 表示未知，不参与过滤。
        pc: 触发者 PC id（``once_scope=pc`` 用）。
        audience: 消息受众；默认 ``player``，``kp_only`` 触发器因此被挡下。

    Returns:
        ``{"triggers_fired": [...], "direct_messages": [...], "trigger_denied": [...],
        "reasons": {trigger_id: reason}}``；没有命中时除 ``trigger_denied`` 外都是空的。
    """
    resolver = runtime.resolver()
    hits, denied = resolver.auto_hits(
        location_id=location_id,
        first_time=first_time,
        pc=pc,
        audience=audience,
    )
    if not hits:
        return {"triggers_fired": [], "direct_messages": [], "trigger_denied": denied, "reasons": {}}

    reasons = {hit.trigger_id: auto_reveal_reason(hit.spec, getattr(hit, "evidence", None)) for hit in hits}
    where = _text(location_id) or _text(getattr(runtime, "location_id", ""))
    messages = publish_hits(
        hits,
        binding={"location_id": where},
        source=AUTO_REVEAL_SOURCE,
        audience=audience,
        reasons=reasons,
    )
    if getattr(runtime, "room_dir", None) is not None:
        runtime.record_batch(
            [
                {
                    "kind": "trigger_fire",
                    "trigger_id": hit.trigger_id,
                    "pc": _text(pc) or None,
                    "check_id": hit.check_id,
                    "group": hit.group,
                    "source": AUTO_REVEAL_SOURCE,
                }
                for hit in hits
            ],
            summary="自动揭示 " + "、".join(hit.trigger_id for hit in hits),
        )
    # 逐条记录「因为什么命中哪一条」：trigger_id + reason 是这一行的两个必填字段，
    # auto_kind / location_id 只是同一条证据的可选展开。
    turn = resolver.turn
    room = _text(getattr(runtime, "room_id", ""))
    for hit in hits:
        log_event(
            "trigger.auto_reveal",
            room_id=room,
            turn=turn,
            trigger_id=hit.trigger_id,
            reason=reasons[hit.trigger_id],
            auto_kind=_text(hit.spec.get("auto_kind")),
            location_id=where,
            pc=_text(pc),
        )
    return {
        "triggers_fired": [hit.trigger_id for hit in hits],
        "direct_messages": messages,
        "trigger_denied": denied,
        "reasons": reasons,
    }


__all__ = [
    "AUTO_REVEAL_SOURCE",
    "DEFAULT_KP_TRIGGER_AUTO",
    "KP_TRIGGER_AUTO_LEVELS",
    "TRIGGER_DIRECTIVE_LEVELS",
    "TRIGGER_DIRECTIVE_LIMIT",
    "auto_reveal_reason",
    "auto_reveal_triggers",
    "build_trigger_directive",
    "fired_trigger_ids",
    "resolve_kp_trigger_settings",
]
