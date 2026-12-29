# -*- coding: utf-8 -*-
"""KK 检验、DRT 峰分析、和拟合对照、活化能（v1.11）。全部用合成数据。"""
import json
import zipfile

import numpy as np
import pandas as pd
import pytest

from ecsuite import cli
from ecsuite.core import arrhenius, drt_peaks, eis_check, eis_crosscheck
from ecsuite.core.drt_options import DRTParams
from ecsuite.core.eisfit.batch import run_batch
from ecsuite.core.eisfit.circuit import Spectrum, parse_cdc

F = np.logspace(5, -2, 71)
W = 2 * np.pi * F
CIRC = parse_cdc("R(QR)(Q(RWo))")


def zarc(r, tau, n=0.9):
    return r / (1 + (1j * W * tau) ** n)


def cell(r2=20.0, r3=50.0):
    """双弧 + 有限扩散；两条弧的特征时间固定，约 0.2 ms 和 40 ms。"""
    return CIRC.impedance(F, {
        "R1": 2.5, "CPE1-P": 0.9, "R2": r2, "CPE1-T": 2e-4 ** 0.9 / r2,
        "CPE2-P": 0.9, "R3": r3, "CPE2-T": 0.04 ** 0.9 / r3, "Wo1-R": 20.0, "Wo1-T": 30.0, "Wo1-P": 0.5})


def noisy(z, level, seed=1):
    g = np.random.default_rng(seed)
    return z + level * np.abs(z) * (g.standard_normal(z.size) + 1j * g.standard_normal(z.size)) / np.sqrt(2)


# ---------------------------------------------------------------- KK
def test_kk_clean_noise_drift_outlier_and_tail():
    z = 2.5 + zarc(20, 2e-4) + zarc(50, 0.04)
    r = eis_check.kk_check(F, z)
    assert r.level == eis_check.OK and r.max_strict < 0.1 and not r.flagged_freqs().size
    assert eis_check.kk_check(F, noisy(z, 0.003)).level == eis_check.OK

    # 从高频测到低频，每个点的耗时约和 1/f 成正比，期间电阻增大 20%：能标出来；5%：标不出来（方法的限度，说明里写了）
    x = np.cumsum(3 / F + 0.3)
    drift = lambda d: 2.5 + (zarc(20, 2e-4) + zarc(50, 0.04)) * (1 + d * x / x[-1])
    assert eis_check.kk_check(F, drift(0.2)).level == eis_check.CAREFUL
    assert eis_check.kk_check(F, drift(1.0)).level == eis_check.BAD
    assert eis_check.kk_check(F, drift(0.05)).level == eis_check.OK

    # 单个点偏 6%：标出来的就是那个点
    bad = z.copy()
    bad[30] *= 1.06
    r = eis_check.kk_check(F, bad)
    assert r.level == eis_check.BAD and F[30] in r.flagged_freqs()
    assert np.abs(r.strict).max(axis=1).argmax() == 30
    # 频率从低到高排列时结果一样
    assert eis_check.kk_check(F[::-1], bad[::-1]).max_strict == pytest.approx(r.max_strict, rel=1e-6)

    # 低频没测完的 Warburg：放宽的一遍残差要小得多，不能说成“残差偏大”
    r = eis_check.kk_check(F, 2.5 + zarc(20, 2e-4) + 8 / np.sqrt(1j * W))
    assert r.max_relaxed < r.max_strict and r.level != eis_check.BAD


@pytest.mark.parametrize("f, z, word", [
    (F[:10], np.ones(10, complex), "2 个数量级"),
    (np.logspace(5, -1, 12), np.ones(12, complex), "频率点太少"),
    (F, np.zeros(71, complex), "不能为 0"),
    (F[:-1], np.ones(71, complex), "不一致"),
])
def test_kk_rejects_bad_input(f, z, word):
    with pytest.raises(ValueError, match=word):
        eis_check.kk_check(f, z)


