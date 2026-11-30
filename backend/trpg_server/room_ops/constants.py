"""房间房规常量与默认值（仅数据，无逻辑）。"""
from trpg_server.immersive.config import AUDIO_BLOCKS
from trpg_server.agents.dice_settings import DICE_ANIMATION_LEVELS
from trpg_server.agents.dice_settings import DICE_REROLL_MODES

USER_ROOM_LIMIT = 3

ROOM_ROLE_OWNER = "owner"

ROOM_ROLE_ADMIN = "admin"

ROOM_ROLE_MEMBER = "member"

ROOM_MEMBER_ACTIVE = "active"

ROOM_MEMBER_REMOVED = "removed"

ROOM_VISIBILITY_PRIVATE = "private"

ROOM_VISIBILITY_PUBLIC = "public"

ROOM_VISIBILITIES = {ROOM_VISIBILITY_PRIVATE, ROOM_VISIBILITY_PUBLIC}

HOUSE_RULE_DEFINITIONS = {
    "action_suggestions_enabled": {"type": "boolean", "default": False, "ai_prompt": True},
    # 骰娘大成功/大失败阈值（全房间统一）。留空表示沿用管理员设置页配置的全局默认值。
    "dice_critical_threshold": {"type": "nullable_integer", "default": None, "min": 0, "max": 100, "ai_prompt": False},
    "dice_fumble_threshold": {"type": "nullable_integer", "default": None, "min": 0, "max": 100, "ai_prompt": False},
    # 骰子动画档位与玩家投掷（留空表示继承管理员默认值）。两者相互独立：
    # 纯文本档位同样可以开启玩家投掷。
    "dice_animation_level": {"type": "nullable_enum", "default": None, "values": list(DICE_ANIMATION_LEVELS), "ai_prompt": False},
    "player_dice_roll": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    # 玩家投掷的重投配置（留空表示继承管理员默认值）。
    "dice_reroll_mode": {"type": "nullable_enum", "default": None, "values": list(DICE_REROLL_MODES), "ai_prompt": False},
    "dice_reroll_limit": {"type": "nullable_integer", "default": None, "min": 1, "max": 20, "ai_prompt": False},
    # 房间背景音乐播放列表（空列表表示该房间不播放背景音乐）。
    # 每首可以是音乐库站内地址或 http(s) 外链，最多 20 首。
    "bgm_urls": {"type": "url_list", "default": [], "max_items": 20, "ai_prompt": False},
    # 播放模式：列表循环 / 单曲循环 / 随机播放。
    "bgm_mode": {"type": "enum", "default": "list", "values": ["list", "single", "shuffle"], "ai_prompt": False},
    # 实时沉浸：房间级开关。null 表示跟随管理员默认；房间只能「关」，不能越过站点总开关重开。
    "immersive_music_enabled": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    "immersive_music_auto_switch": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    # 旧版单值音乐引擎：仅保留读取迁移，新房间请使用 immersive_audio_blocks。
    "immersive_music_engine": {
        "type": "nullable_enum",
        "default": None,
        "values": ["external", "procedural", "off"],
        "ai_prompt": False,
    },
    # 音频块组合：环境音可叠加，配乐四选一；候选项来自管理员允许清单。
    # null 表示未配置（沿用管理员默认组合）。
    "immersive_audio_blocks": {
        "type": "audio_blocks",
        "default": None,
        "values": list(AUDIO_BLOCKS),
        "ai_prompt": False,
    },
    "immersive_illustration_enabled": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    "immersive_illustration_auto": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    # 房间只能把配图触发档位收得更紧：important（仅重要场景）/ off；null 表示跟随。
    "immersive_illustration_trigger": {
        "type": "nullable_enum",
        "default": None,
        "values": ["important", "off"],
        "ai_prompt": False,
    },
    # 剧本配图缓存：房间只能收紧（关闭/不优先），不能越过站点的「记录/优先复用」开关。
    "immersive_scenario_record": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    "immersive_scenario_prefer": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    # 叙事图与守卫：跨规则集的房间级选项。
    "narrative_enabled": {"type": "nullable_boolean", "default": None, "ai_prompt": False},
    "narrative_profile": {"type": "nullable_enum", "default": None, "values": ["graph", "degraded"], "ai_prompt": False},
    "narrative_guard": {"type": "nullable_enum", "default": None, "values": ["off", "shadow", "enforce"], "ai_prompt": False},
    # KP 上下文注入：full=静态层注入当前场景原文（摘要只当索引）；lean=只注入摘要（旧行为）；
    # off=连叙述指令都不注入，完全回到旧提示词。默认 full，老房间无需重新保存即生效。
    # 三个 KP 开关是核心房规（不带 scope），前端按 group=ai_kp 单独渲染成「AI 主持」区块。
    "kp_context_injection": {
        "type": "enum",
        "default": "full",
        "values": ["full", "lean", "off"],
        "ai_prompt": False,
        "group": "ai_kp",
        "group_label": "AI 主持",
        "group_label_i18n": {"zh-CN": "AI 主持", "en-US": "AI Keeper"},
        "label": "上下文注入",
        "label_i18n": {"zh-CN": "上下文注入", "en-US": "Context Injection"},
        "description": "完整＝KP 每轮看到当前场景原文、本场景触发器与线索；精简＝只给摘要和触发器名字；关闭＝回到旧行为，用于对比排查。",
        "description_i18n": {
            "zh-CN": "完整＝KP 每轮看到当前场景原文、本场景触发器与线索；精简＝只给摘要和触发器名字；关闭＝回到旧行为，用于对比排查。",
            "en-US": "Full: the Keeper sees the current scene text, its triggers and clues every turn. Lean: only the summary and trigger names. Off: back to the old behaviour, for comparison and debugging.",
        },
        "option_labels": {
            "full": {"zh-CN": "完整", "en-US": "Full"},
            "lean": {"zh-CN": "精简", "en-US": "Lean"},
            "off": {"zh-CN": "关闭", "en-US": "Off"},
        },
    },
    # KP 自动揭示：on=进入地点/拿到物品/检定成功这三类硬条件由系统直接揭示触发器资料；
    # off=只把触发器列进目录，由 KP 自己用 trigger.request 取。软条件（自然语言、关键词、
    # 线索、时钟…）永远只进目录，不受本项影响。「上下文注入=off」时本项不生效。
    "kp_trigger_auto": {
        "type": "enum",
        "default": "on",
        "values": ["on", "off"],
        "ai_prompt": False,
        "group": "ai_kp",
        "group_label": "AI 主持",
        "group_label_i18n": {"zh-CN": "AI 主持", "en-US": "AI Keeper"},
        "label": "自动揭示",
        "label_i18n": {"zh-CN": "自动揭示", "en-US": "Auto Reveal"},
        "description": "开启＝进入地点、拿到物品、检定成功时由系统直接发出对应资料，不靠 AI 自觉；关闭＝只把触发器列给 AI，由它自己用工具取。关闭「上下文注入」时本项不生效。",
        "description_i18n": {
            "zh-CN": "开启＝进入地点、拿到物品、检定成功时由系统直接发出对应资料，不靠 AI 自觉；关闭＝只把触发器列给 AI，由它自己用工具取。关闭「上下文注入」时本项不生效。",
            "en-US": "On: the server reveals the matching handouts when the party enters a location, gains an item or succeeds on a check, instead of relying on the AI to remember. Off: the AI only gets the trigger list and fetches them with tools itself. Has no effect while Context Injection is off.",
        },
        "option_labels": {
            "on": {"zh-CN": "开启", "en-US": "On"},
            "off": {"zh-CN": "关闭", "en-US": "Off"},
        },
    },
    # KP 叙述忠实度：strict/balanced/loose/free，决定能动多少剧本没写的东西。
    "kp_narration_fidelity": {
        "type": "enum",
        "default": "balanced",
        "values": ["strict", "balanced", "loose", "free"],
        "ai_prompt": False,
        "group": "ai_kp",
        "group_label": "AI 主持",
        "group_label_i18n": {"zh-CN": "AI 主持", "en-US": "AI Keeper"},
        "label": "剧本忠实度",
        "label_i18n": {"zh-CN": "剧本忠实度", "en-US": "Scenario Fidelity"},
        "description": "严格＝只写剧本写过的；平衡＝可以写氛围，但不能编剧本没写的线索与地点；宽松＝允许补无关紧要的细节；自由＝不受剧本约束。",
        "description_i18n": {
            "zh-CN": "严格＝只写剧本写过的；平衡＝可以写氛围，但不能编剧本没写的线索与地点；宽松＝允许补无关紧要的细节；自由＝不受剧本约束。",
            "en-US": "Strict: only what the scenario states. Balanced: atmosphere is fine, but no clues or locations the scenario never wrote. Loose: harmless invented details are allowed. Free: not bound by the scenario.",
        },
        "option_labels": {
            "strict": {"zh-CN": "严格", "en-US": "Strict"},
            "balanced": {"zh-CN": "平衡", "en-US": "Balanced"},
            "loose": {"zh-CN": "宽松", "en-US": "Loose"},
            "free": {"zh-CN": "自由", "en-US": "Free"},
        },
    },
    # KP 叙述浓度：concise/standard/immersive，决定旁白块数与句数上限。
    "kp_narration_verbosity": {
        "type": "enum",
        "default": "standard",
        "values": ["concise", "standard", "immersive"],
        "ai_prompt": False,
        "group": "ai_kp",
        "group_label": "AI 主持",
        "group_label_i18n": {"zh-CN": "AI 主持", "en-US": "AI Keeper"},
        "label": "叙述浓度",
        "label_i18n": {"zh-CN": "叙述浓度", "en-US": "Narration Density"},
        "description": "只影响篇幅，不影响信息量：简洁＝旁白更短，标准＝默认，沉浸＝更多环境与感官描写。",
        "description_i18n": {
            "zh-CN": "只影响篇幅，不影响信息量：简洁＝旁白更短，标准＝默认，沉浸＝更多环境与感官描写。",
            "en-US": "Affects length only, never how much information is conveyed: concise is shorter, immersive adds more sensory detail.",
        },
        "option_labels": {
            "concise": {"zh-CN": "简洁", "en-US": "Concise"},
            "standard": {"zh-CN": "标准", "en-US": "Standard"},
            "immersive": {"zh-CN": "沉浸", "en-US": "Immersive"},
        },
    },
    # 道具工坊：房间级开关，只做「关」，不能越过管理员的总开关重开。
    # 总开关（config [props] enabled）关掉时本项无效；开启时道具工具与【道具】指令才下发。
    "kp_props_enabled": {
        "type": "enum",
        "default": "on",
        "values": ["on", "off"],
        "ai_prompt": False,
        "group": "ai_kp",
        "group_label": "AI 主持",
        "group_label_i18n": {"zh-CN": "AI 主持", "en-US": "AI Keeper"},
        "label": "道具工坊",
        "label_i18n": {"zh-CN": "道具工坊", "en-US": "Prop Workshop"},
        "description": "开启＝KP 可以把线索做成报纸、信件等实物道具发给玩家（受管理员总开关约束）；关闭＝本房间不下发道具工具、不注入道具指令，线索只写进正文。",
        "description_i18n": {
            "zh-CN": "开启＝KP 可以把线索做成报纸、信件等实物道具发给玩家（受管理员总开关约束）；关闭＝本房间不下发道具工具、不注入道具指令，线索只写进正文。",
            "en-US": "On: the Keeper can hand out clues as physical props (newspapers, letters and so on), subject to the admin-level toggle. Off: no prop tools and no prop directive in this room; clues stay in the narration.",
        },
        "option_labels": {
            "on": {"zh-CN": "开启", "en-US": "On"},
            "off": {"zh-CN": "关闭", "en-US": "Off"},
        },
    },
    # 世界意志直执行：房间级开关、成员白名单与限流。与规则集无关。
    "world_override_enabled": {"type": "boolean", "default": True, "ai_prompt": False},
    "world_override_user_ids": {"type": "user_ids", "default": [], "max_items": 50, "ai_prompt": False},
    "world_override_cooldown_seconds": {"type": "nullable_integer", "default": None, "min": 0, "max": 3600, "ai_prompt": False},
    "world_override_hourly_limit": {"type": "nullable_integer", "default": None, "min": 0, "max": 10000, "ai_prompt": False},
    "rule_persist_on_archive": {"type": "boolean", "default": True, "ai_prompt": False},
}

# 兼容别名：核心定义只包含跨规则集设置；CoC7 字段由插件
# ruleset/coc7/house_rules.py 声明。
CORE_HOUSE_RULE_DEFINITIONS = HOUSE_RULE_DEFINITIONS
DEFAULT_ROOM_HOUSE_RULES = {key: spec["default"] for key, spec in HOUSE_RULE_DEFINITIONS.items()}

_BGM_LOCAL_PREFIXES = ("/assets/bgm/builtin/", "/assets/bgm/library/")

_BGM_AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".wav", ".flac", ".webm", ".opus"}
