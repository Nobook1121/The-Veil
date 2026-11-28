"""角色卡的领域服务。

路由与网站 Agent 都从这里进入同一套保存逻辑，避免两条写路径产生不同结果。
本模块刻意不依赖 Flask 的全局 session：身份全部来自 :class:`Actor`。
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import re
import shutil
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from flask import current_app, has_app_context

from trpg_server import weapon_catalog
from trpg_server.config import load_settings
from trpg_server.json_store import read_json, write_json_atomic
from trpg_server.ruleset import get_plugin
from trpg_server.settings import CHARACTERS_DIR, CONFIG_DIR, ROOMS_DIR

CHARACTER_WRITE_FIELDS = (
    "name",
    "occupationId",
    "attributes",
    "skills",
    "maxHp",
    "maxSan",
    "mov",
    "equipment",
    "background",
    "playerId",
    "age",
    "gender",
    "residence",
    "birthplace",
    "portrait",
    "avatar",
    "weapons",
    "customWeapons",
)


class CharacterServiceError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _characters_dir() -> Path:
    """角色卡根目录：优先当前应用配置（测试 / 多实例可覆盖），否则用进程常量。

    Agent 线程与后台任务不保证持有 Flask 应用上下文（``room_rules`` /
    ``agents.tools.dice`` 里同类读取都有这个降级），没有上下文时退回
    ``settings.CHARACTERS_DIR``，而不是抛 ``RuntimeError``。
    """
    if has_app_context():
        return Path(current_app.config.get("CHARACTERS_DIR", CHARACTERS_DIR))
    return Path(CHARACTERS_DIR)


def _get_rooms_dir() -> Path:
    return Path(current_app.config.get("ROOMS_DIR", ROOMS_DIR))


def _preset_weapons_catalog() -> list[dict[str, Any]]:
    """预设武器目录经默认规则集插件的 catalogs 能力读取（D2）。

    CoC 武器表数据已归插件所有（``ruleset/coc7/weapons.py`` 读自己的目录）；
    核心不再直接读武器数据路径。插件缺失 / 未声明目录时按空目录处理，
    ``presetId`` 引用自然落到「无预设匹配」分支，卡面行原样保留。
    """
    from trpg_server.ruleset import builtin_registry
    from trpg_server.ruleset.capabilities import catalog_items

    try:
        plugin = builtin_registry().resolve("")
    except Exception:  # noqa: BLE001 - 插件层故障不应阻断角色卡保存
        return []
    return list(catalog_items(plugin, "weapons")) if plugin is not None else []


def _normalize_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text or "/" in text or "\\" in text or ".." in text:
        return ""
    # 文件名只允许安全字符，与路由保存时的 normalize_filename 保持一致语义。
    return "".join(ch for ch in text if ch.isalnum() or ch in "-_.")[:80]


def character_dir(character_id: str) -> Path:
    """角色卡独立目录：头像、自定义武器等卡片专属资源都在这里。"""
    return _characters_dir() / _normalize_id(character_id)


def character_json_path(character_id: str) -> Path:
    return character_dir(character_id) / "character.json"


def legacy_character_path(character_id: str) -> Path:
    return _characters_dir() / f"{_normalize_id(character_id)}.json"


def iter_character_paths() -> list[tuple[str, Path]]:
    """兼容旧版平铺 ``<id>.json``，优先读取新目录结构。"""
    directory = _characters_dir()
    if not directory.exists():
        return []
    entries: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for item in sorted(directory.iterdir()):
        if not item.is_dir():
            continue
        card_path = item / "character.json"
        if card_path.exists():
            entries.append((item.name, card_path))
            seen.add(item.name)
    for path in sorted(directory.glob("*.json")):
        if path.stem not in seen:
            entries.append((path.stem, path))
    return entries


def _avatar_dir(character_id: str) -> Path:
    return character_dir(character_id)


_AVATAR_DATA_PATTERN = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", re.S)
_AVATAR_MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}
_MAX_AVATAR_BYTES = 4 * 1024 * 1024


def _is_elevated(actor: Any) -> bool:
    return bool(actor.has("characters.manage_all"))


def _player_ids(actor: Any) -> set[str]:
    return {str(actor.user_id), str(actor.username or "")}


def _max_cards_per_user() -> int:
    # 统一走分层加载（含模板/env/CLI），schema 已保证返回 [1, 50] 的 int。
    config_dir = Path(current_app.config.get("CONFIG_DIR", CONFIG_DIR))
    return int(load_settings(config_dir).data["character_rules"]["max_cards_per_user"])


def _load_stored(character_id: str) -> dict[str, Any] | None:
    from trpg_server.routes.characters import _character_from_storage

    normalized = _normalize_id(character_id)
    if not normalized:
        return None
    for path in (character_json_path(normalized), legacy_character_path(normalized)):
        if path.exists():
            return _character_from_storage(read_json(path, default={}), normalized)
    return None


def _owned_count(actor: Any, *, exclude: str | None = None) -> int:
    from trpg_server.routes.characters import _character_from_storage

    players = _player_ids(actor)
    count = 0
    for character_id, path in iter_character_paths():
        if exclude and character_id == exclude:
            continue
        character = _character_from_storage(read_json(path, default=None), character_id)
        if character and str(character.get("playerId") or "") in players:
            count += 1
    return count


def can_access(actor: Any, character: dict[str, Any] | None) -> bool:
    if character is None:
        return False
    if _is_elevated(actor):
        return True
    player_id = str(character.get("playerId") or "")
    return bool(player_id) and player_id in _player_ids(actor)


def list_for_actor(actor: Any, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
    from trpg_server.routes.characters import _character_from_storage

    needle = str(query or "").strip().lower()
    items: list[dict[str, Any]] = []
    entries = sorted(iter_character_paths(), key=lambda entry: entry[1].stat().st_mtime, reverse=True)
    for character_id, path in entries:
        character = _character_from_storage(read_json(path, default=None), character_id)
        if not character or not can_access(actor, character):
            continue
        name = str(character.get("name") or "")
        if needle and needle not in name.lower() and needle not in str(character.get("id") or "").lower():
            continue
        items.append(
            {
                "id": str(character.get("id") or character_id),
                "name": name,
                "occupationId": str(character.get("occupationId") or ""),
                "playerId": str(character.get("playerId") or ""),
                "updatedAt": str(character.get("updatedAt") or ""),
            }
        )
        if len(items) >= max(1, min(int(limit or 20), 50)):
            break
    return items


def get_for_actor(actor: Any, character_id: str) -> dict[str, Any]:
    character = _load_stored(character_id)
    if not character:
        raise CharacterServiceError("character_not_found", "角色卡不存在", 404)
    if not can_access(actor, character):
        raise CharacterServiceError("permission_denied", "无权访问该角色卡", 403)
    return character


def merge_machine_sheet_fields(
    character: dict[str, Any],
    payload: dict[str, Any],
    existing: dict[str, Any],
) -> None:
    """整份 sheet 提交时，把 payload 没写的键从 existing 补回来（原地合并）。

    ``sheet`` 是「规则自有的卡面快照」，核心只负责原样携带；但**整体替换**
    会让任何一处没被客户端重建的键直接消失——导入器写的 ``effect_changes`` /
    ``item_documents`` / ``workflow_hooks``、``pack()`` 写的 ``base_ac`` /
    ``base_speed`` / ``base_abilities`` / ``speeds`` 都在这一类。这些键界面
    没有编辑入口，丢掉只会是意外损失。

    合并口径是「**payload 里没有这个键**」→ 沿用 existing；显式给值（含
    ``[]`` / ``None``）仍然以 payload 为准，所以清空效果照样生效。

    例外是插件声明的派生快照键（:func:`capabilities.sheet_snapshot_fields`，
    如 ``base_ac`` ← ``armorClass``）：快照只对生成它的那组输入成立，可编辑
    键被改动过就必须丢掉旧快照，让 ``pack()`` 用新值重算——否则后端会把用户
    手改判成「派生回写」（AC）或直接以旧基值为准重算（属性 / 速度）而忽略。
    """
    sheet_payload = payload.get("sheet")
    if not isinstance(sheet_payload, dict):
        return
    existing_sheet = existing.get("sheet")
    existing_sheet = existing_sheet if isinstance(existing_sheet, dict) else {}
    if not existing_sheet:
        character["sheet"] = dict(sheet_payload)
        return

    from trpg_server.ruleset.capabilities import sheet_snapshot_fields

    merged = dict(existing_sheet)
    merged.update(sheet_payload)
    for snapshot_key, editable_key in sheet_snapshot_fields(
        _plugin_for_card({"rulesetId": character.get("rulesetId")})
    ):
        if snapshot_key in sheet_payload:
            # 调用方显式给了快照值：以它为准，核心不猜。
            continue
        if editable_key in sheet_payload and sheet_payload.get(editable_key) != existing_sheet.get(editable_key):
            merged.pop(snapshot_key, None)
    if isinstance(sheet_payload.get("equipment"), list):
        merged["equipment"] = _merge_equipment_rows(sheet_payload["equipment"], existing_sheet.get("equipment"))
    character["sheet"] = merged


def _merge_equipment_rows(rows: list[Any], previous: Any) -> list[Any]:
    """同名装备行补回 payload 没写的行内键（``item`` / ``effects`` / 护甲字段…）。

    与 sheet 级同一条口径：行内只有 ``name`` / ``quantity`` / ``weight`` /
    ``notes`` / ``equipped`` 是界面编辑的，其余（导入器写的 ``item`` 完整文档、
    条目级 FVTT 效果、``base_ac`` 等护甲推算字段）只由机器写入。按名字对齐
    上一版的行，缺什么补什么；payload 行里显式给了的键（含 ``None``）一律不动。
    """
    if not isinstance(previous, list):
        return [dict(row) if isinstance(row, dict) else row for row in rows]
    indexed: dict[str, dict[str, Any]] = {}
    for row in previous:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip().casefold()
        if name:
            indexed[name] = row
    result: list[Any] = []
    for row in rows:
        if not isinstance(row, dict):
            result.append(row)
            continue
        match = indexed.get(str(row.get("name") or "").strip().casefold())
        if not match:
            result.append(dict(row))
            continue
        filled = {key: value for key, value in match.items() if key not in row}
        filled.update(row)
        result.append(filled)
    return result


def _normalize_payload(actor: Any, payload: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    character = dict(existing or {})
    character.update(payload or {})
    merge_machine_sheet_fields(character, payload or {}, existing or {})
    character_id = _normalize_id(character.get("id"))
    name = str(character.get("name") or "").strip()
    if not character_id or not name:
        raise CharacterServiceError("invalid_character", "角色卡缺少 ID 或名称", 400)
    if not _is_elevated(actor):
        character["playerId"] = str(actor.user_id)
    else:
        character["playerId"] = str(character.get("playerId") or actor.user_id)
    character["id"] = character_id
    character["name"] = name[:80]
    character.pop("_agent_action", None)
    character["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    character.setdefault("createdAt", character["updatedAt"])
    return character


def preview_save(actor: Any, character_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """生成待确认摘要，不落盘；权限错误会直接抛出。"""
    existing = _load_stored(character_id)
    if existing and not can_access(actor, existing):
        raise CharacterServiceError("permission_denied", "无权修改该角色卡", 403)
    if not existing and not actor.has("characters.create"):
        raise CharacterServiceError("permission_denied", "缺少 characters.create 权限", 403)
    if not existing and not _is_elevated(actor) and _owned_count(actor) >= _max_cards_per_user():
        raise CharacterServiceError("character_limit", "角色卡数量已达上限", 403)
    candidate = _normalize_payload(actor, {"id": character_id, **payload}, existing or {})
    changed_fields = [
        field for field in CHARACTER_WRITE_FIELDS if field in payload and payload.get(field) != (existing or {}).get(field)
    ]
    return {
        "character_id": candidate["id"],
        "name": candidate["name"],
        "is_new": not existing,
        "changed_fields": changed_fields,
        "playerId": candidate.get("playerId", ""),
        "summary": f"{'创建' if not existing else '更新'}角色卡「{candidate['name']}」",
    }


def _persist_avatar(character: dict[str, Any]) -> dict[str, Any]:
    """把 data URI 头像写入角色卡目录，并把卡内字段替换为可访问 URL。"""
    character_id = _normalize_id(character.get("id"))
    if not character_id:
        return character
    card_dir = _avatar_dir(character_id)
    value = str(character.get("avatar") or "").strip()
    if not value:
        if card_dir.exists():
            for path in card_dir.glob("avatar.*"):
                path.unlink(missing_ok=True)
        character["avatar"] = ""
        return character
    match = _AVATAR_DATA_PATTERN.match(value)
    if not match:
        return character
    ext = _AVATAR_MIME_EXT.get(match.group(1).lower())
    if not ext:
        raise CharacterServiceError("invalid_avatar", "不支持的头像格式", 400)
    try:
        data = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        raise CharacterServiceError("invalid_avatar", "头像数据损坏", 400)
    if not data:
        raise CharacterServiceError("invalid_avatar", "头像内容为空", 400)
    if len(data) > _MAX_AVATAR_BYTES:
        raise CharacterServiceError("invalid_avatar", "头像文件过大（上限 4MB）", 400)
    card_dir.mkdir(parents=True, exist_ok=True)
    for path in card_dir.glob("avatar.*"):
        path.unlink(missing_ok=True)
    avatar_path = card_dir / f"avatar.{ext}"
    avatar_path.write_bytes(data)
    character["avatar"] = f"/data/characters/{character_id}/avatar.{ext}"
    return character


def _sync_weapon_payload(character: dict[str, Any], raw_payload: dict[str, Any]) -> dict[str, Any]:
    """解析 Agent 传入的 presetId/custom 武器，并同步角色卡自定义武器库。"""
    custom_values = raw_payload.get("customWeapons")
    additions = list(custom_values) if isinstance(custom_values, list) else []
    rows = raw_payload.get("weapons")
    if isinstance(rows, list):
        presets = _preset_weapons_catalog()
        resolved_rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            preset_ref = str(row.get("presetId") or row.get("preset_id") or "").strip()
            preset = weapon_catalog.find_preset_weapon(presets, preset_ref) if preset_ref else None
            if preset:
                resolved_rows.append(weapon_catalog.merge_character_weapon_row(row, preset))
                continue
            if row.get("custom") is True or row.get("customId"):
                additions.append(dict(row))
            resolved_rows.append(
                {key: value for key, value in row.items() if key not in {"presetId", "preset_id", "customId", "custom"}}
            )
        character["weapons"] = resolved_rows
    character.pop("customWeapons", None)
    if additions:
        card_dir = character_dir(character["id"])
        existing = weapon_catalog.read_custom_weapons(card_dir)
        merged = weapon_catalog.upsert_custom_weapons(existing, additions)
        weapon_catalog.write_custom_weapons(card_dir, merged)
    return character


# --------------------------------------------------- 跨房间持久化 sheet 键（窄写）

# 卡级锁：同一个 ``character_id`` 的「重读 → 只改声明键 → 原子写」在这里串行。
# 形态与 ``room_clock.room_lock`` 的进程内部分一致（同线程可重入）；服务以单进程
# 多线程运行（与 ``room_card_occupancy`` 同一前提），跨进程同时改同一张卡的写入方
# 不存在，因此不叠第二套文件锁。
# 锁顺序：**先卡锁、后房间锁**（``room_clock.room_lock`` 的既定约定）。窄写全程不取
# 房间锁；掷骰链路是「先房间快照、后持久卡」的先后关系，不是嵌套，不会死锁。
_CARD_LOCKS: dict[str, threading.RLock] = {}
_CARD_LOCKS_GUARD = threading.Lock()
#: 锁字典上限。房间服务是长期进程，卡的数量会随时间只增不减；不设上限就是一个
#: 每张卡一个 RLock 的慢泄漏（形态参照 ``props/render.py`` 的 ``_TARGET_LOCKS``）。
_MAX_CARD_LOCKS = 256


@contextlib.contextmanager
def card_lock(character_id: str) -> Iterator[None]:
    """卡级锁：拿到该 ``character_id`` 的进程内可重入锁。"""
    key = _normalize_id(character_id)
    with _CARD_LOCKS_GUARD:
        lock = _CARD_LOCKS.get(key)
        if lock is None:
            if len(_CARD_LOCKS) >= _MAX_CARD_LOCKS:
                _evict_idle_card_lock()
            lock = threading.RLock()
            _CARD_LOCKS[key] = lock
    with lock:
        yield


def _evict_idle_card_lock() -> None:
    """淘汰一把**当前没被持有**的卡锁，给新卡腾位置。

    只淘汰「能立刻拿到且不是本线程持有」的锁。``RLock`` 可重入，同一线程已持有的
    锁在这里 ``acquire(blocking=False)`` 也会成功——若就此淘汰，同线程后续释放的是
    一把已不在表里的锁，别的线程会拿到第二把新锁，互斥当场失效。所以先用
    ``_is_owned()`` 把本线程持有的排掉。

    淘汰在持有 ``_CARD_LOCKS_GUARD`` 时进行，因此从「判定空闲」到「从表里删除」
    之间不会有别的线程插入使用它。全被占用时这次不淘汰（上限短暂超出可接受）。
    """
    for key, candidate in list(_CARD_LOCKS.items()):
        if candidate._is_owned():  # noqa: SLF001 - RLock 没有公开的持有者查询
            continue
        if candidate.acquire(blocking=False):
            try:
                if _CARD_LOCKS.get(key) is candidate:
                    _CARD_LOCKS.pop(key, None)
                return
            finally:
                candidate.release()


def _sheet_store(stored: Mapping[str, Any]) -> dict[str, Any] | None:
    """持久卡里「卡面键」的落点：优先 ``sheet``，没有信封的旧卡退回卡本身。

    与插件读取口径一致（``dnd5e_plugin.checks._usage_store``）：dnd5e 卡一定带
    ``sheet``（``pack()`` 写的）；退回卡本身只服务没有信封的历史数据，不新建空
    ``sheet`` 键——那会把 CoC 卡的结构也改掉。
    """
    sheet = stored.get("sheet")
    if isinstance(sheet, dict):
        return sheet
    return stored if isinstance(stored, dict) else None


def _persistent_card_path(character_id: str) -> Path | None:
    """持久卡的落盘文件；不存在时返回 ``None``（不凭空建目录/文件）。"""
    normalized = _normalize_id(character_id)
    if not normalized:
        return None
    for path in (character_json_path(normalized), legacy_character_path(normalized)):
        if path.exists():
            return path
    return None


def read_persistent_sheet_values(character_id: str, keys: Iterable[str]) -> dict[str, Any] | None:
    """读持久卡上这些 sheet 键的磁盘值；返回 ``None`` 表示「磁盘上没有这张卡」。

    ``None`` 与空 dict 的区别是必要的：前者说明没有权威可依（临时卡 / 测试卡），
    调用方应保持提交内容不动；后者说明卡在、但这些键一个都没有，调用方应当把
    提交上来的同名字段一起丢掉（以磁盘的「没有」为准）。
    """
    wanted = [str(key) for key in keys or () if str(key).strip()]
    if not wanted:
        return {}
    path = _persistent_card_path(character_id)
    if path is None:
        return None
    stored = read_json(path, default=None)
    if not isinstance(stored, dict):
        return None
    store = _sheet_store(stored) or {}
    return {key: store[key] for key in wanted if key in store}


def apply_sheet_key_updates(character_id: str, updates: Mapping[str, Any]) -> dict[str, Any]:
    """**窄写**持久卡的指定 sheet 键，返回真正改动的 ``{键: 值}``（``{}`` = 没改）。

    ``value is None`` 表示**删键**（长休清空用：持久卡上不留空 dict，否则「没有
    记录」与「记录是空」两种状态会混在一起）。

    刻意**不**走 :func:`apply_save` / :func:`apply_room_changes`：那两条链路末尾的
    ``_sync_room_character_snapshots`` 会用持久卡的整份 sheet 覆盖房间快照，把房间内
    的 HP / 法术位 used / 生命骰 / 同调一起打回原形（这也是本函数存在的唯一理由）。
    这里只读原文、只 SET 这几个键、原子写回，其余字节不动，也**不**刷新卡面的
    ``updatedAt``（否则每掷一次骰子都会把卡顶到画廊最前面）。

    卡不存在 / 入参为空时什么都不做（返回 ``{}``），不建目录也不建文件。
    """
    normalized = _normalize_id(character_id)
    if not normalized or not isinstance(updates, Mapping) or not updates:
        return {}
    applied: dict[str, Any] = {}
    with card_lock(normalized):
        path = _persistent_card_path(normalized)
        if path is None:
            return {}
        stored = read_json(path, default=None)
        if not isinstance(stored, dict):
            return {}
        store = _sheet_store(stored)
        if store is None:
            return {}
        for raw_key, value in updates.items():
            key = str(raw_key or "").strip()
            if not key:
                continue
            if value is None:
                if key in store:
                    store.pop(key, None)
                    applied[key] = None
                continue
            if key in store and store[key] == value:
                continue
            store[key] = value
            applied[key] = value
        if applied:
            write_json_atomic(path, stored)
    return applied


def sync_persistent_sheet_keys_from_card(card: Mapping[str, Any]) -> dict[str, Any]:
    """把房间快照里「跨房间持久化」的 sheet 键原样投影到持久卡（缺键 = 删键）。

    用于「整份清零」类时点（长休）：房间里这一刻的卡面就是真相，持久卡跟着走。
    不这样做会出现**反向封印**——长休只清了房间快照，持久卡上残留的已用次数在
    换房间 / 重绑卡时被带回新房间，玩家怎么休息都用不了。

    只碰插件声明的这几个键：房间内的 HP / 法术位 used / 生命骰 / 同调一概不动
    （这正是不能直接用 :func:`apply_save` 的原因）。卡不在磁盘上时什么都不做。
    """
    from trpg_server.ruleset.capabilities import persistent_sheet_keys

    if not isinstance(card, Mapping):
        return {}
    character_id = str(card.get("id") or "").strip()
    if not character_id:
        return {}
    keys = persistent_sheet_keys(_plugin_for_card(dict(card)))
    if not keys:
        return {}
    sheet = card.get("sheet")
    store = sheet if isinstance(sheet, Mapping) else card
    return apply_sheet_key_updates(
        character_id, {key: store.get(key) for key in keys}
    )


def _strip_persistent_sheet_keys(payload: dict[str, Any], existing: Mapping[str, Any] | None) -> None:
    """卡面编辑器保存时剥掉「跨房间持久化」的 sheet 键（原地修改 payload）。

    前端保存是「用 draft 重建整份 sheet 再 PUT」（``character-sheet.ts`` 的
    ``buildPayload``），draft 里带着**加载那一刻**的已用次数；不剥掉就等于玩家
    在编辑器里点保存、次数被打回旧值。这里直接从 payload 里去掉这些键：
    :func:`merge_machine_sheet_fields` 随后会把磁盘上的当前值补回来。
    """
    from trpg_server.ruleset.capabilities import persistent_sheet_keys

    sheet = payload.get("sheet")
    if not isinstance(sheet, dict) or not sheet:
        return
    plugin = _plugin_for_card(
        {"rulesetId": payload.get("rulesetId") or (existing or {}).get("rulesetId")}
    )
    for key in persistent_sheet_keys(plugin):
        sheet.pop(key, None)


def apply_save(actor: Any, character_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    from trpg_server.routes.characters import (
        _is_test_character_shape,
        _runtime_to_test_character,
        _sync_room_character_snapshots,
        _test_character_to_runtime,
    )

    existing = _load_stored(character_id)
    if existing and not can_access(actor, existing):
        raise CharacterServiceError("permission_denied", "无权修改该角色卡", 403)
    if not existing and not actor.has("characters.create"):
        raise CharacterServiceError("permission_denied", "缺少 characters.create 权限", 403)
    if not existing and not _is_elevated(actor) and _owned_count(actor) >= _max_cards_per_user():
        raise CharacterServiceError("character_limit", "角色卡数量已达上限", 403)

    raw_payload = dict(payload or {})
    # 旧卡形状检测统一走 routes.characters 的信封外壳（按卡所属规则集分派），
    # 本模块不再持有第二份 CoC 形状检测副本。
    if _is_test_character_shape(raw_payload):
        raw_payload = _test_character_to_runtime(raw_payload, character_id)
    raw_payload["id"] = character_id
    # 服务端权威：跨房间持久化键（如 5e 可选加值已用次数）以磁盘为准，
    # 前端整份 sheet 回传的旧值不算数（剥掉后由合并步骤补回磁盘当前值）。
    _strip_persistent_sheet_keys(raw_payload, existing)
    character = _normalize_payload(actor, raw_payload, existing or {})
    character = _sync_weapon_payload(character, raw_payload)
    character = _persist_avatar(character)
    # 规则集信封由插件统一补齐，核心不硬编码 CoC 字段；旧顶层字段继续保留为镜像。
    from trpg_server.ruleset.capabilities import pack_card

    ruleset = get_plugin(character.get("rulesetId"))
    character["rulesetId"] = ruleset.id
    card_input = _runtime_to_test_character(character)
    # 规则无关的卡面快照：前端按 descriptor 直接提交 sheet，原样交给插件打包。
    if isinstance(character.get("sheet"), dict):
        card_input["sheet"] = dict(character["sheet"])
    stored = pack_card(ruleset, card_input)
    write_json_atomic(character_json_path(character["id"]), stored)
    # 前端按 schema 渲染：保存响应也带回 sheet，避免再依赖固定顶层字段。
    character["sheet"] = dict(stored.get("sheet") or {})
    legacy_path = legacy_character_path(character["id"])
    if legacy_path.exists():
        legacy_path.unlink(missing_ok=True)
    _sync_room_character_snapshots(character)
    return character


def _plugin_for_card(card: dict[str, Any]):
    try:
        return get_plugin((card or {}).get("rulesetId"))
    except Exception:  # noqa: BLE001 - 规则插件异常时按无扩展能力处理
        return None


def apply_room_changes(actor: Any, character_id: str, changes: list[dict[str, Any]]) -> dict[str, Any]:
    """按房间内实际发生的变更写回持久卡，只覆盖被修改的字段。

    与 :func:`apply_save` 共用同一套校验 / 打包 / 房间镜像同步逻辑；区别是先读取
    持久卡的当前值，再把技能、属性、物品等变更合并进去，避免玩家在卡面编辑器里
    的其它修改被整卡覆盖。
    """
    existing = _load_stored(character_id)
    if not existing:
        raise CharacterServiceError("character_not_found", "角色卡不存在", 404)

    from trpg_server.ruleset.capabilities import clamp_attribute_value
    from trpg_server.ruleset.capabilities import derive_card as derive_with_plugin
    from trpg_server.ruleset.capabilities import resource_slot, resource_slots

    plugin = _plugin_for_card(existing)
    derived = derive_with_plugin(plugin, existing)
    skill_cap = _bounded_int(derived.get("skillCap"), 0, 999, 100)

    payload: dict[str, Any] = {}
    seen_record_keys: set[tuple[str, str]] = set()
    for change in changes or []:
        if not isinstance(change, dict):
            continue
        kind = str(change.get("type") or "").strip().lower()
        record_id = str(change.get("record_id") or "")
        # 同一条变更记录可能被兼容队列重复列出；物品是相对增量，重复应用会让数量翻倍。
        # ``record_id`` 只标识来源审计记录，不同类型（如技能与 SAN 夹紧）可共用同一 ID。
        if record_id:
            record_key = (record_id, kind)
            if record_key in seen_record_keys:
                continue
            seen_record_keys.add(record_key)
        # 资源类变更类型（队列 ``type``）按卡所属规则集的槽位声明解析（F1）：
        # 插件声明了该资源（coc7: san/hp/mp）→ 写回镜像键来自声明，与 D1 战斗侧
        # 槽位驱动同源；未声明该槽位的规则集（dnd5e 的 san/mp）→ 静默跳过，
        # 不把 CoC 镜像键写到别家卡上。插件缺席 / 注册表为空时
        # :func:`resource_slots` 回落核心默认槽位，旧行为逐位不变。
        slot = resource_slot(plugin, kind)
        if slot is not None:
            payload[str(slot["mirror"])] = _bounded_int(change.get("value"), 0, 999, 0)
        elif kind == "armor":
            # 结构类：护甲是卡面派生镜像值（非「当前 / 上限」资源，槽位声明不含
            # armor），dnd5e 无此概念（AC 由装备计算）；保留通用分支，数值随后仍
            # 经插件派生刷新统一重算。
            payload["armor"] = _bounded_int(change.get("value"), 0, 99, 0)
        elif kind == "skill":
            skills = payload.get("skills")
            if skills is None:
                skills = [
                    dict(row) if isinstance(row, dict) else row
                    for row in (existing.get("skills") or [])
                ]
            _apply_skill_change(skills, str(change.get("name") or ""), _bounded_int(change.get("value"), 0, skill_cap, 0))
            payload["skills"] = skills
        elif kind == "attr":
            attributes = payload.get("attributes")
            if attributes is None:
                attributes = dict(existing.get("attributes") or {})
            # 写回时按规则集插件声明的属性上限钳制；旧卡里的超限值只在写入时收敛。
            attr_value = clamp_attribute_value(derived, change.get("value"))
            _apply_attribute_change(
                attributes, str(change.get("key") or ""), _bounded_int(attr_value, 0, 10**9, 0)
            )
            payload["attributes"] = attributes
        elif kind in {"item", "weapon", "item_remove", "weapon_remove"}:
            _apply_item_change(payload, existing, change)
        elif kind == "sheet":
            # 规则无关的整份卡面快照：插件升级规划等场景一次写入新 sheet，
            # 核心只负责合并、打包与房间镜像同步。
            value = change.get("value")
            if isinstance(value, dict):
                payload["sheet"] = dict(value)
        elif kind == "status":
            status = dict(payload.get("status") or existing.get("status") or {})
            value = change.get("value")
            if isinstance(value, dict):
                status.update(value)
            payload["status"] = status
        elif kind == "background":
            background = dict(payload.get("background") or existing.get("background") or {})
            value = change.get("value")
            if isinstance(value, dict):
                background.update(value)
            payload["background"] = background
        elif kind == "extensions":
            # 规则扩展命名空间：按 namespace 合并（如 extensions.mental），未知命名原样保留。
            extensions = dict(payload.get("extensions") or existing.get("extensions") or {})
            value = change.get("value")
            if isinstance(value, dict):
                for namespace, namespace_value in value.items():
                    extensions[str(namespace)] = (
                        dict(namespace_value) if isinstance(namespace_value, dict) else namespace_value
                    )
            payload["extensions"] = extensions
        elif kind == "credit":
            payload["creditRating"] = _bounded_int(change.get("value"), 0, 99, 0)
        elif kind == "assets":
            assets = dict(payload.get("assets") or existing.get("assets") or {})
            value = change.get("value")
            if isinstance(value, dict):
                for key in ("cash", "spendingLevel", "assets"):
                    if key in value:
                        assets[key] = _bounded_int(value.get(key), 0, 999_999_999, 0)
            payload["assets"] = assets

    if not payload:
        return existing
    # 属性 / 神话值变化后统一重算派生值，并写入被夹紧的 HP / MP / SAN 与上限。
    if plugin is not None:
        from trpg_server.ruleset.capabilities import derived_card_keys

        merged = dict(existing)
        merged.update(payload)
        refreshed = derive_with_plugin(plugin, merged)
        keys = list(derived_card_keys(plugin)) + [str(slot["mirror"]) for slot in resource_slots(plugin)]
        for key in keys:
            if key in refreshed:
                payload[key] = refreshed[key]
    payload["id"] = character_id
    return apply_save(actor, character_id, payload)


def _bounded_int(value: Any, minimum: int, maximum: int, fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, number))


def _apply_skill_change(skills: list[Any], name: str, value: int) -> None:
    target = name.strip()
    if not target:
        return
    for row in skills:
        if isinstance(row, dict) and str(row.get("name") or "").strip().casefold() == target.casefold():
            _rebalance_skill_value(row, value)
            return
    skills.append({"name": target, "base": value, "value": value})


def _rebalance_skill_value(row: dict[str, Any], value: int) -> None:
    """技能卡按 base + 职业/兴趣/成长点存储，修改总值时同步调整点数拆分。"""
    row["value"] = value
    keys = ("occupationPoints", "interestPoints", "growthPoints")
    total = _bounded_int(row.get("base"), 0, 999, 0) + sum(_bounded_int(row.get(key), 0, 999, 0) for key in keys)
    diff = value - total
    if diff >= 0:
        row["interestPoints"] = _bounded_int(row.get("interestPoints"), 0, 999, 0) + diff
        return
    remaining = -diff
    for key in ("interestPoints", "growthPoints", "occupationPoints", "base"):
        current = _bounded_int(row.get(key), 0, 999, 0)
        take = min(remaining, current)
        row[key] = current - take
        remaining -= take
        if remaining <= 0:
            return


def _apply_attribute_change(attributes: dict[str, Any], key: str, value: int) -> None:
    target = key.strip()
    if not target:
        return
    for existing_key in list(attributes):
        if str(existing_key).strip().casefold() == target.casefold():
            attributes[existing_key] = value
            return
    attributes[target.upper()] = value


def _apply_item_change(payload: dict[str, Any], existing: dict[str, Any], change: dict[str, Any]) -> None:
    from trpg_server import weapon_catalog

    name = str(change.get("name") or "").strip()
    if not name:
        return
    change_type = str(change.get("type")).lower()
    if change_type in {"weapon_remove", "item_remove"}:
        key = "weapons" if change_type == "weapon_remove" else "equipment"
        rows = payload.get(key)
        if rows is None:
            rows = [
                dict(row) if isinstance(row, dict) else row
                for row in (existing.get(key) or [])
            ]
        amount = max(1, min(999, _bounded_int(change.get("amount"), 1, 999, 1)))
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or str(row.get("name") or "").strip().casefold() != name.casefold():
                continue
            current = max(1, min(999, _bounded_int(row.get("quantity"), 1, 999, 1)))
            if key == "equipment" and current > amount:
                row["quantity"] = current - amount
            else:
                rows.pop(index)
            break
        payload[key] = weapon_catalog.sanitize_character_weapons(rows) if key == "weapons" else rows
        return
    if change_type == "weapon":
        weapons = payload.get("weapons")
        if weapons is None:
            weapons = [
                dict(row) if isinstance(row, dict) else row
                for row in (existing.get("weapons") or [])
            ]
        fields = change.get("fields") if isinstance(change.get("fields"), dict) else {}
        row = next(
            (
                item
                for item in weapons
                if isinstance(item, dict) and str(item.get("name") or "").strip().casefold() == name.casefold()
            ),
            None,
        )
        if row is None:
            weapons.append(weapon_catalog.sanitize_character_weapons([{"name": name, **fields}])[0])
        else:
            row.update({key: value for key, value in fields.items() if value not in (None, "", 0)})
        payload["weapons"] = weapon_catalog.sanitize_character_weapons(weapons)
        return

    equipment = payload.get("equipment")
    if equipment is None:
        equipment = [
            dict(row) if isinstance(row, dict) else row
            for row in (existing.get("equipment") or [])
        ]
    amount = max(1, min(999, _bounded_int(change.get("amount"), 1, 999, 1)))
    note = str(change.get("note") or "").strip()[:200]
    row = next(
        (
            item
            for item in equipment
            if isinstance(item, dict) and str(item.get("name") or "").strip().casefold() == name.casefold()
        ),
        None,
    )
    if row is None:
        equipment.append({"name": name, "quantity": amount, "weight": "", "volume": "", "notes": note})
    else:
        row["quantity"] = max(1, min(999, _bounded_int(row.get("quantity"), 1, 999, 1) + amount))
        if note and not str(row.get("notes") or "").strip():
            row["notes"] = note
    payload["equipment"] = equipment


def get_custom_weapons(actor: Any, character_id: str) -> list[dict[str, Any]]:
    character = get_for_actor(actor, character_id)
    return weapon_catalog.read_custom_weapons(character_dir(character["id"]))


def save_custom_weapons(actor: Any, character_id: str, weapons: list[Any]) -> list[dict[str, Any]]:
    character = get_for_actor(actor, character_id)
    return weapon_catalog.write_custom_weapons(character_dir(character["id"]), weapons)


def delete_character_storage(character_id: str) -> None:
    normalized = _normalize_id(character_id)
    if not normalized:
        return
    directory = character_dir(normalized)
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)
    legacy_character_path(normalized).unlink(missing_ok=True)


def new_character_id(actor: Any) -> str:
    return f"investigator-{int(time.time() * 1000)}"
