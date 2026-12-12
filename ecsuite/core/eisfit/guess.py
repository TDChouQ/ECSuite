# -*- coding: utf-8 -*-
"""
等效电路拟合的自动分段与初值估计（无界面依赖）。

平滑与寻峰谷的做法（_smooth_trace、_valley_between 等）改编自 EISMaster 的 analysis/segmentation.py：
    EISMaster  https://github.com/Jakiewbe/EISMaster
    Copyright (c) 2026 Jakiec, MIT License（许可全文见仓库根目录 THIRD_PARTY_NOTICES.md）
按 Spec 第 2 节实现：
- detect_arcs(spectrum, n_arcs=None) -> ArcSplit
- initial_guess(spectrum, circuit, splits=None) -> dict[str, float]
- generate_seeds(circuit, base_init, warm_start=None) -> list[np.ndarray]
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Optional, Union

import numpy as np
from scipy.signal import find_peaks, peak_prominences

from .circuit import (
    Circuit,
    EXP_LOWER,
    EXP_UPPER,
    POS_LOWER,
    POS_UPPER,
    Spectrum,
)


@dataclass(frozen=True)
class ArcSplit:
    """
    半圆 / 尾部自动分段结果。

    属性（下标均指向频率从高到低排好后的数据点）：
    - peaks：各半圆弧的峰位下标（从高频到低频递增）
    - splits：分界点下标。若含 k 个弧，前 k-1 个为弧间分界；
              若 has_tail=True，最后一个为末弧与低频扩散尾的分界
    - has_tail：是否存在明显的低频扩散尾
    """

    peaks: list[int]
    splits: list[int]
    has_tail: bool


def _smooth_trace(values: np.ndarray) -> np.ndarray:
    """使用 [1, 2, 3, 2, 1] 核（边缘填充）平滑一维曲线。"""
    arr = np.asarray(values, dtype=float)
    if arr.size < 5:
        return arr.copy()
    kernel = np.array([1.0, 2.0, 3.0, 2.0, 1.0], dtype=float) / 9.0
    padded = np.pad(arr, (2, 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _local_noise_sigma(y_raw: np.ndarray) -> np.ndarray:
    """
    基于二阶差分的局部 MAD 噪声估计，避免大信号区噪声阈值吞没高频小半圆。
    对无噪或近无噪平滑曲线返回极小值。
    """
    n = y_raw.size
    if n < 5:
        return np.zeros(n, dtype=float)
    d2 = y_raw[:-2] - 2.0 * y_raw[1:-1] + y_raw[2:]
    d2_full = np.empty(n, dtype=float)
    d2_full[1:-1] = d2
    d2_full[0] = d2[0]
    d2_full[-1] = d2[-1]

    half_win = min(5, max(2, n // 10))
    sigma = np.empty(n, dtype=float)
    scale = 1.4826 / np.sqrt(6.0)
    for i in range(n):
        lo = max(0, i - half_win)
        hi = min(n, i + half_win + 1)
        win = d2_full[lo:hi]
        med = float(np.median(win))
        sigma[i] = scale * float(np.median(np.abs(win - med)))
    return sigma


def first_capacitive_index(z: np.ndarray) -> int:
    """
    返回高频端第一个容抗点（Z'' <= 0）的下标。
    若全谱均为感抗（Z'' > 0），返回 0。
    """
    z_imag = np.asarray(z, dtype=np.complex128).imag
    n = z_imag.size
    if n == 0:
        return 0
    cap_indices = np.flatnonzero(z_imag <= 0.0)
    if cap_indices.size == 0:
        return 0
    # 若高频端有零星噪声点，寻找连续或首个稳定进入容抗区的起点
    for idx in cap_indices:
        i = int(idx)
        if i + 1 >= n or z_imag[i + 1] <= 0.0:
            return i
    return int(cap_indices[0])


def _valley_between(y: np.ndarray, start: int, stop: int) -> int:
    """返回开区间 (start, stop) 内 y 的最小值下标。"""
    if stop <= start + 1:
        return min(start + 1, y.size - 1)
    seg = y[start + 1 : stop]
    if seg.size == 0:
        return start + 1
    return start + 1 + int(np.argmin(seg))


def _detect_tail(
    y: np.ndarray,
    z_real: np.ndarray,
    sigma_noise: np.ndarray,
    last_peak: int,
    cap_start: int,
) -> tuple[bool, Optional[int]]:
    """
    判断最后一个半圆峰之后是否存在低频上升扩散尾，并计算弧-尾分界点。
    尾部点数不足 6 个时把分界往高频方向挪（Spec 2.1）。
    """
    n = y.size
    if last_peak >= n - 2:
        return False, None

    after = y[last_peak + 1 :]
    valley_rel = int(np.argmin(after))
    valley = last_peak + 1 + valley_rel
    tail_after = n - 1 - valley
    if tail_after < 2:
        return False, None

    y_valley = float(y[valley])
    y_tail = y[valley + 1 :]
    y_tail_max = float(np.max(y_tail))
    y_end = float(y[-1])
    rise = y_tail_max - y_valley

    peak_ref = max(float(y[last_peak]), 1e-12)
    noise_ref = float(np.median(sigma_noise[valley:])) if valley < n else 0.0
    rise_thresh = max(0.03 * peak_ref, 4.0 * noise_ref)

    # 扩散尾特征：谷后 -Z'' 明显回升，且在低频端保持回升趋势（排除单点噪尖）
    dz_real = float(z_real[-1] - z_real[valley])
    has_tail = (
        rise > rise_thresh
        and (y_end - y_valley) > 0.4 * rise
        and dz_real > 0.0
    )
    if not has_tail:
        return False, None

    # 尾部点数（valley..n-1 共 n - valley 个点）不足 6 个时往高频方向挪
    tail_split = valley
    if n - tail_split < 6:
        tail_split = max(last_peak + 1, n - 6)
    tail_split = min(tail_split, n - 2)
    return True, int(tail_split)


def _log_mid_index(freq: np.ndarray, a: int, b: int) -> int:
    """在区间 (a, b) 内找最接近对数频率中点的下标。"""
    if b - a <= 1:
        return a
    log_f = np.log(np.maximum(freq[a : b + 1], 1e-30))
    target = 0.5 * (log_f[0] + log_f[-1])
    rel = int(np.argmin(np.abs(log_f - target)))
    mid = a + rel
    return int(np.clip(mid, a + 1, b - 1))


def _pick_peak_in_range(y: np.ndarray, freq: np.ndarray, a: int, b: int) -> int:
    """在区间 [a, b] 内选代表半圆峰位（优先内部极大值，否则对数频率中点）。"""
    if b - a <= 1:
        return a
    inner = y[a + 1 : b]
    if inner.size > 0:
        best = a + 1 + int(np.argmax(inner))
        if y[best] > min(y[a], y[b]):
            return int(best)
    return _log_mid_index(freq, a, b)


def _split_to_target_arcs(
    freq: np.ndarray,
    y: np.ndarray,
    peaks: list[int],
    arc_start: int,
    arc_end: int,
    n_arcs: int,
) -> tuple[list[int], list[int]]:
    """
    峰数不足 n_arcs 时，按对数频率均分当前对数频率跨度最大的一段（Spec 2.1）。
    返回 (peaks, inter_arc_splits)，满足 len(peaks) == n_arcs, len(inter_arc_splits) == n_arcs - 1。
    """
    if n_arcs <= 0:
        return [], []
    if arc_end <= arc_start:
        return [arc_start] * n_arcs, [arc_start] * max(n_arcs - 1, 0)

    # 若没有任何已知峰，直接按对数频率把 [arc_start, arc_end] 均分为 n_arcs 段
    if not peaks:
        log_f = np.log(np.maximum(freq, 1e-30))
        edges = np.linspace(log_f[arc_start], log_f[arc_end], n_arcs + 1)
        bounds = [arc_start]
        for k in range(1, n_arcs):
            idx = arc_start + int(np.argmin(np.abs(log_f[arc_start : arc_end + 1] - edges[k])))
            idx = max(bounds[-1] + 1, min(idx, arc_end - (n_arcs - k)))
            bounds.append(idx)
        bounds.append(arc_end)
        new_peaks = [
            _pick_peak_in_range(y, freq, bounds[k], bounds[k + 1])
            for k in range(n_arcs)
        ]
        return new_peaks, bounds[1:-1]

    cur_peaks = sorted(int(p) for p in peaks if arc_start <= p <= arc_end)
    if not cur_peaks:
        cur_peaks = [_pick_peak_in_range(y, freq, arc_start, arc_end)]

    # 计算当前弧间分界
    inter_splits = [
        _valley_between(y, cur_peaks[i], cur_peaks[i + 1])
        for i in range(len(cur_peaks) - 1)
    ]

    log_f = np.log(np.maximum(freq, 1e-30))
    while len(cur_peaks) < n_arcs:
        bounds = [arc_start] + inter_splits + [arc_end]
        # 找对数频率跨度最大的可分段落（至少宽 2 个间隔）
        best_seg = -1
        best_span = -1.0
        for i in range(len(bounds) - 1):
            a, b = bounds[i], bounds[i + 1]
            if b - a < 2:
                continue
            span = abs(float(log_f[a] - log_f[b]))
            if span > best_span:
                best_span = span
                best_seg = i
        if best_seg < 0:
            # 极端窄谱回退：选点数最多的段
            lengths = [bounds[i + 1] - bounds[i] for i in range(len(bounds) - 1)]
            best_seg = int(np.argmax(lengths))
            a, b = bounds[best_seg], bounds[best_seg + 1]
            if b - a < 2:
                break
        else:
            a, b = bounds[best_seg], bounds[best_seg + 1]

        mid = _log_mid_index(freq, a, b)
        orig_p = cur_peaks[best_seg]
        if a < orig_p < mid:
            p_left = orig_p
            p_right = _pick_peak_in_range(y, freq, mid, b)
        elif mid < orig_p < b:
            p_left = _pick_peak_in_range(y, freq, a, mid)
            p_right = orig_p
        else:
            p_left = _pick_peak_in_range(y, freq, a, mid)
            p_right = _pick_peak_in_range(y, freq, mid, b)

        cur_peaks = cur_peaks[:best_seg] + [p_left, p_right] + cur_peaks[best_seg + 1 :]
        inter_splits = inter_splits[:best_seg] + [mid] + inter_splits[best_seg:]

    return cur_peaks, inter_splits


def detect_arcs(spectrum: Spectrum, n_arcs: Optional[int] = None) -> ArcSplit:
    """
    自动检测半圆弧峰位、弧间分界以及低频扩散尾分界（Spec 2.1）。

    参数：
    - spectrum：阻抗谱（频率从高到低）
    - n_arcs：None 表示按检测结果返回；给定整数时强制分为 n_arcs 个弧
      （峰不够时按对数频率均分最大段，峰太多时合并突出度最小的峰）

    返回：
    - ArcSplit(peaks, splits, has_tail)
    """
    freq = np.asarray(spectrum.freq, dtype=float)
    z = np.asarray(spectrum.z, dtype=np.complex128)
    n = freq.size
    if n == 0:
        return ArcSplit(peaks=[], splits=[], has_tail=False)

    # 防御性保证高到低排序（Spectrum 已保证，兼容鸭子类型输入）
    if n > 1 and not np.all(freq[:-1] >= freq[1:]):
        order = np.argsort(freq)[::-1]
        freq = freq[order]
        z = z[order]

    y_raw = -z.imag
    y = _smooth_trace(y_raw)
    sigma_noise = _local_noise_sigma(y_raw)
    cap_start = first_capacitive_index(z)

    if n_arcs is not None and n_arcs == 0:
        # 仍判断是否有低频上升尾
        has_tail = bool(n >= 4 and y[-1] > y[cap_start] + max(0.03 * float(np.max(y[cap_start:])), 4.0 * float(np.median(sigma_noise))))
        return ArcSplit(peaks=[], splits=[], has_tail=has_tail)

    # 寻峰（仅容抗区内部极值，避免将低频上升尾端点误判为半圆峰）
    raw_peaks, _ = find_peaks(y)
    raw_peaks = raw_peaks[(raw_peaks >= cap_start) & (y[raw_peaks] > 0.0)]

    kept_peaks: list[int] = []
    kept_proms: dict[int, float] = {}

    if raw_peaks.size > 0:
        proms = peak_prominences(y, raw_peaks)[0]
        candidates: list[tuple[int, float]] = []
        for idx_val, prom_val in zip(raw_peaks, proms):
            idx = int(idx_val)
            prom = float(prom_val)
            thresh = max(0.01 * float(y[idx]), 3.0 * float(sigma_noise[idx]))
            if prom >= thresh:
                candidates.append((idx, prom))

        # 若无峰满足阈值，回退到突出度最大的内部正极值，避免被低频尾拉到末端
        if not candidates:
            best_i = int(np.argmax(proms))
            candidates = [(int(raw_peaks[best_i]), float(proms[best_i]))]

        # 按突出度从大到小筛选，保证相邻峰至少间隔 4 个点（Spec 2.1）
        selected: list[tuple[int, float]] = []
        for idx, prom in sorted(candidates, key=lambda item: (item[1], float(y[item[0]])), reverse=True):
            if all(abs(idx - prev_idx) >= 4 for prev_idx, _ in selected):
                selected.append((idx, prom))
        selected.sort(key=lambda item: item[0])
        kept_peaks = [idx for idx, _ in selected]
        kept_proms = {idx: prom for idx, prom in selected}

    # 若完全没有内部极值（例如陡峭扩散尾覆盖了半圆），用非尾端容抗点构造兜底峰
    if not kept_peaks:
        cap_y = y[cap_start:]
        if cap_y.size > 0:
            # 避开末尾连续上升段
            search_end = max(cap_start + 1, n - max(6, n // 4))
            fallback_p = cap_start + int(np.argmax(y[cap_start:search_end]))
            kept_peaks = [int(np.clip(fallback_p, cap_start, max(n - 2, cap_start)))]
            kept_proms = {kept_peaks[0]: 0.0}

    # 先基于当前最末峰判断是否存在低频扩散尾
    has_tail, tail_split = _detect_tail(y, z.real, sigma_noise, kept_peaks[-1], cap_start)

    if n_arcs is None:
        inter_splits = [
            _valley_between(y, kept_peaks[i], kept_peaks[i + 1])
            for i in range(len(kept_peaks) - 1)
        ]
        splits = list(inter_splits)
        if has_tail and tail_split is not None:
            splits.append(tail_split)
        return ArcSplit(peaks=kept_peaks, splits=splits, has_tail=has_tail)

    # 强制分段数 == n_arcs
    target = int(n_arcs)
    if len(kept_peaks) > target:
        # 峰太多：依次合并突出度最小的峰
        while len(kept_peaks) > target:
            drop_idx = min(kept_peaks, key=lambda p: (kept_proms.get(p, 0.0), float(y[p])))
            kept_peaks.remove(drop_idx)
        inter_splits = [
            _valley_between(y, kept_peaks[i], kept_peaks[i + 1])
            for i in range(len(kept_peaks) - 1)
        ]
        has_tail, tail_split = _detect_tail(y, z.real, sigma_noise, kept_peaks[-1], cap_start)
    elif len(kept_peaks) < target:
        arc_end = tail_split if (has_tail and tail_split is not None) else (n - 1)
        kept_peaks, inter_splits = _split_to_target_arcs(
            freq, y, kept_peaks, cap_start, arc_end, target
        )
        if has_tail and tail_split is not None and tail_split <= kept_peaks[-1]:
            tail_split = min(kept_peaks[-1] + 1, n - 2)
    else:
        inter_splits = [
            _valley_between(y, kept_peaks[i], kept_peaks[i + 1])
            for i in range(len(kept_peaks) - 1)
        ]

    splits = list(inter_splits)
    if has_tail and tail_split is not None:
        splits.append(tail_split)
    return ArcSplit(peaks=kept_peaks, splits=splits, has_tail=has_tail)


# ------------------------------------------------------------------ 初值估计（Spec 2.2）
def _estimate_rs(z: np.ndarray, cap_start: int) -> float:
    """高频端第一个容抗点的 Z'；若高频端存在感抗点，取 Z'' 过零处线性插值。"""
    z_real = z.real
    z_imag = z.imag
    if cap_start > 0 and z_imag[cap_start - 1] > 0.0 >= z_imag[cap_start]:
        im0 = float(z_imag[cap_start - 1])
        im1 = float(z_imag[cap_start])
        denom = im0 - im1
        t = im0 / denom if abs(denom) > 1e-30 else 0.5
        rs = float(z_real[cap_start - 1]) + t * (float(z_real[cap_start]) - float(z_real[cap_start - 1]))
    else:
        rs = float(z_real[cap_start]) if cap_start < z_real.size else float(z_real[0])
    return float(np.clip(max(rs, 1e-6), POS_LOWER, POS_UPPER))


