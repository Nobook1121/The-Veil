import base64
import binascii
import logging
import re
import secrets
import string
import time
from pathlib import Path
from typing import Any

from flask import Blueprint, current_app, request, session

from trpg_server.json_store import read_json, write_json_atomic
from trpg_server import character_card_io, character_service, room_ai_changes, weapon_catalog
from trpg_server.logging_config import log_user_action, user_action_text
from trpg_server.permission_config import is_role_allowed, permission_config_path
from trpg_server.preset_characters import is_preset_card_id
from trpg_server.responses import error_response, success_response
from trpg_server.ruleset import builtin_registry, default_ruleset_id, get_plugin
from trpg_server.ruleset.capabilities import (
    CORE_IMPORT_FORMAT_ID,
    catalog_items,
    catalog_value,
    character_import_formats,
    character_import_of,
    character_import_parser,
    character_import_preserved_fields,
    clamp_resource_state,
    derive_card,
    is_legacy_card_shape,
    legacy_card_to_runtime,
    pack_card,
    runtime_card_to_legacy,
)
from trpg_server.security import normalize_filename, safe_join
from trpg_server.settings import CHARACTER_GALLERY_DIR, CHARACTERS_DIR, ROOMS_DIR

bp = Blueprint("characters", __name__)
logger = logging.getLogger(__name__)


def _get_characters_dir():
    return current_app.config.get("CHARACTERS_DIR", CHARACTERS_DIR)


def _get_character_gallery_dir():
    return current_app.config.get("CHARACTER_GALLERY_DIR", CHARACTER_GALLERY_DIR)


def _get_rooms_dir():
    return current_app.config.get("ROOMS_DIR", ROOMS_DIR)


def _require_login():
    if "user_id" not in session:
        return error_response("Please login first", 401, "Not logged in")
    return None


def _is_elevated():
    config_dir = current_app.config.get("CONFIG_DIR")
    config_path = current_app.config.get("PERMISSION_CONFIG_FILE") or permission_config_path(config_dir)
    return is_role_allowed(session.get("role", "USER"), "characters.manage_all", config_path)


def _can_use_permission(node_id):
    config_dir = current_app.config.get("CONFIG_DIR")
    config_path = current_app.config.get("PERMISSION_CONFIG_FILE") or permission_config_path(config_dir)
    return is_role_allowed(session.get("role", "USER"), node_id, config_path)


def _current_player_ids():
    return {str(session.get("user_id", "")), str(session.get("username", ""))}


def character_service_actor():
    """把当前会话转换成领域服务需要的 Actor（身份只来自服务端）。"""
    from trpg_server.site_agent_auth import Actor, AgentAuthError, build_actor, permission_set_for_role

    try:
        return build_actor()
    except AgentAuthError:
        role = str(session.get("role") or "USER").upper()
        return Actor(
            user_id=int(session.get("user_id") or 0),
            username=str(session.get("username") or ""),
            role=role,
            permissions=permission_set_for_role(role),
            room_ids=frozenset(),
        )


def _iter_character_files():
    """新目录结构 ``<id>/character.json`` 与旧平铺 ``<id>.json`` 都兼容。"""
    characters_dir = _get_characters_dir()
    if not characters_dir.exists():
        return []
    paths = []
    for item in sorted(characters_dir.iterdir()):
        if item.is_dir():
            card_path = item / "character.json"
            if card_path.exists():
                paths.append(card_path)
    paths.extend(sorted(characters_dir.glob("*.json")))
    return paths


def _character_id_from_path(path):
    return path.parent.name if path.name == "character.json" else path.stem


def _iter_gallery_character_files():
    gallery_dir = _get_character_gallery_dir()
    if not gallery_dir.exists():
        return []
    return sorted(gallery_dir.glob("*.json"))


# -- 旧卡形状分派（C1 下沉后的信封外壳）--------------------------------
#
# 旧卡（test 卡）形状的检测与转换已下沉到规则集插件（coc7 实现见
# ``ruleset/coc7/card_shape.py``，经 ``ruleset.capabilities`` 的三个访问器
# 暴露）；本模块只保留按 raw.rulesetId 分派的外壳，签名与历史实现逐位一致。
# 未声明该能力的规则集（如 dnd5e）读取 / 保存都原样透传，不再被 CoC 形状改写。


def _shape_plugin(raw):
    """按 raw.rulesetId 解析形状归属插件；未知 / 异常时降级到默认插件或 None。"""
    if not isinstance(raw, dict):
        return None
    ruleset_id = raw.get("rulesetId")
    try:
        return get_plugin(str(ruleset_id) if ruleset_id else None)
    except Exception:  # noqa: BLE001 - 未知 id 时降级到默认插件
        try:
            return get_plugin(None)
        except Exception:  # noqa: BLE001 - 连默认插件都不可用时按无形状能力处理
            return None


def _is_test_character_shape(character):
    """旧卡形状检测外壳；检测逻辑由卡所属规则集插件声明。"""
    if not isinstance(character, dict):
        return False
    return is_legacy_card_shape(_shape_plugin(character), character)


def _runtime_to_test_character(character):
    """运行时卡 → 存储形状外壳；未声明能力的规则集原样返回。"""
    return runtime_card_to_legacy(_shape_plugin(character), character)


def _test_character_to_runtime(character, fallback_id=""):
    """旧卡形状 → 运行时卡外壳；未声明能力的规则集原样返回（不转换）。"""
    converted = legacy_card_to_runtime(_shape_plugin(character), character, fallback_id)
    if converted is None:
        return character
    return converted


def _character_from_storage(raw, fallback_id=""):
    if not isinstance(raw, dict):
        return None
    if _is_test_character_shape(raw):
        try:
            character = _test_character_to_runtime(raw, fallback_id)
        except Exception:  # noqa: BLE001 - 转换失败时不转换，原样返回
            character = raw
        if character is not raw:
            plugin = get_plugin(character.get("rulesetId"))
            character["rulesetId"] = plugin.id
            # 旧卡没有 sheet：读取时由插件按 schema 现算一份，前端无需回退到固定字段。
            if not character.get("sheet"):
                character["sheet"] = dict(pack_card(plugin, raw).get("sheet") or {})
            return character
    character = dict(raw)
    character.setdefault("id", fallback_id)
    return character


