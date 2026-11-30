"""剧本包（``.veil-scenario.zip``）格式：导出与导入共用的单一契约。

包内布局（顺序即写包顺序）::

    manifest.json          # {"format": "veil-scenario-package", "version": 1,
                           #  "exported_at": "...", "app_version": "...", "scenario_id": "..."}
    scenario.json          # 完整剧本记录（模块、场景、结局、时间线等旧版兼容字段）
    narrative.json         # 世界树 + 图谱；剧本有图谱时才会出现
    assets/...             # 封面与插图，路径与剧本目录内的相对路径一致
    trigger-content/...    # 场景触发器附件（若剧本有）
    README.md              # 人类可读说明（可选）

约定：

- **不打包** ``versions/``（历史版本）、``knowledge-index/``（向量索引）以及
  任何运行时房间数据；这些都能由导入流程重新生成，打包进来只会让包体积失控。
- **资产引用必须重写**：剧本目录里的站内地址
  ``/assets/scenarios/<storage>/<rel>`` 在包内改写成相对路径 ``<rel>``
  （例如 ``assets/maps/x.webp``）。导入时再按新剧本 id 拼回
  ``/assets/scenarios/scenario-<newid>/<rel>``。只打包不重写会让导入后的剧本
  指向别人目录里的图，这也是 round-trip 最容易断的一环。
- **导入要真正做校验**：缺 manifest、格式/版本不符、缺 scenario.json、条目路径
  越界、解压体积或压缩比异常（zip 炸弹）都必须给出可读错误，而不是 500。
- **预设角色卡随 ``scenario.json`` 走**：``scenario.preset_characters[]`` 是剧本
  记录里的一个独立字段（形状见 :mod:`trpg_server.preset_characters`），包导入时
  原样读出、按剧本落盘同一套规则归一化（补稳定 id、丢无名坏卡、去重）。它们**不进**
  ``modules`` / 知识块 / 触发器，因此 AI KP 在任何检索路径上都看不到待选的预设卡。
"""
from __future__ import annotations

import io
import json
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from trpg_server.agents.narrative.model import SCHEMA_VERSION as NARRATIVE_MODEL_VERSION
from trpg_server.agents.narrative.model import NarrativeBundle
from trpg_server.agents.narrative.repair import repair_bundle
from trpg_server.json_store import read_json
from trpg_server.preset_characters import PRESET_CHARACTERS_KEY, normalize_preset_characters
from trpg_server.security import safe_join
from trpg_server.version import APP_VERSION

PACKAGE_FORMAT = "veil-scenario-package"
PACKAGE_VERSION = 1
PACKAGE_SUFFIX = ".veil-scenario.zip"

MANIFEST_NAME = "manifest.json"
SCENARIO_NAME = "scenario.json"
NARRATIVE_NAME = "narrative.json"
README_NAME = "README.md"
ROOT_NAMES = frozenset({MANIFEST_NAME, SCENARIO_NAME, NARRATIVE_NAME, README_NAME})

# 资源只从这两个目录收集：剧本目录里的其它内容（versions/knowledge-index/
# fvtt-world）属于历史或可重建数据，不进包。
ASSET_DIR_NAMES = ("assets", "trigger-content")

# 包大小防线：路由层已经限制了上传体积（默认 32 MiB），这里再限制解压后的
# 总量、单条目与压缩比，避免小体积高压缩的 zip 炸弹把内存吃光。
PACKAGE_MAX_ENTRIES = 20000
PACKAGE_MAX_ENTRY_BYTES = 128 * 1024 * 1024
PACKAGE_MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
PACKAGE_MAX_COMPRESSION_RATIO = 400

# 图谱模型版本：model.py 的 SCHEMA_VERSION 是当前模型版本，但仓库既有的
# narrative.json 与 scenario_bundle 一直写 schema_version=2（读取侧不做迁移），
# 因此包格式接受 1..max(模型版本, 2)，超出的版本给可读错误。
NARRATIVE_SCHEMA_MAX = max(int(NARRATIVE_MODEL_VERSION), 2)

