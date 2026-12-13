# -*- coding: utf-8 -*-
"""充放电分析：合成数据的单元测试 + 真实文件对照（缺数据时跳过）。

真实数据（不进仓库）：
  <ECSUITE_REF>/LAND_sample/*.cex、<ECSUITE_REF>/LAND_dll_ref/<名字>.step.csv（蓝电 DLL 读出的工步表）
  <ECSUITE_REF>/Neware_sample/*.ndax
"""
import csv
import os
import zipfile
from pathlib import Path

import numpy as np
import pytest

from ecsuite.core.cycler import CellData, StepInfo, load_cell
from ecsuite.core.cycler.analysis import CellSettings, capacity_for_plot, cycle_summary
from ecsuite.core.cycler.curves import (DqdvSettings, PeakSettings, PeakWindow, detect_peak_windows, dqdv,
                                        dqdv_heatmap, parse_cycles, quick_cycles, track_peaks)
from ecsuite.core.cycler.export import heatmap_table, peak_windows_table, peaks_table, rate_table, summary_table
from ecsuite.core.cycler.gitt import GittSettings, gitt_table
from ecsuite.core.cycler.project import AnalysisOptions, analyze
from ecsuite.core.cycler.rate import cc_current, rate_segments

REF_ROOT = Path(os.environ.get("ECSUITE_REF", Path(__file__).resolve().parents[2] / "ref"))
LAND_DIR = REF_ROOT / "LAND_sample"
DLL_DIR = REF_ROOT / "LAND_dll_ref"
NEWARE_DIR = REF_ROOT / "Neware_sample"


# ------------------------------------------------------------------ 合成电池
class Builder:
    """按工步拼出 CellData。每个工步给电压序列和工步内累计容量序列。"""

    def __init__(self, mass_g=0.001, nominal=372.0):
        self.cols = {k: [] for k in ("t", "st", "v", "i", "q", "e", "step")}
        self.steps = []
        self.t = 0.0
        self.mass, self.nominal = mass_g, nominal

    def add(self, kind, v, q=None, current=0.0, dt=10.0, rate=None):
        v = np.asarray(v, float)
        n = len(v)
        q = np.zeros(n) if q is None else np.asarray(q, float)
        k = len(self.steps)
        first = len(self.cols["t"])
        st = np.arange(n) * dt + dt
        e = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(q)) * (v[1:] + v[:-1]) / 2)])
        sign = 1.0 if kind == "charge" else (-1.0 if kind == "discharge" else 0.0)
        for name, arr in (("t", self.t + st), ("st", st), ("v", v), ("i", np.full(n, sign * abs(current))),
                          ("q", q), ("e", e), ("step", np.full(n, k))):
            self.cols[name].extend(arr.tolist())
        self.t += n * dt
        self.steps.append(StepInfo(k, kind, kind, first_row=first, last_row=first + n - 1, set_rate_C=rate))
        return self

    def rest(self, v, n=5, dt=10.0):
        return self.add("rest", np.full(n, v), dt=dt)

    def cell(self, name="synthetic"):
        c = self.cols
        return CellData(name, name + ".cex", "land", np.array(c["t"]), np.array(c["st"]), np.array(c["v"]),
                        np.array(c["i"]), np.array(c["q"]), np.array(c["e"]), np.array(c["step"], np.int64),
                        self.steps, mass_g=self.mass, nominal_mAh_g=self.nominal)


PEAKS = [(0.20, 0.010, 0.4), (0.10, 0.008, 0.6)]       # (中心 V, 宽度 s, 权重)


def q_of_v(v, cap, peaks=PEAKS, shift=0.0):
    """放电：电压降低、容量增加。Q(V) = cap·Σ w·σ((V0−V)/s)，dQ/dV 的峰在 V0。"""
    out = np.zeros_like(v)
    for v0, s, w in peaks:
        out += w / (1 + np.exp(-((v0 + shift) - v) / s))
    return cap * out


def dqdv_exact(v, cap, peaks=PEAKS, shift=0.0):
    out = np.zeros_like(v)
    for v0, s, w in peaks:
        x = np.exp(-((v0 + shift) - v) / s)
        out += w * x / (s * (1 + x) ** 2)
    return cap * out


def add_cycle(b, cap_d, cap_c, first="discharge", rate_d=None, rate_c=None, shift=0.0, cv_extra=0.0, n=600):
    vd = np.linspace(1.0, 0.01, n)
    vc = vd[::-1]
    qd = q_of_v(vd, 1.0, shift=shift); qd = (qd - qd[0]) / (qd[-1] - qd[0]) * cap_d    # 末点正好是 cap
    qc = q_of_v(vc, 1.0, shift=shift); qc = (qc[0] - qc) / (qc[0] - qc[-1]) * cap_c
    order = [("discharge", vd, qd, rate_d), ("charge", vc, qc, rate_c)]
    if first == "charge":
        order = order[::-1]
    for kind, v, q, r in order:
        b.add(kind, v, q, current=0.2 * (r or 0.1) * 3.72, rate=r)
        if kind == "charge" and cv_extra:
            b.add("charge", np.full(20, v[-1]), np.linspace(0, cv_extra, 20), current=0.05, rate=r)
        b.rest(v[-1])
    return b


# ------------------------------------------------------------------ 圈和库仑效率
def test_cycles_and_ce_discharge_first_with_cccv():
    b = Builder()
    b.rest(1.0)
    for k in range(4):
        add_cycle(b, cap_d=0.40 if k == 0 else 0.35, cap_c=0.33, cv_extra=0.01)
    cell = b.cell()
    assert cell.first_direction == "discharge" and cell.n_cycles == 4
    df = cycle_summary(cell, CellSettings.from_cell(cell))
    # 恒流 + 恒压两个充电工步的容量要加在一起
    np.testing.assert_allclose(df["chg_mAh"], 0.34, rtol=1e-6)
    np.testing.assert_allclose(df["ce"].iloc[0], 0.34 / 0.40 * 100, rtol=1e-6)
    np.testing.assert_allclose(df["ce"].iloc[1:], 0.34 / 0.35 * 100, rtol=1e-6)
    assert df.attrs["lead"] == "discharge" and df.attrs["rev_kind"] == "charge"
    np.testing.assert_allclose(df["rev"], 0.34 / 0.001, rtol=1e-6)        # 可逆容量取充电，mAh/g
    # 手动改成“先充电”：CE = 放电/充电
    df2 = cycle_summary(cell, CellSettings.from_cell(cell).copy(ce_mode="charge_first"))
    np.testing.assert_allclose(df2["ce"].iloc[1], 0.35 / 0.34 * 100, rtol=1e-6)
    # 能量效率总是 放电能量/充电能量
    assert (df["ee"].dropna() < 100).all()


