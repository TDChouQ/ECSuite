# -*- coding: utf-8 -*-
"""充放电数据的统一模型：蓝电、新威读进来以后都转成 CellData。"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

KINDS = ("charge", "discharge", "rest", "other")


@dataclass
class StepInfo:
    index: int                      # 实际执行的第几个工步（从 0 开始）
    kind: str                       # 'charge' | 'discharge' | 'rest' | 'other'
    mode_name: str                  # 中文工步名
    cycle: int = 0                  # 所属循环（从 0 开始）；-1 = 第一圈之前、不计入任何一圈的工步
    first_row: int = -1             # 第一个数据点行号；没有数据点时为 -1
    last_row: int = -1
    set_rate_C: float | None = None         # 程序设定倍率（C）
    set_current_mA: float | None = None     # 程序设定电流（mA，绝对值）

    @property
    def n_points(self) -> int:
        return 0 if self.first_row < 0 else self.last_row - self.first_row + 1


@dataclass
class CellData:
    """一个文件（一个电池）的全部数据点。数组一行一个数据点，长度相同。"""
    name: str
    path: str
    source: str                     # 'land' | 'neware'
    time_s: np.ndarray
    step_time_s: np.ndarray
    voltage_V: np.ndarray
    current_mA: np.ndarray          # 充电为正，放电为负
    capacity_mAh: np.ndarray        # 工步内累计，非负
    energy_mWh: np.ndarray
    step: np.ndarray                # 所属工步（steps 的下标）
    steps: list[StepInfo]
    cycle: np.ndarray = field(default=None)          # 由 assign_cycles 填
    mass_g: float | None = None
    mass_source: str | None = None  # 'file' | 'manual' | None
    nominal_mAh_g: float | None = None
    info: dict = field(default_factory=dict)          # 量程、开始时间等，供界面显示
    warnings: list[str] = field(default_factory=list)
    cycle_lead: str | None = None   # 分圈时用的前半圈方向（由 assign_cycles 填）

    def __post_init__(self):
        if self.cycle is None:
            assign_cycles(self)

    def __len__(self) -> int:
        return len(self.time_s)

    @property
    def n_cycles(self) -> int:
        return int(self.cycle.max()) + 1 if len(self.cycle) else 0

    @property
    def first_direction(self) -> str | None:
        """第一个充放电工步的方向：'charge' / 'discharge'；没有充放电工步时为 None。"""
        for s in self.steps:
            if s.kind in ("charge", "discharge") and s.n_points > 0:
                return s.kind
        return None


def cycle_numbers(steps: list[StepInfo], lead: str) -> list[int]:
    """每个工步的圈号（从 0 起）：lead 方向为前半圈，反方向工步之后再出现 lead 方向的工步时新起一圈。

    第一圈从第一个带数据的 lead 方向工步开始。它前面如果已经有带数据的反方向工步
    （手动指定的方向和文件第一个工步不一致时，例如化成前先放了一小段），这些开头的工步
    不属于任何一圈，圈号记 -1；否则开头的静置等工步算在第一圈里。"""
    other = "charge" if lead == "discharge" else "discharge"
    first = next((k for k, s in enumerate(steps) if s.kind == lead and s.n_points > 0), None)
    if first is None:
        return [0] * len(steps)
    pre = -1 if any(s.kind == other and s.n_points > 0 for s in steps[:first]) else 0
    out = [pre] * first
    cyc, seen_other = 0, False
    for s in steps[first:]:
        if s.kind == lead and seen_other:
            cyc += 1
            seen_other = False
        if s.kind == other:
            seen_other = True
        out.append(cyc)
    return out


def assign_cycles(cell: CellData, lead: str | None = None) -> None:
    """统一循环号。lead 不给时以第一个充放电工步的方向为前半圈（和蓝电软件一致，已用蓝电 DLL 验证）。"""
    lead = lead or cell.first_direction or "charge"
    for s, c in zip(cell.steps, cycle_numbers(cell.steps, lead)):
        s.cycle = c
    step_cycle = np.array([s.cycle for s in cell.steps], dtype=np.int64)
    cell.cycle = step_cycle[cell.step] if len(cell.step) else np.zeros(0, np.int64)
    cell.cycle_lead = lead


def with_lead(cell: CellData, lead: str) -> CellData:
    """按 lead 方向分圈的 CellData。和现有分法相同时原样返回；不同时返回重新分圈的副本
    （数据数组共用，不改原对象）。文件里没有 lead 方向的数据时保持原来的分法。"""
    if (cell.cycle_lead or cell.first_direction or "charge") == lead:
        return cell
    if not any(s.kind == lead and s.n_points > 0 for s in cell.steps):
        return cell
    new = copy.copy(cell)
    new.steps = [replace(s) for s in cell.steps]
    assign_cycles(new, lead)
    return new


def display_name(path) -> str:
    return Path(path).stem
