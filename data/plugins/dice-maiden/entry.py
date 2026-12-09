"""骰娘模式插件后端入口。

提供三个轻量端点（全部挂在 ``/api/plugins/dice-maiden``，需登录）：
- ``POST /check``：基于物理落定的骰面 / 点数，对玩家卡（账号库或临时/导入卡）结算检定。
  优先复用核心 ``check_service`` 与规则集插件；对临时手填技能使用同口径纯规则判定兜底。
- ``POST/DELETE /background`` & ``GET /background/<name>``：按用户存储/读取自定义骰桌背景图。
- ``POST/DELETE /sfx`` & ``GET /sfx/<name>``：按用户存储/读取自定义投骰音效。
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from flask import Blueprint, current_app, request, send_file, session

from trpg_server.config.paths import CONFIG_DIR, DATA_DIR
from trpg_server.json_store import read_json
from trpg_server.permission_config import is_role_allowed
from trpg_server.responses import error_response, success_response
from trpg_server.security import safe_join
from trpg_server.settings import CHARACTERS_DIR

bp = Blueprint("dice_maiden", __name__, url_prefix="/api/plugins/dice-maiden")
logger = logging.getLogger(__name__)

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_SAFE_USER_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_MAX_BG_BYTES = 8 * 1024 * 1024
_MAX_SFX_BYTES = 4 * 1024 * 1024
_MAX_MULTIPART_OVERHEAD = 64 * 1024
_MAX_CHECK_BODY_BYTES = 64 * 1024
_MAX_FACES = 8
_RATE_LOCK = threading.Lock()
_RATE_HITS: dict[tuple[str, str], list[float]] = {}
_RATE_LIMITS = {
    "check": (60, 60.0),
    "upload": (12, 60.0),
    "access": (120, 60.0),
}

_IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_AUDIO_MIME_BY_EXT = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
}

_COC_LEVEL_LABELS = {
    "critical": "大成功",
    "extreme": "极难成功",
    "hard": "困难成功",
    "regular": "成功",
    "failure": "失败",
    "fumble": "大失败",
}
_COC_DIFFICULTY_RANK = {"regular": 1, "hard": 2, "extreme": 3}
_COC_LEVEL_RANK = {
    "fumble": -1,
    "failure": 0,
    "regular": 1,
    "hard": 2,
    "extreme": 3,
    "critical": 4,
}


def _rate_limit_error(bucket: str):
    limit, window = _RATE_LIMITS.get(bucket, (60, 60.0))
    user_key = _safe_user_key()
    key = (bucket, user_key)
    now = time.monotonic()
    with _RATE_LOCK:
        if len(_RATE_HITS) > 512:
            for k in [item for item, stamps in _RATE_HITS.items() if not stamps or now - stamps[-1] >= 120.0]:
                _RATE_HITS.pop(k, None)
        hits = [stamp for stamp in _RATE_HITS.get(key, []) if now - stamp < window]
        if len(hits) >= limit:
            _RATE_HITS[key] = hits
            return error_response("请求过于频繁，请稍后再试", 429, "rate_limited")
        hits.append(now)
        _RATE_HITS[key] = hits
    return None


def _require_login():
    if "user_id" not in session:
        return error_response("Please login first", 401, "Not logged in")
    return None


def _safe_user_key() -> str:
    raw = str(session.get("user_id") or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw)[:64]
    if not cleaned or not _SAFE_USER_RE.match(cleaned):
        return "user"
    return cleaned


def _user_file_re(user_key: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(user_key)}-\d+-[0-9a-f]{{8}}\.[a-z0-9]{{3,4}}$")


def _storage_root() -> Path:
    configured = current_app.config.get("DICE_MAIDEN_DIR")
    if configured:
        return Path(configured)
    data_dir = Path(current_app.config.get("DATA_DIR", DATA_DIR))
    return data_dir / "runtime" / "dice-maiden"


def _detect_image_ext(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    return ""


def _detect_audio_ext(data: bytes) -> str:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return ".wav"
    if data.startswith(b"OggS"):
        return ".ogg"
    if len(data) >= 10 and data[:3] == b"ID3" and data[3] <= 4 and data[4] == 0:
        return ".mp3"
    if (
        len(data) >= 4
        and data[0] == 0xFF
        and (data[1] & 0xE0) == 0xE0
        and (data[1] & 0x18) != 0x08
        and (data[1] & 0x06) != 0x00
        and (data[2] & 0xF0) != 0xF0
        and (data[2] & 0x0C) != 0x0C
    ):
        return ".mp3"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        major = data[8:12]
        if major in {b"M4A ", b"M4B ", b"M4P ", b"F4A "}:
            return ".m4a"
        if major in {b"isom", b"mp41", b"mp42"} and b"M4A " in data[16 : min(len(data), 64)]:
            return ".m4a"
    return ""


def _clear_user_files(folder: Path, user_key: str, *, keep_name: str | None = None) -> None:
    user_dir = folder / user_key
    if user_dir.is_dir():
        for item in user_dir.iterdir():
            if item.is_file() and item.name != keep_name and not item.name.startswith(".tmp-"):
                try:
                    item.unlink()
                except OSError:
                    pass
    if folder.is_dir():
        pattern = _user_file_re(user_key)
        for item in folder.iterdir():
            if item.is_file() and item.name != keep_name and pattern.match(item.name):
                try:
                    item.unlink()
                except OSError:
                    pass


def _can_manage_all_characters() -> bool:
    role = str(session.get("role") or "USER").upper()
    cfg_dir = Path(current_app.config.get("CONFIG_DIR", CONFIG_DIR))
    return is_role_allowed(role, "characters.manage_all", cfg_dir / "permissions.json")


def _load_owned_character(character_id: str) -> dict[str, Any] | None:
    char_id = str(character_id or "").strip()
    if not char_id or not _SAFE_FILENAME_RE.match(char_id):
        return None
    root = Path(current_app.config.get("CHARACTERS_DIR", CHARACTERS_DIR))
    card: Any = None
    for rel_parts in ((char_id, "character.json"), (f"{char_id}.json",)):
        try:
            path = Path(safe_join(root, *rel_parts))
        except ValueError:
            return None
        if path.is_file():
            card = read_json(path, default=None)
            break
    if not isinstance(card, dict):
        return None
    if not _can_manage_all_characters():
        owner = str(card.get("playerId") or card.get("owner_id") or card.get("userId") or "").strip()
        user_ids = {
            val
            for val in (
                str(session.get("user_id") or "").strip(),
                str(session.get("username") or "").strip(),
            )
            if val
        }
        if not owner or owner not in user_ids:
            return None
    return card


def _clamp_int(value: Any, fallback: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if not math.isfinite(num):
        return fallback
    try:
        parsed = int(round(num))
    except (TypeError, ValueError, OverflowError):
        return fallback
    return max(low, min(high, parsed))


def _evaluate_coc7(payload: Mapping[str, Any]) -> dict[str, Any]:
    check_name = (str(payload.get("check_name") or "检定").strip() or "检定")[:80]
    difficulty_raw = str(payload.get("difficulty") or "regular").strip().lower()
    diff_map = {"普通": "regular", "regular": "regular", "困难": "hard", "hard": "hard", "极难": "extreme", "extreme": "extreme"}
    difficulty = diff_map.get(difficulty_raw, "regular")

    base_target = _clamp_int(payload.get("target"), 50, 0, 100)
    crit = _clamp_int(payload.get("critical_threshold"), 1, 0, 100)
    default_fumble = 100 if base_target >= 50 else 96
    fumble = _clamp_int(payload.get("fumble_threshold"), default_fumble, 1, 100)

    bonus = _clamp_int(payload.get("bonus_dice"), 0, 0, 2)
    penalty = _clamp_int(payload.get("penalty_dice"), 0, 0, 2)
    if bonus and penalty:
        net = bonus - penalty
        bonus, penalty = (net, 0) if net > 0 else (0, -net)

    roll_value = _clamp_int(payload.get("roll"), 0, 0, 100)
    candidates: list[int] = []
    raw_faces = payload.get("faces")
    if isinstance(raw_faces, list) and len(raw_faces) >= 2:
        bounded_faces = raw_faces[:_MAX_FACES]
        tens_main = _clamp_int(bounded_faces[0], -1, 0, 99)
        ones = _clamp_int(bounded_faces[1], -1, 0, 99)
        extra_tens = [_clamp_int(v, -1, 0, 99) for v in bounded_faces[2 : 2 + max(bonus, penalty)]]
        if tens_main >= 0 and ones >= 0 and all(t >= 0 for t in extra_tens):
            tens_list = [tens_main % 10] + [t % 10 for t in extra_tens]
            ones_d = ones % 10
            candidates = [100 if (t == 0 and ones_d == 0) else t * 10 + ones_d for t in tens_list]
            if bonus > 0:
                roll_value = min(candidates)
            elif penalty > 0:
                roll_value = max(candidates)
            else:
                roll_value = candidates[0]

    if roll_value <= 0:
        roll_value = 1

    hard_target = math.floor(base_target / 2)
    extreme_target = math.floor(base_target / 5)
    threshold = base_target if difficulty == "regular" else (hard_target if difficulty == "hard" else extreme_target)

    if roll_value <= crit and crit > 0:
        achieved = "critical"
    elif roll_value >= fumble and roll_value > threshold:
        achieved = "fumble"
    elif extreme_target > 0 and roll_value <= extreme_target:
        achieved = "extreme"
    elif hard_target > 0 and roll_value <= hard_target:
        achieved = "hard"
    elif roll_value <= base_target:
        achieved = "regular"
    else:
        achieved = "failure"

    required_rank = _COC_DIFFICULTY_RANK[difficulty]
    achieved_rank = _COC_LEVEL_RANK[achieved]
    success = achieved_rank >= required_rank
    effective_level = achieved if success else ("fumble" if achieved == "fumble" else "failure")

    diff_label = {"regular": "普通", "hard": "困难", "extreme": "极难"}[difficulty]
    verdict = _COC_LEVEL_LABELS.get(effective_level, "成功" if success else "失败")
    detail = f"{check_name}（{diff_label} {threshold}，基础 {base_target}）"
    if candidates and len(candidates) > 1:
        tag = f"奖励骰×{bonus}" if bonus else f"惩罚骰×{penalty}"
        detail += f" · {tag} 候选 {' / '.join(map(str, candidates))}"

    return {
        "ruleset_id": "coc7",
        "mode": "percentile",
        "check_name": check_name,
        "player_name": str(payload.get("player_name") or "")[:80],
        "roll": roll_value,
        "total": roll_value,
        "candidates": candidates,
        "target": threshold,
        "base_target": base_target,
        "thresholds": {"regular": base_target, "hard": hard_target, "extreme": extreme_target},
        "difficulty": difficulty,
        "difficulty_label": diff_label,
        "success": success,
        "success_level": effective_level,
        "verdict": verdict,
        "summary": f"{detail} → 掷出 {roll_value}：{verdict}",
    }


def _evaluate_dnd5e(payload: Mapping[str, Any]) -> dict[str, Any]:
    check_name = (str(payload.get("check_name") or "检定").strip() or "检定")[:80]
    modifier = _clamp_int(payload.get("modifier"), 0, -30, 50)
    advantage = bool(payload.get("advantage"))
    disadvantage = bool(payload.get("disadvantage"))
    if advantage and disadvantage:
        advantage = False
        disadvantage = False

    dc_raw = payload.get("dc")
    dc: int | None = None
    if dc_raw not in (None, ""):
        dc = _clamp_int(dc_raw, 10, 1, 60)

    rolls: list[int] = []
    raw_faces = payload.get("faces")
    if isinstance(raw_faces, list) and raw_faces:
        for item in raw_faces[:2]:
            try:
                rolls.append(_clamp_int(item, 1, 1, 20))
            except (TypeError, ValueError):
                pass

    if not rolls:
        rolls = [_clamp_int(payload.get("roll"), 10, 1, 20)]

    if advantage and len(rolls) >= 2:
        natural = max(rolls[0], rolls[1])
    elif disadvantage and len(rolls) >= 2:
        natural = min(rolls[0], rolls[1])
    else:
        natural = rolls[0]

    total = natural + modifier
    mod_str = f"+{modifier}" if modifier >= 0 else str(modifier)
    success: bool | None = None
    success_level: str | None = None
    if natural == 20:
        success_level = "critical"
    elif natural == 1:
        success_level = "fumble"

    if dc is not None:
        success = total >= dc
        if success_level is None:
            success_level = "regular" if success else "failure"
        verdict = f"通过 DC {dc}" if success else f"未通过 DC {dc}"
        if natural == 20:
            verdict = f"自然 20 · {verdict}"
        elif natural == 1:
            verdict = f"自然 1 · {verdict}"
    else:
        verdict = "自然 20" if natural == 20 else ("自然 1" if natural == 1 else f"总计 {total}")

    adv_tag = "优势" if advantage else ("劣势" if disadvantage else "")
    roll_part = f"[{' / '.join(map(str, rolls))}] 取 {natural}" if len(rolls) > 1 and adv_tag else f"{natural}"
    summary = f"{check_name}{'（' + adv_tag + '）' if adv_tag else ''}：{roll_part} {mod_str} = {total}"
    if dc is not None:
        summary += f" vs DC {dc}（{verdict}）"

    return {
        "ruleset_id": "dnd5e",
        "mode": "standard",
        "check_name": check_name,
        "player_name": str(payload.get("player_name") or "")[:80],
        "roll": natural,
        "natural": natural,
        "rolls": rolls,
        "modifier": modifier,
        "total": total,
        "target": dc,
        "advantage": advantage,
        "disadvantage": disadvantage,
        "success": success,
        "success_level": success_level,
        "verdict": verdict,
        "summary": summary,
    }


def _parse_core_faces(raw_faces: Any) -> list[int] | None:
    if not isinstance(raw_faces, list) or len(raw_faces) < 2 or len(raw_faces) > _MAX_FACES:
        return None
    faces: list[int] = []
    for item in raw_faces:
        if isinstance(item, bool):
            return None
        try:
            num = float(item)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(num):
            return None
        faces.append(int(num))
    return faces


def _try_core_check(payload: Mapping[str, Any], card: dict[str, Any], ruleset_id: str) -> dict[str, Any] | None:
    """当规则集插件可用且传入完整角色卡与物理 faces 时，优先复用核心 check_service。"""
    if ruleset_id != "coc7":
        return None
    faces = _parse_core_faces(payload.get("faces"))
    if faces is None:
        return None
    try:
        from trpg_server.check_service import CheckServiceError, run_room_check

        member = {
            "username": str(payload.get("player_name") or card.get("name") or "玩家")[:80],
            "character_card": card,
        }
        result = run_room_check(
            member,
            player_name=member["username"],
            name=str(payload.get("check_name") or "")[:80],
            difficulty=str(payload.get("difficulty") or "regular"),
            bonus=_clamp_int(payload.get("bonus_dice"), 0, 0, 2),
            penalty=_clamp_int(payload.get("penalty_dice"), 0, 0, 2),
            critical_threshold=payload.get("critical_threshold"),
            fumble_threshold=payload.get("fumble_threshold"),
            ruleset_id="coc7",
            faces=faces,
        )
        raw_level = str(result.get("raw_success_level") or result.get("success_level") or "")
        if bool(result.get("fumble")) or raw_level == "fumble":
            level = "fumble"
        elif result.get("success"):
            level = str(result.get("success_level") or raw_level or "regular")
        else:
            level = "failure"
        diff = str(result.get("difficulty") or "regular")
        base_target = int(result.get("base_target") or result.get("target") or 0)
        threshold = int(result.get("threshold") or result.get("target") or base_target)
        roll_val = int(result.get("roll") or 0)
        verdict = _COC_LEVEL_LABELS.get(level, "成功" if result.get("success") else "失败")
        candidates = list(result.get("rolls") or result.get("candidates") or [])
        return {
            "ruleset_id": "coc7",
            "mode": "percentile",
            "check_name": str(result.get("name") or payload.get("check_name") or "检定")[:80],
            "player_name": member["username"],
            "roll": roll_val,
            "total": roll_val,
            "candidates": candidates,
            "target": threshold,
            "base_target": base_target,
            "thresholds": {
                "regular": base_target,
                "hard": math.floor(base_target / 2),
                "extreme": math.floor(base_target / 5),
            },
            "difficulty": diff,
            "difficulty_label": {"regular": "普通", "hard": "困难", "extreme": "极难"}.get(diff, "普通"),
            "success": bool(result.get("success")),
            "success_level": level,
            "verdict": verdict,
            "summary": str(result.get("summary") or f"{payload.get('check_name')} → {roll_val}：{verdict}"),
        }
    except CheckServiceError:
        return None
    except Exception:
        logger.debug("dice-maiden core check fallback", exc_info=True)
        return None


def _atomic_write_asset(folder: Path, user_key: str, filename: str, data: bytes) -> None:
    user_dir = Path(safe_join(folder, user_key))
    user_dir.mkdir(parents=True, exist_ok=True)
    target = Path(safe_join(user_dir, filename))
    tmp_path = Path(safe_join(user_dir, f".tmp-{uuid.uuid4().hex}"))
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _clear_user_files(folder, user_key, keep_name=filename)


def _resolve_user_asset(folder: Path, user_key: str, filename: str) -> Path | None:
    if not _SAFE_FILENAME_RE.match(filename):
        return None
    for candidate_root in (folder / user_key, folder):
        try:
            path = Path(safe_join(candidate_root, filename))
        except ValueError:
            continue
        if path.is_file():
            return path
    return None


@bp.route("/check", methods=["POST"])
def evaluate_check():
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("check")
    if limited:
        return limited
    if request.content_length is not None and request.content_length > _MAX_CHECK_BODY_BYTES:
        return error_response("Request body too large", 413, "payload_too_large")
    payload = request.get_json(silent=True)
    if not isinstance(payload, Mapping):
        return error_response("Invalid JSON body", 400, "invalid_payload")
    raw_faces = payload.get("faces")
    if raw_faces is not None:
        if not isinstance(raw_faces, list) or len(raw_faces) > _MAX_FACES:
            return error_response("Invalid faces list", 400, "invalid_faces")

    ruleset_id = str(payload.get("ruleset_id") or "coc7").strip().lower()
    if ruleset_id in {"dnd", "5e", "dnd5e"}:
        ruleset_id = "dnd5e"
    elif ruleset_id in {"coc", "coc7", "coc7e"}:
        ruleset_id = "coc7"

    character_id = str(payload.get("character_id") or "").strip()
    card = _load_owned_character(character_id) if character_id else None
    if card is None and isinstance(payload.get("card"), Mapping):
        if len(payload["card"]) > 64:
            return error_response("Card payload too complex", 400, "invalid_card")
        card = dict(payload["card"])

    if card is not None and payload.get("target") is None:
        core_result = _try_core_check(payload, card, ruleset_id)
        if core_result is not None:
            return success_response(core_result, "Check evaluated")

    if ruleset_id == "dnd5e":
        return success_response(_evaluate_dnd5e(payload), "Check evaluated")
    return success_response(_evaluate_coc7(payload), "Check evaluated")


@bp.route("/background", methods=["POST"])
def upload_background():
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("upload")
    if limited:
        return limited
    if request.content_length is not None and request.content_length > _MAX_BG_BYTES + _MAX_MULTIPART_OVERHEAD:
        return error_response("背景图片不能超过 8 MB", 413, "file_too_large")
    file = request.files.get("file")
    if file is None:
        return error_response("Missing file", 400, "missing_file")
    data = file.read(_MAX_BG_BYTES + 1)
    if not data:
        return error_response("Empty file", 400, "empty_file")
    if len(data) > _MAX_BG_BYTES:
        return error_response("背景图片不能超过 8 MB", 413, "file_too_large")
    ext = _detect_image_ext(data)
    if not ext:
        return error_response("仅支持 PNG / JPG / WEBP / GIF 图片", 400, "unsupported_image")

    user_key = _safe_user_key()
    folder = _storage_root() / "bg"
    filename = f"{user_key}-{int(time.time())}-{uuid.uuid4().hex[:8]}{ext}"
    _atomic_write_asset(folder, user_key, filename, data)
    return success_response(
        {"filename": filename, "url": f"/api/plugins/dice-maiden/background/{filename}"},
        "Background uploaded",
    )


@bp.route("/background", methods=["DELETE"])
def delete_background():
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("access")
    if limited:
        return limited
    _clear_user_files(_storage_root() / "bg", _safe_user_key())
    return success_response({"removed": True}, "Background removed")


@bp.route("/background/<filename>", methods=["GET"])
def serve_background(filename: str):
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("access")
    if limited:
        return limited
    if not _SAFE_FILENAME_RE.match(filename):
        return error_response("Not found", 404, "not_found")
    user_key = _safe_user_key()
    if not _user_file_re(user_key).match(filename):
        return error_response("Forbidden", 403, "forbidden")
    path = _resolve_user_asset(_storage_root() / "bg", user_key, filename)
    if path is None:
        return error_response("Not found", 404, "not_found")
    mime = _IMAGE_MIME_BY_EXT.get(path.suffix.lower(), "application/octet-stream")
    resp = send_file(path, mimetype=mime, conditional=True, max_age=3600)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@bp.route("/sfx", methods=["POST"])
def upload_sfx():
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("upload")
    if limited:
        return limited
    if request.content_length is not None and request.content_length > _MAX_SFX_BYTES + _MAX_MULTIPART_OVERHEAD:
        return error_response("音效文件不能超过 4 MB", 413, "file_too_large")
    file = request.files.get("file")
    if file is None:
        return error_response("Missing file", 400, "missing_file")
    data = file.read(_MAX_SFX_BYTES + 1)
    if not data:
        return error_response("Empty file", 400, "empty_file")
    if len(data) > _MAX_SFX_BYTES:
        return error_response("音效文件不能超过 4 MB", 413, "file_too_large")
    ext = _detect_audio_ext(data)
    if not ext:
        return error_response("仅支持 WAV / MP3 / OGG / M4A 音频", 400, "unsupported_audio")

    user_key = _safe_user_key()
    folder = _storage_root() / "sfx"
    filename = f"{user_key}-{int(time.time())}-{uuid.uuid4().hex[:8]}{ext}"
    _atomic_write_asset(folder, user_key, filename, data)
    return success_response(
        {"filename": filename, "url": f"/api/plugins/dice-maiden/sfx/{filename}"},
        "SFX uploaded",
    )


@bp.route("/sfx", methods=["DELETE"])
def delete_sfx():
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("access")
    if limited:
        return limited
    _clear_user_files(_storage_root() / "sfx", _safe_user_key())
    return success_response({"removed": True}, "SFX removed")


@bp.route("/sfx/<filename>", methods=["GET"])
def serve_sfx(filename: str):
    denied = _require_login()
    if denied:
        return denied
    limited = _rate_limit_error("access")
    if limited:
        return limited
    if not _SAFE_FILENAME_RE.match(filename):
        return error_response("Not found", 404, "not_found")
    user_key = _safe_user_key()
    if not _user_file_re(user_key).match(filename):
        return error_response("Forbidden", 403, "forbidden")
    path = _resolve_user_asset(_storage_root() / "sfx", user_key, filename)
    if path is None:
        return error_response("Not found", 404, "not_found")
    mime = _AUDIO_MIME_BY_EXT.get(path.suffix.lower(), "application/octet-stream")
    resp = send_file(path, mimetype=mime, conditional=True, max_age=3600)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


def register(ctx=None):
    """兼容插件内核激活协议（蓝图由 manifest capabilities.http_blueprints 挂载）。"""
    return None
