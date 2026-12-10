"""发布包首启必须进入安装向导：模板、种子配置、状态接口与打包守卫。

首启状态的真实来源是 ``data/config/general.toml`` 的 ``[site] setup_dismissed``：
首次启动时由 ``config/templates/general.toml`` 复制生成；只要该值为 false 且系统里
没有任何 OWNER，``/api/setup/status`` 就会返回 ``setup_required=true``。
发布包不得包含 ``data/config`` / ``data/runtime`` / 用户库，否则解压后可能直接跳过向导。
"""

from pathlib import Path

import tomlkit

from trpg_server.app_factory import create_app
from trpg_server.config.bootstrap import ensure_user_config
from trpg_server.users.database import UserDatabase
from trpg_server.users.service import UserService

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "config" / "templates" / "general.toml"
PACKAGE_SCRIPT = REPO_ROOT / "scripts" / "package-release.ps1"


def _template_site() -> dict:
    return tomlkit.parse(TEMPLATE.read_text(encoding="utf-8"))["site"]


def _fresh_app(tmp_path: Path):
    config_dir = tmp_path / "config"
    database = UserDatabase(tmp_path / "users" / "users.sqlite3")
    database.initialize()
    manager = UserService(database, ip_config_dir=tmp_path / "users" / "ip_configs")
    base = {
        "TESTING": True,
        "SECRET_KEY": "test",
        "USERS_DIR": tmp_path / "users",
        "LOGS_DIR": tmp_path / "logs",
        "CONFIG_DIR": config_dir,
        "SCENARIOS_DIR": tmp_path / "scenarios",
        "CHARACTERS_DIR": tmp_path / "characters",
        "ROOMS_DIR": tmp_path / "rooms",
        "OCCUPATIONS_DIR": tmp_path / "occupations",
        "WEAPONS_DIR": tmp_path / "weapons",
        "SCENARIO_IMPORTS_DIR": tmp_path / "scenario_imports",
        "NARRATIVE_JOBS_DIR": tmp_path / "narrative_jobs",
        "USER_MANAGER": manager,
    }
    return create_app(base), config_dir


def _site_status(app) -> dict:
    response = app.test_client().get("/api/setup/status")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["success"] is True
    return payload["data"]


def test_template_keeps_setup_wizard_enabled():
    """配置模板必须让首启进入向导；改成 true 时本测试先红。"""
    assert _template_site()["setup_dismissed"] is False


def test_fresh_config_seeds_setup_dismissed_false(tmp_path):
    """空配置目录首次启动时，种子 general.toml 必须保持 setup_dismissed=false。"""
    config_dir = tmp_path / "config"

    created = ensure_user_config(config_dir)
    assert config_dir / "general.toml" in created

    seeded = tomlkit.parse((config_dir / "general.toml").read_text(encoding="utf-8"))
    assert seeded["site"]["setup_dismissed"] is False


def test_fresh_deployment_reports_setup_required(tmp_path):
    """干净部署（无配置、无 OWNER）的状态接口必须要求进入安装向导。"""
    app, config_dir = _fresh_app(tmp_path)

    status = _site_status(app)

    assert (config_dir / "general.toml").exists()
    assert status["owner_exists"] is False
    assert status["setup_dismissed"] is False
    assert status["setup_required"] is True


def test_package_script_guards_first_run_state():
    """打包脚本必须把首启规则固化成失败即中止的校验。"""
    script = PACKAGE_SCRIPT.read_text(encoding="utf-8")

    for forbidden in ("data/config", "data/runtime", "data/users", "backend/data"):
        assert forbidden in script, f"打包脚本缺少禁止目录: {forbidden}"

    assert "Assert-FirstRunReady" in script
    assert "Assert-ZipFirstRunReady" in script
    assert "setup_dismissed" in script
    assert "dist/public/js/setup-wizard.js" in script


def test_package_script_excludes_local_demo_scenario_and_cards():
    """演示剧本与预置角色卡只在本机保留，打包脚本必须显式守住。"""
    script = PACKAGE_SCRIPT.read_text(encoding="utf-8")

    # 演示剧本在禁止清单里，打包失败即中止，不靠事后删文件。
    assert "data/scenarios/scenario-demo-dnd5e-001" in script
    # 只按目录名复制示例剧本，不整目录复制 data/scenarios。
    assert "Copy-Relative 'data/scenarios'" not in script
    assert "Copy-Relative 'data/scenarios/scenario-1793438085450'" in script
    # 预置角色卡位于 data/runtime/characters，随 data/runtime 一起排除。
    assert "'data/runtime'" in script


def test_package_script_bundles_official_plugins_enabled():
    """官方 7 个随包插件并默认启用，且只复制白名单。"""
    script = PACKAGE_SCRIPT.read_text(encoding="utf-8")

    assert (
        "$officialPlugins = @('dnd5e-srd', 'dnd5e', 'dnd5e-vtt', 'veil-map', 'fvtt-world-import', 'dice-maiden', 'motion-dice')"
        in script
    )
    assert 'Copy-Relative "data/plugins/$plugin"' in script
    assert "data/plugins/enabled.json" in script
    assert "Assert-OfficialPlugins" in script
    assert "Assert-ZipOfficialPlugins" in script
    # 不能整目录复制，否则会把本机安装的第三方插件一起打进包。
    assert "Copy-Relative 'data/plugins'" not in script
    # 演示剧本仍然排除。
    assert "data/scenarios/scenario-demo-dnd5e-001" in script


def test_requirements_txt_excludes_dev_test_tools():
    """运行依赖清单不包含 pytest 测试框架，测试依赖收敛到 requirements-dev.txt。"""
    req_lines = [
        line.strip()
        for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any(line.lower().startswith("pytest") for line in req_lines)

    dev_req = (REPO_ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "-r requirements.txt" in dev_req
    assert "pytest" in dev_req


def test_package_script_excludes_dev_materials_and_bundles_rulesets():
    """打包脚本排除前端源码、开发配置、测试与 kiwee 本地库，并补齐 CoC7 目录与玩家打包 Skill。"""
    script = PACKAGE_SCRIPT.read_text(encoding="utf-8")

    for forbidden in (
        "'frontend'",
        "'package.json'",
        "'tsconfig.json'",
        "'requirements-dev.txt'",
        "'requirements-all.txt'",
        "'scripts/build-frontend.mjs'",
        "'skills/film-scoring'",
        "'skills/scenario-create'",
        "'data/plugins/dnd5e/kiwee-data'",
    ):
        assert forbidden in script, f"打包脚本缺少禁止项: {forbidden}"

    assert "'data/rulesets'" in script
    assert "Copy-Relative 'skills/scenario-import'" in script
    assert "Assert-NoDevArtifacts" in script
    assert "Assert-ZipNoDevArtifacts" in script