def _skill_key_from_name(name, fallback=""):
    """技能名 → 技能键外壳；目录由规则集插件提供，核心不直接读全局数据文件。"""
    from trpg_server.ruleset.capabilities import schema_of

    try:
        schema = schema_of(get_plugin(None))
    except Exception:  # noqa: BLE001 - 插件缺失时保留调用方兜底值
        return fallback
    resolver = getattr(schema, "skill_key_from_name", None)
    if not callable(resolver):
        return fallback
    try:
        result = resolver(name, fallback)
    except Exception:  # noqa: BLE001 - 插件异常时保留调用方兜底值
        return fallback
    return result if isinstance(result, str) else fallback


def _character_filename(character_id):
    return normalize_filename(f"{character_id or f'investigator-{int(time.time() * 1000)}'}.json")


def _short_public_id(existing_ids):
    alphabet = string.ascii_letters + string.digits
    for _ in range(200):
        value = "".join(secrets.choice(alphabet) for _ in range(6))
        if value not in existing_ids:
            return value
    raise RuntimeError("Failed to generate unique public id")


def _is_short_public_id(value):
    return bool(re.fullmatch(r"[A-Za-z0-9]{6}", str(value or "")))


def _gallery_public_ids(excluded_path=None):
    ids = set()
    for path in _iter_gallery_character_files():
        if excluded_path and Path(path) == Path(excluded_path):
            continue
        data = read_json(path, default={})
        if isinstance(data, dict) and data.get("public_id"):
            ids.add(str(data["public_id"]))
    return ids


def _gallery_character_filename(public_id):
    return normalize_filename(f"{public_id}.json")


def _gallery_character_path(public_id):
    return safe_join(_get_character_gallery_dir(), _gallery_character_filename(public_id))


def _can_modify_gallery_character(character, permission_node):
    if _is_elevated() or (
        session.get("role") in {"ADMIN", "OWNER"}
        and _can_use_permission(permission_node)
    ):
        return True
    return str(character.get("publisher_id") or "") == str(session.get("user_id") or "")


def _character_path(character_id):
    return character_service.character_json_path(character_id)


def _legacy_character_path(character_id):
    return character_service.legacy_character_path(character_id)


def _character_storage_path(character_id):
    """优先返回新目录结构，其次回退到旧平铺文件。"""
    path = _character_path(character_id)
    if path.exists():
        return path
    legacy = _legacy_character_path(character_id)
    return legacy if legacy.exists() else path


def _iter_room_info_files():
    rooms_dir = _get_rooms_dir()
    if not rooms_dir.exists():
        return []
    return sorted(path / "info.json" for path in rooms_dir.iterdir() if path.is_dir() and (path / "info.json").exists())


def _can_access_character(character):
    if _is_elevated():
        return True
    player_id = str(character.get("playerId") or "")
    return bool(player_id) and player_id in _current_player_ids()


def _normalize_character_payload(payload, existing=None):
    if not isinstance(payload, dict):
        return None

    character = dict(existing or {})
    character.update(payload)
    # 整份 sheet 提交时保住 payload 没写的机器写入键（效果载体 / 物品文档 /
    # 派生快照），口径与保存链同源：见 character_service.merge_machine_sheet_fields。
    character_service.merge_machine_sheet_fields(character, payload, existing or {})
    character_id = str(character.get("id") or "").strip()
    name = str(character.get("name") or "").strip()
    if not character_id or not name:
        return None

    player_id = str(character.get("playerId") or "").strip()
    if not _is_elevated():
        player_id = str(session.get("user_id"))

    character["id"] = character_id[:80]
    character["name"] = name[:80]
    character["playerId"] = player_id
    character["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    character.setdefault("createdAt", character["updatedAt"])
    return character


def _bounded_int(value, minimum, maximum, fallback):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, parsed))


def _sanitize_room_character_card(character):
    attributes = character.get("attributes") if isinstance(character.get("attributes"), dict) else {}
    max_hp = _bounded_int(character.get("maxHp", character.get("max_hp")), 1, 999, 1)
    max_san = _bounded_int(character.get("maxSan", character.get("max_san")), 0, 999, 0)
    max_mp = _bounded_int(character.get("maxMp", character.get("max_mp")), 0, 999, 0)
    sanitized = {
        "id": str(character.get("id", ""))[:80],
        "name": str(character.get("name", ""))[:80],
        "rulesetId": str(character.get("rulesetId") or _fallback_ruleset_id())[:40],
        "occupationId": str(character.get("occupationId", character.get("occupation_id", "")))[:80],
        "attributes": attributes,
        "maxHp": max_hp,
        "currentHp": _bounded_int(character.get("currentHp", character.get("current_hp")), 0, max_hp, max_hp),
        "maxSan": max_san,
        "initialSan": _bounded_int(character.get("initialSan"), 0, 999, max_san),
        "currentSan": _bounded_int(character.get("currentSan", character.get("current_san")), 0, max_san, max_san),
        "maxMp": max_mp,
        "currentMp": _bounded_int(character.get("currentMp", character.get("magicPoints")), 0, max_mp, max_mp),
        "mov": _bounded_int(character.get("mov"), 0, 99, 0),
        "build": _bounded_int(character.get("build"), -2, 99, 0),
        "damageBonus": str(character.get("damageBonus") or "")[:20],
        "armor": _bounded_int(character.get("armor"), 0, 99, 0),
        "skills": character.get("skills", []) if isinstance(character.get("skills", []), list) else [],
        "weapons": weapon_catalog.sanitize_character_weapons(character.get("weapons")),
        "customWeapons": weapon_catalog.sanitize_character_weapons(character.get("customWeapons")),
        "equipment": character.get("equipment", []) if isinstance(character.get("equipment", []), list) else [],
        "background": character.get("background", {}) if isinstance(character.get("background", {}), dict) else {},
        "status": character.get("status") if isinstance(character.get("status"), dict) else {},
    }
    # 规则自有卡面快照：插件按 schema 解释，核心只负责原样携带。
    sheet = character.get("sheet")
    if isinstance(sheet, dict) and sheet:
        sanitized["sheet"] = dict(sheet)
    try:
        return derive_card(get_plugin(sanitized["rulesetId"]), sanitized)
    except Exception:  # noqa: BLE001 - 插件异常时按未派生结果写入
        return sanitized