def test_cycles_charge_first_and_retention():
    b = Builder()
    for k in range(5):
        add_cycle(b, cap_d=0.30 - 0.01 * k, cap_c=0.32 - 0.01 * k, first="charge")
    cell = b.cell()
    assert cell.first_direction == "charge" and cell.n_cycles == 5
    st = CellSettings.from_cell(cell).copy(retention_ref=2)
    df = cycle_summary(cell, st)
    np.testing.assert_allclose(df["ce"].iloc[0], 0.30 / 0.32 * 100, rtol=1e-6)
    assert df.attrs["rev_kind"] == "discharge"
    np.testing.assert_allclose(df["retention"].iloc[1], 100.0)
    np.testing.assert_allclose(df["retention"].iloc[4], 0.26 / 0.29 * 100, rtol=1e-6)


def test_manual_ce_direction_regroups_cycles():
    """化成前先放了一小段：手动选“先充电”后按 充电→放电 分圈，开头那段放电不计入。"""
    b = Builder()
    v = np.linspace(1.0, 0.01, 50)
    b.rest(1.0)
    b.add("discharge", np.linspace(1.0, 0.9, 20), np.linspace(0, 0.004, 20), current=0.07)
    caps = [(0.40, 0.36)] + [(0.3600, 0.3582)] * 4                  # (充电, 放电)：首效 90%，之后 99.5%
    for qc, qd in caps:
        b.add("charge", v[::-1], np.linspace(0, qc, 50), current=0.07)
        b.add("discharge", v, np.linspace(0, qd, 50), current=0.07)
    cell = b.cell()
    assert cell.first_direction == "discharge" and cell.n_cycles == 6

    auto = cycle_summary(cell)                                       # 自动：按文件顺序分圈，但要给提示
    assert len(auto) == 6 and any("先充电" in n for n in auto.attrs["notes"])

    st = CellSettings.from_cell(cell).copy(ce_mode="charge_first")
    df = cycle_summary(cell, st)
    assert len(df) == 5 and df["complete"].all() and df.attrs["lead"] == "charge"
    np.testing.assert_allclose(df["ce"], [90.0] + [99.5] * 4, rtol=1e-9)
    np.testing.assert_allclose(df["chg_mAh"], [c for c, _ in caps])
    np.testing.assert_allclose(df["retention"], [100.0] + [0.3582 / 0.36 * 100] * 4)
    assert df.attrs["pre_mAh"]["discharge"] == pytest.approx(0.004)
    assert any("没有计入圈" in n for n in df.attrs["notes"])
    assert cell.n_cycles == 6 and cell.steps[1].cycle == 0           # 读进来的数据不被改动

    r = analyze(cell, st, AnalysisOptions(cycles_text="1,2"))
    assert r.cell.n_cycles == 5 and "没有计入圈" in r.overview["分析提示"]
    c1 = [c for c in r.curves if c.cycle == 1 and c.kind == "charge"][0]
    assert c1.x[-1] == pytest.approx(0.40 / 0.001)                   # 曲线的圈号和汇总表一致
    # 选回和文件一致的方向：和自动完全一样
    same = cycle_summary(cell, CellSettings.from_cell(cell).copy(ce_mode="discharge_first"))
    np.testing.assert_allclose(same["ce"], auto["ce"])


def _tail_cell(frac, n_full=5, first="discharge"):
    """n_full 个完整圈 + 最后一圈（后半圈只跑了 frac）。"""
    b = Builder()
    for _ in range(n_full):
        add_cycle(b, 0.36, 0.35, first=first, rate_d=0.2, rate_c=0.2, n=200)
    vd = np.linspace(1.0, 0.01, 200)
    halves = {"discharge": (vd, 0.36), "charge": (vd[::-1], 0.35)}
    second = "charge" if first == "discharge" else "discharge"
    v1, q1 = halves[first]
    b.add(first, v1, np.linspace(0, q1, 200), current=0.07, rate=0.2)
    v2, q2 = halves[second]
    m = max(3, int(round(200 * frac)))
    b.add(second, v2[:m], np.linspace(0, q2 * frac, m), current=0.07, rate=0.2)
    return b.cell()


@pytest.mark.parametrize("first", ["discharge", "charge"])
def test_unfinished_last_cycle_is_not_complete(first):
    cell = _tail_cell(0.3, first=first)
    df = cycle_summary(cell)
    assert len(df) == 6 and list(df["complete"]) == [True] * 5 + [False]
    kind = "chg" if first == "discharge" else "dchg"
    assert df.attrs["tail_partial"] == kind and any("没有跑完" in n for n in df.attrs["notes"])
    for col in ("ce", "ee", "rev", "retention", "hysteresis"):
        assert np.isnan(df[col].iloc[-1]) and df[col].iloc[:-1].notna().all(), col
    assert df[f"{kind}_mAh"].iloc[-1] == pytest.approx((0.35 if kind == "chg" else 0.36) * 0.3)   # 数值本身保留
    assert np.isnan(capacity_for_plot(df, kind, False)[-1])                    # 但不画
    other = "dchg" if kind == "chg" else "chg"
    assert np.isfinite(capacity_for_plot(df, other, False)).all()
    seg = rate_segments(df).segments
    assert seg["圈数"].sum() == 5                                              # 不进倍率段统计
    r = analyze(cell, CellSettings.from_cell(cell), AnalysisOptions())
    assert list(summary_table(r)["完整"])[-2:] == ["是", "否（未跑完）"]
    assert "没有跑完" in r.overview["分析提示"]


def test_finished_or_half_last_cycle_keeps_old_meaning():
    df = cycle_summary(_tail_cell(1.0))                    # 末圈跑完了：照常算
    assert df["complete"].all() and df.attrs["tail_partial"] is None and not df.attrs["notes"]
    b = Builder()
    for _ in range(3):
        add_cycle(b, 0.36, 0.35, n=100)
    b.add("discharge", np.linspace(1, 0.3, 30), np.linspace(0, 0.1, 30), current=0.07)
    df = cycle_summary(b.cell())                           # 末圈只有前半圈：本来就不完整，不另外提示
    assert list(df["complete"]) == [True] * 3 + [False] and df.attrs["tail_partial"] is None
    # 只有一圈、没有可比的圈：不判断
    b = Builder()
    add_cycle(b, 0.36, 0.35, n=100)
    assert cycle_summary(b.cell())["complete"].all()


# ------------------------------------------------------------------ 倍率
def _rate_cell(plan, first_rates=None):
    b = Builder()
    for r, n in plan:
        for _ in range(n):
            add_cycle(b, 0.35 * (1 - 0.1 * r), 0.35 * (1 - 0.1 * r), rate_d=r, rate_c=r, n=100)
    return b.cell()


