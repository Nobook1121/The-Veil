"""规则集可选能力的访问层。

核心不假设插件一定提供 ``schema`` / ``catalogs`` / ``checks``：这里统一做
"能力存在就调用、不存在就用中性值"的降级，避免删除某个插件或换成只有元数据的
占位插件时出现 ``AttributeError``。

降级原则：

- 角色卡：无法打包/派生时按原样返回，读路径不丢数据、写路径不破坏结构。
- 目录：无法提供时返回空列表，调用方自行展示"该规则集暂无目录"。
- 状态槽位：插件可声明自己的资源键；未声明时使用核心默认槽位。
"""

from __future__ import annotations

from typing import Any, Mapping

from trpg_server.ruleset.resources import normalize_slots

# 默认派生键：插件未声明时按历史 CoC 口径处理，保证旧卡行为不变。
DEFAULT_DERIVED_CARD_KEYS: tuple[str, ...] = (
    "maxHp",
    "maxSan",
    "initialSan",
    "maxMp",
    "mov",
    "build",
    "damageBonus",
    "armor",
)
# 默认运行时资源槽位：kind → 快照键 / 卡面镜像键 / 上限来源。
# ``mirror_aliases`` 兼容旧卡的蛇形 / 历史字段；``initial_*`` 表示该资源另有
# 「初始值」概念（如理智从 POW 起算），由插件声明，核心不判断具体规则。
DEFAULT_RESOURCE_SLOTS: tuple[dict[str, Any], ...] = (
    {
        "kind": "hp",
        "state": "current_hp",
        "mirror": "currentHp",
        "mirror_aliases": ("current_hp",),
        "cap_state": "max_hp",
        "cap_derived": "maxHp",
        "cap_min": 1,
    },
    {
        "kind": "san",
        "state": "current_san",
        "mirror": "currentSan",
        "mirror_aliases": ("current_san",),
        "cap_state": "max_san",
        "cap_derived": "maxSan",
        "cap_min": 0,
        "initial_state": "initial_san",
        "initial_mirror": "initialSan",
    },
    {
        "kind": "mp",
        "state": "current_mp",
        "mirror": "currentMp",
        "mirror_aliases": ("magicPoints",),
        "cap_state": "max_mp",
        "cap_derived": "maxMp",
        "cap_min": 0,
    },
)


def schema_of(plugin: Any) -> Any | None:
    return getattr(plugin, "schema", None)


def checks_of(plugin: Any) -> Any | None:
    return getattr(plugin, "checks", None)


def sanity_of(plugin: Any) -> Any | None:
    """插件的理智 / 疯狂能力；未声明时返回 None。"""
    return getattr(plugin, "sanity", None)


def combat_rules_of(plugin: Any) -> Any | None:
    """插件的战斗细节纯规则模块；未声明时返回 None。"""
    return getattr(plugin, "combat_rules", None)


def options_of(plugin: Any) -> Any | None:
    """插件的房间级房规开关模块（提供 ``resolve_options``）；未声明时返回 None。"""
    return getattr(plugin, "options", None)


def magic_content_of(plugin: Any) -> Any | None:
    """插件的法术 / 典籍内容表模块；未声明时返回 None。"""
    return getattr(plugin, "magic_content", None)


def chase_rules_of(plugin: Any) -> Any | None:
    """插件的追逐细节纯规则模块（行动点 / 险境 / 障碍耐久）；未声明时返回 None。"""
    return getattr(plugin, "chase_rules", None)


def magic_rules_of(plugin: Any) -> Any | None:
    """插件的施法 / 典籍阅读结算纯规则模块；未声明时返回 None。"""
    return getattr(plugin, "magic_rules", None)


def sanity_state_of(plugin: Any) -> Any | None:
    """插件的理智状态模块（发作计时 / 习惯恐惧 / 留痕结构）；未声明时返回 None。"""
    return getattr(plugin, "sanity_state", None)