def test_check_spectra_keeps_length_and_reports_reasons():
    sp = [Spectrum("a", F, cell(), index=1), Spectrum("短", F[:10], cell()[:10], index=2), Spectrum("c", F, cell(), index=3)]
    res = eis_check.check_spectra(sp)
    assert isinstance(res[0], eis_check.KKResult) and "数量级" in res[1] and isinstance(res[2], eis_check.KKResult)
    fr = eis_check.frames(sp, res)
    assert list(fr["KK汇总"]["结果"]) == [eis_check.OK, "没有检验", eis_check.OK] and len(fr["KK残差"]) == 142
    calls = []
    res = eis_check.check_spectra(sp, should_stop=lambda: bool(calls), progress=lambda *a: calls.append(a))
    assert res[1:] == [None, None]


# ---------------------------------------------------------------- DRT 峰
def _peaks(z):
    from ecsuite.core import drt_core
    e = drt_core.run_spectrum(F, z.real, z.imag, DRTParams())
    return drt_peaks.find_drt_peaks(e.out_tau_vec, e.gamma, F.min(), F.max()), e


def test_peak_area_equals_resistance():
    for n in (1.0, 0.9, 0.8):
        ps, e = _peaks(2.5 + zarc(20, 2e-4, n) + zarc(50, 0.04, n))
        a, b = [p for p in ps if p.reliable]                  # 正好两个峰，正则化的小振荡不算
        assert a.area == pytest.approx(20, rel=0.06) and b.area == pytest.approx(50, rel=0.06)
        assert a.tau == pytest.approx(2e-4, rel=0.15) and b.tau == pytest.approx(0.04, rel=0.15)
        o = np.argsort(e.out_tau_vec)
        total = np.trapezoid(np.asarray(e.gamma)[o], np.log(np.asarray(e.out_tau_vec)[o]))
        assert sum(p.area for p in ps) == pytest.approx(total, rel=1e-6)      # 分段相加等于总面积


@pytest.mark.parametrize("sigma, err2, err3", [(10, .1, .15), (300, .3, 1.3)])
def test_real_peaks_survive_a_diffusion_tail(sigma, err2, err3):
    """扩散尾很大时峰面积会偏大，但峰不能丢；测量范围边上的扩散要标出来。"""
    ps, _ = _peaks(2.5 + zarc(20, 2e-4) + zarc(50, 0.04) + sigma / np.sqrt(1j * W))
    good = [p for p in ps if p.reliable]
    assert any(p.area == pytest.approx(20, rel=err2) and p.tau == pytest.approx(2e-4, rel=.2) for p in good)
    assert any(p.area == pytest.approx(50, rel=err3) and p.tau == pytest.approx(.04, rel=.2) for p in good)
    assert ps[-1].problem == drt_peaks.LOW


def test_track_peaks_follows_shift_and_gap():
    P = lambda *taus: [drt_peaks.Peak(t, 1, 1, t / 2, t * 2) for t in taus]
    runs = [P(1e-4, 1e-2), P(1.5e-4, 2e-2), P(2e-4), P(3e-4, 3e-2, 1.0)]
    assert drt_peaks.track_peaks(runs) == ["P1", "P2", "P3"]
    assert [[p.label for p in r] for r in runs] == [["P1", "P2"], ["P1", "P2"], ["P1"], ["P1", "P2", "P3"]]


def test_naming_jump():
    row = lambda arc, peak: {"弧": arc, "DRT 峰": peak}
    tables = {0: [row("Rsei", ""), row("Rct", "P3")], 1: [row("Rsei", ""), row("Rct", "P3")],
              2: [row("Rsei", "P3"), row("Rct", "P5")]}
    assert drt_peaks.naming_jumps(tables) == [("P3", "Rct", "Rsei", [2])]


@pytest.fixture(scope="module")
def series():
    """5 个温度的合成谱（Rsei：40 kJ/mol，Rct：60 kJ/mol），已拟合、已和 DRT 对照。"""
    temps = [5, 15, 25, 35, 45]
    scale = lambda ea, t: np.exp(ea * 1000 / arrhenius.GAS * (1 / (t + 273.15) - 1 / 298.15))
    sp = [Spectrum(f"cell_{t}C", F, noisy(cell(20 * scale(40, t), 50 * scale(60, t)), 0.001, k), index=k)
          for k, t in enumerate(temps, 1)]
    res = run_batch(sp, "double_wo", log=lambda *_: None)
    return temps, sp, res, eis_crosscheck.compare_with_drt(sp, res)


