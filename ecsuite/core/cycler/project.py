# -*- coding: utf-8 -*-
"""一个文件的全部分析结果，界面和导出共用。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .analysis import CellSettings, cycle_summary, lead_direction, overview
from .curves import (Curve, DqdvCurve, DqdvSettings, Heatmap, PeakSettings, PeakTrack, PeakWindow,
                     cycle_curves, cycle_dqdv, detect_peak_windows, dqdv_heatmap, fill_window_refs, parse_cycles,
                     resolve_ref_cycle, track_peaks)
from .gitt import GittSettings, find_pulses, gitt_table
from .model import CellData, with_lead
from .rate import RateResult, rate_segments

MIN_GITT_PULSES = 3


@dataclass
class AnalysisOptions:
    """所有文件共用的分析参数。"""
    cycles_text: str = "1,2,3"            # 充放电曲线、dQ/dV 的圈号
    dqdv: DqdvSettings = field(default_factory=DqdvSettings)
    peaks: PeakSettings = field(default_factory=PeakSettings)
    heat_cycles_text: str = ""            # 热图、峰位追踪的圈号；空 = 全部完整圈
    heat_clip: float = 1.0                # 热图色标去掉两端的百分位
    gitt: GittSettings = field(default_factory=GittSettings)   # 质量、面积用每个文件自己的


@dataclass
class CellResult:
    cell: CellData
    settings: CellSettings
    summary: pd.DataFrame
    overview: dict
    rate: RateResult
    cycles: list[int]
    cycle_notes: list[str]
    curves: list[Curve]
    dqdv: list[DqdvCurve]
    track_cycles: list[int]
    peak_ref: int
    peak_windows: list[PeakWindow]
    peaks: PeakTrack
    heatmaps: dict                         # 'charge' / 'discharge' → Heatmap | None
    gitt: pd.DataFrame | None
    gitt_note: str

    @property
    def name(self) -> str:
        return self.settings.name or self.cell.name

    @property
    def mass(self) -> float | None:
        m = self.settings.mass_g
        return float(m) if m and m > 0 else None

    @property
    def cap_unit(self) -> str:
        return "mAh/g" if self.mass else "mAh"


def complete_cycles(summary: pd.DataFrame) -> list[int]:
    return [int(c) for c, ok in zip(summary["cycle"], summary["complete"]) if ok]


def gitt_settings_for(opts: AnalysisOptions, cs: CellSettings) -> GittSettings:
    return replace(opts.gitt, mass_g=cs.mass_g, area_cm2=cs.area_cm2)


def analyze(cell: CellData, cs: CellSettings, opts: AnalysisOptions) -> CellResult:
    # 手动指定的库仑效率方向和文件第一个工步不一致时按指定方向分圈；之后的曲线、dQ/dV、GITT 都用同一套圈号
    cell = with_lead(cell, lead_direction(cell, cs))
    summary = cycle_summary(cell, cs)
    ov = overview(cell, cs, summary)
    rate = rate_segments(summary)
    n = cell.n_cycles
    mass = cs.mass_g if cs.mass_g and cs.mass_g > 0 else None

    cycles, notes = parse_cycles(opts.cycles_text, n)
    curves = cycle_curves(cell, cycles, mass)
    dq = cycle_dqdv(cell, cycles, opts.dqdv, mass)

    full = complete_cycles(summary)
    if opts.heat_cycles_text.strip():
        tc, tnotes = parse_cycles(opts.heat_cycles_text, n)
        notes += [f"热图：{x}" for x in tnotes]
    else:
        tc = full
    complete = summary["complete"].to_numpy()
    if cs.peak_windows:
        ref = resolve_ref_cycle(opts.peaks, n, complete)
        wins = fill_window_refs(cell, list(cs.peak_windows), ref, opts.dqdv, opts.peaks, mass)
    else:
        ref, wins = detect_peak_windows(cell, opts.dqdv, opts.peaks, mass, n, complete)
    peaks = track_peaks(cell, tc, wins, opts.dqdv, opts.peaks, mass)
    heat = {k: dqdv_heatmap(cell, tc, k, opts.dqdv, mass, opts.heat_clip) for k in ("charge", "discharge")}

    gs = gitt_settings_for(opts, cs)
    gitt_df, gitt_note = None, ""
    if len(find_pulses(cell, gs)) >= MIN_GITT_PULSES:
        gitt_df, gitt_note = gitt_table(cell, gs)

    return CellResult(cell, cs, summary, ov, rate, cycles, notes, curves, dq, tc, ref, wins, peaks, heat,
                      gitt_df, gitt_note)