def sanity_traits_of(plugin: Any) -> Any | None:
    """插件的恐惧 / 躁狂表模块；未声明时返回 None。"""
    return getattr(plugin, "sanity_traits", None)


def sanity_treatment_of(plugin: Any) -> Any | None:
    """插件的心理治疗 / 疗养折算纯规则模块；未声明时返回 None。"""
    return getattr(plugin, "sanity_treatment", None)


def economy_of(plugin: Any) -> Any | None:
    """插件的信用评级 / 开支纯规则模块；未声明时返回 None。"""
    return getattr(plugin, "economy", None)


# ---------------------------------------------------- 角色卡导入（character_import）
#
# 插件经 ``character_import`` 声明自己支持的导入格式与解析器：
#
#     {"formats": [{"id": "coc7-xlsx",
#                   "label": "CoC7 Excel 人物卡",
#                   "suffixes": [".xlsx"]}],
#      "parser": parse_coc7_xlsx,        # callable，或 "module.path:attr" 字符串
#      "preserved_fields": ("creditRating",)}  # 可选：核心白名单之外要保留的顶层字段
#
# 约定：
#
# - ``formats`` 只用于「发现 / 猜格式 / 界面展示」，格式 id 由插件自己定义；
# - 解析器签名固定为 ``parser(raw: bytes, filename: str = "") -> dict``，返回
#   站内角色卡形状的 dict，由核心统一走 ``character_card_io.validate_import_payload``
#   校验（解析器只管读文件，不管落盘与权限）；
# - 格式 id ``json`` 是**核心保留**的站内角色卡 JSON：插件声明它只是为了让界面
#   把「JSON」列在它这一组下，核心仍然走原有 JSON 解析 / 校验链，行为不变；
# - ``preserved_fields`` 是插件解析器会产出、但不在核心卡面规格白名单里的
#   规则自有顶层字段（例如 CoC7 的 ``creditRating``）：核心只对插件解析器
#   产出的卡按此清单补回，用户手写 JSON 不受影响。

# 核心保留的格式 id（站内角色卡 JSON）。
CORE_IMPORT_FORMAT_ID = "json"
# 核心保留格式的展示信息；插件声明同 id 时以核心实现为准。
CORE_IMPORT_FORMAT: dict[str, Any] = {"id": CORE_IMPORT_FORMAT_ID, "label": "站内角色卡 JSON", "suffixes": [".json"]}


def character_import_of(plugin: Any) -> dict[str, Any] | None:
    """插件的角色卡导入声明；未声明 / 声明不是对象时返回 ``None``。"""
    declared = getattr(plugin, "character_import", None)
    if isinstance(declared, Mapping):
        return dict(declared)
    return None


def _normalize_suffixes(raw: Any) -> list[str]:
    suffixes: list[str] = []
    for item in raw if isinstance(raw, (list, tuple, set)) else ():
        text = str(item or "").strip().lower()
        if not text:
            continue
        if not text.startswith("."):
            text = f".{text}"
        if text not in suffixes:
            suffixes.append(text)
    return suffixes


def character_import_formats(plugin: Any) -> list[dict[str, Any]]:
    """插件声明的导入格式（规范化后的 ``[{id, label, suffixes}]``）。

    没有声明、或声明里没有任何可用格式时返回空列表；``json`` 格式按核心口径
    覆盖 label / suffixes，避免插件把站内 JSON 描述成别的东西。
    """
    declared = character_import_of(plugin)
    if declared is None:
        return []
    raw_formats = declared.get("formats")
    formats: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_formats if isinstance(raw_formats, (list, tuple)) else ():
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, Mapping):
            continue
        format_id = str(item.get("id") or "").strip().lower()
        if not format_id or format_id in seen:
            continue
        seen.add(format_id)
        if format_id == CORE_IMPORT_FORMAT_ID:
            formats.append(dict(CORE_IMPORT_FORMAT))
            continue
        suffixes = _normalize_suffixes(item.get("suffixes"))
        formats.append(
            {
                "id": format_id,
                "label": str(item.get("label") or format_id),
                "suffixes": suffixes,
            }
        )
    return formats


