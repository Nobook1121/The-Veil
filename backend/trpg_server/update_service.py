"""应用更新检查与下载服务。

负责「检查版本 + 下载发布包 + 暂存并应用更新」：替换动作不在请求线程里做，
而是解压校验后写 pending，交给进程退出后的助手（scripts/apply_update.py）
执行；助手失败时下次启动的早鸟钩子会重试。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from flask import Flask

from trpg_server.config import load_settings
from trpg_server.json_store import write_json_atomic
from trpg_server.settings import RUNTIME_DIR
from trpg_server.version import APP_VERSION

logger = logging.getLogger(__name__)

DISABLE_ENV = "AI_TRPG_DISABLE_UPDATE_CHECK"
CHECK_THROTTLE_SECONDS = 60
DOWNLOAD_CHUNK_SIZE = 1 << 15
DOWNLOAD_PROGRESS_STEP = 256 * 1024

_lock = threading.Lock()
_download_lock = threading.Lock()
_last_check_at = 0.0
_last_stars: int | None = None
_download_progress = 0
_started_apps: set[int] = set()


def normalize_repo(value: Any) -> str:
    """接受完整 GitHub URL 或 owner/name，统一成 owner/name。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"^https?://", "", text)
    text = re.sub(r"^www\.", "", text)
    text = re.sub(r"^github\.com/", "", text)
    text = text.split("?", 1)[0].split("#", 1)[0]
    parts = [segment for segment in text.strip("/").split("/") if segment]
    if len(parts) < 2:
        return ""
    owner = re.sub(r"\.git$", "", parts[0])
    name = re.sub(r"\.git$", "", parts[1])
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        return ""
    return f"{owner}/{name}"


# ``-hotfixN`` / ``-hotfix.N``（大小写不敏感）；不带编号的 ``-hotfix`` 也认，按 hotfix1 处理。
_HOTFIX_RE = re.compile(r"hotfix[.\-_]?(\d*)")


def _parse_version(value: str) -> tuple[tuple[int, ...], int, int]:
    """把 v1.2.3-hotfix1 解析成 (数字段, 稳定标记, hotfix 序号)。

    同一数字段（例如 1.2.3）内部的先后顺序是::

        预发布 -beta.1/-rc.2/其他后缀  <  正式版  <  -hotfix1  <  -hotfix2  <  ...

    所以 ``-`` 后面**不能一律当预发布**：

    * 预发布（``-beta.1``、``-rc.2`` 以及不认识的 ``-xxx``）：稳定标记 0，序号 0。
      这是 semver 的常规语义，比同号正式版**旧**，stable 通道会跳过。
    * 正式版（没有后缀）：稳定标记 1，序号 0。
    * 补丁（``-hotfix1`` / ``-hotfix.1``，大小写不敏感）：稳定标记 1，序号 N。
      补丁与正式版同属「稳定」，只在序号上比较，于是 ``1.2.3-hotfix1`` 比 ``1.2.3`` 新、
      ``1.2.3-hotfix2`` 比 ``1.2.3-hotfix1`` 新 —— 已经装了 1.2.3 的用户才会收到补丁提示。
      没写编号的 ``-hotfix`` 按 hotfix1 处理（发版请务必带编号，见 version.py 的发版规则）。

    也就是说：``-beta`` 与 ``-hotfix`` 的唯一区别是后缀类型决定稳定标记的取值
    （``-beta`` → 0 更旧，``-hotfix`` → 1 且带序号 更新）；数字段永远优先，
    所以 ``1.2.4-beta.1`` 仍然比 ``1.2.3-hotfix5`` 新。
    """
    text = str(value or "").strip().lower()
    if text.startswith("v"):
        text = text[1:]
    core = text.split("+", 1)[0]
    stable = 1
    hotfix = 0
    if "-" in core:
        core, suffix = core.split("-", 1)
        match = _HOTFIX_RE.fullmatch(suffix.strip())
        if match:
            hotfix = int(match.group(1) or 1)
        else:
            stable = 0
    numbers: list[int] = []
    for part in core.split("."):
        match = re.match(r"\d+", part)
        numbers.append(int(match.group(0)) if match else 0)
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers), stable, hotfix