STAGED_ASSETS_DIR = "package-assets"
PACKAGE_INTERMEDIATE = "package"

_URL_TAIL = r"[^\s\"'<>()\[\]{}]+"
_TRAILING_PUNCTUATION = ".,;:!?，。、；：！？"


class PackageError(ValueError):
    """剧本包无法导出/导入；``message`` 直接展示给用户。"""


# 包内规则集与所选规则集冲突时的错误码（路由层转成 400）。
RULESET_MISMATCH_CODE = "scenario_ruleset_mismatch"


class RulesetMismatchError(PackageError):
    """剧本包声明的规则集与本次导入选择的规则集不一致。

    这里刻意不「安静地用所选覆盖」：房间是按 ``scenario.ruleset_id`` 选插件的，
    覆盖会让人以为剧本按所选规则书跑，实际内容/人物卡/检定却属于另一套规则。
    拒绝并同时报出「包里是什么」与「你选的是什么」，由用户改选或换包。
    """

    def __init__(self, packaged_id: str, selected_id: str) -> None:
        self.packaged_id = packaged_id
        self.selected_id = selected_id
        self.packaged_label = ruleset_label(packaged_id)
        self.selected_label = ruleset_label(selected_id)
        super().__init__(
            f"剧本包声明的规则集是「{self.packaged_label}」（{packaged_id}），"
            f"本次导入选择的却是「{self.selected_label}」（{selected_id}）；"
            "两者不一致，已拒绝导入。请改选与剧本包一致的规则集后重新导入。"
        )


@dataclass(frozen=True)
class RulesetDecision:
    """本次包导入最终采用的规则集与它来自哪里。"""

    ruleset_id: str
    label: str
    # package：沿用包内声明；selected：包内没声明，用用户所选；default：两边都没有。
    source: str
    # 需要写进导入报告的说明（只在水位落到默认规则集时非空）。
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.ruleset_id, "label": self.label, "source": self.source}


def normalize_ruleset_id(value: Any) -> str:
    """规则集 id 统一成小写去空白，比较时不吃大小写/空格差异。"""
    return str(value or "").strip().lower()


def ruleset_label(ruleset_id: str) -> str:
    """规则集显示名；注册表查不到（外部包写了自造 id）时退回 id 本身。"""
    key = normalize_ruleset_id(ruleset_id)
    if not key:
        return ""
    from trpg_server.ruleset import builtin_registry

    plugin = builtin_registry().get(key)
    return str(getattr(plugin, "display_name", "") or key)


def scenario_ruleset_id(scenario: Mapping[str, Any] | None) -> str:
    """剧本记录里的规则集（兼容旧的 camelCase 写法）。"""
    data = scenario if isinstance(scenario, Mapping) else {}
    return normalize_ruleset_id(data.get("ruleset_id") or data.get("rulesetId"))


def resolve_import_ruleset(
    packaged_ruleset_id: Any = "",
    selected_ruleset_id: Any = "",
) -> RulesetDecision:
    """决定包导入用哪个规则集：包内声明 > 用户所选 > 站点默认。

    - 包内有声明且与所选不一致 → :class:`RulesetMismatchError`（不静默覆盖）；
    - 只有包内有 → 用包内；
    - 只有所选有 → 用所选；
    - 两者都没有 → 站点默认规则集，并给一条可核对的 note。

    没有任何可用规则集插件时 ``default_ruleset_id`` 抛 ``RuntimeError``，由路由
    转成可读 400；本函数不吞掉它——那属于部署问题，不该伪装成成功导入。
    """
    packaged = normalize_ruleset_id(packaged_ruleset_id)
    selected = normalize_ruleset_id(selected_ruleset_id)
    if packaged and selected and packaged != selected:
        raise RulesetMismatchError(packaged, selected)
    if packaged:
        return RulesetDecision(packaged, ruleset_label(packaged), "package")
    if selected:
        return RulesetDecision(selected, ruleset_label(selected), "selected")
    from trpg_server.ruleset import default_ruleset_id

    default_id = default_ruleset_id()
    label = ruleset_label(default_id)
    return RulesetDecision(
        default_id,
        label,
        "default",
        note=(
            f"剧本包里没有声明规则集，已按站点默认规则集「{label}」导入；"
            "如果这个剧本其实属于别的规则书，请在剧本设置里改 ruleset_id 后再开房。"
        ),
    )