def test_rate_detection_with_formation_and_recovery():
    cell = _rate_cell([(0.05, 2), (0.1, 5), (0.2, 5), (0.5, 5), (1.0, 5), (0.1, 5)])
    df = cycle_summary(cell)
    res = rate_segments(df)
    assert res.is_rate_test
    assert list(res.segments["倍率"]) == ["0.05C", "0.1C", "0.2C", "0.5C", "1C", "0.1C"]
    assert list(res.segments["圈数"]) == [2, 5, 5, 5, 5, 5]
    np.testing.assert_allclose(res.segments["恢复率 (%)"].iloc[-1], 100.0, rtol=1e-6)
    # 改标签只改名字
    st = CellSettings.from_cell(cell).copy(rate_label_map={"0.1C": "37 mA/g"})
    df2 = cycle_summary(cell, st)
    assert rate_segments(df2).segments["倍率"].iloc[1] == "37 mA/g"
    assert df2["rate_auto"].iloc[2] == "0.1C"


def test_constant_rate_after_formation_is_not_rate_test():
    res = rate_segments(cycle_summary(_rate_cell([(0.1, 3), (0.5, 30)])))
    assert not res.is_rate_test and "化成" in res.note


def test_rate_note_formation_and_short_rate_tests():
    """倍率说明：每个倍率只有 1 圈也是倍率测试；化成可以不止 3 圈；不能写出“前 0 圈为化成”。"""
    res = rate_segments(cycle_summary(_rate_cell([(0.1, 1), (0.2, 1), (0.5, 1)])))
    assert res.is_rate_test and "3 段" in res.note
    res = rate_segments(cycle_summary(_rate_cell([(0.05, 2), (0.1, 2), (1.0, 20)])))
    assert not res.is_rate_test and res.note.startswith("前 4 圈为化成（0.05C、0.1C），之后为 1C 恒定倍率循环")
    res = rate_segments(cycle_summary(_rate_cell([(0.1, 3), (0.2, 3), (0.5, 3), (1.0, 3), (0.5, 40)])))
    assert res.is_rate_test                                          # 倍率测试之后接长循环：仍是倍率测试
    df = cycle_summary(_rate_cell([(0.1, 11)]))
    res = rate_segments(df, labels=["0.1C"] * 5 + [""] + ["0.1C"] * 5)   # 同一倍率被隔成两段
    assert not res.is_rate_test and len(res.segments) == 2
    assert "化成" not in res.note and "隔成 2 段" in res.note
    assert rate_segments(df.iloc[:0]).note == "没有完整的充放电圈。"


def test_retention_reference_fallback_is_reported():
    cell = _rate_cell([(0.1, 5)])
    ok = cycle_summary(cell, CellSettings.from_cell(cell).copy(retention_ref=2))
    assert ok.attrs["retention_ref"] == 2 and not ok.attrs["notes"]
    df = cycle_summary(cell, CellSettings.from_cell(cell).copy(retention_ref=99))
    assert df.attrs["retention_ref"] == 1
    assert any("第 99 圈" in n and "超出了圈数范围" in n and "第 1 圈" in n for n in df.attrs["notes"])
    tail = _tail_cell(0.3)                                           # 第 6 圈没跑完：不能当参考圈
    df = cycle_summary(tail, CellSettings.from_cell(tail).copy(retention_ref=6))
    assert df.attrs["retention_ref"] == 1 and any("第 6 圈" in n and "不完整" in n for n in df.attrs["notes"])


def test_exported_tables_carry_units():
    cell = _rate_cell([(0.1, 3), (0.2, 3), (0.5, 3)])
    r = analyze(cell, CellSettings.from_cell(cell), AnalysisOptions())
    seg = rate_table(r)
    assert {"平均可逆容量 (mAh/g)", "标准差 (mAh/g)", "最后一圈容量 (mAh/g)"} <= set(seg.columns)
    np.testing.assert_allclose(seg["平均可逆容量 (mAh/g)"], r.rate.segments["平均可逆容量"])
    assert r.peak_windows and all(c == "圈数" or c.endswith("(V)") or c.endswith("峰高 (mAh/g/V)")
                                  for c in peaks_table(r).columns)
    assert "参考圈峰高 (mAh/g/V)" in peak_windows_table(r).columns
    h = next(x for x in r.heatmaps.values() if x is not None)
    assert "|dQ/dV| (mAh/g/V)" in heatmap_table(h, "mAh/g/V").columns[0]
    r2 = analyze(cell, CellSettings.from_cell(cell).copy(mass_g=None), AnalysisOptions())     # 没有质量：单位是 mAh
    assert "平均可逆容量 (mAh)" in rate_table(r2).columns


def test_rate_from_current_and_different_charge_discharge():
    b = Builder(mass_g=0.002, nominal=372)
    vd = np.linspace(1, 0.01, 50)
    for _ in range(3):
        b.add("discharge", vd, np.linspace(0, 0.6, 50), current=0.5 * 0.002 * 372)      # 0.5C
        b.add("charge", vd[::-1], np.linspace(0, 0.6, 50), current=0.2 * 0.002 * 372)   # 0.2C
    df = cycle_summary(b.cell())
    assert list(df["rate"]) == ["充0.2C/放0.5C"] * 3
    b.mass = None
    assert cycle_summary(b.cell())["rate_dchg"].iloc[0] == "0.372 mA"


@pytest.mark.parametrize("mass,nominal,unit", [(None, None, "mA"), (0.0011, None, "mA/g"), (0.0011, 372.0, "C")])
def test_rate_from_current_ignores_small_current_jitter(mass, nominal, unit):
    """没有程序倍率时按实测电流定标签：同一倍率的电流有千分之几的起伏，不能拆成很多段。"""
    rng = np.random.default_rng(1)
    b = Builder(mass_g=mass, nominal=nominal)
    v = np.linspace(1, 0.01, 40)
    plan = [0.0731] * 20 + [0.1462] * 5                              # mA：20 圈小电流 + 5 圈大一倍
    for cur in plan:
        for kind, vv in (("discharge", v), ("charge", v[::-1])):
            b.add(kind, vv, np.linspace(0, 0.3, 40), current=cur * (1 + rng.uniform(-0.005, 0.005)))
    df = cycle_summary(b.cell())
    labels = list(dict.fromkeys(df["rate"]))
    assert len(labels) == 2 and all("/" not in x.replace("mA/g", "") for x in labels), labels
    assert all(x.endswith(unit) for x in labels)
    seg = rate_segments(df).segments
    assert list(seg["圈数"]) == [20, 5]