def compare_versions(latest: str, current: str) -> int:
    """latest 比 current 新返回 1，相同返回 0，更旧返回 -1。

    顺序：先比数字段，再比稳定标记（预发布 0 < 正式/补丁 1），最后比 hotfix 序号。
    """
    latest_key = _parse_version(latest)
    current_key = _parse_version(current)
    if latest_key == current_key:
        return 0
    return 1 if latest_key > current_key else -1


def _update_dir(app: Flask | None) -> Path:
    override = app.config.get("UPDATE_DIR") if app is not None else None
    return Path(override) if override else RUNTIME_DIR / "update"


def _state_path(app: Flask | None) -> Path:
    return _update_dir(app) / "state.json"


def _downloads_dir(app: Flask | None) -> Path:
    return _update_dir(app) / "downloads"


_LEGACY_STATES = {"idle": "unknown", "update_available": "available", "downloaded": "ready"}


def _default_state() -> dict[str, Any]:
    return {
        "state": "unknown",
        "current": APP_VERSION,
        "latest": "",
        "tag": "",
        "notes": "",
        "release_url": "",
        "published_at": "",
        "checked_at": "",
        "message": "",
        "download": {},
    }


def _read_state(app: Flask | None) -> dict[str, Any]:
    path = _state_path(app)
    if not path.exists():
        return _default_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("update state file is unreadable: %s", path)
        return _default_state()
    if not isinstance(data, dict):
        return _default_state()
    merged = _default_state()
    merged.update(data)
    # 兼容 1.0.2 之前写入的旧状态名。
    merged["state"] = _LEGACY_STATES.get(merged.get("state"), merged.get("state") or "unknown")
    return merged


def _write_state(app: Flask | None, payload: dict[str, Any]) -> None:
    try:
        write_json_atomic(_state_path(app), payload)
    except OSError:
        logger.warning("failed to persist update state", exc_info=True)


def _update_config(app: Flask) -> dict[str, Any]:
    settings = load_settings(app.config.get("CONFIG_DIR"))
    section = settings.section("update")
    repo = normalize_repo(section.get("repo"))
    channel = str(section.get("channel") or "stable").strip().lower()
    if channel not in ("stable", "prerelease"):
        channel = "stable"
    try:
        timeout = float(section.get("request_timeout_seconds") or 8)
    except (TypeError, ValueError):
        timeout = 8.0
    return {
        "repo": repo,
        "channel": channel,
        "timeout": max(3.0, min(timeout, 15.0)),
        "check_on_startup": bool(section.get("check_update_on_startup", True)),
        "auto_download": bool(section.get("auto_update", False)),
    }


def is_disabled(app: Flask | None, repo: str) -> bool:
    if os.environ.get(DISABLE_ENV) == "1":
        return True
    if app is not None and app.config.get("TESTING"):
        return True
    return not repo


def get_cached_stars() -> int | None:
    return _last_stars


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _public_state(state: dict[str, Any], enabled: bool) -> dict[str, Any]:
    download = state.get("download") if isinstance(state.get("download"), dict) else {}
    progress = _download_progress if state.get("state") == "downloading" else int(download.get("progress") or 0)
    return {
        "state": state.get("state") or "unknown",
        "current": state.get("current") or APP_VERSION,
        "latest": state.get("latest") or "",
        "notes": state.get("notes") or "",
        "release_url": state.get("release_url") or "",
        "published_at": state.get("published_at") or "",
        "checked_at": state.get("checked_at") or "",
        "message": state.get("message") or "",
        "progress": max(0, min(int(progress), 100)),
        "enabled": enabled,
    }


def get_state(app: Flask | None = None) -> dict[str, Any]:
    # 走 _resolve_current：装上新包（含 hotfix）后 APP_VERSION 变了，
    # 这里必须用当前程序的版本，不能沿用 state.json 里缓存下来的旧 current。
    state = _resolve_current(app)
    try:
        repo = _update_config(app).get("repo") if app is not None else ""
    except Exception:
        repo = ""
    return _public_state(state, not is_disabled(app, repo or ""))