@dataclass
class ScenarioPackage:
    """解析后的剧本包内容（全部在内存里，不落临时文件）。"""

    manifest: dict[str, Any]
    scenario: dict[str, Any]
    narrative: dict[str, Any] | None = None
    assets: dict[str, bytes] = field(default_factory=dict)
    readme: str = ""

    @property
    def asset_paths(self) -> list[str]:
        # 长路径优先，避免 ``assets/a.png`` 先替换掉 ``assets/a.png.bak`` 的前缀。
        return sorted(self.assets, key=len, reverse=True)


def _map_strings(value: Any, transform: Callable[[str], str]) -> Any:
    """对结构里所有字符串值做同一变换；dict 的键不动（键不是资源引用）。"""
    if isinstance(value, str):
        return transform(value)
    if isinstance(value, list):
        return [_map_strings(item, transform) for item in value]
    if isinstance(value, tuple):
        return [_map_strings(item, transform) for item in value]
    if isinstance(value, Mapping):
        return {key: _map_strings(item, transform) for key, item in value.items()}
    return value


def _outbound_pattern(storage_name: str) -> re.Pattern[str]:
    """匹配站内资源地址（兼容带域名的绝对地址与协议相对地址）。"""
    return re.compile(
        r"(?:https?:)?//[^\s\"'<>()]*/assets/scenarios/" + re.escape(storage_name) + r"/(" + _URL_TAIL + r")"
        r"|/assets/scenarios/" + re.escape(storage_name) + r"/(" + _URL_TAIL + r")",
        re.IGNORECASE,
    )


def rewrite_outbound_assets(value: Any, storage_name: str) -> Any:
    """导出方向：``/assets/scenarios/<storage>/<rel>`` → 包内相对路径 ``<rel>``。"""
    pattern = _outbound_pattern(storage_name)

    def transform(text: str) -> str:
        if "/assets/scenarios/" not in text:
            return text

        def replace(match: re.Match[str]) -> str:
            rel = (match.group(1) or match.group(2) or "").rstrip(_TRAILING_PUNCTUATION)
            return rel or match.group(0)

        return pattern.sub(replace, text)

    return _map_strings(value, transform)


def rewrite_inbound_assets(value: Any, storage_name: str, asset_paths: Iterable[str]) -> Any:
    """导入方向：包内相对路径 ``<rel>`` → ``/assets/scenarios/<storage>/<rel>``。

    用「已知资源清单」做替换而不是正则猜路径：包里的相对路径集合是确定的，
    只重写真实存在的资源，正文里偶然出现的同名文本不会被打成站内地址。
    """
    prefix = f"/assets/scenarios/{storage_name}/"
    patterns = [
        (
            rel,
            re.compile(r"(?<![A-Za-z0-9_.\-/])" + re.escape(rel) + r"(?![A-Za-z0-9_.\-])"),
        )
        for rel in sorted(asset_paths, key=len, reverse=True)
    ]

    def transform(text: str) -> str:
        for rel, pattern in patterns:
            if pattern.search(text) is None:
                continue
            text = pattern.sub(prefix + rel, text)
        return text

    return _map_strings(value, transform)