def _sync_room_character_snapshots(character):
    character_id = str(character.get("id") or "")
    if not character_id:
        return
    sanitized = _sanitize_room_character_card(character)
    for info_path in _iter_room_info_files():
        info = read_json(info_path, default={})
        members = info.get("members") if isinstance(info, dict) else None
        if not isinstance(members, list):
            continue
        changed = False
        for member in members:
            bound = member.get("character_card") if isinstance(member, dict) else None
            if not isinstance(bound, dict) or str(bound.get("id") or "") != character_id:
                continue
            member["character_card"] = dict(sanitized)
            state = member.setdefault("character_state", {})
            if isinstance(state, dict):
                # 资源键与上限由卡所属规则集声明，核心不写死 HP / SAN / MP 字段名。
                clamp_resource_state(get_plugin(sanitized.get("rulesetId")), sanitized, state)
            changed = True
        if changed:
            info["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            from trpg_server import room_rules

            room_rules.save_room_info(info_path.parent, info)


def _unbind_deleted_character_from_rooms(character_id):
    """Remove stale room snapshots when a character card is deleted."""
    character_id = str(character_id or "")
    if not character_id:
        return
    for info_path in _iter_room_info_files():
        info = read_json(info_path, default={})
        members = info.get("members") if isinstance(info, dict) else None
        if not isinstance(members, list):
            continue
        changed = False
        for member in members:
            if not isinstance(member, dict):
                continue
            card = member.get("character_card")
            if isinstance(card, dict) and str(card.get("id") or "") == character_id:
                member.pop("character_card", None)
                member.pop("character_state", None)
                changed = True
        if changed:
            info["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            from trpg_server import room_rules

            room_rules.save_room_info(info_path.parent, info)


def _fallback_ruleset_id() -> str:
    """当前默认插件 id；无可用插件时返回空串，避免读取旧卡时抛错。"""
    try:
        return default_ruleset_id()
    except RuntimeError:
        return ""


def _request_ruleset():
    """目录接口按 ?ruleset= 选择插件；缺省用站点默认。"""
    return builtin_registry().resolve(str(request.args.get("ruleset") or "").strip())


@bp.route("/api/character-catalogs/occupations", methods=["GET"])
def list_builtin_occupations():
    login_error = _require_login()
    if login_error:
        return login_error

    occupations = catalog_items(_request_ruleset(), "occupations")
    return success_response(occupations, "Occupation catalogs loaded successfully")


@bp.route("/api/character-catalogs/skills", methods=["GET"])
def list_character_skills():
    login_error = _require_login()
    if login_error:
        return login_error

    catalog = catalog_value(_request_ruleset(), "skills", {})
    return success_response(catalog, "Skill catalog loaded successfully")


@bp.route("/api/character-catalogs/weapons", methods=["GET"])
def list_builtin_weapons():
    login_error = _require_login()
    if login_error:
        return login_error

    weapons = catalog_items(_request_ruleset(), "weapons")
    return success_response(weapons, "Weapon catalogs loaded successfully")


def _age_adjustment_checks():
    """取当前规则集的建卡年龄计算能力；不支持时返回错误响应。"""
    plugin = _request_ruleset()
    checks = getattr(plugin, "checks", None)
    if checks is None or not callable(getattr(checks, "age_adjustment_preview", None)):
        return None, error_response("当前规则集不支持建卡年龄调整", 400)
    return checks, None


@bp.route("/api/characters/age-adjustment/preview", methods=["POST"])
def preview_age_adjustment():
    """按年龄返回建卡修正，只读、不写角色卡。"""
    login_error = _require_login()
    if login_error:
        return login_error

    checks, error = _age_adjustment_checks()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    try:
        effects = checks.age_adjustment_preview(payload.get("age"))
    except (TypeError, ValueError) as exc:
        return error_response(str(exc), 400)
    return success_response(effects, "Age adjustment preview loaded")


@bp.route("/api/characters/age-adjustment/edu-roll", methods=["POST"])
def roll_age_adjustment_edu():
    """EDU 增强检定：一次只掷一次，由玩家逐次触发。"""
    login_error = _require_login()
    if login_error:
        return login_error

    checks, error = _age_adjustment_checks()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    try:
        result = checks.edu_enhancement_step(payload.get("edu"))
    except (TypeError, ValueError) as exc:
        return error_response(str(exc), 400)
    return success_response(result, "EDU enhancement roll resolved")


@bp.route("/api/characters/age-adjustment/apply", methods=["POST"])
def apply_age_adjustment():
    """校验玩家分配并返回属性增量；实际写入仍走原有角色卡保存流程。"""
    login_error = _require_login()
    if login_error:
        return login_error

    checks, error = _age_adjustment_checks()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    try:
        result = checks.apply_age_adjustment(
            payload.get("age"),
            str_siz_allocation=payload.get("str_siz_allocation"),
            str_con_dex_allocation=payload.get("str_con_dex_allocation"),
            edu_gain=payload.get("edu_gain") or 0,
        )
    except (TypeError, ValueError) as exc:
        return error_response(str(exc), 400)
    return success_response(result, "Age adjustment applied")


@bp.route("/api/characters", methods=["GET"])
def list_characters():
    login_error = _require_login()
    if login_error:
        return login_error

    characters = []
    for path in _iter_character_files():
        character = _character_from_storage(read_json(path, default=None), _character_id_from_path(path))
        if character and _can_access_character(character):
            characters.append(character)
    characters.sort(key=lambda item: item.get("updatedAt") or item.get("createdAt") or "", reverse=True)
    return success_response(characters, "Characters loaded successfully")


@bp.route("/api/character-gallery", methods=["GET"])
def list_character_gallery():
    login_error = _require_login()
    if login_error:
        return login_error

    gallery = []
    public_ids = set()
    for path in _iter_gallery_character_files():
        character = _character_from_storage(read_json(path, default=None), path.stem)
        if character:
            public_id = str(character.get("public_id") or "")
            if not _is_short_public_id(public_id) or public_id in public_ids:
                public_id = _short_public_id(public_ids)
                character["id"] = public_id
                character["public_id"] = public_id
                stored = _runtime_to_test_character(character) | {
                    "public_id": public_id,
                    "publisher_id": character.get("publisher_id"),
                    "publisher_name": character.get("publisher_name", ""),
                }
                write_json_atomic(path, stored)
            else:
                character["id"] = public_id
            public_ids.add(public_id)
            gallery.append(character)
    gallery.sort(key=lambda item: item.get("updatedAt") or item.get("createdAt") or "", reverse=True)
    return success_response(gallery, "Character gallery loaded successfully")


@bp.route("/api/character-gallery", methods=["POST"])
def publish_character_gallery():
    login_error = _require_login()
    if login_error:
        return login_error
    if not _can_use_permission("characters.gallery.publish"):
        return error_response("Permission denied", 403, "Permission denied")

    payload = request.get_json(silent=True) or {}
    if _is_test_character_shape(payload):
        payload = _test_character_to_runtime(payload)
    character = _normalize_character_payload(payload)
    if character is None:
        return error_response("Invalid character card", 400, "Invalid character card")

    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    public_id = _short_public_id(_gallery_public_ids())
    character["id"] = public_id
    character["public_id"] = public_id
    character["publisher_id"] = session.get("user_id")
    character["publisher_name"] = session.get("username")
    character["createdAt"] = character.get("createdAt") or now
    character["updatedAt"] = now

    path = _gallery_character_path(public_id)
    write_json_atomic(path, _runtime_to_test_character(character) | {
        "public_id": public_id,
        "publisher_id": character["publisher_id"],
        "publisher_name": character["publisher_name"],
    })
    log_user_action(
        logger,
        user_action_text(session.get("username"), "发布了角色卡到广场"),
        用户ID=session.get("user_id"),
        角色卡ID=public_id,
        角色名=character["name"],
    )
    return success_response(character, "Character published successfully", 201)


@bp.route("/api/character-gallery/<public_id>", methods=["PUT"])
def update_character_gallery(public_id):
    login_error = _require_login()
    if login_error:
        return login_error
    if not _can_use_permission("characters.gallery.edit"):
        return error_response("Permission denied", 403, "Permission denied")

    path = _gallery_character_path(public_id)
    if not path.exists():
        return error_response("Character gallery card not found", 404, "Not found")
    existing = _character_from_storage(read_json(path, default={}), public_id)
    if not existing or not _can_modify_gallery_character(existing, "characters.gallery.edit"):
        return error_response("Permission denied", 403, "Permission denied")

    payload = request.get_json(silent=True) or {}
    if _is_test_character_shape(payload):
        payload = _test_character_to_runtime(payload, public_id)
    character = _normalize_character_payload(payload, existing=existing)
    if character is None:
        return error_response("Invalid character card", 400, "Invalid character card")

    character["id"] = str(public_id)
    character["public_id"] = str(public_id)
    character["publisher_id"] = existing.get("publisher_id")
    character["publisher_name"] = existing.get("publisher_name")
    character["createdAt"] = existing.get("createdAt") or character.get("createdAt")
    stored = _runtime_to_test_character(character) | {
        "public_id": public_id,
        "publisher_id": character["publisher_id"],
        "publisher_name": character["publisher_name"],
    }
    write_json_atomic(path, stored)
    log_user_action(logger, user_action_text(session.get("username"), "更新了角色卡广场内容"), 角色卡ID=public_id)
    return success_response(character, "Character gallery card updated successfully")


@bp.route("/api/character-gallery/<public_id>", methods=["DELETE"])
def delete_character_gallery(public_id):
    login_error = _require_login()
    if login_error:
        return login_error
    if not _can_use_permission("characters.gallery.delete"):
        return error_response("Permission denied", 403, "Permission denied")

    path = _gallery_character_path(public_id)
    if not path.exists():
        return error_response("Character gallery card not found", 404, "Not found")
    existing = _character_from_storage(read_json(path, default={}), public_id)
    if not existing or not _can_modify_gallery_character(existing, "characters.gallery.delete"):
        return error_response("Permission denied", 403, "Permission denied")

    path.unlink()
    log_user_action(logger, user_action_text(session.get("username"), "删除了角色卡广场内容"), 角色卡ID=public_id)
    return success_response(message="Character gallery card deleted successfully")


def _preset_card_export_error(character_id):
    """预设角色卡不能导出：它只存在于剧本与房间副本里，没有可携带的持久卡面。

    导出接口可能只收到一个 card id（前端拿的是房间内的成员卡），因此这里按
    ``preset_`` 前缀识别，而不是去角色卡目录里查——那条路径必然 404，用户只会
    看到「角色卡不存在」，看不出真正的原因。
    """
    if not is_preset_card_id(character_id):
        return None
    return error_response(
        "预设角色卡属于房间，不能导出：它只在本房间内有效，离开房间即失效。"
        "想保留这张卡请先在房间里把数值抄成你自己的角色卡。",
        400,
        "preset_card_not_exportable",
        preset_card_id=str(character_id),
    )


@bp.route("/api/character-gallery/<public_id>/export", methods=["GET"])
def export_character_gallery(public_id):
    """导出广场角色卡；仅发布者本人或具备管理权限的账号可取，与编辑规则一致。"""
    login_error = _require_login()
    if login_error:
        return login_error

    preset_error = _preset_card_export_error(public_id)
    if preset_error:
        return preset_error
    path = _gallery_character_path(public_id)
    if not path.exists():
        return error_response("Character gallery card not found", 404, "Not found")
    character = _character_from_storage(read_json(path, default={}), public_id)
    if not character:
        return error_response("Character gallery card not found", 404, "Not found")
    if not _can_modify_gallery_character(character, "characters.gallery.edit"):
        return error_response("Permission denied", 403, "Permission denied")

    bundle = character_card_io.build_export_bundle(character)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "导出了广场角色卡"),
        用户ID=session.get("user_id"),
        角色卡ID=public_id,
        角色名=character.get("name"),
    )
    return success_response(bundle, "Character exported successfully")


