"""内置音色人设（8 个 NPC + 1 个旁白）。

设计约定：
- profile 只描述「怎么读」：pitch/rate 与偏好系统音色关键词，不绑定具体浏览器语音；
- 同一 NPC 的自动分配必须稳定：性别/年龄关键词命中优先，否则用名字哈希在候选集合内取模；
- 本模块不依赖 Flask，也不读写磁盘，房间显式映射由 :mod:`voice.config` 负责。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable

KINDS = ("narrator", "npc")
GENDERS = ("male", "female", "neutral")
AGE_GROUPS = ("teen", "youth", "middle", "elder", "adult")

# 中文标签的 i18n key 交给前端统一翻译；后端只输出稳定 id。
PROFILE_I18N_KEYS = {
    "narrator": "voice.profile.narrator",
    "npc_male_teen": "voice.profile.npc_male_teen",
    "npc_male_youth": "voice.profile.npc_male_youth",
    "npc_male_middle": "voice.profile.npc_male_middle",
    "npc_male_elder": "voice.profile.npc_male_elder",
    "npc_female_teen": "voice.profile.npc_female_teen",
    "npc_female_youth": "voice.profile.npc_female_youth",
    "npc_female_middle": "voice.profile.npc_female_middle",
    "npc_female_elder": "voice.profile.npc_female_elder",
}


@dataclass(frozen=True)
class VoiceProfile:
    id: str
    label: str
    kind: str
    gender: str
    age_group: str
    pitch: float
    rate: float
    preferred_voices: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["preferred_voices"] = list(self.preferred_voices)
        data["i18n_key"] = PROFILE_I18N_KEYS.get(self.id, f"voice.profile.{self.id}")
        return data


# 偏好规则按顺序尝试：先精确的中文/微软音色名，再性别关键词，最后交给前端默认音色。
# 浏览器实际可用音色因系统而异，匹配失败只会记录降级原因，不影响出声。
PROFILES: tuple[VoiceProfile, ...] = (
    VoiceProfile(
        "narrator", "旁白", "narrator", "neutral", "adult", 0.94, 0.96,
        ("Xiaomo", "晓墨", "Yunyang", "云扬", "Xiaoxiao", "晓晓", "Tingting", "Huihui", "慧慧", "zh-CN", "Chinese"),
    ),
    VoiceProfile(
        "npc_male_teen", "少年（男）", "npc", "male", "teen", 1.28, 1.07,
        ("Yunxia", "云夏", "Yunxi", "云希", "Kangkang", "康康", "Li-mu", "Male", "男", "zh-CN"),
    ),
    VoiceProfile(
        "npc_male_youth", "青年（男）", "npc", "male", "youth", 1.04, 1.01,
        ("Yunxi", "云希", "Yunjian", "云健", "Kangkang", "康康", "Male", "男", "zh-CN"),
    ),
    VoiceProfile(
        "npc_male_middle", "成年/中年（男）", "npc", "male", "middle", 0.82, 0.95,
        ("Yunjian", "云健", "Yunyang", "云扬", "Kangkang", "康康", "Male", "男", "zh-CN"),
    ),
    VoiceProfile(
        "npc_male_elder", "老年（男）", "npc", "male", "elder", 0.66, 0.86,
        ("Yunze", "云泽", "Yunyang", "云扬", "Kangkang", "康康", "Male", "男", "zh-CN"),
    ),
    VoiceProfile(
        "npc_female_teen", "少女", "npc", "female", "teen", 1.42, 1.07,
        ("Xiaoyi", "晓伊", "Yaoyao", "瑶瑶", "Xiaoxiao", "晓晓", "Female", "女", "zh-CN"),
    ),
    VoiceProfile(
        "npc_female_youth", "青年（女）", "npc", "female", "youth", 1.20, 1.01,
        ("Xiaoxiao", "晓晓", "Xiaoyi", "晓伊", "Yaoyao", "瑶瑶", "Tingting", "Female", "女", "zh-CN"),
    ),
    VoiceProfile(
        "npc_female_middle", "成年/中年（女）", "npc", "female", "middle", 1.02, 0.95,
        ("Xiaohan", "晓涵", "Xiaochen", "晓辰", "Huihui", "慧慧", "Meijia", "Female", "女", "zh-CN"),
    ),
    VoiceProfile(
        "npc_female_elder", "老年（女）", "npc", "female", "elder", 0.84, 0.86,
        ("Xiaoxuan", "晓萱", "Huihui", "慧慧", "Sinji", "Female", "女", "zh-CN"),
    ),
)

PROFILE_MAP: dict[str, VoiceProfile] = {item.id: item for item in PROFILES}
NPC_PROFILES: tuple[VoiceProfile, ...] = tuple(item for item in PROFILES if item.kind == "npc")
PROFILE_IDS: tuple[str, ...] = tuple(item.id for item in PROFILES)
NPC_PROFILE_IDS: tuple[str, ...] = tuple(item.id for item in NPC_PROFILES)

# 英文词用边界匹配，避免 "female" 里命中 "male"、"woman" 里命中 "man"。
_MALE_PATTERN = re.compile(
    r"男|先生|父亲|爸爸|兄长|哥哥|弟弟|叔叔|大叔|大爷|爷爷|老汉|老头|少年|少爷|小伙|公爵|神父|他"
    r"|\bmale\b|\bman\b|\bboy\b|\bfather\b|\bgrandpa\b|\buncle\b",
    re.IGNORECASE,
)
_FEMALE_PATTERN = re.compile(
    r"女|女士|夫人|太太|母亲|妈妈|姐姐|妹妹|阿姨|大婶|大妈|奶奶|婆婆|阿婆|老妇|老太|少女|姑娘|小姐|老板娘|女仆|修女|她"
    r"|\bfemale\b|\bwoman\b|\bgirl\b|\bmother\b|\blady\b|\bgrandma\b|\baunt\b",
    re.IGNORECASE,
)
_EXPLICIT_MALE = re.compile(
    r"(?:^|[\s，,、。；;（(：:/|])(?:男|男性|男子|\bmale\b)(?=$|[\s，,、。；;)）：:/|])",
    re.IGNORECASE,
)
_EXPLICIT_FEMALE = re.compile(
    r"(?:^|[\s，,、。；;（(：:/|])(?:女|女性|女子|\bfemale\b)(?=$|[\s，,、。；;)）：:/|])",
    re.IGNORECASE,
)

_TEEN_HINTS = (
    "少年", "少女", "孩童", "儿童", "幼童", "小孩", "孩子", "男孩", "女孩",
    "男童", "女童", "小姑娘", "小男孩", "小女孩", "中学生", "小学生", "报童",
    "child", "kid", "teen", "teenager", "boy", "girl", "萝莉", "正太",
)
_YOUTH_HINTS = ("青年", "年轻", "小伙", "姑娘", "小姐", "少爷", "大学生", "学徒", "young adult", "youth", "young")
_MIDDLE_HINTS = (
    "中年", "壮年", "成年", "熟男", "熟女", "大叔", "大婶", "大妈", "阿姨", "叔叔",
    "老板娘", "夫人", "太太", "父亲", "母亲", "middle", "middle-aged", "mature", "adult",
)
_ELDER_HINTS = (
    "老年", "老人", "老者", "老太", "老妇", "老汉", "老头", "老先生", "老奶奶", "老爷爷",
    "爷爷", "奶奶", "婆婆", "阿婆", "大爷", "长老", "白发", "年迈", "沧桑",
    "elder", "elderly", "old", "senior", "aged",
)


def _compile_hints(hints: tuple[str, ...]) -> re.Pattern[str]:
    parts: list[str] = []
    for hint in hints:
        escaped = re.escape(hint)
        if hint.isascii():
            parts.append(rf"\b{escaped}\b")
        else:
            parts.append(escaped)
    return re.compile("|".join(parts), re.IGNORECASE)


_ELDER_PATTERN = _compile_hints(_ELDER_HINTS)
_TEEN_PATTERN = _compile_hints(_TEEN_HINTS)
_YOUTH_PATTERN = _compile_hints(_YOUTH_HINTS)
_MIDDLE_PATTERN = _compile_hints(_MIDDLE_HINTS)
_VALID_AGE_GROUPS = frozenset({"teen", "youth", "middle", "elder"})

_AGE_NUMBER = re.compile(
    r"(?:(?:年龄|age)\s*[：:=]?\s*(?P<labeled>\d{1,3}))"
    r"|(?P<suffixed>\d{1,3})\s*(?:岁|歲|[\s-]*years?[\s-]*old\b|yo\b)",
    re.IGNORECASE,
)

_BRACKET_COMMENT = re.compile(r"[（(][^）)]*[）)]")
_SPACES = re.compile(r"\s+")


def normalize_speaker_name(name: Any) -> str:
    """归一说话人名字：去括号注释、去空白、小写，用于映射与别名比对。"""
    text = _BRACKET_COMMENT.sub("", str(name or ""))
    return _SPACES.sub("", text).strip().lower()


def _stable_index(name: str, candidates: Iterable[VoiceProfile]) -> int:
    digest = hashlib.sha1(normalize_speaker_name(name).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % max(1, len(list(candidates)))


def detect_gender(text: str) -> str | None:
    source = str(text or "")
    exp_m = _EXPLICIT_MALE.search(source)
    exp_f = _EXPLICIT_FEMALE.search(source)
    if exp_m and exp_f:
        return "male" if exp_m.start() < exp_f.start() else "female"
    if exp_m:
        return "male"
    if exp_f:
        return "female"
    m_match = _MALE_PATTERN.search(source)
    f_match = _FEMALE_PATTERN.search(source)
    if f_match and m_match:
        return "male" if m_match.start() < f_match.start() else "female"
    if f_match:
        return "female"
    if m_match:
        return "male"
    return None


def _age_group_from_number(age: int) -> str | None:
    if age <= 0 or age > 150:
        return None
    if age <= 17:
        return "teen"
    if age <= 32:
        return "youth"
    if age <= 57:
        return "middle"
    return "elder"


def detect_age_group(text: str) -> str | None:
    source = str(text or "")
    match = _AGE_NUMBER.search(source)
    if match:
        raw_num = match.group("labeled") or match.group("suffixed")
        if raw_num:
            try:
                parsed = _age_group_from_number(int(raw_num))
                if parsed:
                    return parsed
            except ValueError:
                pass
    hint_source = _AGE_NUMBER.sub(" ", source)
    if _ELDER_PATTERN.search(hint_source):
        return "elder"
    if _TEEN_PATTERN.search(hint_source):
        return "teen"
    if _YOUTH_PATTERN.search(hint_source):
        return "youth"
    if _MIDDLE_PATTERN.search(hint_source):
        return "middle"
    return None


def _join_fields(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    vals: list[str] = []
    for key in keys:
        val = data.get(key)
        if val not in (None, ""):
            vals.append(str(val))
    return " ".join(vals)


def auto_profile_for(name: str, npc: dict[str, Any] | None = None) -> VoiceProfile:
    """稳定分配：结构化字段与数字年龄优先，再查角色名/头衔与描述，缺失项用名字哈希补齐。

    同时检查说话人名字本身（含括号备注，如 ``旅店老板（中年男）`` / ``神秘少年``）与剧本 NPC 资料，
    同名 NPC 在任何回合、任何进程重启后都会得到同一 profile，避免声音漂移。
    """
    data = npc if isinstance(npc, dict) else {}
    structured_gender = _join_fields(data, ("gender", "sex"))
    identity_parts: list[str] = [str(name or ""), _join_fields(data, ("name", "title", "role", "occupation"))]
    # aliases 可能是列表，单独拼接，避免 dict/list 的 str 形式干扰关键词。
    aliases = data.get("aliases")
    if isinstance(aliases, (list, tuple)):
        identity_parts.extend(str(item or "") for item in aliases)
    elif isinstance(aliases, str) and aliases.strip():
        identity_parts.append(aliases.strip())
    identity_text = " ".join(part for part in identity_parts if part)
    free_text = _join_fields(data, ("description", "persona", "appearance"))

    gender = (
        detect_gender(structured_gender)
        or detect_gender(identity_text)
        or detect_gender(free_text)
    )

    age_group: str | None = None
    explicit_group = str(data.get("age_group") or "").strip().lower()
    if explicit_group in _VALID_AGE_GROUPS:
        age_group = explicit_group
    if not age_group:
        raw_age = data.get("age")
        if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool):
            age_group = _age_group_from_number(int(raw_age))
        elif raw_age not in (None, ""):
            age_text = str(raw_age).strip()
            age_group = (
                _age_group_from_number(int(age_text))
                if age_text.isdigit()
                else detect_age_group(age_text)
            )
    if not age_group:
        age_group = detect_age_group(identity_text) or detect_age_group(free_text)

    candidates = list(NPC_PROFILES)
    if gender in {"male", "female"}:
        candidates = [item for item in candidates if item.gender == gender]
    if age_group:
        aged = [item for item in candidates if item.age_group == age_group]
        if aged:
            return aged[_stable_index(name, aged)]
    return candidates[_stable_index(name, candidates)]


def get_profile(profile_id: str | None) -> VoiceProfile:
    text = str(profile_id or "").strip().lower()
    return PROFILE_MAP.get(text, PROFILE_MAP["narrator"])


def narrator_profile() -> VoiceProfile:
    return PROFILE_MAP["narrator"]
