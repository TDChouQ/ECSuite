# -*- coding: utf-8 -*-
"""
等效电路拟合的数据读取模块（无界面依赖）。

按 Spec 第 4.1 节支持四类输入：
1. 辰华（CHI）EIS .txt（A.C. Impedance）：复用 chi_io.read_chi_eis，电位取 init_e
2. 东华 EIS .xlsx/.xls/.txt/.csv：复用 eis_split.collect_segments，每个 Segment 一条谱
3. 三列 .txt/.csv（f, Z', Z''）：与 drt_core.load_eis 相同的读取逻辑（不引入 pyDRTtools）
4. 文件夹：含 drt_manifest.json 时按清单递归读取；否则非递归读取全部可识别文件并自然排序

虚部符号：三列文件和东华数据默认用 eis_split.detect_zim_sign 自动判断，支持 "auto" / "keep" / "flip"。
"""
from __future__ import annotations

import io
import math
import re
import warnings
from collections.abc import Sequence
from pathlib import Path
from typing import Union

import numpy as np
import pandas as pd

from .. import chi_io, eis_split, readers
from .circuit import Spectrum

ZIM_SIGN_CHOICES = eis_split.ZIM_SIGN_CHOICES  # ("auto", "keep", "flip")
_SUPPORTED_EXTS = {".txt", ".csv", ".xlsx", ".xls"}
_NATURAL_RE = re.compile(r"(\d+)")


