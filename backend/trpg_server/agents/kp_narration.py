"""KP 叙述指令拼装（纯文本，无 IO、无时间戳、不读配置）。

对应三档房间房规（定义见 ``room_ops/constants.py``）：

- ``kp_context_injection``：``full`` / ``lean`` / ``off``，决定场景原文与叙述指令是否注入。
- ``kp_narration_fidelity``：``strict`` / ``balanced`` / ``loose`` / ``free``，决定能写多少剧本没写的东西。
- ``kp_narration_verbosity``：``concise`` / ``standard`` / ``immersive``，决定篇幅上限。

本模块只做字符串拼装：同一组入参永远产出同一段文本，因此可以安全地放进
可缓存的静态提示前缀（不要在这里读文件、取时间或读配置）。
"""
from __future__ import annotations

from typing import Any

KP_CONTEXT_INJECTION_LEVELS = ("full", "lean", "off")

KP_NARRATION_FIDELITY_LEVELS = ("strict", "balanced", "loose", "free")

KP_NARRATION_VERBOSITY_LEVELS = ("concise", "standard", "immersive")

# 默认值必须让「没配置过这些开关的老房间」走新行为：注入原文 + 平衡忠实度 + 标准浓度。
DEFAULT_KP_CONTEXT_INJECTION = "full"

DEFAULT_KP_NARRATION_FIDELITY = "balanced"

DEFAULT_KP_NARRATION_VERBOSITY = "standard"

# 场景原文注入上限：静态层不是全文阅读器。超过 SCENE_CONTENT_LIMIT 的场景只放开头
# SCENE_CONTENT_HEAD 字，其余交给 room.get_scenario_module 分页读取。
SCENE_CONTENT_LIMIT = 6000

SCENE_CONTENT_HEAD = 2500


def scene_content_truncation_note(total_chars: int) -> str:
    """超长场景的截断说明行；与注入正文一起进入静态层。"""
    return f"（本场景原文共 {int(total_chars)} 字，其余请用 room.get_scenario_module 读取）"


def _normalize_choice(value: Any, levels: tuple[str, ...], default: str) -> str:
    candidate = str(value or "").strip().lower()
    return candidate if candidate in levels else default


def resolve_kp_narration_settings(house_rules: Any) -> dict[str, str]:
    """把房间房规解析成三档叙述设置。

    未配置（老房间）或取值非法时一律退回默认 ``full`` / ``balanced`` / ``standard``，
    因此新功能对历史房间默认生效，不需要重新保存房规。

    Args:
        house_rules: 房间 house_rules（扁平视图）；``None`` 或非字典按未配置处理。

    Returns:
        形如 ``{"context_injection": "full", "fidelity": "balanced", "verbosity": "standard"}``。
    """
    rules = house_rules if isinstance(house_rules, dict) else {}
    return {
        "context_injection": _normalize_choice(
            rules.get("kp_context_injection"),
            KP_CONTEXT_INJECTION_LEVELS,
            DEFAULT_KP_CONTEXT_INJECTION,
        ),
        "fidelity": _normalize_choice(
            rules.get("kp_narration_fidelity"),
            KP_NARRATION_FIDELITY_LEVELS,
            DEFAULT_KP_NARRATION_FIDELITY,
        ),
        "verbosity": _normalize_choice(
            rules.get("kp_narration_verbosity"),
            KP_NARRATION_VERBOSITY_LEVELS,
            DEFAULT_KP_NARRATION_VERBOSITY,
        ),
    }


_OUTPUT_STRUCTURE = """【叙述指令·输出结构】
- 回复必须拆块，块首标记沿用既有协议：【旁白】与【NPC:名字】。不要自创其它块前缀。
- 一个【旁白】块只推进一个信息单元（看到的 / 听到的 / 发生的），不要在一段里塞两件事。
- 【NPC:名字】块：台词最多 40 字，台词后面可以跟一个动作或表情；同一个 NPC 一轮最多 2 块。
- 不复述上一轮已经写过的环境，不复述玩家刚说的话。
- 检定 / 伤害 / 理智结果由工具渲染，正文不要重述骰点，也不要重复工具已经写出的结果。
- 只有转场（首次进入场景、章节结束、重大揭示）才允许 4–6 块，其余情况 1–3 块。
- 不要模仿自己上一轮回复的篇幅：上一轮写多长与这一轮无关，按本轮剧情需要写。"""

_FIDELITY_RULES = {
    "strict": """【忠实度·strict】只写剧本已经写明的部分。
- 可以写：剧本写明的地点、NPC、物品、线索，以及它们之间已写明的因果。
- 不可以写：剧本没写的地点、NPC、门、脚印、血迹、尸体、物品、可调查对象。
- 玩家去看剧本没写的地方时，写“你没有看到更多”，或要求一次感知类检定后再给结果。
- 氛围可以扩写，线索不能编。""",
    "balanced": """【忠实度·balanced】（默认档）
- 可以写：天气、光线、气味、声音、质感，NPC 的表情与语气，以及不承载信息的纯环境细节。
- 不可以写：剧本没写的地点、门、脚印、血迹、尸体、名字、物品、可调查对象，也不要凭空加入剧本没有的 NPC。
- 玩家追问剧本没写的线索时，写“你没有看到更多”，或要求一次感知类检定后再给结果。
- 氛围可以扩写，线索不能编。""",
    "loose": """【忠实度·loose】
- 可以写：为衔接剧情补写的小道具、环境细节、次要 NPC 的反应。
- 不可以写：新增主线线索、改动剧本既定事实、改动已写明的 NPC 身份或动机。
- 补写的东西只能服务衔接，不能成为新的调查目标。
- 氛围可以扩写，线索不能编。""",
    "free": """【忠实度·free】允许即兴支线。
- 可以写：剧本之外的支线、路人 NPC、临时场景，只要不推翻已发生的事实。
- 不可以写：推翻已经发生的叙事、已确立的 NPC 关系、剧本写明的结局条件。
- 即兴支线要收得回来；玩家长时间偏离主线时，用场景里的既定线索把他们引回去。
- 氛围可以扩写，线索不能编。""",
}