@bp.route("/api/characters/<character_id>", methods=["PUT"])
def save_character(character_id):
    login_error = _require_login()
    if login_error:
        return login_error

    path = _character_storage_path(character_id)
    is_new_character = not path.exists()
    payload = request.get_json(silent=True) or {}
    try:
        character = character_service.apply_save(
            character_service_actor(),
            character_id,
            payload,
        )
    except character_service.CharacterServiceError as exc:
        return error_response(exc.message, exc.status, exc.message)

    log_user_action(
        logger,
        user_action_text(session.get("username"), "保存了角色卡"),
        用户ID=session.get("user_id"),
        操作="创建" if is_new_character else "更新",
        角色卡ID=character["id"],
        角色名=character["name"],
    )
    return success_response(character, "Character saved successfully")


@bp.route("/api/characters/<character_id>", methods=["DELETE"])
def delete_character(character_id):
    login_error = _require_login()
    if login_error:
        return login_error

    path = _character_storage_path(character_id)
    if not path.exists():
        return success_response(message="Character already deleted")
    character = _character_from_storage(read_json(path, default={}), character_id) or {}
    if character and not _can_access_character(character):
        return error_response("Permission denied", 403, "Permission denied")
    _unbind_deleted_character_from_rooms(character_id)
    character_service.delete_character_storage(character_id)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "删除了角色卡"),
        用户ID=session.get("user_id"),
        角色卡ID=character_id,
        角色名=character.get("name"),
    )
    return success_response(message="Character deleted successfully")