def _estimate_cpe_p(freq: np.ndarray, y_neg_imag: np.ndarray, seg_start: int, seg_end: int, peak_idx: int) -> float:
    """
    由峰附近 log|Z''|–log f 翼部斜率估计 CPE 指数 P，限在 [0.6, 1.0]，失败时返回 0.85。
    注：半圆顶点处斜率为 0，因此选取高频侧或低频侧翼部拟合斜率。
    """
    if seg_end - seg_start < 4:
        return 0.85

    # 优先高频侧翼部 [max(seg_start, peak-6) .. peak)，点不足时用低频侧
    candidates = [
        (max(seg_start, peak_idx - 6), peak_idx),
        (peak_idx + 1, min(seg_end + 1, peak_idx + 7)),
    ]
    best_slope: Optional[float] = None
    for lo, hi in candidates:
        if hi - lo < 3:
            continue
        f_sub = freq[lo:hi]
        y_sub = y_neg_imag[lo:hi]
        valid = np.isfinite(f_sub) & np.isfinite(y_sub) & (f_sub > 0.0) & (y_sub > 0.0)
        if int(valid.sum()) < 3:
            continue
        try:
            slope, _ = np.polyfit(np.log10(f_sub[valid]), np.log10(y_sub[valid]), 1)
        except Exception:
            continue
        if np.isfinite(slope) and abs(slope) > 0.05:
            best_slope = float(abs(slope))
            break

    if best_slope is None:
        return 0.85
    return float(np.clip(best_slope, 0.6, 1.0))


