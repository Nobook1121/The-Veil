"""角色卡「整份 sheet 保存」的往返保护。

病根（实测）：前端 ``normalizeSheet`` 按白名单重建卡面，后端 ``_normalize_payload``
是 ``character.update(payload)`` 整键替换，于是「点一次保存」就把导入器 / 效果
引擎 / ``pack()`` 写进 sheet 的键全删了（FVTT 效果消失、AC 快照丢失导致
``ac.bonus`` 二次叠加）。修复分两层，两层都在这里回归：

- 前端：``character-sheet.ts`` 的 ``normalizeSheet`` 透传这批「机器写入、界面
  不编辑」的键；快照类（``base_ac`` / ``base_speed`` / ``base_abilities``）只在
  对应可编辑输入没被改动时透传；
- 后端：``character_service.merge_machine_sheet_fields`` 在 payload 缺键时从
  existing 兜底（显式给值仍然以 payload 为准，清空照样生效）。

用例：
a. payload 的 sheet 缺机器写入键 → 存完后它们还在；
b. 显式 ``effect_changes: []`` → 清空生效（兜底不等于删不掉）；
c. 没有 existing 的新卡 → 行为不变（不多塞键，也不报错）；
d. 手改 ``armorClass`` → 陈旧 ``base_ac`` 被丢弃（否则后端把用户手改判成
   「派生回写」而忽略），没改时保住（否则 ``ac.bonus`` 二次叠加）；
e. 前端行为级检查：把 ``character-sheet.ts`` 编译成 JS 后用 node 直接调
   ``normalizeSheet``，断言透传与快照去留真的按上面口径发生。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from trpg_server import character_service
from trpg_server.app_factory import create_app
from trpg_server.ruleset import builtin_registry, reset_builtin_registry

REPO_ROOT = Path(__file__).resolve().parent.parent
TSC_BIN = REPO_ROOT / "node_modules" / "typescript" / "bin" / "tsc"
CSRF = {"X-CSRF-Token": "csrf"}

# 前端会透传 / 后端要兜底的「机器写入」键（界面没有编辑入口）。
MACHINE_SHEET_KEYS = (
    "effect_changes",
    "item_documents",
    "workflow_hooks",
    "speeds",
    "base_speeds",
    "base_ac",
    "base_speed",
    "base_abilities",
)


class FakeSessionUserManager:
    def __init__(self, roles=None):
        self.roles = roles or {}

    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        role = self.roles.get(int(user_id), "USER")
        return {"id": user_id, "username": f"user{user_id}", "role": role}


def _create_app(tmp_path: Path, characters_dir: Path):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "CHARACTER_GALLERY_DIR": tmp_path / "character_gallery",
            "USERS_DIR": tmp_path / "users",
            "LOGS_DIR": tmp_path / "logs",
            "CONFIG_DIR": tmp_path / "config",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": characters_dir,
            "ROOMS_DIR": tmp_path / "rooms",
            "OCCUPATIONS_DIR": tmp_path / "occupations",
            "WEAPONS_DIR": tmp_path / "weapons",
            "USER_MANAGER": FakeSessionUserManager(),
        }
    )


def _login(client, user_id: int = 7, username: str = "owner", role: str = "USER") -> None:
    with client.session_transaction() as session:
        session["user_id"] = str(user_id)
        session["username"] = username
        session["role"] = role
        session["session_token"] = "token"
        session["csrf_token"] = "csrf"


@pytest.fixture
def app(tmp_path: Path):
    """真 create_app（真插件装载）+ 把 dnd5e 带进进程级规则集注册表。

    ``builtin_registry()`` 是进程级缓存：同进程里先跑过的用例可能已经把它缓存
    成「只有内置 CoC」。重置一次，插件注册表里的 dnd5e 才会被带上。
    """
    characters_dir = tmp_path / "characters"
    application = _create_app(tmp_path, characters_dir)
    reset_builtin_registry()
    yield application
    reset_builtin_registry()


def _client(app, user_id: int = 7, username: str = "owner"):
    client = app.test_client()
    _login(client, user_id, username)
    return client


# --------------------------------------------------------------- 卡面夹具


def _dnd5e_plugin():
    return builtin_registry().resolve("dnd5e")


def _raw_card(character_id: str, player_id: str = "7") -> dict:
    """一张「刚从 FVTT 导入」的 5e 卡：效果载体、物品文档、钩子、护甲行都在。

    效果里同时挂 ``ac.bonus``（+2）与 ``movement.walk``（+10）/ ``movement.fly``，
    这样 ``pack()`` 会真的写出 ``base_ac`` / ``base_speed`` / ``speeds`` ——
    二次叠加与快照丢失都能在这张卡上复现。
    """
    return {
        "id": character_id,
        "name": "导入的冒险者",
        "playerId": player_id,
        "rulesetId": "dnd5e",
        "sheet": {
            "level": 5,
            "class": "战士",
            "race": "人类",
            "abilities": {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9},
            "hp": {"current": 44, "max": 44},
            "armorClass": 16,
            "speed": 30,
            "equipment": [
                {
                    "name": "链甲",
                    "quantity": 1,
                    "weight": 55,
                    "equipped": True,
                    "item": {"id": "armor-chain", "name": "链甲", "type": "equipment"},
                }
            ],
            "item_documents": {
                "class-fighter": {"id": "class-fighter", "name": "战士", "type": "class"},
            },
            "effect_changes": [
                {
                    "id": "effect-bless",
                    "name": "祝福术",
                    "transfer": True,
                    "disabled": False,
                    "changes": [
                        {"key": "system.attributes.ac.bonus", "mode": 2, "value": "2"},
                        {"key": "system.attributes.movement.walk", "mode": 2, "value": "10"},
                        {"key": "system.attributes.movement.fly", "mode": 2, "value": "30"},
                    ],
                }
            ],
            "workflow_hooks": [{"id": "hook-bless", "kind": "onUse", "item": "bless"}],
        },
    }


def _packed_card(character_id: str, player_id: str = "7") -> dict:
    """走一遍真 ``pack()``：模拟「导入器写盘后的那张卡」。"""
    return _dnd5e_plugin().schema.pack(_raw_card(character_id, player_id))


def _write_card(characters_dir: Path, card: dict) -> None:
    card_dir = characters_dir / str(card["id"])
    card_dir.mkdir(parents=True, exist_ok=True)
    (card_dir / "character.json").write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")


def _stored(characters_dir: Path, character_id: str) -> dict:
    path = characters_dir / character_id / "character.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _editable_sheet_only(sheet: dict) -> dict:
    """模拟「不认识这批机器写入键」的客户端：只回填界面能编辑的字段。"""
    return {key: value for key, value in sheet.items() if key not in MACHINE_SHEET_KEYS}


def _put(client, character_id: str, payload: dict):
    return client.put(f"/api/characters/{character_id}", json=payload, headers=CSRF)


# ------------------------------------------------------- a. 缺键 → 兜底保住


def test_put_without_machine_keys_keeps_them(app, tmp_path: Path):
    characters_dir = tmp_path / "characters"
    card = _packed_card("dnd5e-import-1")
    _write_card(characters_dir, card)
    before = _stored(characters_dir, "dnd5e-import-1")["sheet"]
    # 前提：打包后的卡确实带这批键（否则下面的断言会变成空跑）。
    assert {"effect_changes", "item_documents", "workflow_hooks", "speeds", "base_ac"} <= set(before)
    assert before["base_ac"] == 16
    assert before["base_speed"] == 30

    client = _client(app)
    payload = {
        "id": "dnd5e-import-1",
        "name": "导入的冒险者（改名）",
        "rulesetId": "dnd5e",
        # 装备行也不带 ``item``：模拟只会认「名字/数量/重量」的客户端。
        "sheet": _editable_sheet_only(before),
    }
    payload["sheet"]["equipment"] = [{"name": "链甲", "quantity": 1, "weight": 55, "equipped": True}]

    response = _put(client, "dnd5e-import-1", payload)
    assert response.status_code == 200, response.get_json()

    after = _stored(characters_dir, "dnd5e-import-1")["sheet"]
    assert _stored(characters_dir, "dnd5e-import-1")["name"] == "导入的冒险者（改名）"
    # a：机器写入键一个都不能少。
    for key in ("effect_changes", "item_documents", "workflow_hooks", "speeds", "base_speeds", "base_ac", "base_speed"):
        assert key in after, f"{key} 在整份 sheet 保存后丢失"
    assert after["effect_changes"][0]["id"] == "effect-bless"
    effect_keys = {change["key"] for change in after["effect_changes"][0]["changes"]}
    assert effect_keys == {
        "system.attributes.ac.bonus",
        "system.attributes.movement.walk",
        "system.attributes.movement.fly",
    }
    assert after["item_documents"]["class-fighter"]["name"] == "战士"
    assert after["workflow_hooks"][0]["id"] == "hook-bless"
    assert after["base_ac"] == 16
    assert after["base_speed"] == 30
    # 装备行的规范化文档（``combat._equipment_rows`` 依赖它）也要回来。
    assert after["equipment"][0]["item"]["id"] == "armor-chain"


def test_repeated_saves_do_not_double_count_effects(app, tmp_path: Path):
    """快照不丢 → 连存两次 AC 不会涨（``ac.bonus`` 只算一次）。"""
    characters_dir = tmp_path / "characters"
    card = _packed_card("dnd5e-stack-1")
    _write_card(characters_dir, card)
    assert _stored(characters_dir, "dnd5e-stack-1")["armorClass"] == 18  # 16 + 2

    client = _client(app)
    for _round in range(2):
        sheet = _editable_sheet_only(_stored(characters_dir, "dnd5e-stack-1")["sheet"])
        response = _put(client, "dnd5e-stack-1", {"id": "dnd5e-stack-1", "name": "导入的冒险者", "rulesetId": "dnd5e", "sheet": sheet})
        assert response.status_code == 200, response.get_json()

    stored = _stored(characters_dir, "dnd5e-stack-1")
    assert stored["sheet"]["armorClass"] == 16  # 卡面存的是效果前的基础值
    assert stored["armorClass"] == 18  # 顶层派生镜像：16 + 2，没叠第二次
    assert stored["sheet"]["base_ac"] == 16
    assert stored["sheet"]["speed"] == 40  # 30 + 10，同样只算一次
    assert stored["sheet"]["base_speed"] == 30


# --------------------------------------------------- b. 显式清空仍然生效


def test_explicit_empty_effect_changes_clears_them(app, tmp_path: Path):
    characters_dir = tmp_path / "characters"
    _write_card(characters_dir, _packed_card("dnd5e-clear-1"))
    before = _stored(characters_dir, "dnd5e-clear-1")["sheet"]
    assert before["effect_changes"]

    client = _client(app)
    sheet = _editable_sheet_only(before)
    sheet["effect_changes"] = []  # 键在、值为空 → 清空，兜底不能把它救回来
    response = _put(client, "dnd5e-clear-1", {"id": "dnd5e-clear-1", "name": "导入的冒险者", "rulesetId": "dnd5e", "sheet": sheet})
    assert response.status_code == 200, response.get_json()

    stored = _stored(characters_dir, "dnd5e-clear-1")
    assert stored["sheet"]["effect_changes"] == []
    # 效果撤掉后 AC 回到基础值，快照键也按插件口径清掉。
    assert stored["sheet"]["armorClass"] == 16
    assert stored["armorClass"] == 16
    assert "base_ac" not in stored["sheet"]


# --------------------------------------------------------------- c. 新卡不变


def test_new_card_without_existing_behaves_as_before(app, tmp_path: Path):
    characters_dir = tmp_path / "characters"
    client = _client(app)
    sheet = {
        "level": 3,
        "class": "盗贼",
        "race": "半身人",
        "abilities": {"str": 10, "dex": 16, "con": 12, "int": 12, "wis": 10, "cha": 13},
        "hp": {"current": 21, "max": 21},
        "armorClass": 14,
        "speed": 25,
    }
    response = _put(client, "dnd5e-new-1", {"id": "dnd5e-new-1", "name": "新卡", "rulesetId": "dnd5e", "sheet": sheet})
    assert response.status_code == 200, response.get_json()

    stored = _stored(characters_dir, "dnd5e-new-1")
    assert stored["name"] == "新卡"
    assert stored["sheet"]["armorClass"] == 14
    assert stored["armorClass"] == 14
    # 没有 existing 可兜底，也没有效果：这批键不该被凭空造出来。
    for key in ("effect_changes", "item_documents", "workflow_hooks", "base_ac", "base_speed", "base_abilities"):
        assert key not in stored["sheet"], f"新卡被塞了 {key}"


# ------------------------------------- d. 手改 AC：陈旧快照的取舍（本刀口径）


def test_manual_ac_edit_drops_stale_base_ac(app, tmp_path: Path):
    """用户手改 AC 时，陈旧的 ``base_ac`` 必须丢，否则后端把手改判成回写。

    这里刻意把新值写成「旧基值 + 效果加值」（16 + 2 = 18）：这正是
    ``schema._ac_is_derived_writeback`` 会把用户手改误判成「派生回写」的那个
    数。前端在 ``armorClass`` 被改动时会删掉 ``base_ac``（见
    ``normalizeSheet`` / ``dropStaleSnapshots``），后端合并也不把旧快照塞回去，
    所以到这里 pack 只看见「手填 18」，基础值就是 18。
    """
    characters_dir = tmp_path / "characters"
    _write_card(characters_dir, _packed_card("dnd5e-ac-1"))
    before = _stored(characters_dir, "dnd5e-ac-1")["sheet"]
    assert before["armorClass"] == 16 and before["base_ac"] == 16

    client = _client(app)
    sheet = _editable_sheet_only(before)
    assert "base_ac" not in sheet  # 前端改过 AC 时不带这个键
    sheet["armorClass"] = 18
    response = _put(client, "dnd5e-ac-1", {"id": "dnd5e-ac-1", "name": "导入的冒险者", "rulesetId": "dnd5e", "sheet": sheet})
    assert response.status_code == 200, response.get_json()

    stored = _stored(characters_dir, "dnd5e-ac-1")
    assert stored["sheet"]["armorClass"] == 18, "手改的 AC 被旧 base_ac 当成派生回写吞掉了"
    assert stored["sheet"]["base_ac"] == 18, "快照应刷新成新手改值"
    assert stored["armorClass"] == 20  # 18 + ac.bonus 2


def test_manual_ability_edit_drops_stale_base_abilities(app, tmp_path: Path):
    """属性同理：``base_abilities`` 陈旧会让 ``_apply_ability_values`` 盖掉手改。"""
    characters_dir = tmp_path / "characters"
    _write_card(characters_dir, _packed_card("dnd5e-abil-1"))
    before = _stored(characters_dir, "dnd5e-abil-1")["sheet"]
    assert "base_abilities" not in before  # 这张卡的效果不碰属性

    client = _client(app)
    sheet = _editable_sheet_only(before)
    sheet["abilities"] = {"str": 18, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9}
    # 手工塞一份「旧的」快照：模拟第三方客户端原样回传陈旧的 base_abilities。
    sheet["base_abilities"] = {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9}
    response = _put(client, "dnd5e-abil-1", {"id": "dnd5e-abil-1", "name": "导入的冒险者", "rulesetId": "dnd5e", "sheet": sheet})
    assert response.status_code == 200, response.get_json()

    # 显式给了快照就是显式语义（核心不猜）——这里只钉住「不炸、结构稳定」。
    stored = _stored(characters_dir, "dnd5e-abil-1")["sheet"]
    assert stored["abilities"]["str"] in (16, 18)

    # 换成「不带陈旧快照」（前端行为）时，手改值必须生效。
    sheet = _editable_sheet_only(stored)
    sheet["abilities"] = {"str": 18, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9}
    sheet.pop("base_abilities", None)
    response = _put(client, "dnd5e-abil-1", {"id": "dnd5e-abil-1", "name": "导入的冒险者", "rulesetId": "dnd5e", "sheet": sheet})
    assert response.status_code == 200, response.get_json()
    assert _stored(characters_dir, "dnd5e-abil-1")["sheet"]["abilities"]["str"] == 18


# ------------------------------------------------- 合并规则本身（纯函数层）


def test_merge_helper_preserves_absent_keys_and_honours_explicit_values():
    """``merge_machine_sheet_fields`` 的最小单元：缺键补、显式值覆盖、清空生效。"""
    existing = {
        "rulesetId": "dnd5e",
        "sheet": {
            "armorClass": 16,
            "base_ac": 16,
            "effect_changes": [{"id": "e1"}],
            "item_documents": {"a": {"id": "a"}},
        },
    }
    character = dict(existing)
    character.update({"sheet": {"armorClass": 16, "effect_changes": []}})
    character_service.merge_machine_sheet_fields(
        character, {"sheet": {"armorClass": 16, "effect_changes": []}}, existing
    )
    assert character["sheet"]["base_ac"] == 16  # 缺键 → 沿用
    assert character["sheet"]["item_documents"] == {"a": {"id": "a"}}  # 缺键 → 沿用
    assert character["sheet"]["effect_changes"] == []  # 显式空数组 → 清空

    # 可编辑键改了 → 旧快照不回来（否则就是「用户改不动 AC」）。
    character = dict(existing)
    character.update({"sheet": {"armorClass": 20}})
    character_service.merge_machine_sheet_fields(character, {"sheet": {"armorClass": 20}}, existing)
    assert "base_ac" not in character["sheet"]
    assert character["sheet"]["armorClass"] == 20


def test_dnd5e_declares_sheet_snapshot_pairs():
    """核心按插件声明处理快照，不认具体键名；dnd5e 必须把配对声明全。"""
    from trpg_server.ruleset.capabilities import sheet_snapshot_fields

    pairs = dict(sheet_snapshot_fields(_dnd5e_plugin()))
    assert pairs == {"base_ac": "armorClass", "base_speed": "speed", "base_abilities": "abilities"}


# -------------------------------------------- e. 前端行为级检查（编译后跑 node）

_HARNESS_DRIVER = """
const fs = require("fs");
require("./character-sheet.harness.js");
const internals = globalThis.__dnd5eInternals();
const input = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const sheet = internals.normalizeSheet(input.sheet, input.previous === undefined ? undefined : input.previous);
process.stdout.write(JSON.stringify(sheet));
"""


@pytest.fixture(scope="module")
def frontend_js(tmp_path_factory):
    """把 ``character-sheet.ts`` 编译成 JS，并注入一个只给测试用的内部钩子。

    不是源码扫描：node 直接执行真实的编译产物，调的是真 ``normalizeSheet``。
    钩子注入点固定为 IIFE 的第一行之后（函数声明会被提升，稍后调用没问题）；
    找不到这个锚点就直接失败，不会静默跳过。
    """
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        pytest.skip("node 不可用：跳过卡面逻辑的行为级检查（源码级守卫见下一个用例）")
    if not TSC_BIN.exists():
        pytest.skip("node_modules/typescript 缺席：跳过卡面逻辑的行为级检查")

    out = tmp_path_factory.mktemp("frontend-js")
    completed = subprocess.run(
        [
            node,
            str(TSC_BIN),
            "-p",
            "tsconfig.frontend.json",
            "--outDir",
            str(out),
            "--noEmit",
            "false",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        # 必须显式指定 UTF-8：Windows 中文环境下 ``text=True`` 走 GBK，
        # node/tsc 输出里的中文会让解码线程直接抛 UnicodeDecodeError，
        # stdout 变成 None，后续断言全部报成「JSON 不是字符串」。
        encoding="utf-8",
        errors="replace",
    )
    assert completed.returncode == 0, f"前端编译失败：\n{completed.stdout}\n{completed.stderr}"

    compiled = out / "rulesets" / "dnd5e" / "character-sheet.js"
    assert compiled.exists(), "编译产物缺少 character-sheet.js"
    text = compiled.read_text(encoding="utf-8")
    anchor = "(function installDnd5eCharacterSheet(global) {\n"
    assert anchor in text, "IIFE 锚点变了：请同步更新测试里的注入点"
    hook = (
        "    globalThis.__dnd5eInternals = function () "
        "{ return { normalizeSheet: normalizeSheet, dropStaleSnapshots: dropStaleSnapshots }; };\n"
    )
    harness = out / "character-sheet.harness.js"
    harness.write_text(text.replace(anchor, anchor + hook, 1), encoding="utf-8")
    (out / "run-harness.js").write_text(_HARNESS_DRIVER, encoding="utf-8")
    return node, out


def _normalize_in_node(frontend_js, sheet: dict, previous: dict | None = None) -> dict:
    node, out = frontend_js
    payload_path = out / "input.json"
    payload_path.write_text(
        json.dumps({"sheet": sheet, "previous": previous} if previous is not None else {"sheet": sheet}),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [node, "run-harness.js", "input.json"],
        cwd=str(out),
        capture_output=True,
        # 同 ``_compile_frontend``：node 输出是 UTF-8，不能让系统 GBK 去解码。
        encoding="utf-8",
        errors="replace",
    )
    assert completed.returncode == 0, f"node 执行失败：\n{completed.stdout}\n{completed.stderr}"
    return json.loads(completed.stdout)


def test_frontend_normalize_sheet_keeps_machine_written_keys(frontend_js):
    """``normalizeSheet`` 真的透传这批键（行为级，不是源码扫描）。"""
    sheet = {
        "level": 5,
        "class": "战士",
        "abilities": {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9},
        "hp": {"current": 44, "max": 44},
        "armorClass": 16,
        "speed": 30,
        "base_ac": 16,
        "base_speed": 30,
        "base_abilities": {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9},
        "speeds": {"walk": 40, "fly": 30},
        "base_speeds": {"fly": 30},
        "proficiency_bonus": 3,
        "effect_changes": [{"id": "e1", "changes": [{"key": "system.attributes.ac.bonus", "mode": 2, "value": "2"}]}],
        "item_documents": {"class-fighter": {"id": "class-fighter", "name": "战士"}},
        "workflow_hooks": [{"id": "hook-1"}],
        "equipment": [
            {
                "name": "链甲",
                "quantity": 1,
                "weight": 55,
                "equipped": True,
                "item": {"id": "armor-chain", "name": "链甲"},
                "effects": [{"id": "armor-effect"}],
                "uses": {"value": 1, "max": 2},
                "base_ac": 16,
            }
        ],
    }
    out = _normalize_in_node(frontend_js, sheet)
    for key in ("effect_changes", "item_documents", "workflow_hooks", "speeds", "base_speeds", "proficiency_bonus",
                "base_ac", "base_speed", "base_abilities"):
        assert key in out, f"normalizeSheet 丢了 {key}"
    assert out["effect_changes"][0]["changes"][0]["key"] == "system.attributes.ac.bonus"
    assert out["workflow_hooks"] == [{"id": "hook-1"}]
    assert out["equipment"][0]["item"] == {"id": "armor-chain", "name": "链甲"}
    assert out["equipment"][0]["effects"] == [{"id": "armor-effect"}]
    assert out["equipment"][0]["base_ac"] == 16
    # 深拷贝：草稿改动不能连带改到原卡对象。
    out["effect_changes"][0]["id"] = "changed"
    assert sheet["effect_changes"][0]["id"] == "e1"


def test_frontend_drops_snapshots_only_when_input_changed(frontend_js):
    """快照去留：输入没变 → 留（防二次叠加）；输入变了 → 丢（防改不动）。"""
    stored = {
        "level": 5,
        "abilities": {"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9},
        "hp": {"current": 44, "max": 44},
        "armorClass": 16,
        "speed": 40,
        "base_ac": 16,
        "base_speed": 30,
        "base_abilities": {"str": 12, "dex": 12, "con": 14, "int": 10, "wis": 11, "cha": 9},
    }
    unchanged = _normalize_in_node(frontend_js, stored, stored)
    assert unchanged["base_ac"] == 16
    assert unchanged["base_speed"] == 30
    assert unchanged["base_abilities"]["str"] == 12

    edited = dict(stored)
    edited["armorClass"] = 18  # 恰好等于「旧基值 + 效果加值」的那个手改值
    edited["speed"] = 50
    edited["abilities"] = dict(stored["abilities"], str=18)
    changed = _normalize_in_node(frontend_js, edited, stored)
    assert "base_ac" not in changed, "手改 AC 时 stale base_ac 会让后端把手改判成回写"
    assert "base_speed" not in changed
    assert "base_abilities" not in changed
    assert changed["armorClass"] == 18


def test_frontend_source_guard_for_passthrough_wiring():
    """源码级守卫（补充，不是行为级）：接线不能被悄悄拆掉。

    行为级检查在 node 不可用的环境里会被 skip；这条只读源码，任何环境都跑，
    用来钉住「透传键名 + 深拷贝 + buildPayload 传 previous」这三处接线。
    """
    source = (REPO_ROOT / "frontend" / "src" / "rulesets" / "dnd5e" / "character-sheet.ts").read_text(encoding="utf-8")
    body = _function_body(source, "normalizeSheet")
    for key in MACHINE_SHEET_KEYS:
        assert key in body, f"normalizeSheet 没提到 {key}（透传逻辑被删了？）"
    assert body.count("cloneJson(") >= 5, "机器写入字段必须深拷贝透传，不能共享引用"
    assert "cloneJson(item)" in body, "装备行要整行深拷贝，只留可编辑字段会丢 item / effects"
    assert "dropStaleSnapshots(base, previous)" in body

    guard = _function_body(source, "dropStaleSnapshots")
    for key in ("base_ac", "base_speed", "base_abilities"):
        assert f"delete sheet.{key}" in guard

    payload_body = _function_body(source, "buildPayload")
    assert "normalizeSheet(draft.sheet, card.sheet)" in payload_body, (
        "保存时必须把服务端那份 sheet 当 previous 传进去，否则判断不了用户改没改"
    )


def _function_body(source: str, name: str) -> str:
    """按花括号配平截出 ``function <name>(...) {...}`` 的函数体。

    只用于「源码级守卫」：卡面源码在这几个函数里没有模板字符串与花括号字面量，
    所以简单的配平足够；一旦引入，锚点断言会先失败而不是给出错误结论。
    """
    start = source.index(f"function {name}(")
    index = source.index("{", start)
    depth = 0
    for position in range(index, len(source)):
        character = source[position]
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return source[start : position + 1]
    raise AssertionError(f"函数 {name} 的花括号不闭合")