def _natural_key(name: str):
    parts = _NATURAL_RE.split(name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def _read_three_col_array(path: Path) -> np.ndarray:
    """
    读取三列数值文件（f, Z', Z''），逻辑与 drt_core.load_eis 一致，
    同时兼容 UTF-8 BOM 与 GBK 编码的表头行，不导入 pyDRTtools。
    """
    ext = path.suffix.lower()
    text = readers.decode_text(path)

    if ext == ".csv":
        attempts = [
            lambda: pd.read_csv(io.StringIO(text), header=None).to_numpy(dtype=float),
            lambda: pd.read_csv(io.StringIO(text), header=0).to_numpy(dtype=float),
        ]
    else:
        attempts = [
            lambda: np.loadtxt(io.StringIO(text)),
            lambda: np.loadtxt(io.StringIO(text), delimiter=","),
            lambda: np.loadtxt(io.StringIO(text), skiprows=1),
            lambda: np.loadtxt(io.StringIO(text), delimiter=",", skiprows=1),
        ]

    last_err: Exception | None = None
    data: np.ndarray | None = None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for fn in attempts:
            try:
                d = np.atleast_2d(fn())
            except Exception as exc:
                last_err = exc
                continue
            if d.size and d.shape[1] >= 3 and np.isfinite(d[:, :3]).all():
                data = d[:, :3].astype(float, copy=False)
                break
            last_err = ValueError(f"读到 {d.shape[1] if d.size else 0} 列有效数字")

    if data is None:
        raise ValueError(f"无法将 {path.name} 读成三列数值数据（f, Z', Z''）：{last_err}")

    data = data[data[:, 0] > 0.0]
    if len(data) < 2:
        raise ValueError(f"{path.name} 有效频率点不足（仅 {len(data)} 点）。")
    return data


def _load_chi_file(path: Path, zim_sign: str, log) -> list[Spectrum]:
    header = chi_io.parse_chi_header(path)
    tech = header.get("technique")
    if tech != "A.C. Impedance":
        raise ValueError(
            f"文件 {path.name} 不是辰华交流阻抗（A.C. Impedance）数据（实际方法：{tech or '未知'}）。"
        )
    header, df = chi_io.read_chi_eis(path)
    arr = df[["Freq", "Zre", "Zim"]].to_numpy(dtype=float)
    arr = arr[np.isfinite(arr).all(axis=1) & (arr[:, 0] > 0.0)]
    if len(arr) < 2:
        raise ValueError(f"辰华 EIS 文件 {path.name} 有效数据点不足。")

    zim = arr[:, 2].copy()
    if zim_sign == "flip":
        zim = -zim

    raw_v = header.get("init_e")
    voltage = float(raw_v) if (raw_v is not None and math.isfinite(float(raw_v))) else float("nan")
    log(f"读取辰华 EIS：{path.name}（{len(arr)} 点" + (f"，E={voltage:.4f} V" if math.isfinite(voltage) else "") + "）")
    return [
        Spectrum(
            name=path.stem,
            freq=arr[:, 0],
            z=arr[:, 1] + 1j * zim,
            index=1,
            group="",
            voltage=voltage,
            source=str(path),
        )
    ]


def _load_donghua_file(path: Path, zim_sign: str, initial_count: int, log) -> list[Spectrum]:
    segs = eis_split.collect_segments(path, initial_count=initial_count, log_fn=log)
    if not segs:
        raise ValueError(f"东华文件 {path.name} 中未解析出有效 EIS 数据段。")

    valid: list[tuple[eis_split.Segment, np.ndarray]] = []
    for seg in segs:
        arr = eis_split.three_col_array(seg)
        if arr is None or len(arr) < 2:
            log(f"跳过 #{seg.index}（{seg.sheet} seg{seg.seg_num}）：缺少有效 Freq/Zre/Zim 列")
            continue
        valid.append((seg, arr))

    if not valid:
        raise ValueError(f"东华文件 {path.name} 中没有包含 Freq/Zre/Zim 三列的有效数据段。")

    decided = zim_sign
    if zim_sign == "auto":
        decided = eis_split.detect_zim_sign([a[:, 2] for _, a in valid])
        log(
            "虚部符号（自动判断）："
            + ("数据为 -Z''，已取反为物理符号" if decided == "flip" else "数据已是物理符号 Z''，保持不变")
        )

    width = max(3, len(str(max(s.index for s, _ in valid))))
    single = len(valid) == 1
    out: list[Spectrum] = []
    for seg, arr in valid:
        zim = -arr[:, 2] if decided == "flip" else arr[:, 2]
        name = path.stem if single else f"{seg.index:0{width}d}_{seg.group}_{seg.voltage:.4f}V"
        out.append(
            Spectrum(
                name=name,
                freq=arr[:, 0],
                z=arr[:, 1] + 1j * zim,
                index=seg.index,
                group=seg.group,
                voltage=float(seg.voltage),
                source=str(path),
            )
        )
    log(f"读取东华 EIS：{path.name}（共 {len(out)} 条谱）")
    return out


def _load_single_file(path: Path, zim_sign: str, initial_count: int, log) -> list[Spectrum]:
    if not path.is_file():
        raise FileNotFoundError(f"找不到数据文件：{path}")

    fmt = readers.detect_format(path)
    if fmt == "chi":
        return _load_chi_file(path, zim_sign, log)
    if fmt == "donghua":
        return _load_donghua_file(path, zim_sign, initial_count, log)

    # 三列 .txt / .csv
    if path.suffix.lower() in (".xlsx", ".xls"):
        raise ValueError(f"未能识别 Excel 文件 {path.name} 中的东华 Segment 标记。")

    arr = _read_three_col_array(path)
    decided = eis_split.detect_zim_sign([arr[:, 2]]) if zim_sign == "auto" else zim_sign
    zim = -arr[:, 2] if decided == "flip" else arr[:, 2]
    log(
        f"读取三列 EIS：{path.name}（{len(arr)} 点，"
        + ("虚部已取反" if decided == "flip" else "虚部保持不变")
        + "）"
    )
    return [
        Spectrum(
            name=path.stem,
            freq=arr[:, 0],
            z=arr[:, 1] + 1j * zim,
            index=1,
            group="",
            voltage=float("nan"),
            source=str(path),
        )
    ]


def _load_manifest_folder(folder: Path, manifest: dict, zim_sign: str, log) -> list[Spectrum]:
    items = manifest.get("items", [])
    if not items:
        raise ValueError(f"清单文件 {eis_split.MANIFEST_NAME} 中没有任何谱图条目：{folder}")

    items_sorted = sorted(items, key=lambda it: int(it.get("index", 0)))
    raw_entries: list[tuple[dict, Path, np.ndarray]] = []
    for it in items_sorted:
        rel = it.get("file", "")
        fpath = folder / rel
        if not fpath.is_file():
            log(f"跳过缺失文件：{rel}")
            continue
        try:
            arr = _read_three_col_array(fpath)
        except Exception as exc:
            log(f"跳过读取失败的文件 {rel}：{exc}")
            continue
        raw_entries.append((it, fpath, arr))

    if not raw_entries:
        raise ValueError(f"清单目录 {folder} 中没有成功读取任何 EIS 文件。")

    decided = zim_sign
    if zim_sign == "auto":
        decided = eis_split.detect_zim_sign([a[:, 2] for _, _, a in raw_entries])
        log(
            "清单目录虚部符号（自动判断）："
            + ("数据为 -Z''，已取反为物理符号" if decided == "flip" else "数据已是物理符号 Z''，保持不变")
        )

    out: list[Spectrum] = []
    for pos, (it, fpath, arr) in enumerate(raw_entries, start=1):
        zim = -arr[:, 2] if decided == "flip" else arr[:, 2]
        raw_v = it.get("voltage")
        try:
            voltage = float(raw_v) if raw_v is not None else float("nan")
        except (TypeError, ValueError):
            voltage = float("nan")
        out.append(
            Spectrum(
                name=fpath.stem,
                freq=arr[:, 0],
                z=arr[:, 1] + 1j * zim,
                index=int(it.get("index", pos)),
                group=str(it.get("group", "") or ""),
                voltage=voltage,
                source=str(fpath),
            )
        )
    log(f"按清单读取目录：{folder.name}（共 {len(out)} 条谱）")
    return out


def _load_plain_folder(folder: Path, zim_sign: str, initial_count: int, log) -> list[Spectrum]:
    """非递归读取文件夹内全部可识别 EIS 文件，按文件名自然排序。"""
    files = sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTS),
        key=lambda p: _natural_key(p.name),
    )
    if not files:
        raise ValueError(f"文件夹 {folder} 中未找到支持的数据文件（.txt / .csv / .xlsx / .xls）。")

    # 先按文件类型分流，使三列文件可联合判定虚部符号，同时保持自然顺序
    loaded_slots: list[tuple[str, object]] = []
    three_col_arrays: list[np.ndarray] = []

    for fpath in files:
        try:
            fmt = readers.detect_format(fpath)
        except Exception as exc:
            log(f"跳过无法识别的文件 {fpath.name}：{exc}")
            continue

        if fmt == "chi":
            try:
                specs = _load_chi_file(fpath, zim_sign, log)
                loaded_slots.append(("spectra", specs))
            except Exception as exc:
                log(f"跳过文件 {fpath.name}：{exc}")
        elif fmt == "donghua":
            try:
                specs = _load_donghua_file(fpath, zim_sign, initial_count, log)
                loaded_slots.append(("spectra", specs))
            except Exception as exc:
                log(f"跳过文件 {fpath.name}：{exc}")
        else:
            if fpath.suffix.lower() in (".xlsx", ".xls"):
                log(f"跳过非东华 Excel 文件：{fpath.name}")
                continue
            try:
                arr = _read_three_col_array(fpath)
                three_col_arrays.append(arr)
                loaded_slots.append(("three_col", (fpath, arr)))
            except Exception as exc:
                log(f"跳过非三列 EIS 文件 {fpath.name}：{exc}")

    decided_3col = zim_sign
    if three_col_arrays and zim_sign == "auto":
        decided_3col = eis_split.detect_zim_sign([a[:, 2] for a in three_col_arrays])
        log(
            "三列文件虚部符号（自动判断）："
            + ("数据为 -Z''，已取反为物理符号" if decided_3col == "flip" else "数据已是物理符号 Z''，保持不变")
        )

    out: list[Spectrum] = []
    for kind, payload in loaded_slots:
        if kind == "spectra":
            out.extend(payload)  # type: ignore[arg-type]
        else:
            fpath, arr = payload  # type: ignore[misc]
            zim = -arr[:, 2] if decided_3col == "flip" else arr[:, 2]
            out.append(
                Spectrum(
                    name=fpath.stem,
                    freq=arr[:, 0],
                    z=arr[:, 1] + 1j * zim,
                    index=0,
                    group="",
                    voltage=float("nan"),
                    source=str(fpath),
                )
            )

    if not out:
        raise ValueError(f"文件夹 {folder} 中未读取到任何有效的 EIS 谱图。")

    # 统一编排测量顺序序号 1..N（仅当文件本身未带有原位分组序号时重编）
    for i, sp in enumerate(out, start=1):
        sp.index = i
    log(f"从文件夹 {folder.name} 共读取 {len(out)} 条谱图。")
    return out


