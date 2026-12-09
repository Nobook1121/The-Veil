"""主题能力契约的结构 / 单元测试。

只做静态检查（解析 TS 源码与 HTML 片段），不依赖浏览器：
- 每个已注册主题都必须实现 ``ThemeDefinition`` 的必需字段；
- 每个主题都必须声明浅色与深色两套 token；
- 每个主题都必须声明浮层策略（host = body）与 reduced-motion 行为；
- 旧的 FX 设置键必须被迁移到统一存储，而不是继续作为独立面板存在。
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "frontend" / "src" / "app" / "themes" / "contract.ts"
SETTINGS_UI = ROOT / "frontend" / "src" / "app" / "themes" / "settings-ui.ts"
FRAGMENT = ROOT / "frontend" / "src" / "index" / "fragments" / "03-room-tools-auth-settings.html"
SCRIPTS = ROOT / "frontend" / "src" / "index" / "fragments" / "05-platform-modals-and-scripts.html"
APP_CSS = ROOT / "frontend" / "src" / "react" / "app.css"

REQUIRED_BLOCK_FIELDS = (
    "bodyClass",
    "labelKey",
    "descriptionKey",
    "preview",
    "tokens",
    "supportsLightAndDark",
    "settings",
)
TOKEN_KEYS = ("bg", "panel", "text", "accent", "border")
REQUIRED_FORBIDDEN_ANCESTOR_STYLES = (
    "transform",
    "filter",
    "backdrop-filter",
    "perspective",
    "isolation",
    "will-change",
    "z-index",
    "contain",
)


def _contract_source() -> str:
    return CONTRACT.read_text(encoding="utf-8")


def _definition_blocks() -> dict[str, str]:
    source = _contract_source()
    matches = list(re.finditer(r'\bid:\s*"(\w+)"', source))
    blocks: dict[str, str] = {}
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        blocks[match.group(1)] = source[start:end]
    return blocks


def _uses_token_factory(theme_id: str) -> bool:
    source = _contract_source()
    position = source.index(f'id: "{theme_id}"')
    return "tokenDefinition(" in source[max(0, position - 160):position]


def test_theme_contract_exports_required_interface():
    source = _contract_source()
    for field in (
        "id",
        "bodyClass",
        "labelKey",
        "descriptionKey",
        "preview",
        "tokens",
        "supportsLightAndDark",
        "animated",
        "reducedMotion",
        "overlayPolicy",
        "settings",
        "mount",
        "unmount",
        "apply",
    ):
        assert re.search(rf"\b{field}[?:]", source), f"ThemeDefinition 缺少字段 {field}"


def test_every_registered_theme_declares_required_fields():
    blocks = _definition_blocks()
    assert set(blocks) == {
        "light",
        "dark",
        "system",
        "pattern_cyber_2",
        "pattern_coc",
        "pattern_tome",
    }
    for theme_id, block in blocks.items():
        for field in REQUIRED_BLOCK_FIELDS:
            assert re.search(rf"\b{field}:", block), f"主题 {theme_id} 缺少必需字段 {field}"


def test_every_registered_theme_declares_light_and_dark_tokens():
    blocks = _definition_blocks()
    token_constants = dict(
        re.findall(r"const (\w+Tokens): ThemeTokens = \{([^}]*)\}", _contract_source())
    )
    assert token_constants, "未找到任何 ThemeTokens 常量"
    for name, body in token_constants.items():
        for key in TOKEN_KEYS:
            assert re.search(rf"\b{key}:", body), f"token 常量 {name} 缺少 {key}"

    for theme_id, block in blocks.items():
        tokens = re.search(r"tokens:\s*\{\s*light:\s*(\w+),\s*dark:\s*(\w+)\s*\}", block)
        assert tokens, f"主题 {theme_id} 未声明 light/dark 两套 token"
        assert tokens.group(1) in token_constants, f"主题 {theme_id} 的 light token 未定义"
        assert tokens.group(2) in token_constants, f"主题 {theme_id} 的 dark token 未定义"


def test_overlay_policy_is_body_and_forbids_stacking_context():
    source = _contract_source()
    assert re.search(r'host:\s*"body"', source), "浮层宿主必须固定为 body"
    forbidden_block = re.search(
        r"forbiddenAncestorStyles:\s*\[(.*?)\]", source, re.S
    )
    assert forbidden_block, "未声明 forbiddenAncestorStyles"
    entries = forbidden_block.group(1)
    for prop in REQUIRED_FORBIDDEN_ANCESTOR_STYLES:
        assert prop in entries, f"浮层策略缺少禁止属性 {prop}"
    assert re.search(r"overlayPolicy:\s*OVERLAY_POLICY", source), "主题未引用统一浮层策略"


def test_every_registered_theme_declares_reduced_motion():
    source = _contract_source()
    blocks = _definition_blocks()
    # tokenDefinition 工厂统一补齐 reducedMotion。
    assert re.search(r"reducedMotion:\s*\"none\"", source)
    for theme_id, block in blocks.items():
        if _uses_token_factory(theme_id):
            continue
        match = re.search(r'reducedMotion:\s*"(freeze|none)"', block)
        assert match, f"主题 {theme_id} 未声明 reducedMotion"
    for theme_id in ("pattern_cyber_2", "pattern_coc", "pattern_tome"):
        block = blocks[theme_id]
        assert re.search(r'animated:\s*true', block), f"特效主题 {theme_id} 应带动画"
        assert re.search(r'reducedMotion:\s*"freeze"', block), (
            f"动画主题 {theme_id} 在 reduced-motion 下必须 freeze"
        )
        assert "performanceModeField()" in block, f"特效主题 {theme_id} 必须暴露三档性能模式"
        assert 'toggleField("simplified", false)' in block, (
            f"特效主题 {theme_id} 必须暴露默认关闭的精简开关 simplified"
        )
    for theme_id in ("light", "dark", "system"):
        block = blocks[theme_id]
        assert not re.search(r"animated:\s*true", block), f"基础主题 {theme_id} 不应带动画"


def test_slider_fields_have_default_range_and_step():
    source = _contract_source()
    calls = re.findall(
        r'sliderField\(\s*"(\w+)",\s*([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*([\d.]+)',
        source,
    )
    assert calls, "未找到任何 slider 字段"
    for key, default, minimum, maximum, step in calls:
        default_value = float(default)
        minimum_value = float(minimum)
        maximum_value = float(maximum)
        assert minimum_value <= default_value <= maximum_value, (
            f"{key} 默认值 {default_value} 不在 [{minimum_value}, {maximum_value}] 内"
        )
        assert float(step) > 0, f"{key} 缺少有效步进"


def test_color_fields_use_hex_defaults():
    source = _contract_source()
    for match in re.finditer(r'colorField\(\s*"\w+",\s*"([^"]+)"\)', source):
        value = match.group(1)
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", value), f"颜色默认值不是 #rrggbb: {value}"


def test_cyber_theme_exposes_charset_presets_and_rain_controls():
    block = _definition_blocks()["pattern_cyber_2"]
    for key in ("rainDensity", "rainSpeed", "charset", "primaryColor", "backgroundColor", "textColor"):
        assert re.search(rf'"{key}"', block), f"赛博主题缺少可调项 {key}"
    for preset in ("katakana", "symbols", "hex", "binary", "mixed"):
        assert re.search(rf'value:\s*"{preset}"', block), f"赛博主题缺少字符集预设 {preset}"


def test_abyss_theme_exposes_tentacle_trail_and_veil_controls():
    block = _definition_blocks()["pattern_coc"]
    for key in (
        "tentacleDensity",
        "tentacleSize",
        "tentacleHeight",
        "tentacleHeightVariance",
        "swaySpeed",
        "sigilScale",
        "trailDensity",
        "veilAlpha",
        "veilBlur",
        "sidebarAlpha",
        "railAlpha",
        "chatAlpha",
    ):
        assert re.search(rf'"{key}"', block), f"深渊主题缺少可调项 {key}"


def _abyss_fields() -> list[str]:
    block = _definition_blocks()["pattern_coc"]
    fields = re.findall(r'(?:sliderField|colorField|selectField|toggleField)\(\s*"(\w+)"', block)
    if "performanceModeField()" in block:
        fields.insert(0, "performanceMode")
    return fields


def test_abyss_setting_count_matches_schema():
    """深渊可调项数量变化时同步这里的断言。

    全量 17 项 = 1 项精简开关 + 1 项性能档位 + 3 个面板不透明度（chat/sidebar/rail）+ 12 个画面参数。
    """
    fields = _abyss_fields()
    assert len(fields) == 17, f"深渊全量可调项应为 17，实际 {fields}"
    assert "simplified" in fields
    assert "performanceMode" in fields
    canvas_fields = [
        key for key in fields if key not in {"simplified", "performanceMode", "chatAlpha", "sidebarAlpha", "railAlpha"}
    ]
    assert len(canvas_fields) == 12, f"深渊画面参数应为 12，实际 {canvas_fields}"
    assert "tentacleSize" in canvas_fields


def test_abyss_tentacle_size_is_independent_from_height_and_clamped():
    source = (
        ROOT / "frontend" / "src" / "app" / "themes" / "abyss" / "tentacles.ts"
    ).read_text(encoding="utf-8")
    # 大小只乘 widthRatio，不参与 lengthRatio 计算。
    assert re.search(
        r"width\s*\*\s*clamp\(fx\.tentacleSize", source,
    ), "触手大小应只缩放根部宽度"
    assert re.search(
        r"t\.lengthRatio\s*=\s*clamp\(length\s*\*\s*fx\.tentacleHeight", source,
    ), "触手长度不应受 tentacleSize 影响"
    assert "MIN_WIDTH_RATIO" in source and "MAX_WIDTH_RATIO" in source, "缺少渲染端宽度的上下限钳制"


def test_abyss_height_variance_only_affects_height():
    source = (
        ROOT / "frontend" / "src" / "app" / "themes" / "abyss" / "tentacles.ts"
    ).read_text(encoding="utf-8")
    # 固定基准高度：方差为 0 时不再有第二处随机高度来源。
    for base in (
        "BASE_HEIGHT.bottomInner",
        "BASE_HEIGHT.bottomOuter",
        "BASE_HEIGHT.sideTall",
        "BASE_HEIGHT.sideShort",
        "BASE_HEIGHT.topTall",
    ):
        assert base in source, f"缺少固定高度基准 {base}"
    # 高度扰动只叠加在 lengthRatio，并且随机数无条件消耗，切换方差不会打乱其他维度。
    assert re.search(
        r"const heightNoise\s*=\s*rand\(-1,\s*1\)\s*\*\s*clamp\(fx\.tentacleHeightVariance", source,
    ), "高度随机性必须只读 tentacleHeightVariance"
    assert re.search(
        r"t\.lengthRatio\s*=\s*clamp\(length\s*\*\s*fx\.tentacleHeight\s*\*\s*\(1\s*\+\s*heightNoise\)",
        source,
    ), "高度扰动应只作用在 lengthRatio"


def test_palette_themes_offer_token_level_colors():
    blocks = _definition_blocks()
    for theme_id in ("light", "dark", "pattern_tome"):
        block = blocks[theme_id]
        assert re.search(r"paletteFields\(", block), f"{theme_id} 应由 paletteFields 生成配色项"


def test_legacy_fx_settings_are_migrated():
    source = _contract_source()
    assert 'trpg_abyss_fx_settings' in source
    assert 'trpg_cyber_fx_settings' in source
    assert 'trpg_theme_settings_v1' in source
    assert 'trpg_theme_settings_legacy_backup' in source
    assert "removeItem(LEGACY_ABYSS_KEY)" in source
    assert "removeItem(LEGACY_CYBER_KEY)" in source


def test_theme_ui_is_schema_driven_with_all_control_types():
    source = SETTINGS_UI.read_text(encoding="utf-8")
    for control in ("slider", "color", "select"):
        assert re.search(rf'field\.type === "{control}"', source), f"缺少 {control} 控件生成"
    # toggle 是 schema 的最后一种控件，代码中以 else 分支兜底，用类名确认存在。
    assert "theme-toggle" in source, "缺少 toggle 控件生成"
    assert "requestAnimationFrame" in source, "拖动预览必须用 rAF 节流"
    assert "theme-field-reset" in source, "每个字段必须提供恢复默认"


def test_theme_settings_live_inside_general_tab_and_old_fx_panels_are_gone():
    fragment = FRAGMENT.read_text(encoding="utf-8")
    # 主题已并入「基础」分类，旧的独立主题标签不再存在。
    assert 'data-settings="theme"' not in fragment
    assert 'id="theme-settings-content"' not in fragment
    assert 'id="themeAdminPicker"' in fragment
    assert 'id="profile-theme"' in fragment
    assert 'id="profileThemePicker"' in fragment
    assert 'id="profileThemeSelect"' in fragment
    # 旧的两套 FX 面板必须已经并入统一主题面板。
    assert 'id="abyssFxSettings"' not in fragment
    assert 'id="cyberFxSettings"' not in fragment


def test_theme_scripts_and_styles_are_wired():
    scripts = SCRIPTS.read_text(encoding="utf-8")
    contract_pos = scripts.index("js/themes/contract.js")
    settings_pos = scripts.index("js/themes/settings-ui.js")
    engine_types_pos = scripts.index("js/themes/engine/types.js")
    engine_host_pos = scripts.index("js/themes/engine/host.js")
    tome_pos = scripts.index("js/themes/tome/main.js")
    cyber_pos = scripts.index("js/themes/cyber/core.js")
    abyss_pos = scripts.index("js/themes/abyss/core.js")
    assert contract_pos < settings_pos < engine_types_pos < engine_host_pos
    assert engine_host_pos < tome_pos < cyber_pos < abyss_pos
    app_css = APP_CSS.read_text(encoding="utf-8")
    assert "11-theme-tome-tokens.css" in app_css
    assert "12-theme-tome-components.css" in app_css
    assert "12-theme-settings.css" in app_css


def test_tome_theme_exposes_day_night_candle_and_performance_controls():
    block = _definition_blocks()["pattern_tome"]
    for key in ("tomeTone", "candlelight", "dustDensity", "lanternFollow"):
        assert re.search(rf'"{key}"', block), f"羊皮纸主题缺少可调项 {key}"
    assert re.search(r'value:\s*"day"', block)
    assert re.search(r'value:\s*"night"', block)
    assert "supportsLightAndDark: true" in block


def test_shared_theme_fx_engine_enforces_lazy_mount_hard_dispose_and_event_bus():
    host_src = (ROOT / "frontend" / "src" / "app" / "themes" / "engine" / "host.ts").read_text(encoding="utf-8")
    types_src = (ROOT / "frontend" / "src" / "app" / "themes" / "engine" / "types.ts").read_text(encoding="utf-8")
    bus_src = (ROOT / "frontend" / "src" / "app" / "themes" / "engine" / "bus.ts").read_text(encoding="utf-8")

    assert "WEBGL_lose_context" in types_src, "WebGL 销毁必须显式调用 WEBGL_lose_context"
    assert "hardDisposeRuntime" in host_src, "ThemeFxHost 必须提供硬销毁路径"
    assert "IDLE_THRESHOLD_MS = 8000" in host_src, "闲置降频阈值应为 8 秒"
    assert 'FX_EVENT_NAME = "trpg:fx-event"' in bus_src, "叙事事件总线事件名必须为 trpg:fx-event"
    for event_type in ("critical_success", "fumble", "san_loss", "madness", "kp_arrival", "scene_transition"):
        assert f'"{event_type}"' in types_src, f"事件总线缺少类型 {event_type}"

    # 三大主题均通过 ThemeFxEngine.register 真按需挂载，不再在启动时直接创建常驻 Canvas。
    for rel in ("tome/main.ts", "cyber/main.ts", "abyss/main.ts"):
        src = (ROOT / "frontend" / "src" / "app" / "themes" / rel).read_text(encoding="utf-8")
        assert "ThemeFxEngine.register(" in src, f"{rel} 必须接入统一底座 ThemeFxEngine.register"
        assert "document.createElement(\"canvas\")" not in src, f"{rel} 不得绕过 Host 在启动时自建 Canvas"


def test_theme_stylesheets_have_no_live_svg_turbulence_or_main_ui_backdrop_blur():
    styles_dir = ROOT / "frontend" / "src" / "styles"
    theme_files = [
        "00-theme-tokens.css",
        "07-theme-abyss-tokens.css",
        "08-theme-abyss-components.css",
        "09-theme-cyber-tokens.css",
        "10-theme-cyber-components.css",
        "11-theme-tome-tokens.css",
        "12-theme-tome-components.css",
    ]
    for name in theme_files:
        css = re.sub(r"/\*.*?\*/", "", (styles_dir / name).read_text(encoding="utf-8"), flags=re.S)
        assert "feTurbulence" not in css, f"{name} 不得使用耗性能的实时 SVG feTurbulence 滤镜"

    # 羊皮纸主题完全零 backdrop-filter
    for name in ("11-theme-tome-tokens.css", "12-theme-tome-components.css"):
        css = re.sub(r"/\*.*?\*/", "", (styles_dir / name).read_text(encoding="utf-8"), flags=re.S)
        assert "backdrop-filter" not in css, f"{name} 不得使用 backdrop-filter"

    # 深渊主界面零常驻 backdrop-filter（仅允许已停绘背景画布的 .modal-backdrop 遮罩）
    abyss_css = re.sub(
        r"/\*.*?\*/",
        "",
        (styles_dir / "08-theme-abyss-components.css").read_text(encoding="utf-8"),
        flags=re.S,
    )
    for match in re.finditer(r"([^{}]+)\{([^{}]*backdrop-filter[^{}]*)\}", abyss_css, re.S):
        selector = match.group(1)
        assert "modal-backdrop" in selector or "@supports" in selector, (
            f"08-theme-abyss-components.css 存在非模态遮罩的常驻 backdrop-filter: {selector.strip()}"
        )

    # 赛博主题默认保留原版磨砂玻璃，精简模式（.theme-fx-simplified）必须显式关闭主界面 backdrop-filter
    cyber_css = re.sub(
        r"/\*.*?\*/",
        "",
        (styles_dir / "10-theme-cyber-components.css").read_text(encoding="utf-8"),
        flags=re.S,
    )
    assert re.search(
        r"body\.theme-cyber-2\.theme-fx-simplified[^{}]*\{[^{}]*backdrop-filter:\s*none",
        cyber_css,
        re.S,
    ), "赛博主题精简模式必须显式关闭主界面 backdrop-filter"


def test_all_effects_themes_support_simplified_toggle_and_host_class():
    host_src = (ROOT / "frontend" / "src" / "app" / "themes" / "engine" / "host.ts").read_text(encoding="utf-8")
    assert "theme-fx-simplified" in host_src, "ThemeFxHost 必须统一同步 body.theme-fx-simplified"
    for rel in ("tome/main.ts", "cyber/main.ts", "abyss/main.ts"):
        src = (ROOT / "frontend" / "src" / "app" / "themes" / rel).read_text(encoding="utf-8")
        assert "isSimplified(): boolean" in src, f"{rel} 必须实现 isSimplified()"
    for css_name in (
        "07-theme-abyss-tokens.css",
        "08-theme-abyss-components.css",
        "09-theme-cyber-tokens.css",
        "10-theme-cyber-components.css",
        "11-theme-tome-tokens.css",
        "12-theme-tome-components.css",
    ):
        css = (ROOT / "frontend" / "src" / "styles" / css_name).read_text(encoding="utf-8")
        assert "theme-fx-simplified" in css, f"{css_name} 必须提供精简模式覆盖样式"


def _contrast_ratio(fg: str, bg: str) -> float:
    def lum(hex_color: str) -> float:
        rgb = [int(hex_color[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    l1, l2 = lum(fg), lum(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def test_all_registered_theme_tokens_meet_wcag_aa_contrast():
    source = _contract_source()
    for name, body in re.findall(r"const (\w+Tokens): ThemeTokens = \{([^}]*)\}", source):
        values = dict(re.findall(r'(\w+):\s*"(#[0-9a-fA-F]{6})"', body))
        ratio_panel = _contrast_ratio(values["text"], values["panel"])
        ratio_bg = _contrast_ratio(values["text"], values["bg"])
        assert ratio_panel >= 4.5, f"{name} 正文/面板对比度 {ratio_panel:.2f}:1 低于 WCAG AA 4.5:1"
        assert ratio_bg >= 4.5, f"{name} 正文/背景对比度 {ratio_bg:.2f}:1 低于 WCAG AA 4.5:1"


def _assemble_index_html() -> str:
    index_dir = ROOT / "frontend" / "src" / "index"
    parts = json.loads((index_dir / "index.parts.json").read_text(encoding="utf-8"))
    return "\n".join(
        (index_dir / part).read_text(encoding="utf-8").lstrip("\ufeff")
        for part in parts
    )


def test_all_modals_and_top_level_overlays_are_direct_children_of_body():
    """所有 Bootstrap 弹窗与全局浮层必须直挂 body，避免被内容区层叠上下文困在遮罩之下。"""
    void_tags = {
        "area", "base", "br", "col", "embed", "hr", "img",
        "input", "link", "meta", "param", "source", "track", "wbr",
    }
    overlay_ids = {
        "createSaveModal",
        "roomTransferOwnerModal",
        "roomHouseRulesModal",
        "auth-modal",
        "force-password-modal",
        "user-card-popover",
        "memberProfileCard",
    }

    class OverlayHostParser(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.stack: list[tuple[str, str, str]] = []
            self.non_body_modals: list[tuple[str, list[tuple[str, str, str]]]] = []
            self.seen_ids: set[str] = set()

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag in void_tags:
                return
            attr_map = {k: (v or "") for k, v in attrs}
            elem_id = attr_map.get("id", "")
            cls = attr_map.get("class", "")
            classes = set(cls.split())
            parent = self.stack[-1] if self.stack else None
            if "modal" in classes or elem_id in overlay_ids:
                if elem_id:
                    self.seen_ids.add(elem_id)
                if parent is None or parent[0] != "body":
                    self.non_body_modals.append((elem_id or cls, list(self.stack)))
            self.stack.append((tag, elem_id, cls))

        def handle_endtag(self, tag: str) -> None:
            while self.stack:
                top_tag, _, _ = self.stack.pop()
                if top_tag == tag:
                    break

    parser = OverlayHostParser()
    parser.feed(_assemble_index_html())

    missing = overlay_ids - parser.seen_ids
    assert not missing, f"首页缺少预期的弹窗/浮层元素: {sorted(missing)}"
    assert not parser.non_body_modals, (
        "以下弹窗/浮层未直接挂在 <body> 下，会因祖先层叠上下文被 .modal-backdrop 遮住: "
        f"{parser.non_body_modals}"
    )


def test_main_content_column_never_creates_stacking_context():
    """所有样式表不得在 .col-10 或 #mainContent 上声明禁止的层叠上下文属性。"""
    styles_dir = ROOT / "frontend" / "src" / "styles"
    forbidden = re.compile(
        r"\b(?:z-index|transform|filter|backdrop-filter|perspective|isolation|will-change|contain)\s*:",
        re.I,
    )
    for css_file in sorted(styles_dir.glob("*.css")):
        css = re.sub(r"/\*.*?\*/", "", css_file.read_text(encoding="utf-8"), flags=re.S)
        for match in re.finditer(r"([^{}@]+)\{([^{}]*)\}", css, re.S):
            selector_group = match.group(1)
            body = match.group(2)
            # 仅检查直接选中 .col-10 或 #mainContent 本身的选择器（不含其后代选择器）。
            targets_container = any(
                re.search(r"(?:\.col-10|#mainContent)(?:[.:#\[]|\s*$)", part.strip())
                and not re.search(r"(?:\.col-10|#mainContent)\s+[^\s]", part.strip())
                for part in selector_group.split(",")
            )
            if not targets_container:
                continue
            bad = forbidden.search(body)
            assert bad is None, (
                f"{css_file.name} 在容器选择器 `{selector_group.strip()}` 上使用了禁止属性 `{bad.group(0)}`"
            )


def test_modal_lifecycle_guards_portal_and_instance_reuse():
    main_ts = (ROOT / "frontend" / "src" / "app" / "main.ts").read_text(encoding="utf-8")
    rooms_ts = (ROOT / "frontend" / "src" / "app" / "rooms.ts").read_text(encoding="utf-8")

    assert "target.parentElement !== document.body" in main_ts
    assert "document.body.appendChild(target)" in main_ts
    assert "bootstrap.Modal.getOrCreateInstance(modalElement).show()" in rooms_ts
    assert 'element.addEventListener("shown.bs.modal", retryHideOnShown, { once: true })' in rooms_ts