def test_compare_with_drt_and_export(series, tmp_path):
    _, sp, res, cmp = series
    assert set(cmp.tables) == set(range(5)) and not cmp.jumps
    for i in range(5):
        rows = {r["弧"]: r for r in cmp.tables[i]}
        assert abs(rows["Rsei"]["相差 (%)"]) < 25 and rows["Rsei"]["说明"] == "两种方法一致"
        assert rows["Rsei"]["拟合电阻 (Ω)"] == pytest.approx(res[i].params["R2"])
    kk = eis_check.check_spectra(sp)
    from ecsuite.core.eisfit.export import export_results
    plain, full = tmp_path / "a.zip", tmp_path / "b.zip"
    export_results(sp, res, plain, log=lambda *_: None, source_name="t")
    export_results(sp, res, full, log=lambda *_: None, source_name="t", check=dict(spectra=sp, kk=kk, cmp=cmp))
    with zipfile.ZipFile(plain) as a, zipfile.ZipFile(full) as b:
        extra = {n.split("/", 1)[1] for n in set(b.namelist()) - set(a.namelist())}
        assert extra == {"check/数据核对.xlsx", "check/KK_overview.png", "check/DRT_peaks.png"}
        with b.open("t_EIS拟合/check/数据核对.xlsx") as fh:
            sheets = pd.read_excel(fh, sheet_name=None)
    assert {"拟合和DRT对照", "名称跳变", "DRT峰表", "DRT面积趋势", "KK汇总", "KK残差"} <= set(sheets)
    assert len(sheets["拟合和DRT对照"]) == 10


def test_failed_or_missing_fits_are_skipped(series):
    _, sp, res, _ = series
    cmp = eis_crosscheck.compare_with_drt(sp[:3], [None, res[1], None])
    assert list(cmp.tables) == [1]


# ---------------------------------------------------------------- 活化能
def test_arrhenius_end_to_end(series):
    temps, sp, res, _ = series
    assert [arrhenius.temperature_from_name(s.name) for s in sp] == [None, 15, 25, 35, 45]     # 5C 可能是倍率
    assert arrhenius.fit_arrhenius(temps, [r.params["R2"] for r in res], "Rsei").ea == pytest.approx(40, rel=0.05)
    assert arrhenius.fit_arrhenius(temps, [r.params["R3"] for r in res], "Rct").ea == pytest.approx(60, rel=0.05)


def test_arrhenius_exact_and_two_forms(tmp_path):
    t = np.array([45.0, 0, 25, 10, 35])
    r = np.exp(50e3 / arrhenius.GAS / (t + 273.15) - 15)
    a = arrhenius.fit_arrhenius(t, r, "Rct")
    b = arrhenius.fit_arrhenius(t, r, "Rct", "T/R")
    assert a.ea == pytest.approx(50, abs=1e-6) and a.r2 == pytest.approx(1) and not a.warnings
    assert list(a.t_c) == sorted(t) and 2.3 < b.ea - a.ea < 2.7
    assert arrhenius.fit_arrhenius(t, r * 1.54).ea == pytest.approx(50, abs=1e-6)              # 乘面积不影响 Ea
    # 标准误差和 scipy 的线性回归一致
    from scipy.stats import linregress
    q = arrhenius.fit_arrhenius(t, r * [1.02, .97, 1.03, .99, 1.0])
    lr = linregress(q.x, q.y)
    assert q.ea == pytest.approx(-lr.slope * arrhenius.GAS) and q.ea_se == pytest.approx(lr.stderr * arrhenius.GAS)
    xlsx, png = arrhenius.export(str(tmp_path / "ea.xlsx"), [a, q])
    assert len(pd.read_excel(xlsx, sheet_name="活化能")) == 2 and open(png, "rb").read(4) == b"\x89PNG"


def test_arrhenius_errors_and_warnings():
    for t, r, word in (([25, 35], [2, 1], "至少要 3 个"), ([25, 25, 35], [2, 2, 1], "至少要 3 个"),
                       ([5, 25, 35], [2, -1, 1], "大于 0"), ([5, 25], [1, 2, 3], "个数不一致"),
                       ([-300, 25, 35], [3, 2, 1], "绝对零度")):
        with pytest.raises(ValueError, match=word):
            arrhenius.fit_arrhenius(t, r)
    w = " ".join(arrhenius.fit_arrhenius([25, 30, 35], [1, 2, 3]).warnings)
    assert "3 个温度点" in w and "温度范围" in w and "不符合" in w
    assert len(arrhenius.fit_arrhenius([5, 15, 25, 35], [4, np.nan, 2, 1]).t_c) == 3