def _resolve_segments(
    spectrum: Spectrum,
    n_arcs: int,
    splits: Optional[Union[ArcSplit, Sequence[int]]],
    cap_start: int,
) -> tuple[ArcSplit, list[tuple[int, int]], Optional[int]]:
    """
    根据 splits（None / ArcSplit / 手动分界下标序列）生成：
    - ArcSplit 对象
    - 每个弧的区间 [(start_i, end_i), ...]
    - 尾部起始下标 tail_start（若无尾部则为 None）
    """
    n = spectrum.freq.size
    y_neg = -spectrum.z.imag

    if splits is None:
        arc_split = detect_arcs(spectrum, n_arcs=n_arcs)
    elif isinstance(splits, ArcSplit):
        arc_split = splits
    else:
        manual = sorted(int(np.clip(int(s), cap_start + 1, max(n - 2, cap_start + 1))) for s in splits)
        has_tail = len(manual) >= n_arcs and n_arcs > 0
        # 由分界点反推每段峰位
        bounds = [cap_start] + manual[: max(n_arcs - 1, 0)]
        arc_end = manual[n_arcs - 1] if has_tail else (n - 1)
        bounds.append(arc_end)
        peaks = [
            _pick_peak_in_range(y_neg, spectrum.freq, bounds[i], bounds[i + 1])
            for i in range(n_arcs)
        ]
        arc_split = ArcSplit(peaks=peaks, splits=manual, has_tail=has_tail)

    if n_arcs <= 0:
        tail_start = arc_split.splits[-1] if (arc_split.has_tail and arc_split.splits) else None
        return arc_split, [], tail_start

    # 从 arc_split 构造 n_arcs 个区间
    inter = list(arc_split.splits[: max(n_arcs - 1, 0)])
    tail_start: Optional[int] = None
    if arc_split.has_tail and len(arc_split.splits) >= n_arcs:
        tail_start = int(arc_split.splits[n_arcs - 1])
        arc_end = tail_start
    else:
        arc_end = n - 1

    # 若传入的 ArcSplit 弧数与电路弧数不一致，重新按 n_arcs 对齐
    if len(inter) < n_arcs - 1 or len(arc_split.peaks) < n_arcs:
        arc_split = detect_arcs(spectrum, n_arcs=n_arcs)
        inter = list(arc_split.splits[: max(n_arcs - 1, 0)])
        tail_start = int(arc_split.splits[n_arcs - 1]) if (arc_split.has_tail and len(arc_split.splits) >= n_arcs) else None
        arc_end = tail_start if tail_start is not None else (n - 1)

    edges = [cap_start] + inter + [arc_end]
    segments: list[tuple[int, int]] = []
    for i in range(n_arcs):
        s0 = int(np.clip(edges[i], 0, n - 1))
        s1 = int(np.clip(edges[i + 1], s0, n - 1))
        segments.append((s0, s1))
    return arc_split, segments, tail_start


