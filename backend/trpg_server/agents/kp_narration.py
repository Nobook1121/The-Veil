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


_OUTPUT_STRUCTURE = """【叙述指令·段落化】
1. 一轮回复是 1–3 个自然段（转场可到 4–6 段），不是 1–3 个条目。段落之间用空行分隔，这是唯一的块界线。
2. 每个段落 3–6 句、约 60–200 字，围绕一个变化展开：先给位置或当前状态，再给具体细节，最后给这一轮新出现的变化。
3. 禁止一句一段。一句话只有十几二十字、单独成段读起来像卡片条目时，把它并进相邻段落。也不要用空行把同一个自然段切成几块。
4. 一段只推进一件事；需要同时交代两件事就写两段，每段仍然 3–6 句，不要退化成两句。
5. 块首标记沿用既有协议：【旁白】与【NPC:名字】，不要自创其它前缀。标记只写在段落开头，一段一个，同一段内不要重复标记；没有标记的正文按旁白处理。
6. NPC 台词与动作放在同一段里：先动作或表情，再台词，台词后可以再接一个动作。一段内不要塞两轮对话，单次台词不超过 60 字。
7. 不要复述上一轮的助手原文：不复述上一轮已经写过的环境，不复述玩家刚说的话。检定、伤害、理智结果由工具渲染，正文不要重述骰点，也不要重复工具已经写出的结果。
8. 段落可以停在动作、台词或一个未完成的动作上，不必每段都以环境描写收尾。
9. 段落数按下面的浓度档写满，不要因为怕写多就压缩成短条目；也不要因为上一轮写得多这一轮就多写。"""

# 去 AI 味：负向词表 + 替代写法。诊断结论是「只有正向的美学清单（气味/声音/光线）时，
# 模型每段都能产出合格但雷同的描写」，因此这里给的是禁用清单与替换方式，而不是又一份配方。
_STYLE_RULES = """【用词与句式·硬约束】
- 禁用词（出现即改写：不要换近义词，要换写法）：仿佛、似乎、好像、像是、隐约、某种、一种…的感觉、你感到、你意识到、你注意到、你觉得、不禁、忍不住、不寒而栗、令人窒息、毛骨悚然、死寂一片、空气中弥漫着、浮在空气里、这一刻、那一瞬间、与此同时、值得注意的是、不得不说。
- 替代写法：不确定就写「你看不清」；不写情绪结论，写引发它的具体物（不写「你感到不安」，写「登记簿上你的名字被人描过一遍」）；气味写来源（生锈铁钉、煤烟、海腥、石灰），不写「空气里是…的味道」；模糊量词换具体量级（一个人形、齐腰深、两只手宽）；「不是…而是…」拆成两个短句；三段并列形容词只留最可验证的一个。
- 禁用句式：「不是……而是……」「既……又……」「X，然后 Y，然后 Z」式排比推进；一段里两个以上破折号或两个以上省略号；每段都用环境或光线收尾；替玩家补写他没有声明的动作。
- 写法：每句 12–35 字，一句只放一个动作或一个观察；一段里形容词不超过 3 个，且只留可验证的物理属性（锈、湿、滑、冷、窄、重），不写不可验证的形容（诡异、恐怖、阴森）；同一个名词一段内不超过 3 次，同一个比喻整轮只用一次。"""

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
【旁白】抽屉一拉就开，里面压着一叠单据和一把断了齿的钥匙。单据最上面那张写着上个月的日期，签收人一栏被涂掉了。钥匙柄上缠着一圈布条，布条已经发硬。
【NPC:旅店老板】他把抹布往肩上一搭。“翻完了记得给我放回去。”说完绕过柜台，站到门边去了。"""

_FEW_SHOT_FULL = """玩家：我推门进去看看。
【旁白】门轴先卡了一下，随后整扇门向内让开半尺。屋里的光比外面亮，一盏油灯搁在柜台后头，灯罩上积着灰。柜台前的地板上有一道干掉的泥痕，从门口一直拖到柜台里面，边上带着几个指印。柜台后的椅子是空的，桌上的茶杯还有一点热气。

玩家：我问他昨晚几点关门。
【NPC:老人】老人把台灯往你这边推了推，没有立刻回答，眼睛先往门外扫了一眼。“十点。”他把手里的报纸压回桌面，指节在边角上停了一下。灯芯烧得有点高，他的影子在墙上来回晃。
【旁白】柜台上那本登记簿翻开着，今天的日期后面有三行名字，最后一行被划掉了，笔迹压得很重。他把登记簿合上，压回原来的位置，手掌在封面上多停了一秒才收回去。门口的风铃响了半声就断了，门缝里的天已经暗下来。"""

# 输出前自检：放在指令块最末，模型对末尾短句的遵循度最高。
_SELF_CHECK = """【输出前自检】发出前逐条核对，任何一条不过就重写这一段：
1. 有没有编造：这一轮写下的每个具体物件、人、痕迹，能不能指回剧本原文、工具返回值或玩家已声明的动作？指不回去的删掉。
2. 有没有一句成段：每个段落是不是都有 3 句以上、都在推进同一件事？出现单句成段就并进相邻段落。
3. 有没有禁用词：上面清单里的词和句式有没有残留？每段是不是又落在了环境描写上？
4. 该不该检定：本轮有冲突、有代价、结果不确定却一次没投，或者对无风险环视投了骰，都先改过来。"""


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
