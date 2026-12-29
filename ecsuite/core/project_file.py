# -*- coding: utf-8 -*-
"""ECSuite 工程文件（.ecsproj）读写、数据文件登记与路径解析（纯 Python，不导入 PyQt5）。"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from .. import __version__

FORMAT = "ecsuite-project"
FORMAT_VERSION = 1
EXT = ".ecsproj"
MAX_DIR_HASH_FILES = 2000
_HASH_CHUNK = 1 << 20  # 1 MiB


class ProjectError(Exception):
    """工程文件格式错误、损坏或版本不兼容。"""


@dataclass
class ResolveResult:
    """解析工程文件里登记的数据文件后的结果。"""
    paths: dict[str, str] = field(default_factory=dict)          # {编号: 实际路径}
    missing: list[dict[str, Any]] = field(default_factory=list)  # 找不到的文件/文件夹
    changed: list[dict[str, Any]] = field(default_factory=list)  # 大小或内容变了的文件/文件夹
    relocated: dict[str, str] = field(default_factory=dict)      # 通过 rel 或重新选文件夹找到的


def sha256_file(path: str | os.PathLike) -> str:
    """计算单个文件的 SHA-256（十六进制小写）。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _rel_path(target: str, base_dir: str) -> Optional[str]:
    """计算 target 相对 base_dir 的路径（用 / 分隔）；跨盘符时返回 None。"""
    try:
        rel = os.path.relpath(target, base_dir)
    except ValueError:
        return None
    return rel.replace("\\", "/")


def _scan_dir_entries(folder: str) -> tuple[dict[str, Any], bool]:
    """扫描文件夹顶层里的文件，返回 (entries, hashed)。

    文件数 ≤ MAX_DIR_HASH_FILES 时记录 {文件名: [size, sha256]}，hashed=True；
    超过时只记录 {文件名: size}，hashed=False。
    """
    items: list[tuple[str, int, str]] = []
    with os.scandir(folder) as it:
        for entry in it:
            try:
                if entry.is_file():
                    st = entry.stat()
                    items.append((entry.name, int(st.st_size), entry.path))
            except OSError:
                continue
    items.sort(key=lambda x: x[0])
    if len(items) > MAX_DIR_HASH_FILES:
        return {name: size for name, size, _ in items}, False
    entries: dict[str, Any] = {}
    for name, size, fpath in items:
        try:
            digest = sha256_file(fpath)
        except OSError:
            digest = None
        entries[name] = [size, digest]
    return entries, True


def sanitize_json(obj: Any) -> Any:
    """递归把值转成严格 JSON 可序列化的类型：NaN / Infinity 转成 None，numpy 标量转原生类型。"""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    # 兼容 numpy 标量 / 数组（不强制导入 numpy）
    cls_mod = type(obj).__module__
    if cls_mod.startswith("numpy"):
        if hasattr(obj, "item") and getattr(obj, "ndim", 0) == 0:
            return sanitize_json(obj.item())
        if hasattr(obj, "tolist"):
            return sanitize_json(obj.tolist())
    if isinstance(obj, os.PathLike):
        return os.fspath(obj)
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    raise ProjectError(f"工程状态包含无法保存的数据类型：{type(obj).__name__}")


class FileRegistry:
    """保存工程时用来登记数据文件 / 文件夹，去重并分配编号 f1、f2…"""

    def __init__(self, project_path: str | os.PathLike):
        self.project_dir = os.path.dirname(os.path.abspath(os.fspath(project_path)))
        self.files: dict[str, dict[str, Any]] = {}
        self._index: dict[str, str] = {}

    def register(self, path: str | os.PathLike, kind: Optional[str] = None) -> str:
        """登记一个路径并返回编号（如 'f1'）。同一路径重复登记返回同一个编号。"""
        abs_path = os.path.normpath(os.path.abspath(os.fspath(path)))
        key = os.path.normcase(abs_path)
        if key in self._index:
            return self._index[key]

        if kind not in ("file", "dir"):
            kind = "dir" if os.path.isdir(abs_path) else "file"

        fid = f"f{len(self.files) + 1}"
        meta: dict[str, Any] = {
            "path": abs_path,
            "rel": _rel_path(abs_path, self.project_dir),
            "kind": kind,
        }
        if kind == "dir":
            if os.path.isdir(abs_path):
                entries, hashed = _scan_dir_entries(abs_path)
                meta["entries"] = entries
                if not hashed:
                    meta["hashed"] = False
            else:
                meta["entries"] = None
        else:
            if os.path.isfile(abs_path):
                try:
                    meta["size"] = int(os.path.getsize(abs_path))
                    meta["sha256"] = sha256_file(abs_path)
                except OSError:
                    meta["size"] = None
                    meta["sha256"] = None
            else:
                meta["size"] = None
                meta["sha256"] = None

        self.files[fid] = meta
        self._index[key] = fid
        return fid

    # 兼容直接当回调函数传给 page.project_state(ref)
    __call__ = register