_VERBOSITY_RULES = {
    "concise": "【浓度·concise】旁白每块 ≤2 句；每轮 1–2 块；NPC 台词 ≤30 字。",
    "standard": "【浓度·standard】（默认档）旁白每块 ≤3 句；每轮 2–3 块；NPC 台词 ≤40 字。",
    "immersive": "【浓度·immersive】旁白每块 ≤4 句；每轮 3–5 块；NPC 台词 ≤50 字；仍然一块只推进一个信息单元。",
}

# few-shot：两段示例都演示「分块」与「一块只推进一个信息单元」，不绑定任何具体剧本。
# 两段一起给是有意的：示例只示范分块方式，篇幅上限仍以上面的浓度档为准（否则弱模型
# 会照着标准档的字数写，把 concise 档撑回原样）。
_FEW_SHOT_EXAMPLES = """（以下示例只示范分块方式，篇幅上限以上面的浓度档为准）
【标准档示例】
玩家：我推开阅览室的门往里看。
【旁白】门轴发出一声干涩的吱呀，台灯把桌面照出一小块暖黄。
【旁白】旧纸和煤烟的味道浮在空气里，窗玻璃上有细密的雨痕。
【NPC:老人】“这么晚了，先生。”（他把手里的报纸压回桌面。）

【简洁档示例】（immersive 复用标准档示例）
玩家：我问他昨晚几点关门。
【旁白】老人把台灯往你这边推了推，没有立刻回答。
【NPC:老人】“十点。”（他的视线落在桌角。）"""


def build_narration_directive(fidelity: str, verbosity: str) -> str:
    """拼装 KP 叙述指令：输出结构 + 忠实度档 + 浓度档 + few-shot。

    这段文本是给弱模型看的硬规则，因此每档都写成「可以写 / 不可以写」的判定式，
    而不是风格描述。

    Args:
        fidelity: ``strict`` / ``balanced`` / ``loose`` / ``free``；非法值按 ``balanced``。
        verbosity: ``concise`` / ``standard`` / ``immersive``；非法值按 ``standard``。

    Returns:
        可直接追加进系统提示的多行中文文本。
    """
    fidelity_key = _normalize_choice(fidelity, KP_NARRATION_FIDELITY_LEVELS, DEFAULT_KP_NARRATION_FIDELITY)
    verbosity_key = _normalize_choice(verbosity, KP_NARRATION_VERBOSITY_LEVELS, DEFAULT_KP_NARRATION_VERBOSITY)
    return "\n".join(
        [
            _OUTPUT_STRUCTURE,
            _FIDELITY_RULES[fidelity_key],
            _VERBOSITY_RULES[verbosity_key],
            _FEW_SHOT_EXAMPLES,
        ]
    )


def build_scene_directive(scene_title: str, has_full_text: bool) -> str:
    """告诉模型「当前场景」这一段提示词是什么、该怎么用。

    Args:
        scene_title: 当前场景标题；空串时只输出档位说明。
        has_full_text: 本轮静态层是否真的带了场景原文。

    Returns:
        两行左右的中文指令。
    """
    title = str(scene_title or "").strip()
    label = "剧本原文" if has_full_text else "仅摘要"
    header = f"【当前场景（{label}）{f'·{title}' if title else ''}】"
    if has_full_text:
        body = "本段是 KP 唯一的事实来源；摘要只是索引。玩家看不到这里的内容，只写他们能感知到的部分。"
    else:
        body = (
            "本轮只有场景摘要，摘要只是索引、不是事实；需要正文时用 room.get_scenario_module "
            "按 scene_id 读取，再按原文叙事。"
        )
    return f"{header}\n{body}"


def build_kp_directive_block(
    house_rules: Any,
    *,
    scene_title: str | None = None,
    has_full_text: bool = False,
    freeform: bool = False,
) -> str:
    """按房间房规产出要拼进系统提示的完整叙述指令块。

    ``kp_context_injection == "off"`` 时整块为空串——这是「完全回到旧行为」的开关，
    调用方拿到空串就什么都不要追加。

    Args:
        house_rules: 房间 house_rules（扁平视图，可为空）。
        scene_title: 当前场景标题；``None`` 表示本轮没有场景（没有剧本 / 直接导入剧本），
            此时不产出场景段落。
        has_full_text: 静态层是否带了场景原文。
        freeform: 无剧本房间。沙盒房间与剧本无关，"忠实度"应当按 ``free`` 处理，
            否则默认的 ``balanced`` 会禁止 KP 创建任何地点与 NPC。

    Returns:
        多行中文指令；``off`` 档返回空串。
    """
    settings = resolve_kp_narration_settings(house_rules)
    if settings["context_injection"] == "off":
        return ""
    fidelity = "free" if freeform else settings["fidelity"]
    parts = [build_narration_directive(fidelity, settings["verbosity"])]
    # 场景段落只在本轮真的拿到场景信息时出现：直接导入的剧本没有场景模块，
    # 提示它去调用 room.get_scenario_module 会指向一个被禁用的工具。
    if scene_title is not None and not freeform:
        parts.append(build_scene_directive(scene_title, has_full_text))
    return "\n\n".join(parts)