@pytest.mark.parametrize("name, t", [("LFP-25C_1", 25), ("cell_-10℃", -10), ("45 °C", 45), ("0.5C", None), ("10C", None),
                                     ("25C_1C", 25), ("60度", 60), ("30C_45C", None), ("C25", None), ("a_35deg", 35)])
def test_temperature_from_name(name, t):
    assert arrhenius.temperature_from_name(name) == t


# ---------------------------------------------------------------- 命令行、DRT 批量输出
def _cli(capsys, *argv):
    rc = cli.main([str(a) for a in argv])
    return rc, json.loads(capsys.readouterr().out)


def test_cli_kk_fit_check_and_arrhenius(tmp_path, capsys):
    good, bad = cell(), cell()
    bad[30] *= 1.08
    for name, z in (("a", good), ("b", bad)):
        np.savetxt(tmp_path / f"{name}.txt", np.c_[F, z.real, z.imag], delimiter="\t")
    a, b, out = tmp_path / "a.txt", tmp_path / "b.txt", tmp_path / "out"

    rc, d = _cli(capsys, "kk", a, b, "-o", out)
    lv = [s["level"] for s in d["result"]["spectra"]]
    assert rc == 0 and lv == [eis_check.OK, eis_check.BAD] and len(d["outputs"]) == 2 and len(d["warnings"]) == 1
    assert _cli(capsys, "kk", a, b, "-o", out)[0] == 1                       # 不覆盖
    assert _cli(capsys, "kk", a, "--limit", 0)[0] == 2

    rc, d = _cli(capsys, "fit", a, "--circuit", "double_wo", "--check", "-o", out)
    item = d["result"]["spectra"][0]
    assert rc == 0 and item["kk"]["level"] == eis_check.OK and {r["弧"] for r in item["drt_compare"]} == {"Rsei", "Rct"}
    with zipfile.ZipFile(d["result"]["zip_path"]) as z:
        assert any(n.endswith("check/数据核对.xlsx") for n in z.namelist())
    assert "kk" not in _cli(capsys, "fit", a, "--circuit", "double_wo")[1]["result"]["spectra"][0]

    rc, d = _cli(capsys, "arrhenius", "--t", -10, 5, 25, 45, "--r", 80, 40, 15, 6, "--r", 8, 5, 3, 2,
                 "--names", "Rct", "Rsei", "-o", out)
    q = d["result"]["results"]
    assert rc == 0 and [x["name"] for x in q] == ["Rct", "Rsei"] and q[0]["Ea_kJ_mol"] > q[1]["Ea_kJ_mol"] > 0
    assert len(d["outputs"]) == 2
    assert _cli(capsys, "arrhenius", "--t", 5, 25, "--r", 2, 1)[0] == 1
    rc, d = _cli(capsys, "schema", "arrhenius")
    assert rc == 0 and d["result"]["command"]["example"]


def test_drt_batch_writes_peaks(tmp_path):
    from ecsuite.core import drt_core
    src = tmp_path / "in"
    src.mkdir()
    for k, r in enumerate((20, 24, 28), 1):
        z = 2.5 + zarc(r, 2e-4) + zarc(50, 0.04)
        np.savetxt(src / f"{k:03d}.txt", np.c_[F, z.real, z.imag], delimiter="\t")
    out = tmp_path / "o.zip"
    res = drt_core.process_folder(str(src), str(out), DRTParams(), log=lambda *_: None)
    assert len(res["ok"]) == 3
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        xl = next(n for n in names if n.endswith("peaks/DRT_peaks.xlsx"))
        assert any(n.endswith("peaks/DRT_peaks.png") for n in names)
        with z.open(xl) as fh:
            area = pd.read_excel(fh, sheet_name="面积趋势")
    cols = [c for c in area if c.startswith("P")]
    assert len(cols) == 2 and list(area[cols[0]]) == pytest.approx([20, 24, 28], rel=0.06)
    assert list(area[cols[1]]) == pytest.approx([50] * 3, rel=0.06)