def build_project(
    project_path: str | os.PathLike,
    *,
    domain: str,
    instrument: str,
    battery_instrument: str,
    page: str,
    cycler_view: str,
    files: dict[str, dict[str, Any]],
    pages: dict[str, dict[str, Any]],
    saved_at: Optional[str] = None,
    app_version: Optional[str] = None,
) -> dict[str, Any]:
    """组装符合 v1 规格的工程字典。"""
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app_version": app_version or __version__,
        "saved_at": saved_at or _dt.datetime.now().replace(microsecond=0).isoformat(),
        "domain": domain,
        "instrument": instrument,
        "battery_instrument": battery_instrument,
        "page": page,
        "cycler_view": cycler_view,
        "files": files,
        "pages": pages,
    }


def save_project(path: str | os.PathLike, data: dict[str, Any]) -> str:
    """原子写入工程文件：先写同目录临时文件再 os.replace，中途失败不破坏原文件。"""
    target = os.path.abspath(os.fspath(path))
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)

    clean = sanitize_json(data)
    text = json.dumps(clean, ensure_ascii=False, indent=1, allow_nan=False) + "\n"

    tmp_path: Optional[str] = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".ecsproj_", suffix=".tmp", dir=parent or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        except BaseException:
            # fd 已经交给 fdopen 托管，with 退出时会关闭；这里直接继续清理临时文件
            raise
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return target


