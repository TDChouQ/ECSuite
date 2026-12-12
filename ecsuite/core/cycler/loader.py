# -*- coding: utf-8 -*-
"""按扩展名读取充放电原始数据，统一成 CellData。"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

import numpy as np

from .land_cex import CexData, read_cex
from .model import CellData, StepInfo, display_name

SUPPORTED_EXTS = (".cex", ".ndax", ".nda")
MASS_MISMATCH_TOL = 0.03


def cell_from_cex(d: CexData, path) -> CellData:
    steps = [StepInfo(index=s.index, kind=s.kind, mode_name=s.mode_name, first_row=s.first_row,
                      last_row=s.last_row,
                      set_rate_C=round(s.set_rate_C, 6) if s.set_rate_C else None,
                      set_current_mA=s.set_current_mA) for s in d.steps]
    try:
        start = _dt.datetime.fromtimestamp(d.start_unix).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        start = ""
    cap, eng = _per_step(d)
    cell = CellData(
        name=display_name(path), path=str(path), source="land",
        time_s=d.test_time_s, step_time_s=d.step_time_s, voltage_V=d.voltage_V,
        current_mA=d.current_mA, capacity_mAh=cap, energy_mWh=eng,
        step=d.step, steps=steps,
        mass_g=d.mass_g if d.mass_g and d.mass_g > 0 else None,
        mass_source="file" if d.mass_g and d.mass_g > 0 else None,
        nominal_mAh_g=d.nominal_mAh_g,
        info={"仪器": "蓝电", "量程": f"{d.voltage_range_V} V / {d.current_range_mA} mA", "开始时间": start},
        warnings=list(d.warnings))
    _check_land_mass(cell)
    if cell.mass_g is None:
        cell.warnings.append("文件里没有填写活性物质质量，请手动填写，否则只能算容量（mAh），不能算比容量。")
    return cell


def _per_step(d: CexData) -> tuple[np.ndarray, np.ndarray]:
    """蓝电记录里的容量 / 能量在同方向的工步之间接着累加（中间的静置也带着上一个值）。
    换成每个工步从 0 开始（和蓝电软件工步表里的工步容量一致）；静置等工步为 0。"""
    cap = np.zeros(len(d.capacity_mAh), dtype=np.float64)
    eng = np.zeros(len(d.energy_mWh), dtype=np.float64)
    for s in d.steps:
        if s.first_row < 0 or s.kind not in ("charge", "discharge"):
            continue
        sl = slice(s.first_row, s.last_row + 1)
        q = d.capacity_mAh[sl].astype(np.float64)
        e = d.energy_mWh[sl].astype(np.float64)
        q0 = e0 = 0.0
        if s.first_row > 0:
            pq = float(d.capacity_mAh[s.first_row - 1])
            pe = float(d.energy_mWh[s.first_row - 1])
            # 本工步第一个点不小于上一个点：接着累加
            if pq > 0 and q[0] >= pq * (1 - 1e-6):
                q0, e0 = pq, pe
        cap[sl] = np.clip(q - q0, 0, None)
        eng[sl] = np.clip(e - e0, 0, None)
    return cap, eng


def _check_land_mass(cell: CellData) -> None:
    """文件头的质量可能在测试后被改过：和“设定倍率 × 标称比容量”反推的质量比较。"""
    if not (cell.mass_g and cell.nominal_mAh_g):
        return
    implied = [s.set_current_mA / (s.set_rate_C * cell.nominal_mAh_g) for s in cell.steps
               if s.set_rate_C and s.set_current_mA]
    if not implied:
        return
    m = float(np.median(implied))
    if abs(m - cell.mass_g) / cell.mass_g > MASS_MISMATCH_TOL:
        cell.warnings.append(
            f"文件里的活性物质质量是 {cell.mass_g * 1000:.4g} mg，但测试时按倍率设定的电流对应 {m * 1000:.4g} mg，"
            "可能测试后修改过质量。比容量按文件里的质量计算，如不对请手动修改。")
        cell.info["设定电流对应质量 mg"] = round(m * 1000, 4)


def load_cell(path) -> CellData:
    """读取一个充放电数据文件（只读）。"""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".cex":
        return cell_from_cex(read_cex(p), p)
    if ext in (".ndax", ".nda"):
        from .neware import read_neware
        return read_neware(p)
    raise ValueError(f"不支持的文件类型：{p.suffix or '（无扩展名）'}。目前支持蓝电 .cex、新威 .ndax / .nda。")