def resolve_module_callable(target: Any) -> Any | None:
    """把 callable 或 ``"module.path:attr"`` 解析成可调用对象；失败返回 ``None``。"""
    if callable(target):
        return target
    text = str(target or "").strip()
    if not text:
        return None
    module_path, _, attribute = text.partition(":")
    module_path = module_path.strip()
    attribute = attribute.strip()
    if not module_path or not attribute:
        return None
    try:
        import importlib

        module = importlib.import_module(module_path)
    except Exception:  # noqa: BLE001 - 插件模块导入失败按「没有解析器」处理
        return None
    resolved = getattr(module, attribute, None)
    return resolved if callable(resolved) else None


def character_import_parser(plugin: Any, format_id: str = "") -> Any | None:
    """取某个导入格式的解析器；不可用（核心格式 / 未声明 / 解析失败）返回 ``None``。

    格式级 ``parser`` 优先于插件级 ``parser``：一个插件可以同时带多种二进制
    格式，各自指定自己的解析函数。
    """
    declared = character_import_of(plugin)
    if declared is None:
        return None
    target_format = str(format_id or "").strip().lower()
    if target_format == CORE_IMPORT_FORMAT_ID:
        # 站内 JSON 由核心解析，插件不需要也不能替换它。
        return None
    target = ""
    raw_formats = declared.get("formats")
    for item in raw_formats if isinstance(raw_formats, (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        if str(item.get("id") or "").strip().lower() != target_format:
            continue
        target = item.get("parser") or ""
        break
    return resolve_module_callable(target or declared.get("parser"))


def character_import_format_for_suffix(plugin: Any, suffix: str) -> dict[str, Any] | None:
    """按文件后缀找插件声明的导入格式；匹配不到返回 ``None``。"""
    normalized = str(suffix or "").strip().lower()
    if not normalized:
        return None
    if not normalized.startswith("."):
        normalized = f".{normalized}"
    for item in character_import_formats(plugin):
        if normalized in item.get("suffixes") or ():
            return item
    return None


def character_import_preserved_fields(plugin: Any) -> tuple[str, ...]:
    """插件解析器产出、但需核心额外保留的顶层字段名；未声明时为空元组。"""
    declared = character_import_of(plugin)
    if declared is None:
        return ()
    raw = declared.get("preserved_fields")
    names: list[str] = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        name = str(item or "").strip()
        if name:
            names.append(name)
    return tuple(names)


class _NeutralRuleOptions:
    """规则集缺席时的中性房规开关：任何开关读取都按关闭处理。

    CoC 命名工具在 coc7 缺席时整组不挂载；本对象只保证防御性直呼路径
    （调用方绕过工具注册表直接调用处理器）不会因规则包缺席而
    ``AttributeError``，与能力层「缺失就用中性值」的降级原则一致。
    """

    def __getattr__(self, _name: str) -> bool:
        return False


NEUTRAL_RULE_OPTIONS = _NeutralRuleOptions()


def catalogs_of(plugin: Any) -> Any | None:
    return getattr(plugin, "catalogs", None)


def tools_of(plugin: Any) -> Any | None:
    return getattr(plugin, "tools", None)


def pack_card(plugin: Any, card: Mapping[str, Any] | None) -> dict[str, Any]:
    """按插件提供的 schema 打包；无 schema 时原样返回。"""
    pack = getattr(schema_of(plugin), "pack", None)
    if callable(pack):
        return dict(pack(dict(card or {})) or {})
    return dict(card or {})


def derive_card(plugin: Any, card: Mapping[str, Any] | None) -> dict[str, Any]:
    """按插件提供的 schema 派生；无 schema 时原样返回。"""
    derive = getattr(schema_of(plugin), "derive", None)
    if callable(derive):
        return dict(derive(dict(card or {})) or {})
    return dict(card or {})


# ------------------------------------------------------- 旧卡形状（C1 下沉）

# 旧卡（test 卡）形状是各规则集自己的历史存储格式：插件声明
# ``is_legacy_shape`` / ``legacy_to_runtime`` / ``runtime_to_legacy``
# 三个 schema 方法后，核心的信封外壳才做形状转换；未声明的规则集
# （如 dnd5e）读取 / 保存都按原样透传，不再被 CoC 形状改写。


def is_legacy_card_shape(plugin: Any, stored: Mapping[str, Any] | None) -> bool:
    """插件声明的旧卡形状检测；未声明时按非旧形状处理（False）。"""
    detect = getattr(schema_of(plugin), "is_legacy_shape", None)
    if not callable(detect):
        return False
    return bool(detect(stored))


def legacy_card_to_runtime(plugin: Any, stored: Mapping[str, Any] | None, fallback_id: str = "") -> dict[str, Any] | None:
    """旧卡形状 → 运行时卡；插件未声明该能力时返回 ``None``。

    返回 ``None`` 表示「调用方不应做任何形状改写」，由信封外壳决定降级方式。
    """
    convert = getattr(schema_of(plugin), "legacy_to_runtime", None)
    if not callable(convert):
        return None
    converted = convert(dict(stored or {}), fallback_id)
    return converted if isinstance(converted, dict) else None


def runtime_card_to_legacy(plugin: Any, card: Mapping[str, Any] | None) -> dict[str, Any]:
    """运行时卡 → 插件自己的存储形状；未声明时**原样返回**。

    这是 C1 的行为修正点：dnd5e 等未声明旧卡形状能力的规则集保存时
    不再被 CoC 形状改写（此前保存链对任何规则集都跑 CoC 转换）。
    """
    convert = getattr(schema_of(plugin), "runtime_to_legacy", None)
    if callable(convert):
        converted = convert(dict(card or {}))
        if isinstance(converted, dict):
            return converted
    return dict(card or {})


# ------------------------------------------------------- 卡面派生快照（保存合并）

# 卡面里有一类键是「派生输入存档」（如 ``base_ac`` ← ``armorClass``）：它们由
# ``pack`` / 导入器写入、界面不编辑，只对生成它的那组输入成立。整份 sheet 提交
# 时核心要保住它们（不保就是数据丢失），但可编辑字段被改动过就必须丢掉旧快照
# （不丢就是用户改不动）。键名与配对是规则集知识，核心只按插件声明处理。


def sheet_snapshot_fields(plugin: Any) -> tuple[tuple[str, str], ...]:
    """插件声明的 ``(快照键, 可编辑键)`` 配对；未声明时为空元组。

    声明它的规则集接受一条约定：保存合并时，若 payload 显式给了快照键就以
    payload 为准；否则只要可编辑键被改动，核心就删掉旧快照，让插件用新值
    重算并写一份新快照。
    """
    declared = getattr(schema_of(plugin), "sheet_snapshot_fields", None)
    if not callable(declared):
        return ()
    try:
        pairs = declared()
    except Exception:  # noqa: BLE001 - 插件异常时按「没有配对」处理
        return ()
    result: list[tuple[str, str]] = []
    for pair in pairs or ():
        try:
            snapshot_key, editable_key = pair
        except (TypeError, ValueError):
            continue
        snapshot_key = str(snapshot_key or "").strip()
        editable_key = str(editable_key or "").strip()
        if snapshot_key and editable_key:
            result.append((snapshot_key, editable_key))
    return tuple(result)


def persistent_sheet_keys(plugin: Any) -> tuple[str, ...]:
    """插件声明的「跨房间持久化」sheet 键；未声明时为空元组。

    房间快照（``info.json`` 里的 ``members[].character_card``）是角色卡在房间里
    的工作副本，随房间走；这几个键不同：它们描述的是**角色本身**的状态（例如
    5e 可选加值的已用次数），跨房间必须一致。声明它们的规则集接受三条约定：

    1. 核心只在这几个键上做**窄写**（``character_service.apply_sheet_key_updates``），
       不整份覆盖持久卡，也不经 ``apply_save`` 触发房间快照回写；
    2. **磁盘持久卡是权威**：绑卡（``room_ops.cards._sanitize_character_card``）与
       卡面编辑器保存（``character_service.apply_save``）都不许改这几个键；
    3. 由插件决定「一次扣减里哪些值该跟随持久卡」
       （:func:`persistent_sheet_updates`），核心不解释值的含义。

    **不要把房间运行时字段加进来**（HP 当前值 / 法术位 used / 生命骰 / 同调）：
    那些值在房间内有独立真相，持久化只会让两个房间互相打回原形。
    """
    declared = getattr(schema_of(plugin), "persistent_sheet_keys", None)
    if not callable(declared):
        return ()
    try:
        keys = declared()
    except Exception:  # noqa: BLE001 - 插件异常时按「没有持久化键」处理
        return ()
    result: list[str] = []
    for key in keys or ():
        name = str(key or "").strip()
        if name:
            result.append(name)
    return tuple(result)


def persistent_sheet_updates(plugin: Any, updates: Mapping[str, Any]) -> dict[str, Any]:
    """把一次卡面更新投影成「该跟随跨房间持久卡」的那部分。

    ``updates`` 是规则集在检定结果里声明的卡面字段更新（``sheet_updates``，绝对值）。
    哪些值该跨房间保留、哪些只是房间内状态（例如 5e 的 ``each-turn`` / ``each-round``
    加值只在战斗中成立），是规则知识，因此由插件的 ``checks.persistent_sheet_updates``
    决定；核心只负责落盘。未声明该能力的规则集返回空 dict = 这条链完全不存在。
    """
    projector = getattr(checks_of(plugin), "persistent_sheet_updates", None)
    if not callable(projector) or not isinstance(updates, Mapping):
        return {}
    try:
        scoped = projector(updates)
    except Exception:  # noqa: BLE001 - 投影失败按「没有可持久化的值」处理
        return {}
    if not isinstance(scoped, Mapping):
        return {}
    return {str(key): value for key, value in scoped.items()}


def away_long_rest_updates(plugin: Any) -> Any:
    """取插件的「离开期间是否发生过长休」判定；未声明返回 ``None``。

    长休只能在房间里做，玩家离线时不恢复——这条兜底怎么判、清哪些键，是规则知识
    （不同规则集的恢复口径不同），因此由插件决定；核心只负责在绑卡时调用并把结果
    落盘。返回 ``None`` = 该规则集没有这个概念，调用方整条链跳过。
    """
    resolver = getattr(checks_of(plugin), "away_long_rest_updates", None)
    return resolver if callable(resolver) else None


def catalog_value(plugin: Any, name: str, default: Any = None) -> Any:
    """读取插件目录原始值；缺失时返回 ``default``（目录可能是列表或字典）。"""
    provider = getattr(catalogs_of(plugin), name, None)
    if not callable(provider):
        return default
    return provider()


def catalog_items(plugin: Any, name: str) -> list[Any]:
    """读取插件目录项（skills / weapons / occupations / items）；缺失时为空。"""
    items = catalog_value(plugin, name, [])
    if isinstance(items, dict):
        return []
    return list(items or [])


def derived_card_keys(plugin: Any) -> tuple[str, ...]:
    declared = getattr(schema_of(plugin), "derived_card_keys", None)
    if callable(declared):
        keys = tuple(str(key) for key in declared())
        if keys:
            return keys
    return DEFAULT_DERIVED_CARD_KEYS


def resource_slots(plugin: Any) -> tuple[dict[str, Any], ...]:
    """插件声明的资源槽位；统一带 v2 字段，旧字段原样保留。"""
    declared = getattr(schema_of(plugin), "resource_slots", None)
    if callable(declared):
        slots = normalize_slots(declared())
        if slots:
            return slots
    return normalize_slots(DEFAULT_RESOURCE_SLOTS)


def resource_slot(plugin: Any, kind: str) -> dict[str, Any] | None:
    """按资源种类取槽位声明；未声明该种类时返回 ``None``。"""
    target = str(kind or "").strip().lower()
    for slot in resource_slots(plugin):
        if str(slot.get("kind") or "").strip().lower() == target:
            return slot
    return None


def attribute_cap(derived: Mapping[str, Any] | None) -> int | None:
    """从插件派生结果读取属性上限；插件未声明时返回 ``None``。

    上限属于规则数据，核心只认 ``attributeCap`` 这个键，不写死 99 / 999。
    """
    value = derived.get("attributeCap") if isinstance(derived, Mapping) else None
    try:
        cap = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return cap if cap > 0 else None


def clamp_attribute_value(derived: Mapping[str, Any] | None, value: Any) -> Any:
    """按插件上限钳制属性写入值；未声明上限时原样返回。"""
    cap = attribute_cap(derived)
    if cap is None:
        return value
    try:
        number = int(value)
    except (TypeError, ValueError):
        return value
    return min(cap, number)


def clamp_attribute_change(
    derived: Mapping[str, Any] | None,
    card: Mapping[str, Any] | None,
    key: str,
    *,
    value: int | None = None,
    delta: int | None = None,
) -> tuple[int | None, int | None]:
    """把属性写入请求钳制到插件声明的上限，返回新的 ``(value, delta)``。

    未声明上限的规则集原样返回；减益不做额外限制，只拦截会把值推过上限的增益。
    """
    cap = attribute_cap(derived)
    if cap is None:
        return value, delta
    attributes = card.get("attributes") if isinstance(card, Mapping) else None
    target = str(key or "").strip().casefold()
    before = 0
    if isinstance(attributes, Mapping):
        for name, current in attributes.items():
            if str(name).strip().casefold() == target:
                before = _as_int(current, 0)
                break
    if value is not None:
        # 与 ``apply_attribute_change`` 一致：value 优先于 delta。
        return min(_as_int(value, 0), cap), delta
    if delta is not None:
        return None, max(0, min(delta, cap - before)) if delta > 0 else delta
    return value, delta


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _bounded(value: Any, minimum: int, maximum: int, fallback: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, parsed))


def _card_mirror_value(card: Mapping[str, Any], slot: Mapping[str, Any]) -> Any:
    """按「主镜像键 → 历史别名」顺序读卡面值；键存在即返回（含 None）。"""
    keys = [str(slot.get("mirror") or "")]
    keys.extend(str(alias) for alias in slot.get("mirror_aliases") or ())
    for key in keys:
        if key and key in card:
            return card[key]
    return None


def resource_state_defaults(plugin: Any, card: Mapping[str, Any] | None) -> dict[str, Any]:
    """按插件声明的资源槽位生成房间状态初始值。

    产出 ``{上限键: N, 当前键: N, 初始键: N}``；核心只使用槽位声明，
    不假设任何具体规则的资源名称或上限公式。
    """
    data = card if isinstance(card, Mapping) else {}
    result: dict[str, Any] = {}
    for slot in resource_slots(plugin):
        cap_min = _as_int(slot.get("cap_min"), 0)
        cap = _bounded(data.get(str(slot.get("cap_derived") or "")), cap_min, 999, cap_min)
        initial_key = str(slot.get("initial_state") or "")
        initial_value = None
        current_fallback = cap
        if initial_key:
            initial_value = _bounded(data.get(str(slot.get("initial_mirror") or "")), 0, cap, cap)
            current_fallback = min(cap, initial_value)
        result[str(slot["cap_state"])] = cap
        result[str(slot["state"])] = _bounded(_card_mirror_value(data, slot), 0, cap, current_fallback)
        if initial_key:
            result[initial_key] = initial_value
    return result


def clamp_resource_state(plugin: Any, card: Mapping[str, Any] | None, state: dict[str, Any]) -> dict[str, Any]:
    """按插件声明的资源槽位夹紧房间状态快照（原地修改并返回）。

    上限优先取卡面派生值，读不到时沿用快照已有上限；当前值与初始值夹在
    ``[0, 上限]`` 内。槽位未声明时使用核心默认槽位，保持旧房间行为不变。
    """
    data = card if isinstance(card, Mapping) else {}
    snapshot = state if isinstance(state, dict) else {}
    for slot in resource_slots(plugin):
        cap_key = str(slot["cap_state"])
        cap_min = _as_int(slot.get("cap_min"), 0)
        existing_cap = _bounded(snapshot.get(cap_key), cap_min, 999, cap_min)
        cap = _bounded(data.get(str(slot.get("cap_derived") or "")), cap_min, 999, existing_cap)
        snapshot[cap_key] = cap
        snapshot[str(slot["state"])] = _bounded(snapshot.get(str(slot["state"])), 0, cap, cap)
        initial_key = str(slot.get("initial_state") or "")
        if initial_key:
            fallback = _bounded(data.get(str(slot.get("initial_mirror") or "")), 0, cap, cap)
            snapshot[initial_key] = _bounded(snapshot.get(initial_key), 0, cap, fallback)
    return snapshot


# ---------------------------------------------------------------- E0 通用壳访问


def check_outcome_of(plugin: Any, card: Mapping[str, Any], request: Any, rng: Any = None):
    """调用插件结算一次判定并返回通用 ``CheckOutcome``。

    优先使用插件的 ``checks.roll_outcome``；未声明时把历史 ``roll`` 结果包成
    信封，保证 CoC7 与旧插件不需要改签名就能接入。
    """
    from trpg_server.ruleset.check_outcome import coerce_outcome

    checks = checks_of(plugin)
    if checks is None:
        raise ValueError(f"规则集 {getattr(plugin, 'id', '')} 不支持检定")
    ruleset_id = str(getattr(plugin, "id", "") or "")
    kind = str(getattr(request, "kind", "") or "check")
    resolver = getattr(checks, "roll_outcome", None)
    if callable(resolver):
        return coerce_outcome(resolver(card, request, rng), ruleset_id=ruleset_id, kind=kind)
    roller = getattr(checks, "roll", None)
    if not callable(roller):
        raise ValueError(f"规则集 {ruleset_id} 不支持检定")
    return coerce_outcome(roller(card, request, rng), ruleset_id=ruleset_id, kind=kind)


def target_bounds_of(plugin: Any) -> tuple[int | None, int | None]:
    """插件声明的目标值范围；未声明表示核心不做范围校验。

    CoC7 声明 ``(0, 100)``，因此核心不再写死 ``base_target <= 100``；
    d20 类规则可以不声明，或声明自己的范围。
    """
    checks = checks_of(plugin)
    resolver = getattr(checks, "target_bounds", None)
    if not callable(resolver):
        return None, None
    try:
        lower, upper = resolver()
    except (TypeError, ValueError):
        return None, None
    return _optional_int(lower), _optional_int(upper)


def turn_model_of(plugin: Any):
    """插件的回合模型；未声明时按是否具备战斗能力给中性默认。"""
    from trpg_server.ruleset.session import turn_model_of as _turn_model_of

    return _turn_model_of(plugin)


def workspace_of(plugin: Any):
    """插件的 workspace 声明；缺失时回退 conversation 布局。"""
    from trpg_server.ruleset.ui import workspace_of as _workspace_of

    return _workspace_of(plugin)


def card_descriptor_of(plugin: Any) -> dict[str, Any]:
    """插件角色卡描述 v2（sections / fields / labels）。"""
    from trpg_server.ruleset.content import character_card_descriptor

    return character_card_descriptor(plugin).to_dict()


def house_rules_definitions_of(plugin: Any) -> dict[str, dict[str, Any]]:
    """插件的房规 schema；未声明时返回空字典（核心只保留自己的 core 字段）。"""
    declared = getattr(plugin, "house_rules_definitions", None)
    if not callable(declared):
        declared = getattr(plugin, "house_rules", None)
    if not callable(declared):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for key, spec in (declared() or {}).items():
        if isinstance(spec, Mapping):
            result[str(key)] = dict(spec)
    return result


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