def _github_headers() -> dict[str, str]:
    return {
        "User-Agent": f"The-Veil/{APP_VERSION}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _fetch_stars(repo: str, timeout: float) -> None:
    global _last_stars
    try:
        response = requests.get(
            f"https://api.github.com/repos/{repo}",
            headers=_github_headers(),
            timeout=timeout,
        )
        if response.ok:
            payload = response.json()
            value = payload.get("stargazers_count")
            if isinstance(value, int):
                _last_stars = value
    except (requests.RequestException, ValueError):
        logger.debug("failed to fetch repository stars", exc_info=True)


def _is_hotfix_tag(value: Any) -> bool:
    """tag 里带 hotfix 的发布按正式版对待（补丁不是预发布）。"""
    return "hotfix" in str(value or "").lower()


def _select_release(releases: list[dict[str, Any]], channel: str) -> dict[str, Any] | None:
    for release in releases:
        if not isinstance(release, dict):
            continue
        if release.get("draft"):
            continue
        # GitHub 的 prerelease 是发布者手工勾的标记：hotfix 发布本不该勾，
        # 但万一勾了，stable 通道仍应能拿到它（判断依据是 tag 里带 hotfix）。
        # beta/rc 等真正的预发布照旧跳过。
        if channel == "stable" and release.get("prerelease"):
            tag = release.get("tag_name") or release.get("name")
            if not _is_hotfix_tag(tag):
                continue
        return release
    return None


def _release_asset(release: dict[str, Any], tag: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    assets = [asset for asset in release.get("assets") or [] if isinstance(asset, dict)]
    bundle = next((asset for asset in assets if asset.get("name") == f"the-veil-{tag}.zip"), None)
    if bundle is None:
        bundle = next((asset for asset in assets if str(asset.get("name", "")).endswith(".zip")), None)
    checksum = next((asset for asset in assets if str(asset.get("name", "")).endswith(".zip.sha256")), None)
    return bundle, checksum


def _resolve_current(app: Flask | None) -> dict[str, Any]:
    state = _read_state(app)
    payload = _default_state()
    payload.update(state)
    payload["current"] = APP_VERSION
    return payload


def _disabled_state(app: Flask | None, repo: str, message: str) -> dict[str, Any]:
    state = _resolve_current(app)
    state.update({
        "state": "disabled",
        "enabled": False,
        "message": message,
        "checked_at": _now_iso(),
    })
    _write_state(app, state)
    return _public_state(state, False)


def check_for_update(force: bool = False, app: Flask | None = None) -> dict[str, Any]:
    """检查 GitHub 最新发布；失败时写 error 状态而不抛异常。"""
    global _last_check_at

    if app is None:
        return get_state(None)
    config = _update_config(app)
    repo = config["repo"]
    if is_disabled(app, repo):
        message = "未配置更新仓库" if not repo else "更新检查已停用"
        return _disabled_state(app, repo, message)

    with _lock:
        now = time.monotonic()
        if not force and now - _last_check_at < CHECK_THROTTLE_SECONDS:
            state = _resolve_current(app)
            state["enabled"] = True
            return _public_state(state, True)
        _last_check_at = now

        state = _resolve_current(app)
        timeout = config["timeout"]
        try:
            response = requests.get(
                f"https://api.github.com/repos/{repo}/releases?per_page=10",
                headers=_github_headers(),
                timeout=timeout,
            )
            if response.status_code == 404:
                raise ValueError("仓库不存在或不可访问")
            if not response.ok:
                raise ValueError(f"GitHub 返回 {response.status_code}")
            releases = response.json()
            if not isinstance(releases, list):
                raise ValueError("发布信息格式异常")
            release = _select_release(releases, config["channel"])
            if release is None:
                raise ValueError("没有可用的发布版本")

            tag = str(release.get("tag_name") or release.get("name") or "").strip()
            latest = tag[1:] if tag.lower().startswith("v") else tag
            bundle, checksum = _release_asset(release, tag)
            state.update({
                "state": "up_to_date",
                "latest": latest,
                "tag": tag,
                "notes": str(release.get("body") or "")[:20000],
                "release_url": str(release.get("html_url") or ""),
                "published_at": str(release.get("published_at") or ""),
                "checked_at": _now_iso(),
                "message": "",
                "download": {},
            })
            if compare_versions(latest, APP_VERSION) > 0:
                state["state"] = "available"
                state["message"] = f"发现新版本 {latest}"
                state["download"] = {
                    "file": str((bundle or {}).get("name") or ""),
                    "size": int((bundle or {}).get("size") or 0),
                    "url": str((bundle or {}).get("browser_download_url") or ""),
                    "sha256_url": str((checksum or {}).get("browser_download_url") or ""),
                    "progress": 0,
                }
            _write_state(app, state)
            _fetch_stars(repo, timeout)
            return _public_state(state, True)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("update check failed: %s", exc)
            state.update({
                "state": "error",
                "checked_at": _now_iso(),
                "message": "无法连接 GitHub，请检查网络或代理" if isinstance(exc, requests.RequestException) else str(exc),
            })
            _write_state(app, state)
            return _public_state(state, True)


def _expected_sha256(url: str, timeout: float) -> str:
    if not url:
        return ""
    response = requests.get(url, timeout=timeout)
    if not response.ok:
        return ""
    match = re.search(r"\b([a-fA-F0-9]{64})\b", response.text)
    return match.group(1).lower() if match else ""


def download_update(app: Flask | None = None) -> dict[str, Any]:
    """阻塞式下载发布包；成功/失败都写回 state.json。"""
    global _download_progress

    if app is None:
        return get_state(None)
    config = _update_config(app)
    state = _resolve_current(app)
    download = state.get("download") if isinstance(state.get("download"), dict) else {}
    url = str(download.get("url") or "")
    if state.get("state") != "available" or not url:
        return _public_state(state, not is_disabled(app, config["repo"]))
    if not _download_lock.acquire(blocking=False):
        return _public_state(state, True)

    _download_progress = 0
    raw_file = str(download.get("file") or f"the-veil-{state.get('tag') or 'latest'}.zip")
    downloads_root = _downloads_dir(app).resolve()
    if not re.fullmatch(r"[0-9A-Za-z._-]+", raw_file) or ".." in raw_file:
        state["state"] = "error"
        state["message"] = "更新包文件名非法，已中止下载"
        _write_state(app, state)
        _download_lock.release()
        return _public_state(state, True)
    target = (downloads_root / raw_file).resolve()
    if not target.is_relative_to(downloads_root) or target == downloads_root:
        state["state"] = "error"
        state["message"] = "更新包路径非法，已中止下载"
        _write_state(app, state)
        _download_lock.release()
        return _public_state(state, True)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        state["state"] = "downloading"
        state["message"] = "正在下载更新包"
        _write_state(app, state)

        expected = _expected_sha256(str(download.get("sha256_url") or ""), config["timeout"])
        if not expected:
            state["state"] = "error"
            state["message"] = "缺少有效的 SHA-256 校验文件，已中止下载"
            _download_progress = 0
            return _public_state(state, True)
        digest = hashlib.sha256()
        with requests.get(url, stream=True, timeout=(10, 60)) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length") or download.get("size") or 0)
            written = 0
            with target.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                    if total > 0:
                        progress = int(written * 100 / total)
                        if progress != _download_progress:
                            _download_progress = progress
                    if written % DOWNLOAD_PROGRESS_STEP == 0:
                        logger.debug("update download progress=%s%%", _download_progress)
        _download_progress = 100
        if not expected or digest.hexdigest() != expected:
            target.unlink(missing_ok=True)
            state["state"] = "error"
            state["message"] = "更新包校验失败，已删除损坏文件"
        else:
            state["state"] = "ready"
            state["message"] = "更新包已下载，请手动替换程序目录后重启"
            state["download"] = {**download, "progress": 100, "sha256": digest.hexdigest()}
    except (requests.RequestException, OSError, ValueError) as exc:
        logger.warning("update download failed: %s", exc)
        target.unlink(missing_ok=True)
        state["state"] = "error"
        state["message"] = "下载失败，请检查网络后重试"
        _download_progress = 0
    finally:
        _write_state(app, state)
        _download_lock.release()
    return _public_state(state, True)


def apply_update(app: Flask | None = None, *, restart: bool = True) -> dict[str, Any]:
    """把已下载的更新包暂存并安排应用；返回最新公开状态。

    真正的文件替换由独立助手在进程退出后执行（Windows 下运行中的程序可能
    锁定自身文件），因此这里只做：解压 → 校验版本/结构 → 写 pending →
    启动助手 → 短暂延迟后退出主进程，让助手替换并重新拉起 server.py。
    """
    if app is None:
        return get_state(None)

    state = _resolve_current(app)
    download = state.get("download") if isinstance(state.get("download"), dict) else {}
    if state.get("state") != "ready" or not download.get("file"):
        state["message"] = "还没有可用的更新包，请先检查并下载更新"
        _write_state(app, state)
        return _public_state(state, not is_disabled(app, _update_config(app)["repo"]))

    from trpg_server import update_apply  # noqa: PLC0415 - 与应用层解耦

    latest = str(state.get("latest") or "")
    update_dir = _update_dir(app)
    zip_path = _downloads_dir(app) / str(download.get("file"))
    try:
        staged = update_apply.stage_zip(zip_path, update_dir, latest)
        pending = update_apply.write_pending(
            update_dir,
            staged,
            latest or update_apply.read_version(staged / "backend/trpg_server/version.py"),
            notes=str(download.get("sha256") or ""),
        )
    except (OSError, ValueError, KeyError) as exc:
        logger.warning("update apply staging failed: %s", exc)
        state["state"] = "error"
        state["message"] = f"更新包无法应用：{exc}"
        _write_state(app, state)
        return _public_state(state, True)

    state["state"] = "applying"
    state["message"] = "更新已就绪，正在重启并替换程序文件"
    state["apply"] = {"pending": str(pending), "staged_at": _now_iso()}
    _write_state(app, state)

    root = Path(__file__).resolve().parents[2]
    helper = root / "scripts" / "apply_update.py"
    if app.config.get("TESTING"):
        # 测试里只验证「暂存 + pending」，绝不启动会替换真实仓库文件的助手。
        state["message"] = "更新已暂存（测试模式不会替换文件）"
        _write_state(app, state)
        return _public_state(state, True)
    if not helper.exists():
        state["state"] = "ready"
        state["message"] = "更新已暂存，但缺少应用脚本；重启应用后会自动完成更新"
        _write_state(app, state)
        return _public_state(state, True)

    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    log_path = update_dir / "apply.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log_path.open("a", encoding="utf-8") as output:
            subprocess.Popen(
                [
                    sys.executable,
                    str(helper),
                    "--pending",
                    str(pending),
                    "--parent-pid",
                    str(os.getpid()),
                    "--launch",
                ],
                cwd=str(root),
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                close_fds=True,
            )
    except OSError as exc:
        logger.warning("update helper failed to start: %s", exc)
        state["state"] = "ready"
        state["message"] = "更新已暂存，重启应用后会自动完成更新"
        _write_state(app, state)
        return _public_state(state, True)

    if restart and not app.config.get("TESTING"):
        # 留出时间把响应写回浏览器，再结束进程；助手会在进程退出后替换文件。
        threading.Timer(1.5, lambda: os._exit(0)).start()
    return _public_state(state, True)


def apply_pending_on_startup(root: Path | None = None) -> dict[str, Any] | None:
    """服务启动前检查 pending（助手意外失败时的兜底）。"""
    from trpg_server import update_apply  # noqa: PLC0415

    base = Path(root) if root is not None else Path(__file__).resolve().parents[2]
    pending = update_apply.pending_path(base / "data" / "runtime" / "update")
    if not pending.exists():
        return None
    try:
        return update_apply.apply_pending(pending, root=base)
    except Exception as exc:  # noqa: BLE001 - 启动兜底不能挡住服务
        logger.warning("startup update apply failed: %s", exc)
        return None


def start_startup_checker(app: Flask) -> None:
    """启动后延迟 60 秒检查一次；尊重配置与测试开关。"""
    if id(app) in _started_apps:
        return
    if os.environ.get(DISABLE_ENV) == "1" or app.config.get("TESTING"):
        return
    try:
        config = _update_config(app)
    except Exception:
        logger.debug("skip startup update checker: config unavailable", exc_info=True)
        return
    if not config["check_on_startup"] or is_disabled(app, config["repo"]):
        return
    _started_apps.add(id(app))

    def _run() -> None:
        time.sleep(60)
        check_for_update(force=True, app=app)
        if _read_state(app).get("state") == "available" and config["auto_download"]:
            download_update(app)

    threading.Thread(target=_run, name="update-checker", daemon=True).start()
