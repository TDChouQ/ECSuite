# -*- coding: utf-8 -*-
"""充放电曲线、dQ/dV、dQ/dV 峰位随圈数变化、dQ/dV 热图。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
from scipy.signal import find_peaks, savgol_filter

from .analysis import half_cycle
from .model import CellData

KIND_LABELS = {"charge": "充电", "discharge": "放电"}


# ---------------------------------------------------------------- 选圈
def parse_cycles(text: str, n_cycles: int) -> tuple[list[int], list[str]]:
    """解析圈号（从 1 起）：'1,2,5,10-50:10,100'。返回 (圈号列表, 提示)。"""
    out: list[int] = []
    notes: list[str] = []
    for part in re.split(r"[,，;；\s]+", (text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[-~—–]\s*(\d+)(?:\s*[:：]\s*(\d+))?", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            k = int(m.group(3) or 1)
            if a > b:
                a, b = b, a
            vals = list(range(a, b + 1, max(k, 1)))
        elif part.isdigit():
            vals = [int(part)]
        else:
            notes.append(f"看不懂“{part}”，已忽略")
            continue
        bad = [v for v in vals if not (1 <= v <= n_cycles)]
        if bad:
            notes.append(f"超出范围（共 {n_cycles} 圈）的圈号已忽略：{_compact(bad)}")
        out.extend(v for v in vals if 1 <= v <= n_cycles)
    seen = set()
    uniq = [v for v in out if not (v in seen or seen.add(v))]
    return uniq, notes


def _compact(vals: list[int]) -> str:
    vals = sorted(set(vals))
    if len(vals) <= 6:
        return "、".join(map(str, vals))
    return f"{vals[0]}…{vals[-1]}（{len(vals)} 个）"


def quick_cycles(kind: str, n_cycles: int, complete: np.ndarray | None = None, segments=None) -> list[int]:
    """快捷选圈：'first3' 前 3 圈；'every10' 每 10 圈（含第 1 圈）；'first_last' 首末圈；'rate_last' 各倍率段最后一圈。"""
    if n_cycles <= 0:
        return []
    ok = [c for c in range(1, n_cycles + 1) if complete is None or bool(complete[c - 1])] or [1]
    if kind == "first3":
        return ok[:3]
    if kind == "every10":
        return [c for c in ok if c == 1 or c % 10 == 0]
    if kind == "first_last":
        return sorted({ok[0], ok[-1]})
    if kind == "rate_last" and segments is not None and len(segments):
        return [int(x) for x in segments["结束圈"]]
    return ok[:1]


# ---------------------------------------------------------------- 曲线
@dataclass
class Curve:
    cycle: int               # 从 1 起
    kind: str                # 'charge' | 'discharge'
    x: np.ndarray            # 容量（比容量或 mAh）
    y: np.ndarray            # 电压
    label: str = ""


def cycle_curves(cell: CellData, cycles: list[int], mass_g: float | None,
                 kinds=("discharge", "charge")) -> list[Curve]:
    """所选圈（从 1 起）的充放电曲线。质量为 None 时横轴是 mAh。"""
    out = []
    for c in cycles:
        for k in kinds:
            q, v = half_cycle(cell, c - 1, k)
            if len(q) < 2:
                continue
            x = q / mass_g if mass_g else q
            out.append(Curve(c, k, x, v, f"第 {c} 圈 {KIND_LABELS[k]}"))
    return out


# ---------------------------------------------------------------- dQ/dV
@dataclass
class DqdvSettings:
    dv_mV: float = 5.0               # 电压网格间距
    smooth_window: int = 7           # Savitzky–Golay 窗口（点数，奇数；1 = 不平滑）
    smooth_order: int = 2
    negate_discharge: bool = True    # 放电支取负号


def dqdv(q: np.ndarray, v: np.ndarray, kind: str, st: DqdvSettings, mass_g: float | None = None
         ) -> tuple[np.ndarray, np.ndarray]:
    """一条半圈曲线的 dQ/dV：返回 (电压网格, dQ/dV)。"""
    q = np.asarray(q, float)
    v = np.asarray(v, float)
    good = np.isfinite(q) & np.isfinite(v)
    q, v = q[good], v[good]
    if len(q) < 5:
        return np.zeros(0), np.zeros(0)
    if mass_g:
        q = q / mass_g
    # 电压单调化：充电取累计最大、放电取累计最小，回摆点去掉
    if kind == "charge":
        keep = v >= np.maximum.accumulate(v)
    else:
        keep = v <= np.minimum.accumulate(v)
    q, v = q[keep], v[keep]
    if kind != "charge":
        q, v = q[::-1], v[::-1]          # 让电压升序
    v, idx = np.unique(v, return_index=True)
    q = q[idx]
    if len(v) < 5:
        return np.zeros(0), np.zeros(0)
    dv = max(st.dv_mV, 0.1) / 1000.0
    lo = np.ceil(v[0] / dv) * dv
    hi = np.floor(v[-1] / dv) * dv
    if hi - lo < 4 * dv:
        return np.zeros(0), np.zeros(0)
    grid = np.round(np.arange(lo, hi + dv / 2, dv), 6)
    qg = np.interp(grid, v, q)
    d = np.gradient(qg, grid)
    w = int(st.smooth_window)
    if w > 2:
        w = w if w % 2 else w + 1
        w = min(w, len(d) - (1 - len(d) % 2))
        if w > st.smooth_order + 1:
            d = savgol_filter(d, w, min(st.smooth_order, w - 1))
    # 充电支应当 ≥ 0、放电支（电压升序时）应当 ≤ 0。平滑在尖峰两侧会产生反号的旁瓣，
    # 这里截成 0；不能取绝对值，否则旁瓣会变成和主峰同号的假峰。
    if kind == "charge":
        d = np.maximum(d, 0.0)
    else:
        d = np.minimum(d, 0.0) if st.negate_discharge else np.maximum(-d, 0.0)
    return grid, d


@dataclass
class DqdvCurve:
    cycle: int
    kind: str
    v: np.ndarray
    d: np.ndarray
    label: str = ""


def cycle_dqdv(cell: CellData, cycles: list[int], st: DqdvSettings, mass_g: float | None,
               kinds=("discharge", "charge")) -> list[DqdvCurve]:
    out = []
    for c in cycles:
        for k in kinds:
            q, v = half_cycle(cell, c - 1, k)
            g, d = dqdv(q, v, k, st, mass_g)
            if len(g):
                out.append(DqdvCurve(c, k, g, d, f"第 {c} 圈 {KIND_LABELS[k]}"))
    return out


def dqdv_unit(mass_g: float | None) -> str:
    return "mAh g⁻¹ V⁻¹" if mass_g else "mAh V⁻¹"


# ---------------------------------------------------------------- 峰位追踪
@dataclass
class PeakWindow:
    kind: str            # 'charge' | 'discharge'
    lo: float            # 电压窗口（V）
    hi: float
    ref_v: float         # 参考圈峰位
    ref_h: float         # 参考圈峰高（绝对值）；参考圈在窗口里没有峰时为 0
    min_h: float = 0.0   # 峰高下限（绝对值）：参考圈在窗口里没有峰时，低于它的起伏不算峰

    @property
    def name(self) -> str:
        return f"{KIND_LABELS[self.kind]} {self.ref_v:.3f} V"


@dataclass
class PeakSettings:
    ref_cycle: int = 2
    prominence: float = 0.05         # 相对该曲线最大值
    min_sep_mV: float = 20.0
    half_width_mV: float = 50.0
    min_rel_height: float = 0.10     # 窗口内峰高 < 参考峰高 × 该值时记为空


def resolve_ref_cycle(pk: PeakSettings, n_cycles: int, complete=None) -> int:
    """实际用的找峰参考圈：设定的圈不存在或不完整时用第 2 圈（只有 1 圈时用第 1 圈）。"""
    ref = pk.ref_cycle
    if not (1 <= ref <= n_cycles) or (complete is not None and not complete[ref - 1]):
        ref = 2 if n_cycles >= 2 else 1
    return ref


def _window_peak(g: np.ndarray, a: np.ndarray, lo: float, hi: float):
    """窗口 [lo, hi] 内 |dQ/dV| 最大的点的下标；窗口内点太少、或最大值落在窗口边上且边外更高
    （说明不是窗口内的峰）时返回 None。"""
    m = (g >= lo) & (g <= hi)
    if m.sum() < 3:
        return None
    sub = np.flatnonzero(m)
    i = sub[int(np.argmax(a[sub]))]
    if i in (sub[0], sub[-1]):
        nb = i - 1 if i == sub[0] else i + 1
        if 0 <= nb < len(a) and a[nb] >= a[i]:
            return None
    return int(i)


def fill_window_refs(cell: CellData, windows: list[PeakWindow], ref: int, dq: DqdvSettings, pk: PeakSettings,
                     mass_g: float | None) -> list[PeakWindow]:
    """手动改过的峰窗口：参考峰位、参考峰高在参考圈（从 1 起）上重新取。

    参考圈在窗口里有够格的峰（不低于这条曲线最大值 × 找峰突出度）时，和自动找峰一样记下峰位、峰高。
    没有时参考峰位取窗口中点、参考峰高记 0，并把峰高下限定为找峰门槛：之后各圈里低于门槛的起伏
    不算峰（否则窗口里的噪声最大值会被当成峰位）。"""
    out, cache = [], {}
    for w in windows:
        if w.kind not in cache:
            q, v = half_cycle(cell, ref - 1, w.kind)
            cache[w.kind] = dqdv(q, v, w.kind, dq, mass_g)
        g, d = cache[w.kind]
        ref_v, ref_h, min_h = (w.lo + w.hi) / 2, 0.0, 0.0
        if len(g):
            a = np.abs(d)
            min_h = pk.prominence * float(a.max())
            i = _window_peak(g, a, w.lo, w.hi)
            if i is not None and a[i] > 0 and a[i] >= min_h:
                ref_v, ref_h, min_h = float(g[i]), float(a[i]), 0.0
        out.append(PeakWindow(w.kind, w.lo, w.hi, ref_v, ref_h, min_h))
    return out


def detect_peak_windows(cell: CellData, dq: DqdvSettings, pk: PeakSettings, mass_g: float | None,
                        n_cycles: int, complete=None) -> tuple[int, list[PeakWindow]]:
    """在参考圈上找峰，给出每个峰的电压窗口。返回 (实际参考圈, 窗口列表)。"""
    ref = resolve_ref_cycle(pk, n_cycles, complete)
    wins: list[PeakWindow] = []
    for k in ("charge", "discharge"):
        q, v = half_cycle(cell, ref - 1, k)
        g, d = dqdv(q, v, k, dq, mass_g)
        if len(g) < 5:
            continue
        a = np.abs(d)
        step = g[1] - g[0]
        idx, _ = find_peaks(a, prominence=pk.prominence * a.max(),
                            distance=max(1, int(round(pk.min_sep_mV / 1000 / step))))
        idx = sorted(idx, key=lambda i: g[i])
        vs = [float(g[i]) for i in idx]
        for j, i in enumerate(idx):
            hw = pk.half_width_mV / 1000
            lo = vs[j] - hw
            hi = vs[j] + hw
            if j > 0:
                lo = max(lo, (vs[j - 1] + vs[j]) / 2)
            if j < len(vs) - 1:
                hi = min(hi, (vs[j] + vs[j + 1]) / 2)
            lo, hi = max(lo, float(g[0])), min(hi, float(g[-1]))       # 不超出数据范围
            wins.append(PeakWindow(k, round(lo, 4), round(hi, 4), vs[j], float(a[i])))
    return ref, wins


def _refine(g, a, i):
    if 0 < i < len(a) - 1:
        y0, y1, y2 = a[i - 1], a[i], a[i + 1]
        den = y0 - 2 * y1 + y2
        if den < 0:
            off = 0.5 * (y0 - y2) / den
            if abs(off) <= 1:
                step = g[1] - g[0]
                return float(g[i] + off * step), float(y1 - 0.25 * (y0 - y2) * off)
    return float(g[i]), float(a[i])


@dataclass
class PeakTrack:
    cycles: list[int]
    windows: list[PeakWindow]
    pos: np.ndarray          # (圈数, 峰数) 峰位 V；没有时 NaN
    height: np.ndarray       # (圈数, 峰数) 峰高（绝对值）


def track_peaks(cell: CellData, cycles: list[int], windows: list[PeakWindow], dq: DqdvSettings,
                pk: PeakSettings, mass_g: float | None) -> PeakTrack:
    pos = np.full((len(cycles), len(windows)), np.nan)
    hgt = np.full((len(cycles), len(windows)), np.nan)
    cache: dict = {}
    for ci, c in enumerate(cycles):
        for wi, w in enumerate(windows):
            key = (c, w.kind)
            if key not in cache:
                q, v = half_cycle(cell, c - 1, w.kind)
                cache[key] = dqdv(q, v, w.kind, dq, mass_g)
            g, d = cache[key]
            if not len(g):
                continue
            a = np.abs(d)
            i = _window_peak(g, a, w.lo, w.hi)
            if i is None or a[i] <= 0 or a[i] < max(pk.min_rel_height * w.ref_h, w.min_h):
                continue
            pos[ci, wi], hgt[ci, wi] = _refine(g, a, i)
    return PeakTrack(list(cycles), list(windows), pos, hgt)


# ---------------------------------------------------------------- 热图
@dataclass
class Heatmap:
    kind: str
    cycles: list[int]
    v: np.ndarray            # 电压网格
    z: np.ndarray            # (圈数, 电压) dQ/dV，没有数据为 NaN
    vmin: float
    vmax: float


def dqdv_heatmap(cell: CellData, cycles: list[int], kind: str, dq: DqdvSettings, mass_g: float | None,
                 clip_percentile: float | None = 1.0) -> Heatmap | None:
    rows = []
    for c in cycles:
        q, v = half_cycle(cell, c - 1, kind)
        g, d = dqdv(q, v, kind, dq, mass_g)
        if len(g):
            rows.append((c, g, np.abs(d)))      # 热图一律画 |dQ/dV|，充放电读法一致
    if not rows:
        return None
    step = max(dq.dv_mV, 0.1) / 1000
    lo = min(r[1][0] for r in rows)
    hi = max(r[1][-1] for r in rows)
    grid = np.round(np.arange(lo, hi + step / 2, step), 6)
    z = np.full((len(rows), len(grid)), np.nan)
    for i, (_c, g, d) in enumerate(rows):
        j = np.rint((g - lo) / step).astype(int)
        ok = (j >= 0) & (j < len(grid))
        z[i, j[ok]] = d[ok]
    fin = z[np.isfinite(z)]
    if clip_percentile and len(fin):
        vmin, vmax = np.percentile(fin, [clip_percentile, 100 - clip_percentile])
    else:
        vmin, vmax = (float(fin.min()), float(fin.max())) if len(fin) else (0.0, 1.0)
    if vmin == vmax:
        vmax = vmin + 1e-12
    return Heatmap(kind, [r[0] for r in rows], grid, z, float(vmin), float(vmax))