def _collect_asset_files(storage_dir: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for name in ASSET_DIR_NAMES:
        base = storage_dir / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                files[path.relative_to(storage_dir).as_posix()] = path
    return files


def _readme_text(scenario: Mapping[str, Any], manifest: Mapping[str, Any], asset_count: int, narrative: Mapping[str, Any] | None) -> str:
    modules = scenario.get("modules") if isinstance(scenario.get("modules"), list) else []
    lines = [
        f"# {scenario.get('title') or '未命名剧本'}",
        "",
        "这是《帷幕》的剧本包，可以直接在站内「剧本 → 导入 → 导入剧本包」中导回。",
        "",
        "## 包内容",
        "",
        "| 文件 | 说明 |",
        "| --- | --- |",
        f"| `{MANIFEST_NAME}` | 包格式与版本（format={manifest.get('format')}，version={manifest.get('version')}） |",
        f"| `{SCENARIO_NAME}` | 剧本本体：{len(modules)} 个模块 |",
    ]
    if narrative is not None:
        lines.append(
            f"| `{NARRATIVE_NAME}` | 世界树/图谱：{len(narrative.get('nodes') or [])} 个节点、"
            f"{len(narrative.get('edges') or [])} 条关系 |"
        )
    lines.append(f"| `assets/` 等 | {asset_count} 个资源文件 |")
    lines += [
        "",
        "## 说明",
        "",
        f"- 由 {manifest.get('app_name') or '帷幕'} {manifest.get('app_version') or ''} 于 {manifest.get('exported_at') or ''} 导出。",
        "- 包内剧本资源的引用已改写成包内相对路径，导入时会重新映射到新剧本目录。",
        "- 不含历史版本（`versions/`）、向量索引（`knowledge-index/`）与运行时房间数据。",
        "",
    ]
    return "\n".join(lines)


def build_scenario_package(
    descriptor_path: Path | str,
    scenarios_dir: Path | str,
    *,
    app_version: str = APP_VERSION,
    include_readme: bool = True,
) -> bytes:
    """把一个剧本目录打包成 zip 字节串（全程内存，不落临时文件）。"""
    descriptor = Path(descriptor_path)
    storage_dir = descriptor.parent
    storage_name = storage_dir.name
    raw_scenario = read_json(descriptor, default=None)
    if not isinstance(raw_scenario, dict):
        raise PackageError("剧本文件损坏，无法导出（scenario.json 不是合法对象）")

    narrative_path = storage_dir / NARRATIVE_NAME
    raw_narrative: dict[str, Any] | None = None
    if narrative_path.exists():
        loaded = read_json(narrative_path, default=None)
        if not isinstance(loaded, dict):
            raise PackageError("剧本图谱文件损坏，无法导出（narrative.json 不是合法对象）")
        raw_narrative = loaded

    scenario = rewrite_outbound_assets(raw_scenario, storage_name)
    # 规则集归属必须进包：房间靠 ``scenario.ruleset_id`` 选插件，包里丢了这个字段
    # 导回去只能落到站点默认规则集，规则书不对房间就跑不起来。历史剧本缺该字段
    # （或写成 camelCase）时，导出即按注册表默认值补齐。
    existing_ruleset = scenario_ruleset_id(raw_scenario)
    if not existing_ruleset:
        try:
            from trpg_server.ruleset import default_ruleset_id

            existing_ruleset = normalize_ruleset_id(default_ruleset_id())
        except RuntimeError:  # 没有任何可用规则集插件时不阻断导出
            existing_ruleset = ""
    scenario.pop("rulesetId", None)
    if existing_ruleset:
        scenario["ruleset_id"] = existing_ruleset
    narrative = rewrite_outbound_assets(raw_narrative, storage_name) if raw_narrative is not None else None
    asset_files = _collect_asset_files(storage_dir)

    manifest: dict[str, Any] = {
        "format": PACKAGE_FORMAT,
        "version": PACKAGE_VERSION,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "app_version": str(app_version or ""),
        "app_name": "The Veil",
        "scenario_id": str(raw_scenario.get("id") or storage_name),
        "scenario_title": str(raw_scenario.get("title") or ""),
        "scenario_version": str(raw_scenario.get("scenario_version") or ""),
        # 让人在解包前就能看出这个包属于哪套规则书。
        "ruleset_id": str(existing_ruleset or ""),
        "node_count": len((narrative or {}).get("nodes") or []),
        "edge_count": len((narrative or {}).get("edges") or []),
        "asset_count": len(asset_files),
        # 预设角色卡在 scenario.json 里；manifest 记一份计数，方便解包前核对。
        "preset_character_count": len(scenario.get(PRESET_CHARACTERS_KEY) or []),
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr(SCENARIO_NAME, json.dumps(scenario, ensure_ascii=False, indent=2))
        if narrative is not None:
            archive.writestr(NARRATIVE_NAME, json.dumps(narrative, ensure_ascii=False, indent=2))
        for rel, path in asset_files.items():
            archive.writestr(rel, path.read_bytes())
        if include_readme:
            archive.writestr(README_NAME, _readme_text(scenario, manifest, len(asset_files), narrative))
    return buffer.getvalue()


def _is_safe_entry_name(name: str) -> bool:
    """拒绝绝对路径、盘符与 ``..`` 片段，防止解压写到包外。"""
    normalized = name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return ".." not in normalized.split("/")


def _check_archive_limits(archive: zipfile.ZipFile) -> None:
    infos = archive.infolist()
    if len(infos) > PACKAGE_MAX_ENTRIES:
        raise PackageError(f"剧本包条目过多（{len(infos)} 个，上限 {PACKAGE_MAX_ENTRIES}）")
    total = 0
    compressed = 0
    for info in infos:
        if info.file_size > PACKAGE_MAX_ENTRY_BYTES:
            raise PackageError(f"剧本包内文件过大：{info.filename}（{info.file_size} 字节）")
        total += info.file_size
        compressed += max(int(info.compress_size), 1)
    if total > PACKAGE_MAX_UNCOMPRESSED_BYTES:
        raise PackageError(f"剧本包解压后体积过大（{total} 字节）")
    if compressed and total / compressed > PACKAGE_MAX_COMPRESSION_RATIO and total > 8 * 1024 * 1024:
        raise PackageError("剧本包压缩比异常，疑似 zip 炸弹，已拒绝导入")


def _read_json_entry(archive: zipfile.ZipFile, name: str) -> Any:
    try:
        raw = archive.read(name)
    except KeyError as exc:
        raise PackageError(f"剧本包缺少 {name}") from exc
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError(f"剧本包内 {name} 不是合法 JSON") from exc


def parse_scenario_package(raw: bytes) -> ScenarioPackage:
    """解析并校验剧本包；任何不合法都抛 ``PackageError``（带可读中文原因）。"""
    if not raw:
        raise PackageError("剧本包为空")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise PackageError("剧本包不是有效的 zip 文件") from exc

    with archive:
        names = [info.filename for info in archive.infolist()]
        if MANIFEST_NAME not in names:
            raise PackageError("剧本包缺少 manifest.json，无法确认这是剧本包")
        _check_archive_limits(archive)

        manifest = _read_json_entry(archive, MANIFEST_NAME)
        if not isinstance(manifest, dict):
            raise PackageError("manifest.json 不是合法对象")
        fmt = str(manifest.get("format") or "").strip()
        if fmt != PACKAGE_FORMAT:
            raise PackageError(f"不是剧本包：manifest.format={fmt or '空'}（应为 {PACKAGE_FORMAT}）")
        try:
            version = int(manifest.get("version") or 0)
        except (TypeError, ValueError) as exc:
            raise PackageError("manifest.version 不是整数") from exc
        if version > PACKAGE_VERSION:
            raise PackageError(f"剧本包版本 {version} 高于当前支持的 {PACKAGE_VERSION}，请升级程序后再导入")

        if SCENARIO_NAME not in names:
            raise PackageError("剧本包缺少 scenario.json")
        scenario = _read_json_entry(archive, SCENARIO_NAME)
        if not isinstance(scenario, dict):
            raise PackageError("剧本包内 scenario.json 不是合法对象")
        if not str(scenario.get("title") or "").strip() and not isinstance(scenario.get("modules"), list):
            raise PackageError("剧本包内 scenario.json 既没有标题也没有模块")

        narrative: dict[str, Any] | None = None
        if NARRATIVE_NAME in names:
            loaded = _read_json_entry(archive, NARRATIVE_NAME)
            if not isinstance(loaded, dict):
                raise PackageError("剧本包内 narrative.json 不是合法对象")
            try:
                schema_version = int(loaded.get("schema_version") or NARRATIVE_MODEL_VERSION)
            except (TypeError, ValueError) as exc:
                raise PackageError("narrative.json 的 schema_version 不是整数") from exc
            if schema_version < 1 or schema_version > NARRATIVE_SCHEMA_MAX:
                raise PackageError(
                    f"narrative.json 的模型版本 {schema_version} 不受支持"
                    f"（当前支持 1–{NARRATIVE_SCHEMA_MAX}）"
                )
            narrative = loaded
            narrative["schema_version"] = schema_version

        assets: dict[str, bytes] = {}
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/") or name in ROOT_NAMES:
                continue
            if not _is_safe_entry_name(name):
                raise PackageError(f"剧本包内条目路径不安全：{info.filename}")
            assets[name] = archive.read(info)

        readme = ""
        if README_NAME in names:
            try:
                readme = archive.read(README_NAME).decode("utf-8-sig", errors="replace")
            except KeyError:  # pragma: no cover - names 已确认存在
                readme = ""

    return ScenarioPackage(manifest=manifest, scenario=scenario, narrative=narrative, assets=assets, readme=readme)


def is_scenario_package(raw: bytes) -> bool:
    """按内容（而不是扩展名）判断上传物是否为剧本包。"""
    if not raw or not raw.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            return MANIFEST_NAME in archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return False


def next_available_script_id(scenarios_dir: Path | str, base: int | str | None = None) -> int:
    """为包导入分配一个新的剧本 id，避免与已有剧本（目录或 id）冲突。"""
    from trpg_server.scenario_store import find_scenario_descriptor_by_id

    root = Path(scenarios_dir)
    try:
        candidate = int(base if base is not None else time.time() * 1000)
    except (TypeError, ValueError):
        candidate = int(time.time() * 1000)
    while (root / f"scenario-{candidate}").exists() or find_scenario_descriptor_by_id(root, candidate) is not None:
        candidate += 1
    return candidate


def prepare_package_scenario(
    package: ScenarioPackage,
    *,
    script_id: int,
    username: str = "",
    owner_id: Any = None,
    ruleset_id: str = "",
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """把包内容转成可直接落盘的 ``(scenario, narrative)``。

    资产引用按新剧本 id 拼回站内地址；图谱过一遍 ``NarrativeBundle`` 与
    ``repair_bundle``（纯结构修复，不调用 AI），保证节点/边端点可靠。

    ``ruleset_id`` 是本次导入最终采用的规则集（见 :func:`resolve_import_ruleset`），
    传了就写进剧本记录——房间靠它选插件，缺了就只能在默认规则集下开房。

    预设角色卡按剧本落盘的同一套规则归一化（:func:`normalize_preset_characters`）：
    补 ``preset_01`` 这类稳定 id、丢掉没有 ``name`` 的坏卡、重复 id 让位。这样
    「预览里看到几张卡」就等于「发布后存几张卡」，也保证与 ``save_scenario_record``
    里的二次归一化幂等（同一张卡两次出口 id 一致）。包里没有该字段时不动它，
    旧包行为保持不变。
    """
    storage_name = f"scenario-{script_id}"
    path_list = package.asset_paths
    scenario = rewrite_inbound_assets(dict(package.scenario), storage_name, path_list)
    scenario["id"] = int(script_id)
    scenario["scenario_version"] = str(
        scenario.get("scenario_version") or package.manifest.get("scenario_version") or "1.0.0"
    )
    scenario["import_mode"] = "package"
    chosen_ruleset = normalize_ruleset_id(ruleset_id)
    if chosen_ruleset:
        scenario.pop("rulesetId", None)
        scenario["ruleset_id"] = chosen_ruleset
    if username and not str(scenario.get("creator_username") or "").strip():
        scenario["creator_username"] = username
    if owner_id not in (None, ""):
        scenario["owner_id"] = owner_id
    # 公开编号在发布时按站内现有编号重新分配，避免两个包撞号。
    scenario.pop("public_id", None)
    if PRESET_CHARACTERS_KEY in scenario:
        presets = normalize_preset_characters(scenario.get(PRESET_CHARACTERS_KEY))
        if presets:
            scenario[PRESET_CHARACTERS_KEY] = presets
        else:
            scenario.pop(PRESET_CHARACTERS_KEY, None)

    narrative: dict[str, Any] | None = None
    if isinstance(package.narrative, dict) and package.narrative.get("nodes"):
        normalized = rewrite_inbound_assets(dict(package.narrative), storage_name, path_list)
        bundle = NarrativeBundle.from_dict(normalized)
        repair = repair_bundle(bundle)
        bundle.scenario_id = str(script_id)
        bundle.scenario_version = scenario["scenario_version"]
        bundle.meta = {
            **dict(bundle.meta or {}),
            "generator": "package_import",
            "package_format": package.manifest.get("format"),
            "package_version": package.manifest.get("version"),
            "repair": repair.to_dict(),
        }
        narrative = bundle.to_dict()
        scenario["narrative_summary"] = {
            "nodes": len(bundle.nodes),
            "edges": len(bundle.edges),
            "repair_count": len(repair.applied),
        }
    return scenario, narrative


def stage_package_assets(store: Any, job_id: str, assets: Mapping[str, bytes]) -> int:
    """把包内资产暂存到导入任务目录，等发布时再铺到最终剧本目录。"""
    staged_root = Path(store.root) / str(job_id) / "intermediate" / STAGED_ASSETS_DIR
    written: list[str] = []
    for name, payload in assets.items():
        target = safe_join(staged_root, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        written.append(name)
    store.save_intermediate(job_id, PACKAGE_INTERMEDIATE, {"assets": sorted(written)})
    return len(written)


def restore_staged_assets(store: Any, job_id: str, target_dir: Path | str) -> int:
    """发布时把暂存资产铺到剧本目录；没有暂存（普通导入）时直接返回 0。"""
    meta = store.load_intermediate(job_id, PACKAGE_INTERMEDIATE, None)
    if not isinstance(meta, dict):
        return 0
    staged_root = Path(store.root) / str(job_id) / "intermediate" / STAGED_ASSETS_DIR
    restored = 0
    for name in meta.get("assets") or []:
        try:
            source = safe_join(staged_root, str(name))
        except ValueError:
            continue
        if not source.is_file():
            continue
        target = safe_join(target_dir, str(name))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        restored += 1
    return restored


__all__ = [
    "MANIFEST_NAME",
    "NARRATIVE_NAME",
    "NARRATIVE_SCHEMA_MAX",
    "PACKAGE_FORMAT",
    "PACKAGE_SUFFIX",
    "PACKAGE_VERSION",
    "RULESET_MISMATCH_CODE",
    "PackageError",
    "README_NAME",
    "RulesetDecision",
    "RulesetMismatchError",
    "SCENARIO_NAME",
    "ScenarioPackage",
    "build_scenario_package",
    "is_scenario_package",
    "next_available_script_id",
    "normalize_ruleset_id",
    "parse_scenario_package",
    "prepare_package_scenario",
    "resolve_import_ruleset",
    "restore_staged_assets",
    "rewrite_inbound_assets",
    "rewrite_outbound_assets",
    "ruleset_label",
    "scenario_ruleset_id",
    "stage_package_assets",
]