def test_rate_from_current_uses_constant_current_part_of_cccv_step():
    """没有程序倍率的恒流恒压工步：恒压段的点再多，倍率也按恒流段的电流定。"""
    i_cc = 0.372                                                     # 1 mg × 372 mAh/g → 1C
    for n_cc, n_cv in ((40, 400), (5, 1000), (200, 0)):
        cur = np.r_[np.full(n_cc, i_cc), i_cc * np.exp(-np.arange(1, n_cv + 1) / 80.0)]
        assert cc_current(cur) == pytest.approx(i_cc, rel=0.02), (n_cc, n_cv)
        assert cc_current(-cur) == pytest.approx(i_cc, rel=0.02)
    spike = np.r_[0.9, np.full(50, i_cc), i_cc * np.exp(-np.arange(1, 301) / 80.0)]   # 工步开头一个尖峰
    assert cc_current(spike) == pytest.approx(i_cc)
    assert cc_current(np.zeros(5)) is None and cc_current(np.array([0.0, 0.2])) == pytest.approx(0.2)

    b = Builder(mass_g=0.001, nominal=372.0)
    n_cc, n_cv = 40, 400
    for _ in range(3):
        b.add("discharge", np.linspace(4.2, 3.0, 200), np.linspace(0, 0.36, 200), current=i_cc)
        b.add("charge", np.r_[np.linspace(3.0, 4.2, n_cc), np.full(n_cv, 4.2)], np.linspace(0, 0.36, n_cc + n_cv),
              current=i_cc)
    cell = b.cell()
    for s in cell.steps:
        if s.kind == "charge":
            cell.current_mA[s.first_row:s.last_row + 1] = np.r_[np.full(n_cc, i_cc),
                                                                 i_cc * np.exp(-np.arange(n_cv) / 80.0)]
    df = cycle_summary(cell)
    assert list(df["rate"]) == ["1C"] * 3 and list(df["rate_chg"]) == ["1C"] * 3


# ------------------------------------------------------------------ 选圈
def test_parse_cycles_and_quick():
    assert parse_cycles("1,2,5，10-50:10", 100)[0] == [1, 2, 5, 10, 20, 30, 40, 50]
    cyc, notes = parse_cycles("3-1, 120, abc", 100)
    assert cyc == [1, 2, 3] and len(notes) == 2
    assert quick_cycles("every10", 25) == [1, 10, 20]
    assert quick_cycles("first_last", 25, np.array([True] * 24 + [False])) == [1, 24]


# ------------------------------------------------------------------ dQ/dV
def test_dqdv_matches_analytic_curve():
    v = np.linspace(1.0, 0.01, 4000)
    q = q_of_v(v, 0.35); q -= q[0]
    g, d = dqdv(q, v, "discharge", DqdvSettings(dv_mV=2, smooth_window=5, negate_discharge=True), mass_g=0.001)
    exact = -dqdv_exact(g, 0.35) / 0.001
    big = np.abs(exact) > 0.05 * np.abs(exact).max()
    assert np.max(np.abs(d[big] - exact[big])) < 0.01 * np.abs(exact).max()
    for v0, _s, _w in PEAKS:                             # 峰位误差 < 2 mV
        m = np.abs(g - v0) < 0.02
        assert abs(g[m][np.argmax(np.abs(d[m]))] - v0) < 0.002


def test_peak_tracking_follows_drift_and_heatmap_grid():
    b = Builder()
    shifts = np.linspace(0, 0.02, 8)                     # 每圈峰往高电压移，共 20 mV
    for s in shifts:
        add_cycle(b, 0.35, 0.34, shift=s, n=1500)
    cell = b.cell()
    dq = DqdvSettings(dv_mV=2, smooth_window=5)
    pk = PeakSettings(ref_cycle=1)
    ref, wins = detect_peak_windows(cell, dq, pk, 0.001, cell.n_cycles)
    dis = sorted((w for w in wins if w.kind == "discharge"), key=lambda w: w.ref_v)
    assert ref == 1 and [round(w.ref_v, 2) for w in dis] == [0.10, 0.20]
    # 窗口 ±50 mV 内跟得住 20 mV 漂移
    tr = track_peaks(cell, list(range(1, 9)), dis, dq, pk, 0.001)
    np.testing.assert_allclose(tr.pos[:, 0], 0.10 + shifts, atol=0.002)
    np.testing.assert_allclose(tr.pos[:, 1], 0.20 + shifts, atol=0.002)
    hm = dqdv_heatmap(cell, list(range(1, 9)), "discharge", dq, 0.001)
    assert hm.z.shape == (8, len(hm.v)) and hm.cycles == list(range(1, 9))
    assert np.all(np.diff(hm.v) > 0) and hm.vmax > hm.vmin
    assert (np.nan_to_num(hm.z) >= 0).all()


# ------------------------------------------------------------------ GITT
def test_dqdv_smoothing_lobes_are_clipped_not_flipped():
    """尖峰两侧平滑产生的反号旁瓣要截成 0；取绝对值会把旁瓣变成和主峰同号的假峰。"""
    from scipy.signal import find_peaks

    v = np.linspace(0.01, 1.0, 3000)
    q = 0.3 / (1 + np.exp(-(v - 0.5) / 0.0015)) + 0.01 * v           # 充电：一个很窄的峰 + 斜坡
    q -= q[0]
    st = DqdvSettings(dv_mV=2.0, smooth_window=21, smooth_order=3)
    g, d = dqdv(q, v, "charge", st, None)
    assert (d >= 0).all() and (d == 0).any()
    assert len(find_peaks(d, prominence=0.01 * d.max())[0]) == 1
    qd = q[-1] - q                                                    # 放电：同一条曲线反过来走
    g2, d2 = dqdv(qd[::-1], v[::-1], "discharge", st, None)
    assert (d2 <= 0).all() and (d2 == 0).any()
    np.testing.assert_allclose(-d2, d, atol=1e-6 * d.max())
    st.negate_discharge = False
    assert (dqdv(qd[::-1], v[::-1], "discharge", st, None)[1] >= 0).all()


def _vanishing_peak_cell():
    """放电支 0.20 V 的峰只在前 3 圈有，之后只剩带噪声的斜坡。"""
    b = Builder(mass_g=0.001)
    rng = np.random.default_rng(0)
    vd = np.linspace(1.0, 0.01, 600)
    for k in range(6):
        qd = q_of_v(vd, 0.36, peaks=[(0.20, 0.010, 1.0 if k < 3 else 0.0)]) + 0.02 * (1.0 - vd)
        qd = np.maximum.accumulate(qd - qd[0] + np.abs(rng.normal(0, 1e-5, 600)).cumsum())
        b.add("discharge", vd, qd, rate=0.1)
        b.add("charge", vd[::-1], np.linspace(0, qd[-1], 600), rate=0.1)
    return b.cell()