def load_project(path: str | os.PathLike) -> dict[str, Any]:
    """读取并校验工程文件；格式不对、JSON 坏或版本过高时抛出 ProjectError（中文说明）。"""
    target = os.fspath(path)
    try:
        with open(target, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError as exc:
        raise ProjectError(f"找不到工程文件：{target}") from exc
    except OSError as exc:
        raise ProjectError(f"无法读取工程文件：{exc}") from exc
    except UnicodeDecodeError as exc:
        raise ProjectError("工程文件不是有效的 UTF-8 文本，可能已损坏。") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProjectError(f"工程文件已损坏，无法解析（第 {exc.lineno} 行）。") from exc

    if not isinstance(data, dict):
        raise ProjectError("工程文件格式不正确（顶层应为 JSON 对象）。")

    if data.get("format") != FORMAT:
        raise ProjectError("这不是 ECSuite 工程文件（缺少或错误的 format 标记）。")

    ver = data.get("format_version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
        raise ProjectError("工程文件版本号无效。")
    if ver > FORMAT_VERSION:
        raise ProjectError(
            f"工程文件版本（v{ver}）高于当前程序支持的版本（v{FORMAT_VERSION}），请升级 ECSuite 后再打开。"
        )

    files = data.get("files")
    if files is None:
        data["files"] = {}
    elif not isinstance(files, dict):
        raise ProjectError("工程文件里的 files 字段格式不正确。")

    pages = data.get("pages")
    if pages is None:
        data["pages"] = {}
    elif not isinstance(pages, dict):
        raise ProjectError("工程文件里的 pages 字段格式不正确。")

    return data


def _exists_kind(path: str, kind: str) -> bool:
    return os.path.isdir(path) if kind == "dir" else os.path.isfile(path)


def _find_in_extra_dirs(basename: str, kind: str, extra_dirs: Iterable[str | os.PathLike],
                        meta: Optional[dict[str, Any]] = None) -> Optional[str]:
    """在用户重新选择的文件夹里按文件名（或文件夹名）找缺失项：先找顶层，再递归查找。

    不同文件夹里可能有同名文件（如 data.txt）：优先要内容和保存时一致的，都不一致才用第一个。
    """
    check = _check_dir_changed if kind == "dir" else _check_file_changed
    first: Optional[str] = None
    if not basename:
        return None
    target_nc = os.path.normcase(basename)
    for d in extra_dirs:
        root = os.path.abspath(os.fspath(d))
        if not os.path.isdir(root):
            continue
        direct = os.path.normpath(os.path.join(root, basename))
        if _exists_kind(direct, kind):
            if meta is None or check(direct, meta) is None:
                return direct
            first = first or direct
        # 顶层没有时再往下找一层或多层
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            names = dirnames if kind == "dir" else sorted(filenames)
            for name in names:
                if os.path.normcase(name) == target_nc:
                    cand = os.path.normpath(os.path.join(dirpath, name))
                    if _exists_kind(cand, kind) and cand != direct:
                        if meta is None or check(cand, meta) is None:
                            return cand
                        first = first or cand
    return first


def _check_file_changed(resolved: str, meta: dict[str, Any]) -> Optional[str]:
    """比较文件 size 和 sha256，有变动时返回中文原因，否则返回 None。"""
    stored_size = meta.get("size")
    stored_sha = meta.get("sha256")
    if stored_size is None and stored_sha is None:
        return None
    try:
        cur_size = int(os.path.getsize(resolved))
    except OSError:
        return "无法读取文件大小"
    if stored_size is not None and cur_size != stored_size:
        return "文件大小已变化"
    if stored_sha is not None:
        try:
            cur_sha = sha256_file(resolved)
        except OSError:
            return "无法读取文件内容"
        if cur_sha != stored_sha:
            return "文件内容已变化"
    return None


def _check_dir_changed(resolved: str, meta: dict[str, Any]) -> Optional[str]:
    """比较文件夹顶层文件列表、size 和（若已算哈希）sha256，有变动时返回中文原因。"""
    stored = meta.get("entries")
    if not isinstance(stored, dict):
        return None
    hashed = meta.get("hashed", True) is not False

    cur_files: dict[str, tuple[int, str]] = {}
    try:
        with os.scandir(resolved) as it:
            for entry in it:
                try:
                    if entry.is_file():
                        cur_files[entry.name] = (int(entry.stat().st_size), entry.path)
                except OSError:
                    continue
    except OSError:
        return "无法读取文件夹内容"

    if set(cur_files.keys()) != set(stored.keys()):
        return "文件夹里的文件数量或名称已变化"

    for name, (cur_size, fpath) in cur_files.items():
        val = stored[name]
        if isinstance(val, list) and len(val) >= 1:
            exp_size = val[0]
            exp_sha = val[1] if len(val) >= 2 else None
        elif isinstance(val, int) and not isinstance(val, bool):
            exp_size = val
            exp_sha = None
        else:
            continue
        if exp_size is not None and cur_size != exp_size:
            return f"文件夹里的 {name} 大小已变化"
        if hashed and exp_sha is not None:
            try:
                if sha256_file(fpath) != exp_sha:
                    return f"文件夹里的 {name} 内容已变化"
            except OSError:
                return f"无法读取文件夹里的 {name}"
    return None


def resolve_files(
    data: dict[str, Any],
    project_path: str | os.PathLike,
    extra_dirs: Iterable[str | os.PathLike] = (),
) -> ResolveResult:
    """解析工程文件里登记的所有数据文件：先找 path，再找 rel，再在 extra_dirs 里按名字找；找到后核对 size / sha256。"""
    project_dir = os.path.dirname(os.path.abspath(os.fspath(project_path)))
    extra_list = [os.fspath(d) for d in extra_dirs if d]
    res = ResolveResult()

    files = data.get("files") or {}
    if not isinstance(files, dict):
        return res

    for fid, meta in files.items():
        if not isinstance(meta, dict):
            continue
        kind = "dir" if meta.get("kind") == "dir" else "file"
        orig_path = str(meta.get("path") or "")
        rel = meta.get("rel")

        resolved: Optional[str] = None
        via_relocate = False

        if orig_path and _exists_kind(orig_path, kind):
            resolved = os.path.normpath(orig_path)
        elif isinstance(rel, str) and rel:
            cand = os.path.normpath(os.path.join(project_dir, rel))
            if _exists_kind(cand, kind):
                resolved = cand
                via_relocate = True
        if resolved is None and extra_list and orig_path:
            cand = _find_in_extra_dirs(os.path.basename(orig_path.rstrip("\\/")), kind, extra_list, meta)
            if cand is not None:
                resolved = cand
                via_relocate = True

        if resolved is None:
            res.missing.append({
                "id": fid,
                "path": orig_path,
                "rel": rel if isinstance(rel, str) else None,
                "kind": kind,
                "name": os.path.basename(orig_path.rstrip("\\/")) or fid,
            })
            continue

        res.paths[fid] = resolved
        if via_relocate:
            res.relocated[fid] = resolved

        reason = _check_dir_changed(resolved, meta) if kind == "dir" else _check_file_changed(resolved, meta)
        if reason:
            res.changed.append({
                "id": fid,
                "path": resolved,
                "kind": kind,
                "name": os.path.basename(resolved.rstrip("\\/")) or fid,
                "reason": reason,
            })

    return res
