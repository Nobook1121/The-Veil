"""KP 叙述指令拼装（纯文本，无 IO、无时间戳、不读配置）。

对应三档房间房规（定义见 ``room_ops/constants.py``）：

- ``kp_context_injection``：``full`` / ``lean`` / ``off``，决定场景原文与叙述指令是否注入。
- ``kp_narration_fidelity``：``strict`` / ``balanced`` / ``loose`` / ``free``，决定能写多少剧本没写的东西。
- ``kp_narration_verbosity``：``concise`` / ``standard`` / ``immersive``，决定篇幅上限。

除房规档位外，指令块固定包含五段（顺序即拼装顺序，见 ``build_kp_directive_block``）：
段落化输出结构、去 AI 味的用词与句式硬约束、盒装文本（read aloud）逐字复述协议、
检定时机、输出前自检。这些段落都由代码提供、不改 ``data/config/roles/kp.md``。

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

# 叙述指令块（含场景段落）的字符上限。这段文本排在系统提示最末尾，进的是静态前缀，
# provider 的前缀缓存会把它的成本摊到「每个房间档位组合 + 当前场景」上，而不是每轮都付；
# 这个上限的作用是：以后往指令块里追加规则时不会无声地把 full 档的静态前缀撑大。
# 换算口径（中文约 1.5–2 字/token）：4200 字 ≈ 2.1–2.8k token，占 64k 上下文 4% 以内。
# 当前实测：standard 3045 字、immersive 3041、concise 2847、沙盒 2482，留约 1.1k 字余量
# 给后续追加（例如把忠实度档换成更详细的禁编造条款）。
NARRATION_DIRECTIVE_CHAR_BUDGET = 4200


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


_OUTPUT_STRUCTURE = """【叙述指令·自然段落】
1. 用 1–3 个自然段推进本轮局面（转场或重要揭秘可到 4–5 段）；段落间空行分隔，禁止把单句拆成卡片式短条目，也不要用空行把同一自然段切碎。
2. 每段围绕一个焦点展开（一般 3–6 句）：长短句自然错落，先承接玩家动作或眼前局势，再给出具体感官细节与事态变化，像真人守秘人当面讲故事一样连贯。
3. 语音标记沿用 `【旁白】` 与 `【NPC:名字】`，只写在段首，一段一个，不要自创其它前缀；无标记正文按旁白处理。
4. NPC 的神态、小动作与台词揉进同一自然段里，带着角色的脾气、口吻、犹疑或戒心来说话，不要像念说明书；单段只写一轮表态，台词精炼自然。
5. 不要复述玩家刚说的话，不要重复上一轮已经交代过的环境；检定骰点、伤害、理智损失已由工具展示，正文直接演绎其戏剧后果，不要把数字与结果再念一遍。
6. 段落可以干净利落地停在动作结果、NPC 反应或异动出现的瞬间，让玩家自然接招，不必每段都用景物收尾，也不要在结尾塞“你们打算怎么做”或 A/B/C 选项。"""

# 去 AI 味与活人感：精准去除紫文腔/翻译腔/机械清单腔，鼓励自然生动、有节奏的守秘人口吻。
_STYLE_RULES = """【措辞与质感·真人守秘人口吻】
- 禁用 AI 陈词滥调：空气中弥漫着、浮在空气里、不寒而栗、令人窒息、毛骨悚然、死寂一片、这一刻、那一瞬间、与此同时、值得注意的是、不得不说、某种难以言喻、你感到一阵、你意识到、你不禁、你忍不住。
- 去翻译腔与机械清单感：不要写成一串长度雷同的“主谓宾”冷漠物证汇报（如连续五句“A怎么样。B怎么样。C又怎么样。”），要根据当下氛围调整节奏——调查时沉稳清晰、紧绷时简短有力、危机时干脆利落。
- 展示而非替玩家感受：不替玩家下情绪结论（不写「你感到不安」），直接写触发情绪的具体细节（例如「登记簿上你的名字被人用指甲反复划过」）；写气味与声音时落到来源（铁锈、潮木、煤油烟、远处柴油机的低鸣），不套模板。
- 严守线索门控（检定结果绝不白给）：剧本中写明“某某检定成功/困难成功/极难成功表明…”的细节，在尚未真正通过对应检定之前，绝不能提前混进环境描写里！只写肉眼和常理直接可见的表层信息。
- 禁用句式：频繁使用「不是……而是……」「既……又……」「X，然后 Y，然后 Z」排比；一段里多个破折号或省略号；替玩家补写他没有声明的动作或内心戏。"""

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
    "concise": "【浓度·concise】本轮 1–2 段；每段 3–5 句、50–140 字；NPC 单次台词 ≤40 字。",
    "standard": "【浓度·standard】（默认档）本轮 2–3 段；每段 3–6 句、60–200 字；NPC 单次台词 ≤60 字。",
    "immersive": "【浓度·immersive】本轮 3–5 段；每段 4–7 句、80–260 字；NPC 单次台词 ≤80 字。",
}

# few-shot：整段示例，句式取自 CoC7 规则书自带的守秘人示范（克制、具体名词、不解释心理），
# 且刻意不含上面的任何禁用词——示例是模型的文风锚点，比规则更有效。
# 只有一段示例、按浓度档切换：把两份示例同时塞进去会把「简洁」档的字数锚点抬回标准档，
# 也是这一段指令块里最贵的可选内容（降级档就是 concise：示例更短）。
_FEW_SHOT_COMPACT = """玩家：我翻一下他的桌子。
【旁白】抽屉没上锁，一拉就顺着滑轨滚了出来。里头压着一叠发黄的收货单据，边上躺着一把断了齿的铜钥匙；最上面那张单据写着上个月的日期，签收人一栏却被人涂成了一团黑墨，钥匙柄上缠着的布条也已经干硬发脆。
【NPC:旅店老板】他把抹布往肩上一甩，抬眼扫了你一下。“翻够了记得给我归位，那抽屉底下卡着张老账单，别弄丢了。”说完他绕出柜台，顺手把门边那盏灯拧亮了些。"""

_FEW_SHOT_FULL = """玩家：我推门进去看看。
【旁白】门轴先涩涩地卡了一下，随后整扇木门向内让开半尺，带出一股陈年灰尘和煤油混在一起的闷味。屋里比外头亮堂，柜台后头搁着一盏灯罩积灰的油灯，暖黄的光刚好照见门前地板上一道干透的泥痕——从门槛一路拖进柜台里侧，边缘还沾着几枚凌乱的指印。柜台后的椅子空着，桌边半杯茶倒还冒着一点微弱的热气。