@bp.route("/api/characters/<character_id>/weapons", methods=["GET"])
def list_character_weapons(character_id):
    login_error = _require_login()
    if login_error:
        return login_error
    try:
        weapons = character_service.get_custom_weapons(character_service_actor(), character_id)
    except character_service.CharacterServiceError as exc:
        return error_response(exc.message, exc.status, exc.message)
    return success_response({"weapons": weapons, "count": len(weapons)}, "Custom weapons loaded successfully")


@bp.route("/api/characters/<character_id>/weapons", methods=["PUT"])
def save_character_weapons(character_id):
    login_error = _require_login()
    if login_error:
        return login_error
    payload = request.get_json(silent=True) or {}
    weapons = payload.get("weapons") if isinstance(payload, dict) else None
    if not isinstance(weapons, list):
        return error_response("weapons 必须是数组", 400, "Invalid weapons payload")
    try:
        saved = character_service.save_custom_weapons(character_service_actor(), character_id, weapons)
    except character_service.CharacterServiceError as exc:
        return error_response(exc.message, exc.status, exc.message)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "更新了角色卡自定义武器"),
        用户ID=session.get("user_id"),
        角色卡ID=character_id,
        武器数量=len(saved),
    )
    return success_response({"weapons": saved, "count": len(saved)}, "Custom weapons saved successfully")


@bp.route("/api/characters/<character_id>/export", methods=["GET"])
def export_character(character_id):
    """导出角色卡的完整持久化数据；仅有查看权限的本人/管理员可取。"""
    login_error = _require_login()
    if login_error:
        return login_error
    preset_error = _preset_card_export_error(character_id)
    if preset_error:
        return preset_error
    try:
        character = character_service.get_for_actor(character_service_actor(), character_id)
    except character_service.CharacterServiceError as exc:
        return error_response(exc.message, exc.status, exc.message)

    bundle = character_card_io.build_export_bundle(character)
    log_user_action(
        logger,
        user_action_text(session.get("username"), "导出了角色卡"),
        用户ID=session.get("user_id"),
        角色卡ID=character.get("id"),
        角色名=character.get("name"),
    )
    return success_response(bundle, "Character exported successfully")


@bp.route("/api/rooms/<room_id>/members/<user_id>/character-diff", methods=["GET"])
def room_member_character_diff(room_id, user_id):
    """房间快照与持久角色卡的差异；仅房间成员或管理员可读。

    用于卡面标记「房间内临时」：只返回实际变化的字段（当前值 / 保存值），
    不返回整张持久卡，避免扩大可见范围。房间未绑定持久卡时返回空差异。
    """
    login_error = _require_login()
    if login_error:
        return login_error

    room_dir = safe_join(_get_rooms_dir(), room_id)
    info = read_json(room_dir / "info.json", default=None)
    if not isinstance(info, dict):
        return error_response("房间不存在", 404, "room_not_found")
    members = info.get("members") if isinstance(info.get("members"), list) else []
    member = next(
        (
            row
            for row in members
            if isinstance(row, dict) and str(row.get("user_id")) == str(user_id)
        ),
        None,
    )
    if member is None:
        return error_response("房间成员不存在", 404, "member_not_found")
    if not _is_elevated():
        viewer = str(session.get("user_id") or "")
        is_room_member = any(
            isinstance(row, dict)
            and str(row.get("user_id")) == viewer
            and row.get("status") != "removed"
            for row in members
        )
        if not is_room_member:
            return error_response("无权查看该房间角色卡", 403, "permission_denied")

    current = member.get("character_card") if isinstance(member.get("character_card"), dict) else None
    diff = {}
    if current:
        persistent = _load_room_member_card(member, current)
        diff = room_ai_changes.diff_room_card(persistent, current)
    return success_response(
        {"room_id": str(room_id), "user_id": str(user_id), "diff": diff},
        "Room character diff loaded",
    )


