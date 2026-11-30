"""压缩包素材包：解开 zip/7z，认出主剧本，其余文件交给补充材料流水线。

用户拿到手的原始模组包通常是 ``.7z`` / ``.zip``：主剧本 PDF 之外还有一叠图片附件和
预设人物卡 Excel。站内「导入剧本文档」只认单份文档，因此这里补一条「导入素材包」的
入口：解压 → 挑主文档 → 其余文件按扩展名归类 → 复用既有的导入流水线。

三条硬约定：

- **安全优先**：绝对路径、``..``、符号链接、超出数量/体积/层数上限的包一律拒绝，
  并且给出人能读懂的原因（:class:`ArchiveError`），不静默丢文件；
- **不猜**：主文档候选多于一份时**不替用户决定**，把候选交回调用方让用户选
  （:func:`pick_main_document` 只负责排序）；
- **不加硬依赖**：``.7z`` 先试可选依赖 ``py7zr``，没有就找系统的 ``7z``/``7za``，
  都没有就明确说明「请先解压再打成 zip 上传」，而不是抛 ImportError。

本模块只做文件系统操作，不依赖 Flask 请求上下文；归类与落盘由路由复用
:mod:`trpg_server.scenario_supplements` 里既有的 ``stage_supplement_sources``。
"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from trpg_server.security import safe_join

logger = logging.getLogger(__name__)

ARCHIVE_EXTENSIONS = frozenset({".zip", ".7z"})
# 「主剧本」候选，与 scenario_documents.SUPPORTED_SCENARIO_EXTENSIONS 保持一致；
# 体积才是主判据，这里只决定「哪些开头的文件值得当主文档」。
MAIN_DOCUMENT_EXTENSIONS = (".pdf", ".docx", ".doc", ".md", ".markdown", ".txt", ".text")

DEFAULT_MAX_FILES = 200
DEFAULT_MAX_TOTAL_BYTES = 500 * 1024 * 1024
DEFAULT_MAX_DEPTH = 6

# macOS 打包残留（``__MACOSX/._foo.pdf``）不是内容，不该成为主文档候选。
_JUNK_PARTS = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"}
_SEVEN_ZIP_BINARIES = ("7z", "7za", "7zz", "7zr")
_WINDOWS_7Z_PATHS = (
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
)
# 系统 7z 是外部进程：不允许它无限占住后台线程。
_SEVEN_ZIP_TIMEOUT_SECONDS = 600
# 体积上限的提示里带单位（MB），直接给「500 MiB」比给字节数好读。
SEVEN_ZIP_HINT = "请把 7z 解压后重新打成 zip 上传"
SEVEN_ZIP_UNAVAILABLE = (
    f"这台服务器还不能直接解开 .7z：{SEVEN_ZIP_HINT}"
    "（或让管理员安装可选依赖 py7zr，或安装 7-Zip 命令行）"
)

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ArchiveError(ValueError):
    """压缩包不合规：路径不安全、超出上限、格式不支持或缺解压能力。"""


def is_archive(filename: str) -> bool:
    """文件名是否是本站支持的压缩包（``.zip`` / ``.7z``）。"""
    return Path(str(filename or "")).suffix.casefold() in ARCHIVE_EXTENSIONS


def is_junk_path(path: str) -> bool:
    """是否是打包工具/操作系统留下的垃圾条目（``__MACOSX``、``._foo``、``.DS_Store``）。"""
    for part in str(path or "").replace("\\", "/").split("/"):
        if not part:
            continue
        if part in _JUNK_PARTS or part.startswith("._"):
            return True
    return False


def _format_bytes(value: int) -> str:
    return f"{max(0, int(value)) // 1024 // 1024} MiB"


def _too_many_files(max_files: int) -> str:
    return f"压缩包里文件太多（超过 {max_files} 个），请先精简后再上传"


def _too_big(max_total_bytes: int) -> str:
    return f"压缩包解压后超过 {_format_bytes(max_total_bytes)} 上限，请先精简后再上传"


def _relative_parts(name: str, *, max_depth: int) -> tuple[str, ...]:
    """把包内条目名收敛成安全的相对路径分段；不安全就抛 :class:`ArchiveError`。

    这一层是唯一的口径来源：zip 与 7z 两条路径都先过它，之后才允许拼路径写盘。
    """
    raw = str(name or "").replace("\\", "/").strip()
    if not raw:
        raise ArchiveError("压缩包里有空文件名，无法安全解压")
    if "\x00" in raw:
        raise ArchiveError(f"压缩包里含有非法文件名：{name}")
    if raw.startswith("/") or raw.startswith("//") or _DRIVE_RE.match(raw):
        raise ArchiveError(f"压缩包里含有绝对路径，已拒绝解压：{name}")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts:
        raise ArchiveError(f"压缩包里含有空路径条目：{name}")
    if any(part == ".." for part in parts):
        raise ArchiveError(f"压缩包里含有向上跳转的路径，已拒绝解压：{name}")
    if len(parts) > max_depth:
        raise ArchiveError(f"压缩包目录层级超过 {max_depth} 层，请先整理后再上传：{name}")
    return tuple(parts)


# ---------------------------------------------------------------------------
# 7z 后端探测（可 monkeypatch：测试据此模拟「有 py7zr / 有 7z / 都没有」）
# ---------------------------------------------------------------------------


def _load_py7zr() -> Any:
    """可选依赖 ``py7zr``；没装或装坏了都返回 ``None``（降级到系统 7z）。"""
    try:
        import py7zr  # type: ignore
    except Exception:  # noqa: BLE001 - 缺依赖/二进制损坏/平台不支持都按「没有」处理
        return None
    return py7zr


def find_seven_zip_executable() -> str:
    """系统 7z 可执行文件路径；找不到返回空串。"""
    for name in _SEVEN_ZIP_BINARIES:
        try:
            found = shutil.which(name)
        except (OSError, ValueError):  # pragma: no cover - which 极少抛异常
            found = None
        if found:
            return found
    for candidate in _WINDOWS_7Z_PATHS:
        if Path(candidate).is_file():
            return candidate
    return ""


def seven_zip_backend() -> str:
    """当前可用的 7z 后端：``"py7zr"`` / ``"binary"`` / ``""``（一个都没有）。"""
    if _load_py7zr() is not None:
        return "py7zr"
    if find_seven_zip_executable():
        return "binary"
    return ""


def archive_capabilities() -> dict[str, bool]:
    """给前端/接口用的能力自述：哪种格式现在能解开。"""
    return {"zip": True, "7z": bool(seven_zip_backend())}


# ---------------------------------------------------------------------------
# 解压
# ---------------------------------------------------------------------------


def _zip_is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (int(info.external_attr or 0) >> 16) & 0xFFFF
    return (mode & 0o170000) == 0o120000


def _extract_zip(
    raw: bytes,
    target: Path,
    *,
    max_files: int,
    max_total_bytes: int,
    max_depth: int,
) -> list[str]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError("压缩包已损坏或不是合法的 zip 文件") from exc
    created: list[Path] = []
    with archive:
        planned: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
        declared = 0
        for info in archive.infolist():
            name = info.filename
            if info.is_dir() or str(name).endswith("/"):
                # 目录条目只校验路径，不落盘（写文件时按需建目录）。
                _relative_parts(name, max_depth=max_depth)
                continue
            if _zip_is_symlink(info):
                raise ArchiveError(f"压缩包里含有符号链接，出于安全考虑拒绝解压：{name}")
            parts = _relative_parts(name, max_depth=max_depth)
            # 垃圾条目（macOS 的 ``__MACOSX/`` 等）不解、不计：它们只会污染候选列表。
            if is_junk_path("/".join(parts)):
                continue
            planned.append((info, parts))
            if len(planned) > max_files:
                raise ArchiveError(_too_many_files(max_files))
            declared += max(0, int(info.file_size or 0))
            if declared > max_total_bytes:
                raise ArchiveError(_too_big(max_total_bytes))
        written: list[str] = []
        actual = 0
        try:
            for info, parts in planned:
                path = safe_join(target, *parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                created.append(path)
                with archive.open(info) as source, path.open("wb") as sink:
                    while True:
                        block = source.read(1024 * 1024)
                        if not block:
                            break
                        # 头里声明的体积可以撒谎；实际写盘量才是最终判据。
                        actual += len(block)
                        if actual > max_total_bytes:
                            raise ArchiveError(_too_big(max_total_bytes))
                        sink.write(block)
                written.append("/".join(parts))
        except BaseException:
            for path in created:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
    return sorted(written)


def _seven_zip_is_symlink(info: Any) -> bool:
    """py7zr 的 ``FileInfo`` 在较新版本才有 ``is_symlink``；缺字段时按普通文件处理。"""
    for attribute in ("is_symlink", "is_symbolic_link"):
        if bool(getattr(info, attribute, False)):
            return True
    return False


def _extract_7z_py7zr(
    raw: bytes,
    staging: Path,
    *,
    max_files: int,
    max_total_bytes: int,
    max_depth: int,
) -> None:
    py7zr = _load_py7zr()
    if py7zr is None:  # pragma: no cover - 探测与使用之间有竞态时兜底
        raise ArchiveError(SEVEN_ZIP_UNAVAILABLE)
    try:
        archive = py7zr.SevenZipFile(io.BytesIO(raw))
    except Exception as exc:  # noqa: BLE001 - 第三方库的异常类型不稳定
        raise ArchiveError("压缩包已损坏或不是合法的 7z 文件") from exc
    with archive:
        # 先按包头信息预检：等到整包解压完才发现超限，磁盘已经被写满了。
        count = 0
        declared = 0
        for info in list(archive.list() or []):
            name = str(getattr(info, "filename", "") or "")
            if not name:
                continue
            if bool(getattr(info, "is_directory", False)) or name.endswith("/"):
                _relative_parts(name, max_depth=max_depth)
                continue
            if _seven_zip_is_symlink(info):
                raise ArchiveError(f"压缩包里含有符号链接，出于安全考虑拒绝解压：{name}")
            _relative_parts(name, max_depth=max_depth)
            count += 1
            if count > max_files:
                raise ArchiveError(_too_many_files(max_files))
            declared += max(0, int(getattr(info, "uncompressed", 0) or 0))
            if declared > max_total_bytes:
                raise ArchiveError(_too_big(max_total_bytes))
        try:
            archive.extractall(path=str(staging))
        except Exception as exc:  # noqa: BLE001 - 同上
            raise ArchiveError(f"7z 解压失败：{exc}") from exc


def _extract_7z_binary(raw: bytes, staging: Path, *, work_dir: Path) -> Path:
    """用系统 7z 把包装解开到 ``staging/out``；返回该目录供统一校验后落盘。"""
    executable = find_seven_zip_executable()
    if not executable:  # pragma: no cover - 探测与使用之间有竞态时兜底
        raise ArchiveError(SEVEN_ZIP_UNAVAILABLE)
    output = staging / "out"
    output.mkdir(parents=True, exist_ok=True)
    # 7z 只能吃文件：临时包放在 work_dir（任务目录）而不是 staging，免得被自己的
    # 遍历当成包内文件。
    handle, archive_name = tempfile.mkstemp(prefix="veil-7z-", suffix=".7z", dir=str(work_dir))
    os.close(handle)
    archive_path = Path(archive_name)
    try:
        archive_path.write_bytes(raw)
        completed = subprocess.run(  # noqa: S603 - 参数是列表，不经 shell
            [executable, "x", "-y", f"-o{output}", str(archive_path)],
            capture_output=True,
            timeout=_SEVEN_ZIP_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ArchiveError(f"7z 解压超时（超过 {_SEVEN_ZIP_TIMEOUT_SECONDS} 秒）") from exc
    except OSError as exc:
        raise ArchiveError(f"无法运行 7z 解压程序：{exc}") from exc
    finally:
        try:
            archive_path.unlink()
        except OSError:
            pass
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or b"").decode("utf-8", errors="replace").strip()
        raise ArchiveError(f"7z 解压失败（退出码 {completed.returncode}）：{detail[-300:] or '没有更多信息'}")
    return output


def _move_staged(
    staging: Path,
    target: Path,
    *,
    max_files: int,
    max_total_bytes: int,
    max_depth: int,
) -> list[str]:
    """把临时目录里的解压结果**逐条校验后**挪进目标目录，返回相对路径列表。

    ``.7z`` 的两条后端都先解到临时目录再走这里：安全校验（符号链接、绝对路径、
    ``..``、数量与体积上限）只需实现一次，也不怕外部程序把文件写到别处。
    """
    planned: list[tuple[tuple[str, ...], Path]] = []
    total = 0
    for root, directories, names in os.walk(staging, followlinks=False):
        root_path = Path(root)
        for name in sorted(directories):
            if (root_path / name).is_symlink():
                raise ArchiveError(f"压缩包里含有符号链接，出于安全考虑拒绝解压：{name}")
        for name in sorted(names):
            path = root_path / name
            if path.is_symlink():
                raise ArchiveError(f"压缩包里含有符号链接，出于安全考虑拒绝解压：{name}")
            if not path.is_file():  # 设备文件、管道等一律不认
                continue
            parts = _relative_parts(path.relative_to(staging).as_posix(), max_depth=max_depth)
            if is_junk_path("/".join(parts)):
                continue
            planned.append((parts, path))
            if len(planned) > max_files:
                raise ArchiveError(_too_many_files(max_files))
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            total += max(0, size)
            if total > max_total_bytes:
                raise ArchiveError(_too_big(max_total_bytes))
    written: list[str] = []
    for parts, path in planned:
        destination = safe_join(target, *parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(destination))
        written.append("/".join(parts))
    return sorted(written)


def _extract_7z(
    raw: bytes,
    target: Path,
    *,
    max_files: int,
    max_total_bytes: int,
    max_depth: int,
) -> list[str]:
    backend = seven_zip_backend()
    if not backend:
        raise ArchiveError(SEVEN_ZIP_UNAVAILABLE)
    staging = Path(tempfile.mkdtemp(prefix="veil-7z-", dir=str(target.parent)))
    try:
        if backend == "py7zr":
            _extract_7z_py7zr(
                raw,
                staging,
                max_files=max_files,
                max_total_bytes=max_total_bytes,
                max_depth=max_depth,
            )
            source = staging
        else:
            source = _extract_7z_binary(raw, staging, work_dir=target.parent)
        return _move_staged(
            source,
            target,
            max_files=max_files,
            max_total_bytes=max_total_bytes,
            max_depth=max_depth,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def extract_archive(
    raw: bytes,
    filename: str,
    target_dir: Path | str,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_depth: int = DEFAULT_MAX_DEPTH,
) -> list[str]:
    """把压缩包安全解开到 ``target_dir``，返回包内文件的相对路径（``/`` 分隔）。

    抛 :class:`ArchiveError` 的情况：格式不支持、包损坏、条目路径不安全（绝对路径 /
    ``..`` / 符号链接）、文件数或解压体积超限、``.7z`` 但服务器没有任何解压能力。
    解压中途失败时，已经落盘的文件会被清掉，不留半成品。
    """
    if not raw:
        raise ArchiveError("压缩包是空文件")
    suffix = Path(str(filename or "")).suffix.casefold()
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    if suffix == ".zip":
        return _extract_zip(
            raw,
            target,
            max_files=max_files,
            max_total_bytes=max_total_bytes,
            max_depth=max_depth,
        )
    if suffix == ".7z":
        return _extract_7z(
            raw,
            target,
            max_files=max_files,
            max_total_bytes=max_total_bytes,
            max_depth=max_depth,
        )
    raise ArchiveError(f"不支持的压缩包格式：{suffix or '无扩展名'}（仅支持 .zip 与 .7z）")


def list_extracted(target_dir: Path | str) -> list[str]:
    """列出已解压目录里的文件（相对路径，``/`` 分隔）；目录不存在时返回空列表。

    用于「同一个导入任务第二次提交」时复用上一次的解压结果——用户选了主文档再回来时，
    不必重新上传一遍几百 MB 的压缩包。
    """
    root = Path(target_dir)
    if not root.is_dir():
        return []
    paths: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if is_junk_path(relative):
            continue
        paths.append(relative)
    return sorted(paths)


def pick_main_document(
    paths: Iterable[str],
    *,
    sizes: Mapping[str, int] | None = None,
) -> list[str]:
    """从包内路径里挑出「主剧本」候选，按体积降序（同体积按路径，保证顺序稳定）。

    **多候选时不替用户猜**：主剧本可能是一份 PDF，也可能另有「附录.pdf」，只有用户
    知道哪份是要导入的正文。调用方拿到多于一个候选时应让用户选。

    Args:
        paths: :func:`extract_archive` 的返回值（或任意相对路径集合）。
        sizes: 相对路径 → 字节数；不给时按 ``Path(path)`` 现场 stat（该路径是相对
            当前进程 cwd 的，只有 ``paths`` 恰好是绝对/可用相对路径时才有意义）。
    """
    table = {str(key): int(value or 0) for key, value in (sizes or {}).items()}
    candidates: list[tuple[int, str, int]] = []
    for path in paths or ():
        rel = str(path or "").replace("\\", "/").strip()
        if not rel or rel.endswith("/") or is_junk_path(rel):
            continue
        suffix = Path(rel).suffix.casefold()
        if suffix not in MAIN_DOCUMENT_EXTENSIONS:
            continue
        size = table.get(rel)
        if size is None:
            try:
                size = Path(rel).stat().st_size
            except OSError:
                size = 0
        # 第三列是扩展名优先级：体积相同时 PDF 排在 docx/md 前面。
        rank = MAIN_DOCUMENT_EXTENSIONS.index(suffix)
        candidates.append((int(size), rel, rank))
    candidates.sort(key=lambda item: (-item[0], item[2], item[1]))
    return [rel for _size, rel, _rank in candidates]


def main_document_payload(
    paths: Iterable[str],
    sizes: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """候选主文档的可读清单（给前端弹选择列表用）：``path`` / ``name`` / ``size``。"""
    table = {str(key): int(value or 0) for key, value in (sizes or {}).items()}
    payload: list[dict[str, Any]] = []
    for rel in pick_main_document(paths, sizes=table):
        size = table.get(rel)
        if size is None:
            try:
                size = Path(rel).stat().st_size
            except OSError:
                size = 0
        payload.append({"path": rel, "name": Path(rel).name, "size": int(size)})
    return payload


__all__ = [
    "ARCHIVE_EXTENSIONS",
    "ArchiveError",
    "DEFAULT_MAX_DEPTH",
    "DEFAULT_MAX_FILES",
    "DEFAULT_MAX_TOTAL_BYTES",
    "MAIN_DOCUMENT_EXTENSIONS",
    "SEVEN_ZIP_HINT",
    "SEVEN_ZIP_UNAVAILABLE",
    "archive_capabilities",
    "extract_archive",
    "find_seven_zip_executable",
    "is_archive",
    "is_junk_path",
    "list_extracted",
    "main_document_payload",
    "pick_main_document",
    "seven_zip_backend",
]