def test_manual_peak_window_uses_reference_cycle_height():
    """手动改过的峰窗口：参考峰高在参考圈上重新取，峰消失的圈记为空，不把噪声当成峰。"""
    cell = _vanishing_peak_cell()
    opts = AnalysisOptions()
    auto = analyze(cell, CellSettings.from_cell(cell), opts)
    wa = [w for w in auto.peak_windows if w.kind == "discharge"]
    assert len(wa) == 1 and abs(wa[0].ref_v - 0.20) < 0.005
    ja = auto.peak_windows.index(wa[0])
    assert np.isfinite(auto.peaks.pos[:3, ja]).all() and np.isnan(auto.peaks.pos[3:, ja]).all()

    # 界面上改过窗口上下限后传进来的样子：参考峰位 = 窗口中点、参考峰高 = 0
    manual = [PeakWindow("discharge", 0.15, 0.26, 0.205, 0.0),       # 参考圈有峰
              PeakWindow("discharge", 0.50, 0.60, 0.55, 0.0)]        # 参考圈没有峰
    r = analyze(cell, CellSettings.from_cell(cell).copy(peak_windows=manual), opts)
    w0, w1 = r.peak_windows
    assert w0.ref_v == pytest.approx(wa[0].ref_v) and w0.ref_h == pytest.approx(wa[0].ref_h) and w0.min_h == 0
    np.testing.assert_allclose(r.peaks.pos[:3, 0], auto.peaks.pos[:3, ja])
    assert np.isnan(r.peaks.pos[3:, 0]).all()
    assert w1.ref_h == 0 and w1.min_h > 0 and np.isnan(r.peaks.pos[:, 1]).all()


def test_gitt_weppner_huggins():
    b = Builder(mass_g=0.0015)
    e0, tau, k, ir, des = 0.80, 600.0, 0.004, 0.010, 0.020
    b.rest(e0, n=60, dt=60)
    E = e0
    for _ in range(4):
        t = np.arange(1, 61) * 10.0                       # 10 s 一个点，τ = 600 s
        v = E - ir - k * np.sqrt(t)
        b.add("discharge", v, np.linspace(0, 0.05, 60), current=0.3, dt=10.0)
        E = E - des
        b.add("rest", E + (v[-1] - E) * np.exp(-np.arange(1, 121) / 10), dt=30.0)   # 1 h 弛豫到 E
    b.add("charge", np.linspace(E, 1.0, 50), np.linspace(0, 0.2, 50), current=0.3)
    cell = b.cell()
    S, rho = 1.0, 2.2
    st = GittSettings(mass_g=0.0015, area_cm2=S, density_g_cm3=rho)
    df, note = gitt_table(cell, st)
    assert len(df) == 4 and "4 个脉冲" in note
    L = 0.0015 / (rho * S)
    dEt = k * (np.sqrt(600) - np.sqrt(10))
    D = 4 / (np.pi * tau) * L ** 2 * (des / dEt) ** 2
    np.testing.assert_allclose(df["τ (s)"], tau, rtol=1e-9)
    np.testing.assert_allclose(df["ΔEs (V)"], des, atol=2e-6)
    np.testing.assert_allclose(df["D (cm²/s)"], D, rtol=1e-3)
    np.testing.assert_allclose(df["欧姆内阻 (Ω)"], (ir + k * np.sqrt(10)) / 0.3 * 1000, rtol=1e-4)   # 静置末端还剩 e^-12 的弛豫
    np.testing.assert_allclose(df["比容量 (mAh/g)"], np.arange(1, 5) * 0.05 / 0.0015, rtol=1e-6)
    # √t 拟合：斜率就是 k
    df2, _ = gitt_table(cell, GittSettings(mass_g=0.0015, area_cm2=S, density_g_cm3=rho, dEt_method="sqrt"))
    np.testing.assert_allclose(df2["ΔEt (V)"], k * np.sqrt(tau), rtol=1e-6)
    assert (df2["√t 拟合 R²"] > 0.9999).all()
    # 参数不够：不算 D，给说明
    df3, note3 = gitt_table(cell, GittSettings(mass_g=0.0015))
    assert df3["D (cm²/s)"].isna().all() and "电极面积" in note3

    # 测试时间在脉冲、静置中间跳变（新威的测试时间是电脑时钟，暂停会算进去）：τ、拟合、D 都按工步时间，不受影响
    for method in ("endpoints", "sqrt"):
        gs = GittSettings(mass_g=0.0015, area_cm2=S, density_g_cm3=rho, dEt_method=method)
        ref, _ = gitt_table(cell, gs)
        jumped = b.cell()
        pulse2 = [s for s in jumped.steps if s.kind == "discharge"][1]
        rest3 = [s for s in jumped.steps if s.kind == "rest"][3]
        jumped.time_s[pulse2.first_row + 30:] += 600.0                # 第 2 个脉冲中间停了 10 分钟
        jumped.time_s[rest3.first_row + 5:] += 86400.0                # 之后的一次静置中间停了一天
        got, _ = gitt_table(jumped, gs)
        for col in ("τ (s)", "ΔEt (V)", "D (cm²/s)", "√t 拟合 R²"):
            np.testing.assert_allclose(got[col], ref[col], rtol=1e-12, equal_nan=True, err_msg=col)
    # 工步时间不可用（倒退）时退回到测试时间之差
    broken = b.cell()
    p1 = [s for s in broken.steps if s.kind == "discharge"][0]
    broken.step_time_s[p1.first_row + 10] = 0.0
    assert gitt_table(broken, GittSettings(mass_g=0.0015))[0]["τ (s)"].iloc[0] == pytest.approx(tau)


def test_gitt_skips_steps_without_data_points():
    """静置和脉冲之间夹着没有数据点的工步（循环、跳转之类）：照样认出脉冲、取到 E0。"""
    def build(with_empty):
        b = Builder(mass_g=0.0015)
        b.rest(0.8, n=60, dt=60)
        E = 0.8
        for _ in range(5):
            if with_empty:
                b.steps.append(StepInfo(len(b.steps), "other", "循环"))          # 静置 → 空工步 → 脉冲
            t = np.arange(1, 61) * 10.0
            v = E - 0.01 - 0.004 * np.sqrt(t)
            b.add("discharge", v, np.linspace(0, 0.05, 60), current=0.3, dt=10.0)
            if with_empty:
                b.steps.append(StepInfo(len(b.steps), "other", "跳转"))          # 脉冲 → 空工步 → 静置
            E -= 0.02
            b.add("rest", E + (v[-1] - E) * np.exp(-np.arange(1, 121) / 10), dt=30.0)
        return b.cell()

    gs = GittSettings(mass_g=0.0015, area_cm2=1.0, density_g_cm3=2.2)
    ref, _ = gitt_table(build(False), gs)
    got, note = gitt_table(build(True), gs)
    assert len(got) == len(ref) == 5 and "5 个脉冲" in note
    assert got["D (cm²/s)"].notna().all() and not got["备注"].str.contains("没有 E0").any()
    for col in ("E0 (V)", "Es (V)", "τ (s)", "D (cm²/s)", "比容量 (mAh/g)"):
        np.testing.assert_allclose(got[col], ref[col], rtol=1e-12, err_msg=col)