def _load_room_member_card(member, current):
    """读取房间成员绑定的持久卡；无绑定或读取失败时返回 None。"""
    from trpg_server.site_agent_auth import Actor

    card_id = str(current.get("id") or "")
    if not card_id:
        return None
    try:
        user_id = int(str(member.get("user_id") or "0"))
    except (TypeError, ValueError):
        user_id = 0
    actor = Actor(
        user_id=user_id,
        username=str(member.get("username") or ""),
        role="USER",
        permissions=frozenset(),
        room_ids=frozenset(),
    )
    try:
        return character_service.get_for_actor(actor, card_id)
    except character_service.CharacterServiceError:
        return None


# ------------------------------------------------------- 角色卡导入（插件化）


class _ImportRequestError(Exception):
    """导入请求本身不合法（格式 / 内容 / 编码）；路由层转成 400 之类。"""

    def __init__(self, message: str, status: int = 400, code: str = "invalid_import_payload") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class _ImportRequest:
    """归一后的导入请求：原始字节 + 可选的文本视图 + 显式声明的格式。"""

    __slots__ = ("raw", "text", "filename", "mode", "format_id", "ruleset_id")

    def __init__(
        self,
        *,
        raw: bytes,
        text: str | None,
        filename: str,
        mode: str,
        format_id: str,
        ruleset_id: str,
    ) -> None:
        self.raw = raw
        self.text = text
        self.filename = filename
        self.mode = mode
        self.format_id = format_id
        self.ruleset_id = ruleset_id

    def suffix(self) -> str:
        """文件后缀；没给文件名时按内容嗅探（ZIP → .xlsx、JSON 文本 → .json）。"""
        name = str(self.filename or "").strip()
        if name:
            return Path(name).suffix.lower()
        if self.raw[:2] == b"PK":
            return ".xlsx"
        if self.raw[:1] in (b"{", b"["):
            return ".json"
        return ""


def _import_availability(plugin: Any) -> tuple[bool, str]:
    """插件声明的导入可用性 ``(是否可用, 不可用原因)``。

    声明里没有 ``available`` 时视为可用（老插件行为不变）；只有明确写 ``False``
    才标成「暂不支持」，此时 ``unavailable_reason`` 原样透传给界面展示。
    """
    declared = character_import_of(plugin) or {}
    available = declared.get("available") is not False
    reason = "" if available else str(declared.get("unavailable_reason") or "").strip()
    return available, reason


def _import_entries() -> list[dict]:
    """所有已加载插件声明的导入格式（按注册表顺序，结果稳定）。

    每条包含 ``available`` / ``unavailable_reason``：规则集能声明「格式登记了、
    但这一版还解析不了」，界面据此置灰而不是假装可用（也**不**把规则集藏起来，
    用户要能看到为什么不能用）。
    """
    registry = builtin_registry()
    entries: list[dict] = []
    for ruleset_id in registry.ids():
        plugin = registry.get(ruleset_id)
        if plugin is None:
            continue
        formats = character_import_formats(plugin)
        if not formats:
            continue
        available, unavailable_reason = _import_availability(plugin)
        entries.append(
            {
                "ruleset_id": str(getattr(plugin, "id", ruleset_id) or ruleset_id),
                "ruleset_label": str(getattr(plugin, "display_name", "") or ruleset_id),
                "formats": formats,
                "available": available,
                "unavailable_reason": unavailable_reason,
            }
        )
    return entries


def _safe_default_ruleset_id() -> str:
    try:
        return default_ruleset_id()
    except RuntimeError:  # 没有任何插件时不该让导入接口 500
        return ""


def _core_import_target(entries: list[dict], wanted_ruleset: str):
    """回落到核心 JSON 导入格式（行为与拆分前一致）。"""
    for entry in entries:
        if wanted_ruleset and entry["ruleset_id"] != wanted_ruleset:
            continue
        for item in entry["formats"]:
            if item["id"] == CORE_IMPORT_FORMAT_ID:
                return entry, item
    return None


def _resolve_import_target(format_id: str, ruleset_id: str, suffix: str):
    """解析 (插件条目, 格式声明)；解析不出来返回 ``None``。

    - 显式 ``format``：在该格式 id 上找（同时给了 ``ruleset`` 就再按规则集过滤）；
    - 只给 ``ruleset``：按后缀在该规则集里找；
    - 都不给：按后缀猜，优先默认规则集。
    """
    entries = _import_entries()
    wanted_format = str(format_id or "").strip().lower()
    wanted_ruleset = str(ruleset_id or "").strip().lower()
    if wanted_format:
        for entry in entries:
            if wanted_ruleset and entry["ruleset_id"] != wanted_ruleset:
                continue
            for item in entry["formats"]:
                if item["id"] == wanted_format:
                    return entry, item
        return None
    normalized_suffix = str(suffix or "").strip().lower()
    if not normalized_suffix:
        # 没有后缀、也没显式指定格式：这是拆分前的站内分享串/JSON 路径，
        # 不能因为「猜不出格式」就把老调用方拒掉。
        return _core_import_target(entries, wanted_ruleset)
    matches: list[tuple[dict, dict]] = []
    for entry in entries:
        for item in entry["formats"]:
            if normalized_suffix in item.get("suffixes", []):
                matches.append((entry, item))
    if not matches:
        # 只对「文本类」后缀回落到核心 JSON：老客户端传分享串时后缀可能是空、
        # .json 或 .txt，由核心解析给出 invalid_share_text 这类真实原因。
        # 二进制后缀（.bin/.png/.zip…）说明用户选错了文件，直接报格式不支持更清楚。
        if normalized_suffix in {"", ".json", ".txt", ".text"}:
            return _core_import_target(entries, wanted_ruleset)
        return None
    if wanted_ruleset:
        scoped = [pair for pair in matches if pair[0]["ruleset_id"] == wanted_ruleset]
        return scoped[0] if scoped else None
    default_id = _safe_default_ruleset_id()
    preferred = [pair for pair in matches if pair[0]["ruleset_id"] == default_id]
    return (preferred or matches)[0]


