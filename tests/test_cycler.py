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
from ecsuite.core.cycler.analysis import CellSettings, cycle_summary
from ecsuite.core.cycler.curves import (DqdvSettings, PeakSettings, detect_peak_windows, dqdv, dqdv_heatmap,
                                        parse_cycles, quick_cycles, track_peaks)
from ecsuite.core.cycler.gitt import GittSettings, gitt_table
from ecsuite.core.cycler.project import AnalysisOptions, analyze
from ecsuite.core.cycler.rate import rate_segments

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