# ------------------------------------------------------------------ 整体分析 + 导出
def test_analyze_and_export_zip(tmp_path):
    from ecsuite.core.cycler.export import export_cycler

    b = Builder()
    for s in np.linspace(0, 0.01, 6):
        add_cycle(b, 0.35, 0.34, shift=s, n=300)
    cell = b.cell("合成样品")
    opts = AnalysisOptions(cycles_text="1,3,99")
    r = analyze(cell, CellSettings.from_cell(cell), opts)
    assert r.cycles == [1, 3] and r.cycle_notes
    assert r.peaks is not None and r.heatmaps
    z = export_cycler([r], tmp_path / "out.zip", opts, origin=True, log=lambda *_: None, title="测试")
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
    root = "测试_充放电分析/"
    for need in ("循环汇总.xlsx", "充放电曲线.xlsx", "dQdV.xlsx", "设置.txt", "origin/Cycler_Origin.py"):
        assert root + need in names, need
    assert any(n.startswith(root + "图/") and n.endswith(".png") for n in names)
    assert any(n.startswith(root + "txt/") for n in names)


# ------------------------------------------------------------------ 真实文件
def _land_pairs():
    if not LAND_DIR.is_dir() or not DLL_DIR.is_dir():
        return []
    return [p for p in sorted(LAND_DIR.glob("*.cex")) if (DLL_DIR / (p.stem + ".step.csv")).exists()]