def _unsupported_import_message(format_id: str, ruleset_id: str, filename: str) -> str:
    """猜不到格式时的可读提示：把可选规则集 / 格式 / 后缀全列出来。"""
    requested = "、".join(item for item in (ruleset_id, format_id) if item)
    suffix = Path(str(filename or "")).suffix.lower()
    options: list[str] = []
    for entry in _import_entries():
        for item in entry["formats"]:
            suffixes = "/".join(item.get("suffixes") or [])
            options.append(f"{entry['ruleset_id']} / {item['label']}（{item['id']}{'，' + suffixes if suffixes else ''}）")
    detail = f"当前可选的导入格式：{'；'.join(options) or '无'}。"
    if requested:
        return f"不支持导入格式「{requested}」。{detail}"
    if suffix:
        return f"无法按后缀「{suffix}」判断导入格式，请显式指定 ruleset / format。{detail}"
    return f"无法判断导入格式，请显式指定 ruleset / format。{detail}"


def _try_base64(text: str) -> bytes | None:
    """尽力把字符串当 base64 解一份字节；不是 base64 / 解不了时返回 ``None``。"""
    compact = "".join(str(text or "").split())
    if not compact:
        return None
    try:
        return base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        return None


def _decode_import_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _ImportRequestError("导入内容不是 UTF-8 文本。", 400, "invalid_import_text") from exc


def _read_import_request() -> _ImportRequest:
    """把请求体归一成 :class:`_ImportRequest`。

    两条入口：

    - ``multipart/form-data`` 上传 ``file``：二进制格式（.xlsx 等）的推荐通道，
      文件名即后缀来源；``ruleset`` / ``format`` / ``mode`` 走同名表单字段。
    - JSON 对象：``payload`` 必填。文本格式（站内 JSON / 分享串）直接给原文；
      二进制格式给该文件的 base64（``format`` 显式声明时按 base64 解）。
      可选 ``filename`` / ``ruleset`` / ``format`` / ``mode``。
    """
    upload = request.files.get("file") if request.files else None
    if upload is not None:
        raw = upload.read()
        if not raw:
            raise _ImportRequestError("导入内容为空。", 400, "empty_import_payload")
        form = request.form
        return _ImportRequest(
            raw=raw,
            text=None,
            filename=str(upload.filename or form.get("filename") or ""),
            mode=str(form.get("mode") or "auto"),
            format_id=str(form.get("format") or ""),
            ruleset_id=str(form.get("ruleset") or ""),
        )

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise _ImportRequestError("请求体必须是 JSON 对象。", 400, "invalid_import_payload")
    text_value = payload.get("payload")
    if not isinstance(text_value, str) or not text_value.strip():
        raise _ImportRequestError("导入内容为空。", 400, "empty_import_payload")
    format_id = str(payload.get("format") or "").strip().lower()
    ruleset_id = str(payload.get("ruleset") or "").strip().lower()
    filename = str(payload.get("filename") or "")
    mode = str(payload.get("mode") or "auto")
    stripped = text_value.lstrip("\ufeff").strip()

    # 文本通道：站内角色卡 JSON / zlib+base64 分享串（历史行为完全不变）。
    if format_id in {"", CORE_IMPORT_FORMAT_ID} and stripped[:1] in {"{", "["}:
        return _ImportRequest(
            raw=stripped.encode("utf-8"),
            text=text_value,
            filename=filename,
            mode=mode,
            format_id=format_id,
            ruleset_id=ruleset_id,
        )
    # 二进制通道：显式声明了非 json 格式，或 base64 解出来是个 ZIP / 非文本。
    decoded = _try_base64(stripped)
    if decoded is not None:
        looks_binary = decoded[:2] == b"PK"
        if not looks_binary:
            try:
                candidate = decoded.decode("utf-8")
            except UnicodeDecodeError:
                candidate = None
            if candidate is not None and candidate.lstrip("\ufeff").lstrip()[:1] in {"{", "["}:
                return _ImportRequest(
                    raw=decoded,
                    text=candidate,
                    filename=filename,
                    mode=mode,
                    format_id=format_id,
                    ruleset_id=ruleset_id,
                )
        if looks_binary or format_id not in {"", CORE_IMPORT_FORMAT_ID}:
            return _ImportRequest(
                raw=decoded,
                text=None,
                filename=filename,
                mode=mode,
                format_id=format_id,
                ruleset_id=ruleset_id,
            )
    # 其余按文本处理（例如非法分享串）：交给 JSON 通道给出可读错误。
    return _ImportRequest(
        raw=stripped.encode("utf-8"),
        text=text_value,
        filename=filename,
        mode=mode,
        format_id=format_id,
        ruleset_id=ruleset_id,
    )


def _run_plugin_import_parser(parser, raw: bytes, filename: str) -> dict:
    """调用插件解析器；插件抛错转成 400（不把插件异常漏成 500）。"""
    try:
        parsed = parser(bytes(raw or b""), filename)
    except Exception as exc:  # noqa: BLE001 - 插件边界：任何异常都要变成可展示错误
        message = str(getattr(exc, "message", "") or exc).strip() or "解析失败。"
        code = str(getattr(exc, "code", "") or "import_parse_failed")
        # 用户选错文件是常态，不打整段栈；解析器自身的 bug 有下面的 error 文案可查。
        logger.warning("character_import_parse_failed filename=%s code=%s error=%s", filename, code, exc)
        raise _ImportRequestError(message, 400, code) from exc
    if not isinstance(parsed, dict):
        raise _ImportRequestError("解析器没有返回角色卡对象。", 400, "import_parse_failed")
    return parsed