def initial_guess(
    spectrum: Spectrum,
    circuit: Circuit,
    splits: Optional[Union[ArcSplit, Sequence[int]]] = None,
) -> dict[str, float]:
    """
    按 Spec 2.2 的规则根据分段结果估计等效电路全部参数的初值。

    返回有序字典 `{param_name: value}`（顺序与 circuit.param_names 一致）。
    """
    freq = np.asarray(spectrum.freq, dtype=float)
    z = np.asarray(spectrum.z, dtype=np.complex128)
    n = freq.size
    if n == 0:
        raise ValueError("阻抗谱为空，无法估计初值。")

    y_neg = -z.imag
    cap_start = first_capacitive_index(z)
    n_arcs = len(circuit.arcs)
    arc_split, segments, tail_start = _resolve_segments(spectrum, n_arcs, splits, cap_start)

    values: dict[str, float] = {}
    assigned_elements: set[str] = set()

    # 1. 顶层串联的第一个 R（Rs）
    if circuit.series_resistor is not None:
        rs_elem = circuit.series_resistor
        values[rs_elem.param_names[0]] = _estimate_rs(z, cap_start)
        assigned_elements.add(rs_elem.name)

    # 2. 电感 L
    for l_elem in circuit.inductors:
        if z.imag[0] > 0.0 and freq[0] > 0.0:
            l_val = float(z.imag[0] / (2.0 * np.pi * freq[0]))
        else:
            l_val = 1e-7
        values[l_elem.param_names[0]] = float(np.clip(max(l_val, POS_LOWER), POS_LOWER, POS_UPPER))
        assigned_elements.add(l_elem.name)

    # 3. 各半圆弧的 R 与 Q / C
    for arc, (s0, s1) in zip(circuit.arcs, segments):
        r_span = float(z.real[s1] - z.real[s0])
        if r_span <= 0.0 and s1 > s0:
            seg_re = z.real[s0 : s1 + 1]
            r_span = float(np.max(seg_re) - np.min(seg_re))
        r_arc = float(np.clip(max(r_span, 1e-3), POS_LOWER, POS_UPPER))
        values[arc.resistor.param_names[0]] = r_arc
        assigned_elements.add(arc.resistor.name)

        if arc.index < len(arc_split.peaks) and s0 <= arc_split.peaks[arc.index] <= s1:
            peak_idx = int(arc_split.peaks[arc.index])
        else:
            peak_idx = _pick_peak_in_range(y_neg, freq, s0, s1)
        f_peak = max(float(freq[peak_idx]), 1e-12)

        cap_elem = arc.capacitive
        if cap_elem.symbol == "Q":
            p_val = _estimate_cpe_p(freq, y_neg, s0, s1, peak_idx)
            t_val = 1.0 / (r_arc * (2.0 * np.pi * f_peak) ** p_val)
            values[cap_elem.param_names[0]] = float(np.clip(t_val, POS_LOWER, POS_UPPER))
            values[cap_elem.param_names[1]] = float(np.clip(p_val, EXP_LOWER, EXP_UPPER))
        else:  # "C"
            c_val = 1.0 / (r_arc * 2.0 * np.pi * f_peak)
            values[cap_elem.param_names[0]] = float(np.clip(c_val, POS_LOWER, POS_UPPER))
        assigned_elements.add(cap_elem.name)

    # 4. 扩散元件 W / Wo / Ws
    if circuit.diffusions:
        if tail_start is not None and tail_start < n - 1:
            t0 = tail_start
        else:
            t0 = max(cap_start, n - max(6, n // 5))
        t0 = int(np.clip(t0, 0, max(n - 2, 0)))
        f_tail = freq[t0:]
        z_tail = z[t0:]
        omega_tail = 2.0 * np.pi * np.maximum(f_tail, 1e-12)

        for diff in circuit.diffusions:
            if diff.symbol == "W":
                sigma_arr = np.abs(z_tail.imag) * np.sqrt(omega_tail)
                sigma = float(np.median(sigma_arr)) if sigma_arr.size > 0 else 1.0
                values[diff.param_names[0]] = float(np.clip(max(sigma, 1e-6), POS_LOWER, POS_UPPER))
            else:  # "Wo" or "Ws"
                r_tail = float(z_tail.real[-1] - z_tail.real[0])
                if r_tail <= 0.0 and z_tail.size > 1:
                    r_tail = float(np.max(z_tail.real) - np.min(z_tail.real))
                r_diff = float(np.clip(max(r_tail, 1e-3), POS_LOWER, POS_UPPER))
                f_min_tail = max(float(f_tail[-1]), 1e-12)
                t_diff = float(np.clip(1.0 / (2.0 * np.pi * f_min_tail), POS_LOWER, POS_UPPER))
                values[diff.param_names[0]] = r_diff
                values[diff.param_names[1]] = t_diff
                values[diff.param_names[2]] = 0.5
            assigned_elements.add(diff.name)

    # 5. 其余自定义电路里未归属上述角色的元件（Spec 2.2 末行）
    cap_z = z[cap_start:] if cap_start < n else z
    cap_f = freq[cap_start:] if cap_start < n else freq
    total_span = max(float(np.max(cap_z.real) - np.min(cap_z.real)), 1e-3)
    n_resistors = max(sum(1 for e in circuit.elements if e.symbol == "R"), 1)
    r_default = float(np.clip(max(total_span / n_resistors, 1e-3), POS_LOWER, POS_UPPER))
    global_peak_rel = int(np.argmax(-cap_z.imag)) if cap_z.size > 0 else 0
    f_global_peak = max(float(cap_f[global_peak_rel]), 1e-12)

    for elem in circuit.elements:
        if elem.name in assigned_elements:
            continue
        if elem.symbol == "R":
            values[elem.param_names[0]] = r_default
        elif elem.symbol == "C":
            c_val = 1.0 / (r_default * 2.0 * np.pi * f_global_peak)
            values[elem.param_names[0]] = float(np.clip(c_val, POS_LOWER, POS_UPPER))
        elif elem.symbol == "Q":
            p_val = 0.85
            t_val = 1.0 / (r_default * (2.0 * np.pi * f_global_peak) ** p_val)
            values[elem.param_names[0]] = float(np.clip(t_val, POS_LOWER, POS_UPPER))
            values[elem.param_names[1]] = p_val
        elif elem.symbol == "L":
            values[elem.param_names[0]] = 1e-7
        elif elem.symbol == "W":
            values[elem.param_names[0]] = 1.0
        elif elem.symbol in ("Wo", "Ws"):
            values[elem.param_names[0]] = r_default
            values[elem.param_names[1]] = float(
                np.clip(1.0 / (2.0 * np.pi * max(float(freq[-1]), 1e-12)), POS_LOWER, POS_UPPER)
            )
            values[elem.param_names[2]] = 0.5

    # 按 circuit.param_names 顺序返回
    return {name: float(values[name]) for name in circuit.param_names}


# ------------------------------------------------------------------ 多起点生成（Spec 2.3）
def _clip_params(circuit: Circuit, vec: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(vec, dtype=float), circuit.lower_bounds, circuit.upper_bounds)


def generate_seeds(
    circuit: Circuit,
    base_init: Union[Mapping[str, float], Sequence[float], np.ndarray],
    *,
    warm_start: Optional[Union[Mapping[str, float], Sequence[float], np.ndarray]] = None,
) -> list[np.ndarray]:
    """
    按 Spec 2.3 生成多起点初值列表：
    - 批量暖启动结果（warm_start，若有效）排在第一个
    - 基础初值
    - 各弧 R ×0.5 / ×2
    - 各弧 Q 的 T（及 C）×0.3 / ×3
    - 相邻两弧 R 互换
    - 若含 Wo / Ws，额外生成扩散时间常数与电阻缩放起点
    """
    base = _clip_params(circuit, circuit.params_to_array(base_init))
    seeds: list[np.ndarray] = []

    if warm_start is not None:
        try:
            ws_arr = _clip_params(circuit, circuit.params_to_array(warm_start))
            if np.all(np.isfinite(ws_arr)):
                seeds.append(ws_arr)
        except Exception:
            pass

    seeds.append(base.copy())

    arc_r_indices = [arc.resistor.param_indices[0] for arc in circuit.arcs]
    arc_cap_indices = [arc.capacitive.param_indices[0] for arc in circuit.arcs]

    if arc_r_indices:
        for factor in (0.5, 2.0):
            s = base.copy()
            for idx in arc_r_indices:
                s[idx] *= factor
            seeds.append(_clip_params(circuit, s))

    if arc_cap_indices:
        for factor in (0.3, 3.0):
            s = base.copy()
            for idx in arc_cap_indices:
                s[idx] *= factor
            seeds.append(_clip_params(circuit, s))

    # 相邻两弧 R 互换
    if len(arc_r_indices) >= 2:
        for i in range(len(arc_r_indices) - 1):
            s = base.copy()
            i1, i2 = arc_r_indices[i], arc_r_indices[i + 1]
            s[i1], s[i2] = s[i2], s[i1]
            seeds.append(_clip_params(circuit, s))

    # Wo / Ws 的 R 和 T 初值在有限扩散过渡区可能偏离数量级，增加两个互补缩放起点
    wo_ws_elems = [e for e in circuit.diffusions if e.symbol in ("Wo", "Ws")]
    if wo_ws_elems:
        for r_fac, t_fac in ((0.3, 0.2), (3.0, 5.0)):
            s = base.copy()
            for e in wo_ws_elems:
                s[e.param_indices[0]] *= r_fac
                s[e.param_indices[1]] *= t_fac
            seeds.append(_clip_params(circuit, s))

    # 去重（避免暖启动或等值弧产生重复起点浪费计算）
    unique_seeds: list[np.ndarray] = []
    for s in seeds:
        if not any(np.allclose(s, prev, rtol=1e-6, atol=1e-15) for prev in unique_seeds):
            unique_seeds.append(s)
    return unique_seeds