玩家：我问他昨晚几点关门。
【NPC:老人】老人把台灯往你这边推了推，没急着答话，浑浊的眼睛先往门外黑漆漆的街口扫了一眼。“十点。”他把手里的旧报纸按回桌面，指节在纸角上停顿了一下，声音压低了半分，“天一黑就没船靠岸了，留着门也没意思。”
【旁白】说话间，柜台上摊开的那本住宿登记簿正好落在灯光下——今天的日期后面原本记着三行名字，最后一行却被人用笔尖重重划穿了纸背。见你的视线落过去，老人不声不响地合上本子压回手肘底下，门口那串风铃在穿堂风里叮当响了半声，随即沉进外头渐浓的夜色里。"""

# 输出前自检：放在指令块最末，模型对末尾短句的遵循度最高。
_SELF_CHECK = """【输出前自检】发出前逐条核对，任何一条不过就重写：
1. 事实与线索门控：写出的地点、人物、物品与痕迹是否都能指回剧本原文、工具结果或玩家声明？有没有把剧本里“检定成功后才揭示”的线索白送出去？
2. 读白与记忆：盒装开场白/朗读文本是否原样保留（若系统已发则不重复）？有没有违背长期记忆或前文已确立的事实？
3. 语感与节奏：读起来是否像真人守秘人在流畅讲故事，没有一句成段、没有禁用 AI 腔、没有重复词句或结尾硬塞选项？
4. 检定裁定：有风险有代价且结果不确定时是否已在本轮直接调用检定工具？无风险环视与显明线索是否直接给出了信息？"""


def _few_shot_examples(verbosity: str) -> str:
    """按浓度档选示例篇幅：concise 用短示例，standard / immersive 用整段示例。

    示例刻意标注为「下限」：旧的拆条协议 + 一句一块的示例把每段句数压成了下界，
    模型照着示例写就变成了一条一句。
    """
    body = _FEW_SHOT_COMPACT if verbosity == "concise" else _FEW_SHOT_FULL
    label = {"concise": "简洁档", "standard": "标准档", "immersive": "沉浸档"}.get(verbosity, "标准档")
    return (
        f"【篇幅下限示范·{label}】（这是下限，不是上限：一段至少这么长，照这个密度写，不要写得更短）\n"
        f"{body}"
    )


def build_narration_directive(fidelity: str, verbosity: str, *, examples: str | None = None) -> str:
    """拼装 KP 叙述指令：段落化结构 + 去 AI 味约束 + 忠实度档 + 浓度档 + few-shot。

    这段文本是给弱模型看的硬规则，因此每档都写成「可以写 / 不可以写」的判定式，
    而不是风格描述。

    Args:
        fidelity: ``strict`` / ``balanced`` / ``loose`` / ``free``；非法值按 ``balanced``。
        verbosity: ``concise`` / ``standard`` / ``immersive``；非法值按 ``standard``。
        examples: 覆盖示例段；``None`` 表示按浓度档选。传空串表示不放示例
            （只由 :func:`build_kp_directive_block` 在超预算降级时使用：示例只是文风锚点，
            上面各档的硬规则仍然完整）。

    Returns:
        可直接追加进系统提示的多行中文文本。
    """
    fidelity_key = _normalize_choice(fidelity, KP_NARRATION_FIDELITY_LEVELS, DEFAULT_KP_NARRATION_FIDELITY)
    verbosity_key = _normalize_choice(verbosity, KP_NARRATION_VERBOSITY_LEVELS, DEFAULT_KP_NARRATION_VERBOSITY)
    example_block = _few_shot_examples(verbosity_key) if examples is None else examples
    lines = [
        _OUTPUT_STRUCTURE,
        _STYLE_RULES,
        _FIDELITY_RULES[fidelity_key],
        _VERBOSITY_RULES[verbosity_key],
    ]
    if example_block:
        lines.append(example_block)
    return "\n".join(lines)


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


# 盒装文本（boxed text / read aloud）：模组作者已经写好念给玩家的成品台本。规则书自带的
# 两个模组示范都用「向玩家朗读或复述：」「对玩家朗读下段内容：」作标记，KP 的默认动作是
# 照读，不是重写成另一种文体。平台此前没有这个概念，导入被当成普通场景摘要处理。
_VERBATIM_PROTOCOL = """【读白协议·盒装文本与导入】
- 剧本模块里出现「向玩家朗读或复述」「对玩家朗读下段内容」「朗读下面的内容」「读给玩家」「盒装文本」「read aloud」时，紧跟其后的段落就是盒装文本：作者已经写好了念给玩家的文本。
- 盒装文本逐字复述：不改写、不压缩、不调换顺序、不合并段落，不添加剧本没写的气味、光线、心情或比喻（盒装文本里的词即使命中上面的禁用词也照念——读者是玩家，原文优先）。唯一允许的改动是按实际队伍落实称谓（通常仍用「你们」）。
- 盒装文本在遇到 KP 侧指令时结束，典型标志是「守秘人笔记」「如果…」「进行…检定」「别忘了…」「调查员可以…」。标志之前的每一段都要念完，标志之后的内容不要再念。
- 盒装文本之外的 KP 侧指令不朗读，转成动作：要求检定的在同一轮直接调用检定工具；要求玩家选择的直接提问；要求掷建卡数值（例如幸运值）的调用对应工具或明确请玩家掷骰。
- 念盒装文本的这一轮不掺自己的氛围描写。念完后玩家需要行动时，只补一段 3–6 句的当前可感知状态，不追加引导问句或选项。
- 盒装文本已由系统发布到聊天里时，本轮不要重复它，也不要改写它；后续引用一律以原文为准。"""

# 检定时机（CoC7 5.1 / 10.6 / 10.8 / 10.11 / 检定规则5）。旧常驻约束把「不要塞选项」
# 扩大成了「不要主动要求检定」，触发权于是落到了玩家措辞上：只有说出技能名才掷骰。
_CHECK_TIMING = """【检定时机】
- 允许并鼓励你主动要求检定，不必等玩家说出技能名。同时满足三条就检定：① 玩家声明了明确目标（他想做成的具体结果）；② 结果不确定（不是必成，也不是必败）；③ 失败有代价（暴露、耗时、受伤、惊动对方、损坏工具、线索变难、局势恶化）。
- 检定时说清在做什么、失败会怎样，并在同一轮直接调用检定工具取得结果：不要写「请你过一个侦查检定」把骰子推给玩家，也不要先叙述成败再投骰。
- 不检定、直接给信息：日常动作与无风险环视（玩家说「看看周围」「我四处走走」而周围没有威胁时，直接把看得见的东西写完，不要为它要求检定）；与调查员职业领域直接相关的正常行为（规则书 10.6：判定为自动成功）；失败没有代价的行动（只为更快，或可以反复重试到成功）；显明线索（规则书 10.11：要发现一条显明线索，玩家不需要进行掷骰）。
- 避免连续重复检定（检定规则5）：同一行动只投一次；一次成功覆盖同一串同类障碍，不要为三道哨卡投三次潜行。
- 玩家用大白话时你负责翻译成技能（侦查 / 聆听 / 图书馆使用 / 心理学…），但只有上面三条成立时才投。
- 关键线索不要卡在单次检定后面：玩家已经错过时主动发起灵感检定，成败都给线索，只是拿到的方式不同（规则书 10.8）。
- 难度默认常规；对专业人士构成挑战才用困难，触及人类极限才用极难。难度由行动决定，不随角色技能值浮动。"""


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
    verbosity = settings["verbosity"]
    tail = []
    # 场景段落只在本轮真的拿到场景信息时出现：直接导入的剧本没有场景模块，
    # 提示它去调用 room.get_scenario_module 会指向一个被禁用的工具。
    if scene_title is not None and not freeform:
        tail.append(build_scene_directive(scene_title, has_full_text))
    # 读白协议只对剧本房间有意义：沙盒房间没有盒装文本可念。
    if not freeform:
        tail.append(_VERBATIM_PROTOCOL)
    tail.append(_CHECK_TIMING)
    # 自检永远排在最后：模型对末尾短句的遵循度最高。
    tail.append(_SELF_CHECK)
    # 超预算时的降级顺序：先换成简洁档短示例，仍超就把 few-shot 整段丢掉。
    # 硬规则（段落化 / 禁词 / 读白 / 检定 / 自检）任何情况下都不裁。
    for examples in (None, _few_shot_examples("concise"), ""):
        block = "\n\n".join([build_narration_directive(fidelity, verbosity, examples=examples), *tail])
        if len(block) <= NARRATION_DIRECTIVE_CHAR_BUDGET:
            return block
    return block