@bp.route("/api/character-import/formats", methods=["GET"])
def list_character_import_formats():
    """各规则集声明的角色卡导入格式（供导入界面渲染格式选择）。

    每条另带 ``available`` / ``unavailable_reason``：``available=False`` 表示该
    规则集的导入还没做（例如 D&D 5e 目前只登记了站内 JSON、真实卡解析待后续版本），
    界面应当列出但置灰，并展示 ``unavailable_reason``。
    """
    login_error = _require_login()
    if login_error:
        return login_error
    return success_response(_import_entries(), "Character import formats loaded")


@bp.route("/api/characters/import", methods=["POST"])
def import_character():
    """导入一张新角色卡，不覆盖已有卡。

    导入格式由规则集插件声明（``ruleset.capabilities.character_import_*``）：

    - 站内角色卡 JSON（格式 id ``json``，核心保留）：``payload`` 为 JSON 文本或
      zlib + base64 分享串，行为与拆分前完全一致；
    - 插件自己的格式（如 CoC7 的 ``coc7-xlsx``）：``payload`` 为该文件的 base64，
      或直接用 ``multipart/form-data`` 上传 ``file``。

    可选字段 ``ruleset``（规则集 id）与 ``format``（格式 id）：缺省时按 ``filename``
    后缀猜（``.xlsx`` → coc7-xlsx、``.json`` → json），猜不到返回 400 并列出可选项。
    """
    login_error = _require_login()
    if login_error:
        return login_error
    request_length = request.content_length or 0
    if request_length > character_card_io.MAX_IMPORT_REQUEST_BYTES:
        return error_response("导入内容过大，超过请求体上限。", 413, "import_too_large")
    try:
        upload = _read_import_request()
    except _ImportRequestError as exc:
        return error_response(exc.message, exc.status, exc.code)

    actor = character_service_actor()
    try:
        target = _resolve_import_target(upload.format_id, upload.ruleset_id, upload.suffix())
        if target is None:
            return error_response(
                _unsupported_import_message(upload.format_id, upload.ruleset_id, upload.filename),
                400,
                "unsupported_import_format",
            )
        entry, import_format = target
        format_id = str(import_format.get("id") or "")
        plugin = builtin_registry().get(str(entry.get("ruleset_id") or ""))
        forced_ruleset = upload.ruleset_id or ("" if format_id == CORE_IMPORT_FORMAT_ID else str(entry.get("ruleset_id") or ""))
        preserved: tuple[str, ...] = ()

        if format_id == CORE_IMPORT_FORMAT_ID:
            text = upload.text
            if text is None:
                text = _decode_import_text(upload.raw)
            parsed = character_card_io.parse_import_text(text, upload.mode)
        else:
            parser = character_import_parser(plugin, format_id)
            if parser is None:
                return error_response(
                    f"规则集「{entry.get('ruleset_label') or entry.get('ruleset_id')}」"
                    f"的导入格式「{import_format.get('label') or format_id}」没有可用的解析器。",
                    400,
                    "import_parser_unavailable",
                )
            preserved = character_import_preserved_fields(plugin)
            parsed = _run_plugin_import_parser(parser, upload.raw, upload.filename)

        merged = character_card_io.merge_sheet_fields(parsed)
        if _is_test_character_shape(merged):
            merged = _test_character_to_runtime(merged)
        if forced_ruleset and isinstance(merged, dict):
            merged["rulesetId"] = forced_ruleset
        card = character_card_io.validate_import_payload(merged)
        # 插件解析器产出的「核心白名单之外」的规则自有顶层字段（如 CoC7 的
        # ``creditRating``）：只对插件解析器生效，手写 JSON 不受影响。
        if preserved and isinstance(parsed, dict):
            for key in preserved:
                if key in parsed:
                    card[key] = parsed[key]

        own_names = {
            str(item.get("name") or "")
            for item in character_service.list_for_actor(actor, limit=50)
            if str(item.get("playerId") or "") == str(getattr(actor, "user_id", ""))
        }
        desired_name = str(card.get("name") or "")
        card["name"] = character_card_io.unique_character_name(desired_name, own_names)

        character_id = character_card_io.new_unique_character_id()
        card["id"] = character_id
        # 导入的卡固定归当前登录用户，忽略来源里的归属与发布信息。
        card["playerId"] = str(getattr(actor, "user_id", ""))
        card["playerName"] = str(getattr(actor, "username", "") or "")
        card["public_id"] = ""
        card["publisher_id"] = None
        card["publisher_name"] = ""
        avatar_data = card.pop("avatarData", "")
        if avatar_data:
            card["avatar"] = avatar_data
        saved = character_service.apply_save(actor, character_id, card)
    except character_card_io.CharacterCardIOError as exc:
        log_user_action(
            logger,
            user_action_text(session.get("username"), "导入角色卡失败"),
            用户ID=session.get("user_id"),
            失败原因=exc.code,
        )
        return error_response(exc.message, exc.status, exc.code)
    except _ImportRequestError as exc:
        log_user_action(
            logger,
            user_action_text(session.get("username"), "导入角色卡失败"),
            用户ID=session.get("user_id"),
            失败原因=exc.code,
        )
        return error_response(exc.message, exc.status, exc.code)
    except character_service.CharacterServiceError as exc:
        return error_response(exc.message, exc.status, exc.message)

    renamed = str(saved.get("name") or "") != desired_name
    log_user_action(
        logger,
        user_action_text(session.get("username"), "导入了角色卡"),
        用户ID=session.get("user_id"),
        角色卡ID=saved.get("id"),
        角色名=saved.get("name"),
        导入格式=format_id,
        是否重命名=renamed,
    )
    return success_response(
        {"character": saved, "renamed": renamed},
        "Character imported successfully",
        201,
    )