def load_spectra(
    path: Union[str, Path, Sequence[Union[str, Path]]],
    log=print,
    zim_sign: str = "auto",
    initial_count: int = 2,
) -> list[Spectrum]:
    """
    统一读取单文件、多文件列表或文件夹为 Spectrum 列表（Spec 4.1）。

    参数：
    - path：单个文件路径、文件夹路径，或文件路径列表
    - log：日志回调，默认 print
    - zim_sign："auto"（默认，对三列/东华自动判定）| "keep" | "flip"
    - initial_count：东华原位 EIS 初始段数（传给 collect_segments），默认 2
    """
    if zim_sign not in ZIM_SIGN_CHOICES:
        raise ValueError(f"zim_sign 必须是 {ZIM_SIGN_CHOICES} 之一，实际收到：{zim_sign!r}")

    if isinstance(path, (list, tuple)):
        all_specs: list[Spectrum] = []
        for item in path:
            all_specs.extend(load_spectra(item, log=log, zim_sign=zim_sign, initial_count=initial_count))
        for i, sp in enumerate(all_specs, start=1):
            sp.index = i
        return all_specs

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"路径不存在：{p}")

    if p.is_dir():
        manifest = eis_split.read_manifest(p)
        if manifest is not None:
            return _load_manifest_folder(p, manifest, zim_sign, log)
        return _load_plain_folder(p, zim_sign, initial_count, log)

    return _load_single_file(p, zim_sign, initial_count, log)