@pytest.mark.skipif(not _land_pairs(), reason="没有蓝电真实文件或 DLL 对照数据")
@pytest.mark.parametrize("path", _land_pairs(), ids=lambda p: p.stem)
def test_land_step_capacity_matches_dll(path):
    """工步容量、能量（读取时已按工步归零）和蓝电 DLL 的工步表一致。"""
    cell = load_cell(path)
    with open(DLL_DIR / (path.stem + ".step.csv"), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(cell.steps)
    for s, r in zip(cell.steps, rows):
        q = cell.capacity_mAh[s.last_row] if s.last_row >= 0 else 0.0
        e = cell.energy_mWh[s.last_row] if s.last_row >= 0 else 0.0
        assert abs(q - abs(float(r["8196"]))) < 1e-6
        assert abs(e - abs(float(r["8198"]))) < 1e-6


def _neware_files():
    return sorted(NEWARE_DIR.glob("*.ndax")) if NEWARE_DIR.is_dir() else []


def _mass_case(prog, spec=372.0, steps=((0.2, 0.089),)):
    from types import SimpleNamespace
    from ecsuite.core.cycler.neware import _resolve_mass
    cell = SimpleNamespace(nominal_mAh_g=spec, mass_g=None, mass_source=None, warnings=[],
                           steps=[StepInfo(index=k, kind="discharge", mode_name="", set_rate_C=r, set_current_mA=c)
                                  for k, (r, c) in enumerate(steps)])
    _resolve_mass(cell, prog)
    return cell


def test_neware_mass_resolution_rules():
    # BTS 8.0 正常文件：SCQ、SCQ_F 一致，设定电流按 3 位小数取整（0.0888 → 0.089）
    c = _mass_case({"scq_f": 1.1936e-05, "scq": 1194})
    assert c.mass_g == pytest.approx(1.1936e-3) and c.mass_source == "file" and not c.warnings
    # 工步编辑器另存（RateType 103）：没有 SpecificCap 和 Rate，仍采用质量
    c = _mass_case({"scq_f": 1.2e-05, "scq": 1200}, spec=None, steps=((None, 0.446),))
    assert c.mass_g == pytest.approx(1.2e-3) and not c.warnings
    # 很小的电流：取整误差超过 2%，但在 0.0005 mA 以内
    c = _mass_case({"scq_f": 1.2e-05}, steps=((0.01, 0.004),))
    assert c.mass_g == pytest.approx(1.2e-3)
    # 改过质量、电流还是旧的：采用文件质量并提示
    c = _mass_case({"scq_f": 1.5e-05, "scq": 1500}, steps=((0.2, 0.089),))
    assert c.mass_g == pytest.approx(1.5e-3) and len(c.warnings) == 1
    # 两处质量不一致：不采用
    c = _mass_case({"scq_f": 1.5e-05, "scq": 1200})
    assert c.mass_g is None and len(c.warnings) == 1
    # 没有 SCQ、电流也对不上：不采用
    c = _mass_case({"scq_f": 1.5e-05}, steps=((0.2, 0.089),))
    assert c.mass_g is None and len(c.warnings) == 1
    # 没有 SCQ_F
    assert _mass_case({"scq": 1200}).mass_g is None


@pytest.mark.skipif(not _neware_files(), reason="没有新威真实文件")
def test_neware_mass_and_rate_from_program():
    for p in _neware_files():
        cell = load_cell(p)
        assert cell.mass_g and cell.mass_source == "file", p.name
        assert cell.nominal_mAh_g == pytest.approx(372)
        assert cell.first_direction == "discharge"
        rates = [s.set_rate_C for s in cell.steps if s.kind in ("charge", "discharge") and s.first_row >= 0]
        assert any(rates), p.name


def _neware_frame(runs):
    """拼一个 NewareNDA.read 返回的表。runs：[(Step, Step_Index, Status, 点数, 末容量 mAh)]。
    Cycle 列（新威记的循环号）全填 1，要测圈号对照时自己改。"""
    import pandas as pd

    rows, clock = [], pd.Timestamp("2026-01-01 08:00:00")
    for step, idx, status, n, cap in runs:
        chg = status.endswith("_Chg")
        dchg = status.endswith("_DChg")
        for j in range(n):
            clock += pd.Timedelta(seconds=10)
            q = cap * (j + 1) / n
            rows.append({"Cycle": 1, "Step": step, "Step_Index": idx, "Status": status, "Time": 10.0 * j,
                         "Timestamp": clock, "Voltage": 3.0 + (0.01 * j if chg else -0.01 * j),
                         "Current(mA)": 0.5 if chg else (-0.5 if dchg else 0.0),
                         "Charge_Capacity(mAh)": q if chg else 0.0, "Discharge_Capacity(mAh)": q if dchg else 0.0,
                         "Charge_Energy(mWh)": 3.5 * q if chg else 0.0, "Discharge_Energy(mWh)": 3.3 * q if dchg else 0.0})
    return pd.DataFrame(rows)


def test_neware_same_step_repeated_is_not_merged(monkeypatch, tmp_path):
    """同一个工步号连续执行几遍（循环体里只有它带数据）：NewareNDA 的 Step 不变，要按工步时间归零拆开。"""
    import NewareNDA
    from ecsuite.core.cycler.neware import read_neware

    runs = [(1, 1, "Rest", 5, 0.0),
            (2, 2, "CC_DChg", 20, 0.30), (2, 2, "CC_DChg", 20, 0.28), (2, 2, "CC_DChg", 20, 0.26),   # 放电 ×3
            (3, 3, "CC_Chg", 20, 0.80),
            (4, 4, "Rest", 6, 0.0), (4, 4, "Rest", 6, 0.0)]                                          # 静置 ×2
    df = _neware_frame(runs)
    monkeypatch.setattr(NewareNDA, "read", lambda *a, **k: df.copy())
    cell = read_neware(tmp_path / "x.nda")
    assert [s.kind for s in cell.steps] == ["rest"] + ["discharge"] * 3 + ["charge", "rest", "rest"]
    assert [s.n_points for s in cell.steps] == [5, 20, 20, 20, 20, 6, 6]
    s = cycle_summary(cell)
    assert s["dchg_mAh"].iloc[0] == pytest.approx(0.30 + 0.28 + 0.26)          # 三遍的容量都算上
    assert s["chg_mAh"].iloc[0] == pytest.approx(0.80)

    assert not cell.warnings or not any("停过" in w for w in cell.warnings)

    # 工步中间电脑时钟多走了两天（测试暂停过）：给读取提示，工步时间和容量不变
    import pandas as pd
    paused = df.copy()
    paused.loc[30:, "Timestamp"] += pd.Timedelta(days=2)             # 第二遍放电的中间
    monkeypatch.setattr(NewareNDA, "read", lambda *a, **k: paused.copy())
    cell2 = read_neware(tmp_path / "p.nda")
    assert any("停过 1 次" in w and "2.00 天" in w for w in cell2.warnings)
    assert [s.n_points for s in cell2.steps] == [s.n_points for s in cell.steps]
    assert cell2.time_s[-1] - cell.time_s[-1] == pytest.approx(2 * 86400)

    # 圈号对照：新威文件里记的循环号和这里重新分的圈号不同时，写进文件信息
    assert "圈号" not in cell.info
    two = _neware_frame([(1, 1, "CC_DChg", 10, 0.3), (2, 2, "CC_Chg", 10, 0.3),
                         (3, 1, "CC_DChg", 10, 0.3), (4, 2, "CC_Chg", 10, 0.3),
                         (5, 1, "CC_DChg", 10, 0.3), (6, 2, "CC_Chg", 10, 0.3)])
    two["Cycle"] = [1] * 40 + [1] * 20                               # 新威把第 3 圈也记成第 1 个循环段里的
    two.loc[20:39, "Cycle"] = 2
    two.loc[40:, "Cycle"] = 2
    monkeypatch.setattr(NewareNDA, "read", lambda *a, **k: two.copy())
    cell3 = read_neware(tmp_path / "c.nda")
    assert cell3.n_cycles == 3 and "第 3 圈起" in cell3.info["圈号"] and "新威的第 2 圈" in cell3.info["圈号"]

    # 只有时间倒退、容量接着涨（时钟问题）：不拆
    glitch = _neware_frame([(1, 1, "CC_DChg", 30, 0.30), (2, 2, "CC_Chg", 30, 0.30)])
    glitch.loc[15:29, "Time"] -= 100.0
    monkeypatch.setattr(NewareNDA, "read", lambda *a, **k: glitch.copy())
    cell = read_neware(tmp_path / "y.nda")
    assert [s.n_points for s in cell.steps] == [30, 30]
    assert cycle_summary(cell)["dchg_mAh"].iloc[0] == pytest.approx(0.30)


# ------------------------------------------------------------------ D 类
def test_leading_empty_step_does_not_add_an_empty_cycle():
    """文件开头有一个不带数据点的反方向工步：不能多出一个全空的第 1 圈。"""
    b = Builder()
    b.steps.append(StepInfo(0, "charge", "恒流充电"))                 # 没有数据点
    for _ in range(3):
        add_cycle(b, 0.36, 0.355, n=100)
    cell = b.cell()
    assert cell.first_direction == "discharge" and cell.n_cycles == 3
    df = cycle_summary(cell)
    assert len(df) == 3 and df["complete"].all() and not df.attrs["notes"]


def test_rate_uses_settings_not_file_values_when_cleared():
    """界面上清空了质量 / 标称比容量：倍率标签跟着变，不再回退用文件里的值。"""
    b = Builder(mass_g=0.002, nominal=372)
    v = np.linspace(1, 0.01, 50)
    for _ in range(3):
        b.add("discharge", v, np.linspace(0, 0.6, 50), current=0.2 * 0.002 * 372)
        b.add("charge", v[::-1], np.linspace(0, 0.6, 50), current=0.2 * 0.002 * 372)
    cell = b.cell()
    st = CellSettings.from_cell(cell)
    assert list(cycle_summary(cell, st)["rate"]) == ["0.2C"] * 3
    assert list(cycle_summary(cell, st.copy(nominal_mAh_g=None))["rate"]) == ["74.4 mA/g"] * 3
    assert list(cycle_summary(cell, st.copy(mass_g=None))["rate"]) == ["0.149 mA"] * 3
    assert list(cycle_summary(cell, st.copy(mass_g=0.004))["rate"]) == ["0.1C"] * 3       # 改了质量：按新质量


def test_stale_rate_rename_is_reported_not_listed_as_applied():
    """倍率改名按自动标签记；改了质量以后自动标签变了，改名失效：要说明，设置里不能还当成生效的列着。"""
    from ecsuite.core.cycler.export import settings_lines

    b = Builder(mass_g=0.002, nominal=None)
    v = np.linspace(1, 0.01, 50)
    for _ in range(3):
        b.add("discharge", v, np.linspace(0, 0.6, 50), current=0.15)
        b.add("charge", v[::-1], np.linspace(0, 0.6, 50), current=0.15)
    cell = b.cell()
    st = CellSettings.from_cell(cell).copy(rate_label_map={"75 mA/g": "0.2C"})
    r = analyze(cell, st, AnalysisOptions())
    assert list(r.summary["rate"]) == ["0.2C"] * 3 and not r.summary.attrs["notes"]
    assert any("倍率标签修改：75 mA/g → 0.2C" in ln for ln in settings_lines([r], AnalysisOptions()))

    r2 = analyze(cell, st.copy(mass_g=0.003), AnalysisOptions())      # 改了质量：自动标签变成 50 mA/g
    assert list(r2.summary["rate"]) == ["50 mA/g"] * 3
    assert r2.summary.attrs["rate_renames_stale"] == ["75 mA/g"]
    assert any("倍率改名没有生效" in n and "75 mA/g → 0.2C" in n for n in r2.summary.attrs["notes"])
    lines = settings_lines([r2], AnalysisOptions())
    assert not any(ln.strip().startswith("倍率标签修改") for ln in lines)
    assert any("倍率改名没有生效" in ln for ln in lines)


def test_heatmap_with_uneven_cycle_numbers_uses_one_row_per_cycle():
    """热图的圈号间隔不均匀时一圈一行、刻度写真实圈号；间隔均匀时照常按圈号画。"""
    from matplotlib.figure import Figure
    from ecsuite.core.cycler import plots

    b = Builder()
    for k in range(12):
        add_cycle(b, 0.36, 0.355, shift=-0.001 * k, n=300)
    cell = b.cell()
    r = analyze(cell, CellSettings.from_cell(cell), AnalysisOptions(heat_cycles_text="1,2,5,12"))
    fig = Figure()
    plots.draw_heatmap(fig, r)
    ax = fig.axes[0]
    assert "不连续" in ax.get_ylabel()
    assert [t.get_text() for t in ax.get_yticklabels()] == ["1", "2", "5", "12"]
    assert list(ax.get_yticks()) == [0, 1, 2, 3]

    r = analyze(cell, CellSettings.from_cell(cell), AnalysisOptions(heat_cycles_text="2-12:2"))
    fig = Figure()
    plots.draw_heatmap(fig, r)
    assert fig.axes[0].get_ylabel() == "循环圈数"
    lo, hi = fig.axes[0].get_ylim()
    assert lo <= 2 and hi >= 12                                       # 纵轴就是圈号


def test_gitt_ignores_short_cycling_steps_with_long_rests():
    """高倍率循环里“短的充放电 + 更长的静置”是充、放交替的，不是 GITT 脉冲。"""
    from ecsuite.core.cycler.gitt import find_pulses

    b = Builder()
    v = np.linspace(1.0, 0.01, 30)
    for _ in range(6):                                                # 每个充放电 5 分钟，后面静置 10 分钟
        b.add("discharge", v, np.linspace(0, 0.3, 30), current=3.6, dt=10.0)
        b.rest(0.05, n=20, dt=30.0)
        b.add("charge", v[::-1], np.linspace(0, 0.3, 30), current=3.6, dt=10.0)
        b.rest(1.0, n=20, dt=30.0)
    cell = b.cell()
    assert find_pulses(cell, GittSettings()) == []
    r = analyze(cell, CellSettings.from_cell(cell), AnalysisOptions())
    assert r.gitt is None and len(r.summary) == 6
    assert len(find_pulses(cell, GittSettings(min_run=1))) == 12      # 不要求成串时这些都会被当成脉冲


def test_cycler_origin_script_runs_on_fake_origin():
    """充放电的 Origin 脚本：用模拟的 originpro 跑一遍，检查建了哪些表和图、数据列和轴标题。"""
    import importlib.util
    import json

    from ecsuite.core.cycler.export import pack_origin_data
    from test_core import FakeOrigin

    class Fake(FakeOrigin):
        def new_graph(self, lname="", template=""):
            g = super().new_graph(lname=lname, template=template)
            if template == "doubley":                                 # 双 Y 模板有两个图层
                g.add_layer()
            return g

    src = Path(__file__).resolve().parents[1] / "ecsuite" / "core" / "cycler_origin_script.py"
    spec = importlib.util.spec_from_file_location("cycler_origin_script_under_test", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)                                      # DATA_JSON 是 None：只定义函数，不运行

    rate = _rate_cell([(0.1, 3), (0.2, 3), (0.5, 3), (0.1, 3)])
    tail = _tail_cell(0.3)
    opts = AnalysisOptions(cycles_text="1,2")
    rs = [analyze(rate, CellSettings.from_cell(rate).copy(name="倍率 30%"), opts),
          analyze(tail, CellSettings.from_cell(tail).copy(name="没填质量", mass_g=None), opts)]
    data = json.loads(json.dumps(pack_origin_data(rs)))               # 和写进脚本里的一样，经过一次 JSON
    op = Fake()
    made = mod.build_project(op, data)

    assert made["warnings"] == ["循环性能图：各文件的容量单位不同（有的没有填质量），纵轴数值不能直接比较"]
    assert made["books"][:1] == ["循环汇总"] and {"充放电曲线", "dQdV", "峰位"} <= set(made["books"])
    assert made["graphs"][:2] == ["循环性能", "倍率性能"]
    assert sum(g.startswith("热图_") for g in made["graphs"]) == 4 and not any(g.startswith("GITT") for g in made["graphs"])
    books = {b.name: b for b in op.books}
    s1, s2 = books["循环汇总"].sheets
    assert s1.cols == 7 and s1.data[0]["axis"] == "X" and s1.data[1]["units"] == "mAh/g" and s2.data[1]["units"] == "mAh"
    np.testing.assert_allclose(s1.data[6]["data"], rs[0].summary["rev"])
    assert s1.data[5]["data"][:4] == ["0.1C", "0.1C", "0.1C", "0.2C"]
    assert np.isnan(s2.data[2]["data"][-1]) and np.isfinite(s2.data[1]["data"][-1])     # 没跑完的那半圈不画
    graphs = {g.lname: g for g in op.graphs}
    cyc = graphs["循环性能"]
    assert len(cyc.layers) == 2 and len(cyc[0].plots) == 4 and len(cyc[1].plots) == 2
    assert cyc[0].axes["y"].title == "Capacity (mAh g\\+(-1) or mAh, see worksheet)"
    rg = graphs["倍率性能"]
    assert len(rg[0].plots) == 1 and rg[0].axes["y"].title == "Reversible capacity (mAh g\\+(-1))"
    assert sum("label -a" in c for c in rg.lt) == 4 and any("30％" in c for c in cyc.lt)   # % 换成全角
    cur = next(g for name, g in graphs.items() if name.startswith("充放电曲线_1_"))
    assert len(cur[0].plots) == 4 and cur[0].axes["x"].title == "Capacity (mAh g\\+(-1))"
    dq2 = next(g for name, g in graphs.items() if name.startswith("dQdV_2_"))
    assert dq2[0].axes["y"].title == "dQ/dV (mAh V\\+(-1))"

    # 单位相同时照常写单位
    op = Fake()
    made = mod.build_project(op, json.loads(json.dumps(pack_origin_data(rs[:1]))))
    assert made["warnings"] == [] and op.graphs[0][0].axes["y"].title == "Capacity (mAh g\\+(-1))"
