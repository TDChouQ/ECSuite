# -*- coding: utf-8 -*-
"""逐圈汇总：容量、比容量、面积容量、库仑效率、能量效率、平均 / 中值电压、极化、保持率。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .model import CellData, with_lead

KIND_CN = {"charge": "充电", "discharge": "放电"}
# 判断“最后一圈的后半圈没跑完”：末电压和此前几圈同方向半圈的末电压比，差得比容差多就算没跑完
TAIL_REF_CYCLES = 5
TAIL_TOL_V = 0.02
TAIL_TOL_FRAC = 0.02            # 占充放电电压范围的比例
PRE_HINT_FRAC = 0.10            # 自动方向下，第一个半圈的容量不到下一圈同方向的这个比例时给提示

CE_MODES = ("auto", "discharge_first", "charge_first")
CE_MODE_LABELS = {
    "auto": "自动（按第一个工步）",
    "discharge_first": "先放电：CE = 充电 / 放电",
    "charge_first": "先充电：CE = 放电 / 充电",
}

# 汇总表的列：内部名 → 中文表头
COLUMNS = {
    "cycle": "圈数",
    "chg_mAh": "充电容量 (mAh)",
    "dchg_mAh": "放电容量 (mAh)",
    "chg_mAh_g": "充电比容量 (mAh/g)",
    "dchg_mAh_g": "放电比容量 (mAh/g)",
    "chg_mAh_cm2": "充电面积容量 (mAh/cm²)",
    "dchg_mAh_cm2": "放电面积容量 (mAh/cm²)",
    "chg_mWh": "充电能量 (mWh)",
    "dchg_mWh": "放电能量 (mWh)",
    "ce": "库仑效率 (%)",
    "ee": "能量效率 (%)",
    "v_chg_avg": "平均充电电压 (V)",
    "v_dchg_avg": "平均放电电压 (V)",
    "hysteresis": "极化 ΔV (V)",
    "v_chg_mid": "中值充电电压 (V)",
    "v_dchg_mid": "中值放电电压 (V)",
    "rev": "可逆容量",
    "retention": "容量保持率 (%)",
    "rate_chg": "充电倍率",
    "rate_dchg": "放电倍率",
    "rate": "倍率",
    "complete": "完整",
}


@dataclass
class CellSettings:
    """每个文件一份，可在界面上改。"""
    name: str = ""
    mass_g: float | None = None
    area_cm2: float | None = None
    ce_mode: str = "auto"
    nominal_mAh_g: float | None = None
    retention_ref: int = 1          # 参考圈（从 1 起）
    rate_label_map: dict = field(default_factory=dict)   # 自动倍率标签 → 用户改的标签
    peak_windows: list | None = None                      # 用户改过的 dQ/dV 峰窗口（PeakWindow 列表）
    color: str = ""                                       # 这个文件在各张图里的颜色（#RRGGBB）；空 = 按顺序自动给

    @classmethod
    def from_cell(cls, cell: CellData) -> "CellSettings":
        return cls(name=cell.name, mass_g=cell.mass_g, nominal_mAh_g=cell.nominal_mAh_g)

    def copy(self, **kw) -> "CellSettings":
        return replace(self, **kw)


def lead_direction(cell: CellData, settings: CellSettings) -> str:
    """CE 方向：返回前半圈方向 'discharge' / 'charge'。"""
    if settings.ce_mode == "discharge_first":
        return "discharge"
    if settings.ce_mode == "charge_first":
        return "charge"
    return cell.first_direction or "charge"


def _pos(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if np.isfinite(x) and x > 0 else None


def step_end_values(cell: CellData) -> tuple[np.ndarray, np.ndarray]:
    """每个工步末的容量（mAh）和能量（mWh）；没有数据点的工步为 0。"""
    cap = np.zeros(len(cell.steps))
    eng = np.zeros(len(cell.steps))
    for k, s in enumerate(cell.steps):
        if s.last_row >= 0:
            cap[k] = abs(float(cell.capacity_mAh[s.last_row]))
            eng[k] = abs(float(cell.energy_mWh[s.last_row]))
    return cap, eng


def half_cycle(cell: CellData, cycle: int, kind: str) -> tuple[np.ndarray, np.ndarray]:
    """某圈（从 0 起）某方向的 (累计容量 mAh, 电压 V)；多个工步（如恒流 + 恒压）首尾相接。"""
    qs, vs, off = [], [], 0.0
    for s in cell.steps:
        if s.cycle != cycle or s.kind != kind or s.first_row < 0:
            continue
        sl = slice(s.first_row, s.last_row + 1)
        q = np.abs(cell.capacity_mAh[sl].astype(float))
        qs.append(q + off)
        vs.append(cell.voltage_V[sl].astype(float))
        off += float(q[-1])
    if not qs:
        return np.zeros(0), np.zeros(0)
    return np.concatenate(qs), np.concatenate(vs)


def _mid_voltage(q: np.ndarray, v: np.ndarray) -> float:
    if len(q) < 2 or q[-1] <= 0:
        return np.nan
    half = q[-1] / 2.0
    k = int(np.searchsorted(q, half))
    k = min(max(k, 1), len(q) - 1)
    q0, q1 = q[k - 1], q[k]
    if q1 == q0:
        return float(v[k])
    return float(v[k - 1] + (v[k] - v[k - 1]) * (half - q0) / (q1 - q0))


def _tail_unfinished(cell: CellData, lead: str, has_c: np.ndarray, has_d: np.ndarray):
    """最后一圈的后半圈是否没跑完（手动停测、测试中途复制文件）。

    文件里没有“工步是否正常结束”的标记，用末电压判断：文件的最后一个带数据的工步是最后一圈的
    后半圈方向时，把它的末电压和此前几圈后半圈的末电压（中位数）比，充电明显没升到、放电明显没降到
    就算没跑完。没跑完时返回 (后半圈方向, 末电压, 参考末电压)，否则返回 None。此前没有完整圈可比时返回 None。"""
    n = len(has_c)
    if n < 2 or not (has_c[-1] and has_d[-1]):
        return None
    second = "charge" if lead == "discharge" else "discharge"
    data_steps = [s for s in cell.steps if s.first_row >= 0]
    last = data_steps[-1]
    if last.kind != second or last.cycle != n - 1:
        return None
    end_v: dict[int, float] = {}
    for s in data_steps:
        if s.kind == second and 0 <= s.cycle < n - 1:
            end_v[s.cycle] = float(cell.voltage_V[s.last_row])        # 每圈后半圈最后一个工步的末电压
    ref = [end_v[c] for c in sorted(end_v) if has_c[c] and has_d[c]][-TAIL_REF_CYCLES:]
    if not ref:
        return None
    ref_v = float(np.median(ref))
    is_cd = np.array([s.kind in ("charge", "discharge") for s in cell.steps], dtype=bool)[cell.step]
    v = cell.voltage_V[is_cd]
    window = float(np.nanmax(v) - np.nanmin(v)) if len(v) else 0.0
    tol = max(TAIL_TOL_V, TAIL_TOL_FRAC * window)
    v_last = float(cell.voltage_V[last.last_row])
    short = v_last < ref_v - tol if second == "charge" else v_last > ref_v + tol
    return (second, v_last, ref_v) if short else None


def capacity_for_plot(df: pd.DataFrame, kind: str, specific: bool) -> np.ndarray:
    """作图用的逐圈容量（kind：'chg' / 'dchg'）：最后一圈没跑完的那半圈不画。"""
    y = df[f"{kind}_mAh_g" if specific else f"{kind}_mAh"].to_numpy(float).copy()
    if len(y) and df.attrs.get("tail_partial") == kind:
        y[-1] = np.nan
    return y


def cycle_summary(cell: CellData, settings: CellSettings | None = None) -> pd.DataFrame:
    """逐圈汇总表（列名见 COLUMNS 的键）。

    手动指定的库仑效率方向和文件第一个工步的方向不一致时，按指定方向重新分圈
    （每圈 = 前半圈方向的工步 + 之后的反方向工步），开头不成圈的工步不计入。"""
    from .rate import step_rates, cycle_rate_labels

    st = settings or CellSettings.from_cell(cell)
    mass = _pos(st.mass_g)
    area = _pos(st.area_cm2)
    lead = lead_direction(cell, st)
    cell = with_lead(cell, lead)
    cap, eng = step_end_values(cell)
    n = cell.n_cycles
    chg = np.zeros(n); dchg = np.zeros(n); e_chg = np.zeros(n); e_dchg = np.zeros(n)
    has_c = np.zeros(n, bool); has_d = np.zeros(n, bool)
    pre = {"charge": 0.0, "discharge": 0.0}          # 第一圈之前、不计入圈的容量
    for k, s in enumerate(cell.steps):
        if s.first_row < 0:
            continue
        if s.cycle < 0:
            if s.kind in pre:
                pre[s.kind] += cap[k]
            continue
        if s.kind == "charge":
            chg[s.cycle] += cap[k]; e_chg[s.cycle] += eng[k]; has_c[s.cycle] = True
        elif s.kind == "discharge":
            dchg[s.cycle] += cap[k]; e_dchg[s.cycle] += eng[k]; has_d[s.cycle] = True

    with np.errstate(divide="ignore", invalid="ignore"):
        if lead == "discharge":
            ce = np.where(dchg > 0, chg / dchg * 100, np.nan)
            rev_mAh = chg.copy()
        else:
            ce = np.where(chg > 0, dchg / chg * 100, np.nan)
            rev_mAh = dchg.copy()
        # 能量效率：电池放出的能量 / 充入的能量（与工步先后无关）
        ee = np.where(e_chg > 0, e_dchg / e_chg * 100, np.nan)
        v_c = np.where(chg > 0, e_chg / chg, np.nan)
        v_d = np.where(dchg > 0, e_dchg / dchg, np.nan)
    complete = has_c & has_d
    notes: list[str] = []
    tail = _tail_unfinished(cell, lead, has_c, has_d)
    if tail is not None:
        complete[-1] = False
        notes.append(f"最后一圈（第 {n} 圈）的{KIND_CN[tail[0]]}没有跑完（末电压 {tail[1]:.3f} V，此前各圈为 {tail[2]:.3f} V），"
                     "这一圈不计入库仑效率、保持率和倍率段。")
    for kind, q in pre.items():
        if q > 0:
            notes.append(f"开头有 {q:.4g} mAh 的{KIND_CN[kind]}在第一次{KIND_CN[lead]}之前，没有计入圈。")
    if st.ce_mode == "auto" and n >= 2:
        q_lead = dchg if lead == "discharge" else chg
        if 0 < q_lead[0] < PRE_HINT_FRAC * q_lead[1]:
            other = "charge" if lead == "discharge" else "discharge"
            notes.append(f"第一个{KIND_CN[lead]}工步的容量只有第 2 圈的 {q_lead[0] / q_lead[1] * 100:.0f}%，可能是测试前的预处理；"
                         f"如果是，请把“库仑效率方向”手动选为“先{KIND_CN[other]}”。")
    ce[~complete] = np.nan
    ee[~complete] = np.nan

    mid_c = np.array([_mid_voltage(*half_cycle(cell, c, "charge")) for c in range(n)]) if n else np.zeros(0)
    mid_d = np.array([_mid_voltage(*half_cycle(cell, c, "discharge")) for c in range(n)]) if n else np.zeros(0)

    rev = rev_mAh / mass if mass else rev_mAh
    rev_valid = np.where(complete | ((lead == "discharge") & has_c) | ((lead == "charge") & has_d), rev, np.nan)
    if tail is not None:
        rev_valid[-1] = np.nan
    ref = want = int(st.retention_ref) - 1
    if not (0 <= ref < n) or not np.isfinite(rev_valid[ref]) or rev_valid[ref] <= 0:
        ref = next((c for c in range(n) if np.isfinite(rev_valid[c]) and rev_valid[c] > 0), -1)
        if ref >= 0:
            why = "超出了圈数范围" if not (0 <= want < n) else "没有可逆容量（不完整）"
            notes.append(f"保持率参考圈设的是第 {want + 1} 圈，这一圈{why}，实际以第 {ref + 1} 圈为 100%。")
    retention = rev_valid / rev_valid[ref] * 100 if ref >= 0 else np.full(n, np.nan)

    rates = step_rates(cell, st)
    lab_c, lab_d, lab = cycle_rate_labels(cell, rates)
    lab_auto = list(lab)
    stale: list[str] = []
    if st.rate_label_map:
        lab = [st.rate_label_map.get(x, x) for x in lab]
        # 改名是按自动标签记的；自动标签变了（改过质量、标称比容量）以后原来的改名就对不上了
        stale = [k for k in st.rate_label_map if k not in set(lab_auto)]
        if stale:
            notes.append("倍率改名没有生效：" + "、".join(f"{k} → {st.rate_label_map[k]}" for k in stale)
                         + "（自动标签已经变了，比如改过质量或标称比容量）。请在“倍率”页重新改名，或点“恢复自动标签”。")

    nan = np.full(n, np.nan)
    df = pd.DataFrame({
        "cycle": np.arange(1, n + 1),
        "chg_mAh": np.where(has_c, chg, np.nan),
        "dchg_mAh": np.where(has_d, dchg, np.nan),
        "chg_mAh_g": np.where(has_c, chg / mass, np.nan) if mass else nan,
        "dchg_mAh_g": np.where(has_d, dchg / mass, np.nan) if mass else nan,
        "chg_mAh_cm2": np.where(has_c, chg / area, np.nan) if area else nan,
        "dchg_mAh_cm2": np.where(has_d, dchg / area, np.nan) if area else nan,
        "chg_mWh": np.where(has_c, e_chg, np.nan),
        "dchg_mWh": np.where(has_d, e_dchg, np.nan),
        "ce": ce,
        "ee": ee,
        "v_chg_avg": v_c,
        "v_dchg_avg": v_d,
        "hysteresis": np.where(complete, v_c - v_d, np.nan),
        "v_chg_mid": mid_c,
        "v_dchg_mid": mid_d,
        "rev": rev_valid,
        "retention": retention,
        "rate_chg": lab_c,
        "rate_dchg": lab_d,
        "rate": lab,
        "rate_auto": lab_auto,          # 未经用户修改的自动标签（不导出）
        "complete": complete,
    })
    df.attrs.update({"lead": lead, "mass_g": mass, "area_cm2": area, "retention_ref": ref + 1 if ref >= 0 else None,
                     "rev_unit": "mAh/g" if mass else "mAh",
                     "rev_kind": "charge" if lead == "discharge" else "discharge",
                     "tail_partial": None if tail is None else ("chg" if tail[0] == "charge" else "dchg"),
                     "pre_mAh": pre, "notes": notes, "rate_renames_stale": stale})
    return df


def overview(cell: CellData, settings: CellSettings, df: pd.DataFrame, at_cycles=(50, 100, 200, 500)) -> dict:
    """总览：首圈效率、最大可逆容量、若干圈的保持率等。"""
    lead = df.attrs.get("lead")
    full = df[df["complete"]]
    out = {
        "文件": settings.name or cell.name,
        "仪器": cell.info.get("仪器", cell.source),
        "活性物质质量 (mg)": round(settings.mass_g * 1000, 5) if _pos(settings.mass_g) else None,
        "电极面积 (cm²)": _pos(settings.area_cm2),
        "CE 方向": "先放电（CE = 充/放）" if lead == "discharge" else "先充电（CE = 放/充）",
        "圈数": int(len(df)),
        "完整圈数": int(len(full)),
        f"首圈库仑效率 (%)": float(df["ce"].iloc[0]) if len(df) and np.isfinite(df["ce"].iloc[0]) else None,
        f"首圈放电容量 ({df.attrs.get('rev_unit')})": _first(df, "dchg_mAh_g" if df.attrs.get("mass_g") else "dchg_mAh"),
        f"首圈充电容量 ({df.attrs.get('rev_unit')})": _first(df, "chg_mAh_g" if df.attrs.get("mass_g") else "chg_mAh"),
        f"最大可逆容量 ({df.attrs.get('rev_unit')})": float(np.nanmax(df["rev"])) if np.isfinite(df["rev"]).any() else None,
        "保持率参考圈": df.attrs.get("retention_ref"),
    }
    for c in at_cycles:
        if c <= len(df):
            r = df["retention"].iloc[c - 1]
            out[f"第 {c} 圈保持率 (%)"] = float(r) if np.isfinite(r) else None
    out["分析提示"] = "".join(df.attrs.get("notes", []))
    out["读取提示"] = "；".join(cell.warnings)
    return out


def _first(df, col):
    if not len(df):
        return None
    v = df[col].iloc[0]
    return float(v) if np.isfinite(v) else None
