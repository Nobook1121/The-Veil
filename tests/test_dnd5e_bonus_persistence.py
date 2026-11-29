"""可选加值已用次数的**跨房间持久化**（窄写 + 服务端权威）。

病根：次数只落在房间快照（``info.json`` 的 ``members[].character_card.sheet``），
持久卡 ``character.json`` 里从来没有这两个键，于是「换房间 / 重新绑卡」= 从画廊卡
重新开始 = 回满次。修复走方案 A：

- 扣减之后把「该跟随持久卡」的那部分**窄写**进 ``character.json``
  （:func:`character_service.apply_sheet_key_updates`，只 SET 指定键、原子写，
  **不**经 ``apply_save`` / ``_sync_room_character_snapshots``——那会把房间内的
  HP / 法术位 used / 生命骰 / 同调一起打回持久卡的值）；
- 绑卡（:func:`room_ops.cards._sanitize_character_card`）与卡面编辑器保存
  （``apply_save``）都以**磁盘**为准：客户端提交的旧值不算数；
- 长休清空两处一起清，否则会出现「长休过但换个房间还是已用」的反向封印。

本文件按方案的测试清单组织：

1. 窄写本身（只改指定键 / ``None`` 删键 / 卡不存在 / 并发）；
2. 掷骰链路（两处一致 / 持久卡写失败退化 / ``dry_run`` 不写 / 长休与短休）；
3. 换房间（漏洞是否真堵住 / 旧快照被覆盖 / AI 玩家 / 占用锁前提）；
4. 编辑器（整份 sheet 回传不改持久键）；
5. 规则集边界（没配 ``count`` 的加值、``each-turn`` 口径、战斗推进）。

随机数一律注入：``rng`` 在 d20 上回 10、在 d4 上回 3，期望值是算术题。
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

import pytest

from trpg_server import character_service, room_rest, room_rules
from trpg_server.agents.tools import dice as dice_tools
from trpg_server.app_factory import create_app
from trpg_server.json_store import read_json, write_json_atomic
from trpg_server.ruleset import builtin_registry, reset_builtin_registry
from trpg_server.ruleset.contracts import CheckRequest
from trpg_server.site_agent_auth import Actor

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "data" / "plugins"
DND5E_DIR = PLUGIN_ROOT / "dnd5e"
if str(DND5E_DIR) not in sys.path:
    sys.path.insert(0, str(DND5E_DIR))

from dnd5e_plugin import effect_changes as ec  # noqa: E402

#: 力量 14 → +2；rng 在 d20 上回 10、在其它骰上回 3。
STAT_MODIFIER = 2
D20 = 10
D4 = 3
#: 持久卡 / 房间卡共用的角色卡 id（绑卡、占用锁、持久落点都按它对齐）。
CARD_ID = "dnd5e-bonus-persist"


def _rng(sides: int) -> int:
    return D20 if int(sides) == 20 else D4


class FakeSessionUserManager:
    def __init__(self) -> None:
        pass

    def is_session_current(self, user_id, token):
        return True

    def get_user_by_id(self, user_id):
        return {"id": user_id, "username": f"user{user_id}", "role": "ADMIN"}


@pytest.fixture
def app(tmp_path: Path):
    """真 ``create_app``（真插件装载）+ 临时角色卡 / 房间目录。

    ``builtin_registry()`` 与插件运行时都是进程级缓存，用前用后各重置一次，
    避免同进程里别的用例把它留成「只有内置 CoC」。
    """
    application = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "CHARACTER_GALLERY_DIR": tmp_path / "character_gallery",
            "USERS_DIR": tmp_path / "users",
            "LOGS_DIR": tmp_path / "logs",
            "CONFIG_DIR": tmp_path / "config",
            "SCENARIOS_DIR": tmp_path / "scenarios",
            "CHARACTERS_DIR": tmp_path / "characters",
            "ROOMS_DIR": tmp_path / "rooms",
            "OCCUPATIONS_DIR": tmp_path / "occupations",
            "WEAPONS_DIR": tmp_path / "weapons",
            "USER_MANAGER": FakeSessionUserManager(),
            "AUTOSAVE_SCHEDULER_DISABLED": True,
            "ROOM_CLEANUP_SCHEDULER_DISABLED": True,
        }
    )
    reset_builtin_registry()
    with application.app_context():
        yield application
    reset_builtin_registry()


def _plugin():
    return builtin_registry().resolve("dnd5e")


# ---------------------------------------------------------------------------
# 卡面样本
# ---------------------------------------------------------------------------


def _effect(name: str, changes: list[dict]) -> dict:
    return {"id": f"eff-{name}", "name": name, "transfer": True, "disabled": False, "changes": changes}


def _change(key: str, value) -> dict:
    return {"key": key, "mode": ec.MODE_OVERRIDE, "value": value}


def _guidance_effect(*, count: int | str) -> dict:
    """神导术：midi-qol 的 ``flags.midi-qol.optional.guidance.*``（带次数）。"""
    return _effect(
        "神导术",
        [
            _change("flags.midi-qol.optional.guidance.label", "神导术"),
            _change("flags.midi-qol.optional.guidance.count", count),
            _change("flags.midi-qol.optional.guidance.check.all", "1d4"),
        ],
    )


def _counsel_effect(*, count: int | None = None) -> dict:
    """建言：只有 ``check.all`` 的加值；``count=None`` 表示没配次数（不限）。"""
    changes = [
        _change("flags.midi-qol.optional.counsel.label", "建言"),
        _change("flags.midi-qol.optional.counsel.check.all", "1d4"),
    ]
    if count is not None:
        changes.append(_change("flags.midi-qol.optional.counsel.count", count))
    return _effect("建言", changes)


def _packed_card(effects: list[dict] | None = None) -> dict:
    """走真插件 ``pack()`` 生成卡面（与真实保存同形，含 ``sheet`` 信封）。

    这就是**画廊卡**的样子：不带 ``optional_bonus_used``——换房间后回满次的漏洞
    正是从这里来的。
    """
    return _plugin().schema.pack(
        {
            "id": CARD_ID,
            "name": "皮普",
            "playerId": "1",
            "sheet": {
                "level": 5,
                "class": "牧师",
                "abilities": {"str": 14, "dex": 12, "con": 12, "int": 10, "wis": 15, "cha": 10},
                "hp": {"current": 30, "max": 30},
                "equipment": [],
                "effect_changes": list(effects or []),
            },
        }
    )


def _card_used(card: dict) -> dict:
    return dict((card.get("sheet") or {}).get("optional_bonus_used") or {})


def _card_reset(card: dict) -> dict:
    return dict((card.get("sheet") or {}).get("optional_bonus_reset") or {})


def _remaining(card: dict) -> dict:
    options = _plugin().checks.bonus_options(card, _check_request())
    return {str(item["id"]): item["remaining"] for item in options}


def _check_request(**kwargs) -> CheckRequest:
    payload = {"kind": "check", "name": "力量检定", "target": 15}
    payload.update(kwargs)
    return CheckRequest(**payload)


# ---------------------------------------------------------------------------
# 持久卡 / 房间样本
# ---------------------------------------------------------------------------


def _persistent_path() -> Path:
    return character_service.character_json_path(CARD_ID)


def _save_persistent_card(card: dict) -> dict:
    write_json_atomic(_persistent_path(), card)
    return card


def _persistent_card() -> dict:
    return read_json(_persistent_path(), default={})


class RoomContext:
    """带房间目录的上下文：``room_info()`` 每次都从 ``info.json`` 重读一份快照。"""

    def __init__(self, room_dir: Path, room_id: str) -> None:
        self.room_dir = room_dir
        self.room_id = room_id
        self.config_dir = None
        self.user_id = 1
        self.tool_state = {}

    def room_info(self) -> dict:
        return room_rules.load_room_info(self.room_dir)


def _room(
    tmp_path: Path,
    card: dict,
    *,
    room_id: str = "room-a",
    active: bool = True,
) -> RoomContext:
    info = {
        "id": room_id,
        "name": room_id,
        "ruleset_id": "dnd5e",
        "house_rules": {},
        "members": [
            {
                "user_id": 1,
                "username": "皮普",
                "character_card": card,
                "character_state": {},
                "is_active": active,
            }
        ],
    }
    room_dir = tmp_path / "rooms" / room_id
    room_dir.mkdir(parents=True, exist_ok=True)
    room_rules.save_room_info(room_dir, info)
    return RoomContext(room_dir, room_id)


def _room_card(tmp_path: Path, room_id: str = "room-a") -> dict:
    return room_rules.load_room_info(tmp_path / "rooms" / room_id)["members"][0]["character_card"]


def _set_member_active(tmp_path: Path, room_id: str, active: bool) -> None:
    """模拟「退出房间」：成员离场，占用锁随之释放。"""
    room_dir = tmp_path / "rooms" / room_id
    info = room_rules.load_room_info(room_dir)
    info["members"][0]["is_active"] = active
    room_rules.save_room_info(room_dir, info)


def _roll(context: RoomContext, *, use_optional: list[str] | None = None, **extra) -> dict:
    arguments = {"player_name": "皮普", "name": "力量检定", "dc": 15}
    if use_optional is not None:
        arguments["use_optional"] = use_optional
    arguments.update(extra)
    return dice_tools.roll_room_check(arguments, context, rng=_rng)


def _system_actor() -> Actor:
    """可以写任意角色卡的身份（与归档写回用的是同一个 ``system_actor`` 口径）。"""
    return Actor(
        user_id=1,
        username="dev",
        role="ADMIN",
        permissions=frozenset({"characters.manage_all", "characters.create"}),
        room_ids=frozenset(),
    )


# ---------------------------------------------------------------------------
# 1. 窄写本身
# ---------------------------------------------------------------------------


def test_narrow_write_only_touches_the_given_key(app) -> None:
    """只 SET 指定键：其它 sheet 键与顶层信封逐字节不变。"""
    card = _packed_card([_guidance_effect(count=2)])
    card["sheet"]["hp"] = {"current": 7, "max": 30, "temp": 3}
    card["sheet"]["spellcasting"] = {"slots": {"1": {"used": 2, "max": 4}}}
    card["sheet"]["equipment"] = [{"name": "圣徽", "quantity": 1}]
    card["sheet"]["attunement"] = ["圣徽"]
    _save_persistent_card(card)
    before = _persistent_card()

    applied = character_service.apply_sheet_key_updates(
        CARD_ID, {"optional_bonus_used": {"midi:guidance": 1}}
    )
    assert applied == {"optional_bonus_used": {"midi:guidance": 1}}

    expected = dict(before)
    expected["sheet"] = {**before["sheet"], "optional_bonus_used": {"midi:guidance": 1}}
    # 房间运行时字段（HP / 法术位 used / 同调 / 装备）一个字节都不动，
    # 顶层信封（updatedAt 等）也不动——否则每掷一次骰子都会把卡顶到画廊最前。
    assert _persistent_card() == expected


def test_none_deletes_the_key_and_a_missing_key_is_a_noop(app) -> None:
    """``value=None`` 删键（长休清空）；键本来不存在时返回 ``{}`` 且不写脏数据。"""
    _save_persistent_card(_packed_card([_guidance_effect(count=2)]))
    character_service.apply_sheet_key_updates(
        CARD_ID,
        {
            "optional_bonus_used": {"midi:guidance": 2},
            "optional_bonus_reset": {"midi:guidance": "turn"},
        },
    )
    assert _persistent_card()["sheet"]["optional_bonus_used"] == {"midi:guidance": 2}

    applied = character_service.apply_sheet_key_updates(
        CARD_ID, {"optional_bonus_used": None, "optional_bonus_reset": None}
    )
    assert applied == {"optional_bonus_used": None, "optional_bonus_reset": None}
    sheet = _persistent_card()["sheet"]
    assert "optional_bonus_used" not in sheet
    assert "optional_bonus_reset" not in sheet

    # 再删一次：没有键就没有变化，也不留下「空 dict」这种半个状态。
    assert character_service.apply_sheet_key_updates(CARD_ID, {"optional_bonus_used": None}) == {}
    assert "optional_bonus_used" not in _persistent_card()["sheet"]


def test_missing_card_or_empty_id_does_not_create_anything(app) -> None:
    """卡不存在 / id 为空：不抛异常、不建目录、不建脏文件。"""
    characters_dir = Path(app.config["CHARACTERS_DIR"])
    assert character_service.apply_sheet_key_updates("", {"optional_bonus_used": {"a": 1}}) == {}
    assert character_service.apply_sheet_key_updates(
        "no-such-card", {"optional_bonus_used": {"a": 1}}
    ) == {}
    assert not (characters_dir / "no-such-card").exists()


def test_concurrent_narrow_writes_do_not_roll_back(app) -> None:
    """两个线程同时窄写不同键：卡级锁保证谁都不会被另一方的旧快照覆盖。"""
    _save_persistent_card(_packed_card())

    def worker(key: str) -> None:
        # 线程里没有继承应用上下文（``current_app`` 是线程局部的），自己推一个，
        # 窄写才会读到本用例的临时 CHARACTERS_DIR。
        with app.app_context():
            for index in range(20):
                character_service.apply_sheet_key_updates(CARD_ID, {key: {f"n{index}": 1}})

    threads = [
        threading.Thread(target=worker, args=("optional_bonus_used",)),
        threading.Thread(target=worker, args=("optional_bonus_reset",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    sheet = _persistent_card()["sheet"]
    # 没有卡级锁时「读 → 改 → 写」会互相吃掉对方的键（后写者用旧快照覆盖）。
    assert sheet["optional_bonus_used"] == {"n19": 1}
    assert sheet["optional_bonus_reset"] == {"n19": 1}


# ---------------------------------------------------------------------------
# 2. 掷骰链路
# ---------------------------------------------------------------------------


def test_roll_keeps_room_snapshot_and_persistent_card_equal(app, tmp_path) -> None:
    """同一次扣减：房间快照与持久卡的已用次数相等（绝对值，天然幂等）。"""
    _save_persistent_card(_packed_card([_guidance_effect(count=2)]))
    context = _room(tmp_path, _packed_card([_guidance_effect(count=2)]))

    first = _roll(context, use_optional=["midi:guidance"])
    assert first["total"] == D20 + STAT_MODIFIER + D4
    assert first["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 1}}
    assert _card_used(_room_card(tmp_path)) == {"midi:guidance": 1}
    assert _card_used(_persistent_card()) == {"midi:guidance": 1}

    second = _roll(context, use_optional=["midi:guidance"])
    assert second["sheet_updates"] == {"optional_bonus_used": {"midi:guidance": 2}}
    assert _card_used(_room_card(tmp_path)) == {"midi:guidance": 2}
    assert _card_used(_persistent_card()) == {"midi:guidance": 2}

    # 次数用完之后：清单空、不写持久卡、也不把它删掉（删掉等于回满次）。
    third = _roll(context, use_optional=["midi:guidance"])
    assert third["total"] == D20 + STAT_MODIFIER
    assert "sheet_updates" not in third
    assert _card_used(_persistent_card()) == {"midi:guidance": 2}


def test_persistent_write_failure_still_keeps_the_roll(app, tmp_path, monkeypatch, caplog) -> None:
    """持久卡写失败：房间快照照扣、掷骰结果正常、只留一条 warning。"""
    _save_persistent_card(_packed_card([_guidance_effect(count=2)]))
    context = _room(tmp_path, _packed_card([_guidance_effect(count=2)]))

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(character_service, "apply_sheet_key_updates", boom)
    with caplog.at_level(logging.WARNING):
        result = _roll(context, use_optional=["midi:guidance"])

    assert result["total"] == D20 + STAT_MODIFIER + D4
    assert "error" not in result
    # 房间内表现优先：扣减照样落盘（退化成「换房间回满次」的老行为，不更糟）。
    assert _card_used(_room_card(tmp_path)) == {"midi:guidance": 1}
    assert _card_used(_persistent_card()) == {}
    assert any("写回持久卡失败" in record.getMessage() for record in caplog.records)


def test_dry_run_and_rejected_terms_do_not_touch_the_persistent_card(app, tmp_path) -> None:
    """只看清单 / 非法骰式被跳过：持久卡一个字节都不动。"""
    _save_persistent_card(_packed_card([_guidance_effect(count=2)]))
    context = _room(tmp_path, _packed_card([_guidance_effect(count=2)]))
    before = _persistent_card()

    dry = dice_tools.execute_roll_dnd5e_check(
        {"player_name": "皮普", "name": "力量检定", "dry_run": True}, context
    )
    assert dry["dry_run"] is True
    assert [item["id"] for item in dry["bonus_options"]] == ["midi:guidance"]

    skipped = _roll(context, bonus_terms=["abc"])
    assert skipped["bonus_notes"]
    assert _persistent_card() == before


def test_long_rest_clears_both_sides_and_short_rest_keeps_both(app, tmp_path) -> None:
    """长休：房间快照与持久卡一起清空；短休：两处都不动。"""
    _save_persistent_card(_packed_card([_guidance_effect(count=2)]))
    context = _room(tmp_path, _packed_card([_guidance_effect(count=2)]))
    _roll(context, use_optional=["midi:guidance"])
    assert _card_used(_persistent_card()) == {"midi:guidance": 1}

    # 短休不清：midi-qol 的 count 是「一次休整 = 长休」的口径。
    room_rest.take_rest(tmp_path / "rooms" / "room-a", room_rules.load_room_info(context.room_dir), kind="short")
    assert _card_used(_room_card(tmp_path)) == {"midi:guidance": 1}
    assert _card_used(_persistent_card()) == {"midi:guidance": 1}

    row = room_rest.take_rest(
        tmp_path / "rooms" / "room-a", room_rules.load_room_info(context.room_dir), kind="long"
    )["members"][0]
    assert "皮普 的长休可选加值次数已恢复（1 项）。" in row["notes"]
    assert _card_used(_room_card(tmp_path)) == {}
    # 持久卡也必须清：否则长休完换房间还是「已用」= 反向封印。
    assert _card_used(_persistent_card()) == {}
    assert _card_reset(_persistent_card()) == {}
    assert "optional_bonus_used" not in _persistent_card()["sheet"]


# ---------------------------------------------------------------------------
# 3. 换房间：漏洞是否真堵住
# ---------------------------------------------------------------------------


def test_gallery_card_in_another_room_keeps_the_used_count(app, tmp_path) -> None:
    """房间 A 用掉 2 次 → 退出 → 用画廊卡进房间 B：剩余 = 上限 − 2。"""
    from trpg_server.room_ops.cards import _sanitize_character_card

    effects = [_guidance_effect(count=3)]
    _save_persistent_card(_packed_card(effects))
    context = _room(tmp_path, _packed_card(effects))
    _roll(context, use_optional=["midi:guidance"])
    _roll(context, use_optional=["midi:guidance"])
    assert _card_used(_persistent_card()) == {"midi:guidance": 2}
    assert _remaining(_room_card(tmp_path)) == {"midi:guidance": 1}

    # 退出房间 A：占用锁释放（同一张卡可以在别的房间重新绑）。
    _set_member_active(tmp_path, "room-a", False)
    from trpg_server.room_card_occupancy import find_card_occupancy

    assert find_card_occupancy(app.config["ROOMS_DIR"], CARD_ID) is None

    # 用**画廊卡**（不带 used）进房间 B：服务端以磁盘为准补回 2 次已用。
    gallery = _packed_card(effects)
    assert "optional_bonus_used" not in gallery["sheet"]
    bound = _sanitize_character_card(gallery, room_info={"id": "room-b", "ruleset_id": "dnd5e"})
    assert _card_used(bound) == {"midi:guidance": 2}
    assert _remaining(bound) == {"midi:guidance": 1}


def test_stale_client_value_is_overridden_by_the_disk(app, tmp_path) -> None:
    """客户端提交带旧 used 的卡（旧快照）：服务端以磁盘值为准。"""
    from trpg_server.room_ops.cards import _sanitize_character_card

    effects = [_guidance_effect(count=3)]
    _save_persistent_card(_packed_card(effects))
    _room(tmp_path, _packed_card(effects))
    context = RoomContext(tmp_path / "rooms" / "room-a", "room-a")
    _roll(context, use_optional=["midi:guidance"])
    _roll(context, use_optional=["midi:guidance"])

    stale = _packed_card(effects)
    stale["sheet"]["optional_bonus_used"] = {"midi:guidance": 1}
    stale["sheet"]["optional_bonus_reset"] = {"midi:guidance": "turn"}
    bound = _sanitize_character_card(stale, room_info={"id": "room-b", "ruleset_id": "dnd5e"})
    assert _card_used(bound) == {"midi:guidance": 2}
    assert _card_reset(bound) == {}

    # 磁盘上没有这张卡（临时卡）：没有权威可依，提交内容保持不动。
    unknown = dict(stale, id="temp-card-not-on-disk")
    kept = _sanitize_character_card(unknown, room_info={"id": "room-b", "ruleset_id": "dnd5e"})
    assert _card_used(kept) == {"midi:guidance": 1}


def test_ai_player_binding_uses_the_same_authority(app, tmp_path) -> None:
    """AI 玩家走同一个 ``_sanitize_character_card``：同样以磁盘为准。"""
    from trpg_server.room_ops.ai_players import make_ai_player_member

    effects = [_guidance_effect(count=3)]
    _save_persistent_card(_packed_card(effects))
    context = _room(tmp_path, _packed_card(effects))
    _roll(context, use_optional=["midi:guidance"])

    member = make_ai_player_member(
        _packed_card(effects), created_by="1", info={"id": "room-b", "ruleset_id": "dnd5e"}
    )
    assert _card_used(member["character_card"]) == {"midi:guidance": 1}
    assert _remaining(member["character_card"]) == {"midi:guidance": 2}


def test_same_card_cannot_be_bound_in_two_active_rooms(app, tmp_path) -> None:
    """并发前提（方案 4.2 D2 的依赖）：一张卡不可能同时在两个活跃房间。

    占用判据是「房间未归档 + 成员在场 + 卡 id 相同」，而且没有「取消归档」入口，
    所以同一张卡在同一时刻只可能有一个房间扣减它——卡级进程内锁就够了。
    """
    from trpg_server.room_card_occupancy import find_card_occupancy

    effects = [_guidance_effect(count=2)]
    _save_persistent_card(_packed_card(effects))
    _room(tmp_path, _packed_card(effects), room_id="room-a")

    conflict = find_card_occupancy(app.config["ROOMS_DIR"], CARD_ID)
    assert conflict is not None
    assert conflict["room_id"] == "room-a"

    _set_member_active(tmp_path, "room-a", False)
    assert find_card_occupancy(app.config["ROOMS_DIR"], CARD_ID) is None


# ---------------------------------------------------------------------------
# 4. 卡面编辑器
# ---------------------------------------------------------------------------


def test_apply_save_strips_the_persistent_keys(app, tmp_path) -> None:
    """整份 sheet 回传：持久键保持磁盘原值，其它字段仍按 payload 更新。"""
    card = _packed_card([_guidance_effect(count=3)])
    card["sheet"]["optional_bonus_used"] = {"midi:guidance": 2}
    card["sheet"]["optional_bonus_reset"] = {"midi:guidance": "round"}
    _save_persistent_card(card)

    payload = _packed_card([_guidance_effect(count=3)])
    payload["name"] = "皮普（改名）"
    payload["sheet"]["optional_bonus_used"] = {}  # 前端 draft 里加载时的旧值
    payload["sheet"]["optional_bonus_reset"] = {}
    payload["sheet"]["xp"] = 900
    character_service.apply_save(_system_actor(), CARD_ID, payload)

    stored = _persistent_card()
    assert stored["sheet"]["optional_bonus_used"] == {"midi:guidance": 2}
    assert stored["sheet"]["optional_bonus_reset"] == {"midi:guidance": "round"}
    assert stored["name"] == "皮普（改名）"
    assert stored["sheet"]["xp"] == 900


# ---------------------------------------------------------------------------
# 5. 规则集边界
# ---------------------------------------------------------------------------


def test_bonus_without_count_never_writes_the_persistent_card(app, tmp_path) -> None:
    """没配 ``count`` 的加值：不扣、不限，持久卡上永远不出现这两个键。"""
    effects = [_counsel_effect()]
    _save_persistent_card(_packed_card(effects))
    context = _room(tmp_path, _packed_card(effects))

    result = _roll(context, use_optional=["midi:counsel"])
    assert result["total"] == D20 + STAT_MODIFIER + D4
    assert "sheet_updates" not in result
    sheet = _persistent_card()["sheet"]
    assert "optional_bonus_used" not in sheet
    assert "optional_bonus_reset" not in sheet
    assert "optional_bonus_used" not in _room_card(tmp_path)["sheet"]


def test_each_turn_bonus_stays_in_the_room(app, tmp_path) -> None:
    """``each-turn`` 口径只活在房间里：持久卡上不出现这个 id（D6 的取舍）。"""
    effects = [_guidance_effect(count="each-turn")]
    _save_persistent_card(_packed_card(effects))
    context = _room(tmp_path, _packed_card(effects))

    _roll(context, use_optional=["midi:guidance"])
    # 房间快照：扣了一次，并记下「每回合恢复」的旁注。
    assert _card_used(_room_card(tmp_path)) == {"midi:guidance": 1}
    assert _card_reset(_room_card(tmp_path)) == {"midi:guidance": "turn"}
    # 持久卡：跟这次扣减无关，一个键都没有。
    sheet = _persistent_card()["sheet"]
    assert "optional_bonus_used" not in sheet
    assert "optional_bonus_reset" not in sheet


def test_combat_advance_only_clears_the_room_snapshot(app, tmp_path) -> None:
    """战斗推进（``on_combat_saved``）仍只碰房间快照：持久卡不动（D6 的代价）。"""
    effects = [_guidance_effect(count="each-round")]
    _save_persistent_card(_packed_card(effects))
    context = _room(tmp_path, _packed_card(effects))
    _roll(context, use_optional=["midi:guidance"])
    assert _card_used(_room_card(tmp_path)) == {"midi:guidance": 1}
    before = _persistent_card()

    def snapshot(round_no: int, turn: int) -> dict:
        return {
            "active": True,
            "id": "combat-1",
            "round": round_no,
            "turn": turn,
            "order": ["皮普", "Goblin"],
            "combatants": {
                "皮普": {"name": "皮普", "is_player": True, "side": "player", "user_id": 1},
                "Goblin": {"name": "Goblin", "is_player": False, "side": "enemy"},
            },
            "ruleset": "dnd5e",
            "log": [],
        }

    for round_no, turn in ((1, 0), (1, 1), (2, 0)):
        _plugin().combat.on_combat_saved(snapshot(round_no, turn), context=context)

    assert _card_used(_room_card(tmp_path)) == {}
    assert _persistent_card() == before


def test_ruleset_without_the_declaration_is_untouched(app) -> None:
    """没有声明持久化键的规则集（如 CoC7）：能力返回空、窄写与绑卡都不做事。"""
    from trpg_server.ruleset.capabilities import persistent_sheet_keys

    coc7 = builtin_registry().resolve("coc7")
    assert persistent_sheet_keys(coc7) == ()
    assert persistent_sheet_keys(_plugin()) == (
        "optional_bonus_used",
        "optional_bonus_reset",
        "optional_bonus_rested_at",
    )

    coc_campaign = character_service.character_json_path("coc-card-1")
    write_json_atomic(coc_campaign, {"id": "coc-card-1", "name": "调查员", "sheet": {"hp": 10}})
    assert character_service.sync_persistent_sheet_keys_from_card(
        {"id": "coc-card-1", "rulesetId": "coc7", "sheet": {"hp": 4}}
    ) == {}
    assert read_json(coc_campaign)["sheet"] == {"hp": 10}


def test_schema_literals_match_the_checks_constants() -> None:
    """``schema.PERSISTENT_SHEET_KEYS`` 写字面量，必须与 ``checks`` 的常量一致。

    ``schema`` 刻意不 import ``checks``（后者依赖 ``trpg_server``，导入会让
    「只加载插件目录」的测试与打包场景多一条核心依赖）。代价是键名写了两份，
    这条用例就是钉住两份别漂。
    """
    from dnd5e_plugin import checks, schema

    assert schema.PERSISTENT_SHEET_KEYS == (
        checks.OPTIONAL_BONUS_USAGE_KEY,
        checks.OPTIONAL_BONUS_RESET_KEY,
        checks.OPTIONAL_BONUS_RESTED_AT_KEY,
    )


def test_card_lock_registry_is_bounded() -> None:
    """卡锁字典不会随卡数无限增长（长期进程的慢泄漏）。

    同时钉住淘汰的一条安全边界：正在被持有的锁不能被淘汰，否则同一张卡的写入方
    会各自拿到不同的锁，互斥当场失效。
    """
    from trpg_server import character_service

    guard = character_service._MAX_CARD_LOCKS
    assert guard > 0

    # 灌满到上限再多一批，字典不应继续涨。
    for index in range(guard + 20):
        with character_service.card_lock(f"leak-card-{index}"):
            pass
    assert len(character_service._CARD_LOCKS) <= guard + 1

    # 持有一把锁期间继续灌，被持有的那把不能被淘汰。
    held_id = "held-card"
    with character_service.card_lock(held_id):
        held_lock = character_service._CARD_LOCKS[held_id]
        for index in range(guard + 20):
            with character_service.card_lock(f"churn-{index}"):
                pass
        assert character_service._CARD_LOCKS.get(held_id) is held_lock


# ---------------------------------------------------------------------------
# 6. 房间外恢复：按真实时间（长休只能在房间里做，玩家离线时次数永远不恢复）
# ---------------------------------------------------------------------------


def _rested_card(*, used: int | None = 2, rested_at: int | None = None) -> dict:
    """造一张带「已用次数 / 上次长休时间戳」的卡（时间戳 None = 老数据没记过）。"""
    sheet: dict = {}
    if used is not None:
        sheet["optional_bonus_used"] = {"midi:guidance": used}
        sheet["optional_bonus_reset"] = {"midi:guidance": "long-rest"}
    if rested_at is not None:
        sheet["optional_bonus_rested_at"] = rested_at
    return {"id": "away-card", "name": "Mira", "rulesetId": "dnd5e", "sheet": sheet}


# 各休息变体的长休时长（秒），与 rest.REST_PROFILES 一致。
STANDARD_LONG_REST = 8 * 60 * 60        # 8 小时
GRITTY_LONG_REST = 10080 * 60           # 7 天
HEROIC_LONG_REST = 60 * 60              # 1 小时


def test_away_rest_within_threshold_keeps_uses(app) -> None:
    """离上次长休还没到阈值 → 次数保留（不能提前白送）。"""
    from dnd5e_plugin.checks import refresh_optional_bonus_after_long_rest_away

    now = 1_700_000_000
    card = _rested_card(rested_at=now - (STANDARD_LONG_REST - 60))

    assert refresh_optional_bonus_after_long_rest_away(card, STANDARD_LONG_REST, now=now) is None
    assert _card_used(card) == {"midi:guidance": 2}


def test_away_rest_beyond_threshold_clears_uses(app) -> None:
    """超过阈值 → 清空已用次数与粒度旁注，并把时间戳推到「现在」。"""
    from dnd5e_plugin.checks import refresh_optional_bonus_after_long_rest_away

    now = 1_700_000_000
    card = _rested_card(rested_at=now - (STANDARD_LONG_REST + 60))

    updates = refresh_optional_bonus_after_long_rest_away(card, STANDARD_LONG_REST, now=now)

    assert updates == {
        "optional_bonus_rested_at": now,
        "optional_bonus_used": None,
        "optional_bonus_reset": None,
    }
    # 原卡不动（调用方决定怎么落盘）。
    assert _card_used(card) == {"midi:guidance": 2}


def test_away_rest_threshold_follows_each_rest_variant(app) -> None:
    """三档休息变体各用各的时长，不是写死 8 小时。"""
    from dnd5e_plugin.checks import refresh_optional_bonus_after_long_rest_away

    now = 1_700_000_000
    # 同样的「5 小时前休过」：标准档还没到、英雄式早该恢复、坚韧现实远没到。
    elapsed = 5 * 60 * 60
    card = _rested_card(rested_at=now - elapsed)

    assert refresh_optional_bonus_after_long_rest_away(card, STANDARD_LONG_REST, now=now) is None
    assert refresh_optional_bonus_after_long_rest_away(card, HEROIC_LONG_REST, now=now)
    assert refresh_optional_bonus_after_long_rest_away(card, GRITTY_LONG_REST, now=now) is None

    # 坚韧现实要 7 天才恢复：第 6 天还不行，第 8 天可以。
    week = _rested_card(rested_at=now - 6 * 24 * 60 * 60)
    assert refresh_optional_bonus_after_long_rest_away(week, GRITTY_LONG_REST, now=now) is None
    later = _rested_card(rested_at=now - 8 * 24 * 60 * 60)
    assert refresh_optional_bonus_after_long_rest_away(later, GRITTY_LONG_REST, now=now)


def test_away_rest_without_timestamp_does_not_clear(app) -> None:
    """时间戳缺失（老卡 / 新卡）→ 只补时间戳，不清次数（第一次绑卡不能白送）。"""
    from dnd5e_plugin.checks import refresh_optional_bonus_after_long_rest_away

    now = 1_700_000_000
    card = _rested_card(rested_at=None)

    updates = refresh_optional_bonus_after_long_rest_away(card, STANDARD_LONG_REST, now=now)

    assert updates == {"optional_bonus_rested_at": now}
    assert _card_used(card) == {"midi:guidance": 2}


def test_long_rest_stamps_even_without_uses(app) -> None:
    """长休无条件刷新时间戳，哪怕这次一次都没用过（否则永远缺时间戳）。"""
    from dnd5e_plugin.checks import (
        OPTIONAL_BONUS_RESTED_AT_KEY,
        clear_optional_bonus_usage,
    )

    card = _rested_card(used=None)
    before = 1_699_000_000
    card["sheet"][OPTIONAL_BONUS_RESTED_AT_KEY] = before

    cleared = clear_optional_bonus_usage(card)

    assert cleared == 0  # 没有已用次数，清掉 0 条
    assert card["sheet"][OPTIONAL_BONUS_RESTED_AT_KEY] > before


def test_away_rest_leaves_turn_scoped_options_alone(app) -> None:
    """``each-turn`` 口径的加值不该被这条「离开恢复」碰到（它们在战斗内自己重置）。"""
    from dnd5e_plugin.checks import refresh_optional_bonus_after_long_rest_away

    now = 1_700_000_000
    card = {
        "id": "away-turn",
        "name": "Mira",
        "rulesetId": "dnd5e",
        "sheet": {
            "optional_bonus_used": {"midi:tactical": 1},
            "optional_bonus_reset": {"midi:tactical": "turn"},
            "optional_bonus_rested_at": now - (STANDARD_LONG_REST + 60),
        },
    }

    # 超过阈值时会把「长休口径」的记录清掉；turn 口径本来就不进持久卡
    # （见 persistent_optional_updates），所以它出现在这里不影响跨房间口径。
    updates = refresh_optional_bonus_after_long_rest_away(card, STANDARD_LONG_REST, now=now)
    assert updates is not None

    # 未到阈值时，turn 口径的记录原样保留。
    fresh = {
        "id": "away-turn-2",
        "name": "Mira",
        "rulesetId": "dnd5e",
        "sheet": {
            "optional_bonus_used": {"midi:tactical": 1},
            "optional_bonus_reset": {"midi:tactical": "turn"},
            "optional_bonus_rested_at": now - 60,
        },
    }
    assert refresh_optional_bonus_after_long_rest_away(fresh, STANDARD_LONG_REST, now=now) is None
    assert _card_used(fresh) == {"midi:tactical": 1}


def test_binding_a_card_restores_after_away_long_rest(app) -> None:
    """端到端：绑卡时距上次长休超过阈值 → 房间快照里的次数被清空，持久卡也刷新。"""
    from trpg_server import room_spells
    from trpg_server.room_ops import cards as cards_ops

    now_stamp = 1_700_000_000
    card_id = "away-e2e"
    # 直接写一张磁盘持久卡：``apply_sheet_key_updates`` 只改已存在的卡、不会建文件
    # （没有持久落点就谈不上「以磁盘为准」）。
    write_json_atomic(
        character_service.character_json_path(card_id),
        {
            "id": card_id,
            "name": "Mira",
            "rulesetId": "dnd5e",
            "sheet": {
                "level": 5,
                "hp": {"current": 30, "max": 44},
                "optional_bonus_used": {"midi:guidance": 2},
                "optional_bonus_reset": {"midi:guidance": "long-rest"},
                "optional_bonus_rested_at": now_stamp - (STANDARD_LONG_REST + 60),
            },
        },
    )

    room_info = _room_info_for_rest("dnd5e") if "_room_info_for_rest" in globals() else {}

    # 绑卡时卡上的值本来就会被「以磁盘为准」覆盖，所以关键是**磁盘**上那个旧时间戳。
    # 这里让房间快照先带上同样的旧值，模拟「加入那一刻的快照」。
    card = {
        "id": card_id,
        "name": "Mira",
        "rulesetId": "dnd5e",
        "sheet": {
            "optional_bonus_used": {"midi:guidance": 2},
            "optional_bonus_reset": {"midi:guidance": "long-rest"},
            "optional_bonus_rested_at": now_stamp - (STANDARD_LONG_REST + 60),
        },
    }
    cards_ops._restore_persistent_sheet_keys(card, room_info=room_info)

    assert _card_used(card) == {}


def test_binding_also_clears_the_persistent_card(app) -> None:
    """绑卡时清的空不只是房间快照：持久卡上的已用次数也要跟着清掉。

    只清快照的话，下次再绑卡又会从持久卡读到旧值——等于没修。
    """
    from trpg_server.room_ops import cards as cards_ops

    now_stamp = 1_700_000_000
    card_id = "away-e2e-persist"
    path = character_service.character_json_path(card_id)
    write_json_atomic(
        path,
        {
            "id": card_id,
            "name": "Mira",
            "rulesetId": "dnd5e",
            "sheet": {
                "optional_bonus_used": {"midi:guidance": 1},
                "optional_bonus_reset": {"midi:guidance": "long-rest"},
                "optional_bonus_rested_at": now_stamp - (STANDARD_LONG_REST + 60),
            },
        },
    )

    card = {"id": card_id, "name": "Mira", "rulesetId": "dnd5e", "sheet": {}}
    cards_ops._restore_persistent_sheet_keys(card, room_info={})

    stored = read_json(path, default={})
    assert _card_used(stored) == {}
    assert (stored.get("sheet") or {}).get("optional_bonus_rested_at", 0) > now_stamp


def test_unrelated_sheet_keys_survive_the_away_rest(app) -> None:
    """清次数不能碰到其它 sheet 键（窄写只动声明的那几个）。"""
    from trpg_server.room_ops import cards as cards_ops

    now_stamp = 1_700_000_000
    card_id = "away-keep-keys"
    path = character_service.character_json_path(card_id)
    write_json_atomic(
        path,
        {
            "id": card_id,
            "name": "Mira",
            "rulesetId": "dnd5e",
            "sheet": {
                "level": 7,
                "hp": {"current": 12, "max": 50},
                "spellcasting": {"slots": {"1": {"max": 4, "used": 3}}},
                "optional_bonus_used": {"midi:guidance": 2},
                "optional_bonus_rested_at": now_stamp - (STANDARD_LONG_REST + 60),
            },
        },
    )

    card = {"id": card_id, "name": "Mira", "rulesetId": "dnd5e", "sheet": {}}
    cards_ops._restore_persistent_sheet_keys(card, room_info={})

    sheet = read_json(path, default={}).get("sheet") or {}
    assert sheet["level"] == 7
    assert sheet["hp"] == {"current": 12, "max": 50}
    assert sheet["spellcasting"] == {"slots": {"1": {"max": 4, "used": 3}}}
    assert "optional_bonus_used" not in sheet
