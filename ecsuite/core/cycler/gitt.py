# -*- coding: utf-8 -*-
"""
GITT（恒电流间歇滴定）扩散系数，Weppner–Huggins 简化式：

    D = 4 / (π τ) · L² · (ΔEs / ΔEt)²

τ：脉冲时长（s）；ΔEs：相邻两次弛豫末的稳态电压差；ΔEt：脉冲期间的电压变化（扣除 IR 降）；
L：扩散长度（cm）。L 的三种给法：
  electrode  L = m / (ρ S) = m V_M / (M S)   （活性物质质量 m、密度 ρ 或 摩尔质量 M + 摩尔体积 V_M、电极面积 S）
  particle   L = r / 3                       （球形颗粒，半径 r）
  direct     直接给 L
适用条件 τ ≪ L²/D。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .analysis import half_cycle
from .model import CellData

KIND_LABELS = {"charge": "充电", "discharge": "放电"}


@dataclass
class GittSettings:
    max_pulse_h: float = 4.0            # 超过这个时长的充放电工步不算脉冲
    min_run: int = 3                    # 至少这么多个同方向的脉冲连在一起才算滴定
    dEt_method: str = "endpoints"       # 'endpoints'：脉冲首末点；'sqrt'：E–√t 线性拟合
    fit_lo: float = 0.1                 # √t 拟合窗口（脉冲时间的比例）
    fit_hi: float = 0.9
    length_mode: str = "electrode"      # 'electrode' | 'particle' | 'direct'
    mass_g: float | None = None
    density_g_cm3: float | None = None
    molar_mass_g_mol: float | None = None
    molar_volume_cm3_mol: float | None = None
    area_cm2: float | None = None
    radius_um: float | None = None
    length_cm: float | None = None
    kinds: tuple = ("discharge", "charge")
    cycles: tuple | None = None         # 只看这些圈（从 1 起）；None = 全部

    def diffusion_length_cm(self) -> tuple[float | None, str]:
        """返回 (L, 说明)；参数不够时 L 为 None，说明里写缺什么。"""
        if self.length_mode == "direct":
            if self.length_cm and self.length_cm > 0:
                return float(self.length_cm), f"L = {_um(self.length_cm)}（直接输入）"
            return None, "请填写扩散长度 L"
        if self.length_mode == "particle":
            if self.radius_um and self.radius_um > 0:
                L = self.radius_um * 1e-4 / 3
                return L, f"L = {_um(L)}（r/3，r = {self.radius_um:g} µm）"
            return None, "请填写颗粒半径 r"
        m, S = self.mass_g, self.area_cm2
        if not (m and m > 0):
            return None, "请填写活性物质质量"
        if not (S and S > 0):
            return None, "请填写电极面积 S"
        if self.density_g_cm3 and self.density_g_cm3 > 0:
            L = m / (self.density_g_cm3 * S)
            return L, f"L = {_um(L)}（m/(ρS)，ρ = {self.density_g_cm3:g} g/cm³）"
        if self.molar_mass_g_mol and self.molar_volume_cm3_mol and self.molar_mass_g_mol > 0 and self.molar_volume_cm3_mol > 0:
            L = m * self.molar_volume_cm3_mol / (self.molar_mass_g_mol * S)
            return L, (f"L = {_um(L)}（m·V_M/(M·S)，M = {self.molar_mass_g_mol:g} g/mol，"
                       f"V_M = {self.molar_volume_cm3_mol:g} cm³/mol）")
        return None, "请填写密度 ρ，或摩尔质量 M 和摩尔体积 V_M"


def _um(length_cm: float) -> str:
    return f"{length_cm * 1e4:.4g} µm"


@dataclass
class Pulse:
    cycle: int          # 从 1 起
    kind: str
    pulse_step: int
    rest_step: int
    prev_rest_step: int | None


def find_pulses(cell: CellData, st: GittSettings) -> list[Pulse]:
    """脉冲：时长 ≤ max_pulse_h 的充放电工步，后面紧跟一个时长不短于它的静置工步。

    “紧跟”“前一个”都只看有数据点的工步：没有数据点的工步（循环、跳转之类的控制工步）不占时间，跳过。

    滴定是同一个方向的脉冲一个接一个（中间只隔静置）。普通循环里“短的充放电 + 更长的静置”
    （高倍率循环常见）是充、放交替的，不算：同方向连着不到 min_run 个的不要。"""
    steps = cell.steps
    data = [k for k, s in enumerate(steps) if s.first_row >= 0]
    runs: list[list[Pulse]] = []            # 连在一起的同方向脉冲
    last_kind, last_was_pulse = None, False
    for j, k in enumerate(data):
        s = steps[k]
        if s.kind not in ("charge", "discharge"):
            continue
        pulse = None
        if j + 1 < len(data) and steps[data[j + 1]].kind == "rest":
            tau = _duration(cell, s)
            if 0 < tau <= st.max_pulse_h * 3600 and _duration(cell, steps[data[j + 1]]) >= tau:
                k_prev = data[j - 1] if j > 0 else None
                pulse = Pulse(s.cycle + 1, s.kind, k, data[j + 1],
                              k_prev if k_prev is not None and steps[k_prev].kind == "rest" else None)
        if pulse is not None:
            if last_was_pulse and last_kind == s.kind:
                runs[-1].append(pulse)
            else:
                runs.append([pulse])
        last_kind, last_was_pulse = s.kind, pulse is not None
    out = []
    for run in runs:
        if len(run) < st.min_run:
            continue
        out += [p for p in run if p.kind in st.kinds and (not st.cycles or p.cycle in st.cycles)]
    return out


def _step_time(cell: CellData, s) -> np.ndarray:
    """工步内各点的工步时间（s，从工步开始算）。

    用仪器记录的工步时间，不用测试时间：新威文件的测试时间取自电脑时钟，暂停、对时都会算进去，
    落在脉冲里会让 τ 和 √t 拟合出错。工步时间不可用（有空值或倒退）时才退回到测试时间之差。"""
    sl = slice(s.first_row, s.last_row + 1)
    t = cell.step_time_s[sl].astype(float)
    if np.isfinite(t).all() and (len(t) < 2 or bool((np.diff(t) >= 0).all())):
        return t
    t0 = float(t[0]) if np.isfinite(t[0]) else 0.0
    return cell.time_s[sl].astype(float) - float(cell.time_s[s.first_row]) + t0


def _duration(cell: CellData, s) -> float:
    """工步时长（s）：工步最后一个点的工步时间。"""
    if s.first_row < 0:
        return 0.0
    return float(_step_time(cell, s)[-1])


COLUMNS = ["序号", "圈数", "方向", "开始时间 (h)", "τ (s)", "电流 (mA)", "E0 (V)", "Es (V)", "脉冲末电压 (V)",
           "ΔEs (V)", "ΔEt (V)", "√t 拟合 R²", "IR 降 (V)", "欧姆内阻 (Ω)", "过电位 (V)",
           "比容量 (mAh/g)", "D (cm²/s)", "log10 D", "L²/D (s)", "备注"]


def gitt_table(cell: CellData, st: GittSettings) -> tuple[pd.DataFrame, str]:
    """每次滴定一行。返回 (表, 说明)。"""
    L, L_note = st.diffusion_length_cm()
    mass = st.mass_g if st.mass_g and st.mass_g > 0 else None
    rows = []
    pulses = find_pulses(cell, st)
    # 半圈累计容量：按圈缓存
    cum_cache: dict = {}
    for n, p in enumerate(pulses, 1):
        s = cell.steps[p.pulse_step]
        r = cell.steps[p.rest_step]
        sl = slice(s.first_row, s.last_row + 1)
        v = cell.voltage_V[sl].astype(float)
        t = _step_time(cell, s)
        tau = float(t[-1])
        cur = float(np.median(cell.current_mA[sl]))
        e0 = float(cell.voltage_V[cell.steps[p.prev_rest_step].last_row]) if p.prev_rest_step is not None else np.nan
        es = float(cell.voltage_V[r.last_row])
        notes = []
        if not np.isfinite(e0):
            notes.append("前面没有静置，没有 E0")
        dEs = abs(es - e0) if np.isfinite(e0) else np.nan
        r2 = np.nan
        if st.dEt_method == "sqrt":
            m = (t >= st.fit_lo * tau) & (t <= st.fit_hi * tau)
            if m.sum() >= 3:
                x = np.sqrt(t[m])
                coef = np.polyfit(x, v[m], 1)
                fit = np.polyval(coef, x)
                ss = float(np.sum((v[m] - v[m].mean()) ** 2))
                r2 = 1 - float(np.sum((v[m] - fit) ** 2)) / ss if ss > 0 else np.nan
                dEt = abs(coef[0]) * np.sqrt(tau)
            else:
                dEt = np.nan
                notes.append("拟合窗口内数据点不足")
        else:
            dEt = abs(float(v[-1] - v[0])) if len(v) >= 2 else np.nan
        ir = abs(float(v[0]) - e0) if np.isfinite(e0) else np.nan
        R_ohm = ir / abs(cur) * 1000 if np.isfinite(ir) and cur != 0 else np.nan
        eta = abs(float(v[-1]) - es)

        key = (p.cycle, p.kind)
        if key not in cum_cache:
            cum_cache[key] = _step_end_cum(cell, p.cycle - 1, p.kind)
        q_end = cum_cache[key].get(p.pulse_step, np.nan)
        cap = q_end / mass if mass else np.nan

        D = np.nan
        if L is None:
            pass
        elif not np.isfinite(e0):
            pass
        elif not (np.isfinite(dEs) and dEs > 0):
            notes.append("ΔEs ≤ 0")
        elif not (np.isfinite(dEt) and dEt > 0):
            notes.append("ΔEt ≤ 0")
        else:
            D = 4.0 / (np.pi * tau) * L ** 2 * (dEs / dEt) ** 2
        l2d = L ** 2 / D if (L is not None and np.isfinite(D) and D > 0) else np.nan
        if np.isfinite(l2d) and l2d < 5 * tau:
            notes.append("τ 与 L²/D 相近（不满足 τ≪L²/D），仅供参考")
        rows.append([n, p.cycle, KIND_LABELS[p.kind], float(cell.time_s[s.first_row]) / 3600, tau, cur, e0, es,
                     float(v[-1]), dEs, dEt, r2, ir, R_ohm, eta, cap, D,
                     np.log10(D) if np.isfinite(D) and D > 0 else np.nan, l2d, "；".join(notes)])
    df = pd.DataFrame(rows, columns=COLUMNS)
    if not pulses:
        note = ("没有找到 GITT 脉冲（充放电工步后面紧跟不短于它的静置，脉冲不超过 %g 小时，"
                "并且同方向至少连着 %d 个）。" % (st.max_pulse_h, st.min_run))
    elif L is None:
        note = f"找到 {len(pulses)} 个脉冲；{L_note}，才能计算扩散系数。"
    else:
        note = f"找到 {len(pulses)} 个脉冲；{L_note}；ΔEt 取法：{'E–√t 拟合' if st.dEt_method == 'sqrt' else '脉冲首末点'}。"
    df.attrs["note"] = note
    df.attrs["L_cm"] = L
    return df, note


def _step_end_cum(cell: CellData, cycle0: int, kind: str) -> dict:
    """某圈某方向：工步号 → 该工步结束时的半圈累计容量（mAh）。"""
    out, acc = {}, 0.0
    for k, s in enumerate(cell.steps):
        if s.cycle != cycle0 or s.kind != kind or s.first_row < 0:
            continue
        acc += abs(float(cell.capacity_mAh[s.last_row]))
        out[k] = acc
    return out


def voltage_time(cell: CellData, max_points: int = 20000) -> tuple[np.ndarray, np.ndarray]:
    """GITT 全程图用：电压–时间（h），点太多时等间隔抽取。"""
    stride = max(1, len(cell.time_s) // max_points)
    return cell.time_s[::stride] / 3600, cell.voltage_V[::stride]
