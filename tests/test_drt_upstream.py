# -*- coding: utf-8 -*-
"""
DRT 计算（上游 pyDRTtools）的检验。

data/drt_v1.10_reference.npz：ECSuite v1.10.0（旧版 pyDRTtools）对三条合成谱的结果。
选“旧版 τ 网格”、λ 相同时，新旧结果应当一致；换上游版本后先跑这个文件。
"""
from pathlib import Path

import numpy as np
import pytest

from ecsuite.core import drt_core
from ecsuite.core.drt_options import DISCRETIZATIONS, LAMBDA_METHODS, TAU_GRIDS, DRTParams

REF = Path(__file__).parent / "data" / "drt_v1.10_reference.npz"
F = np.logspace(5, -2, 71)
W = 2 * np.pi * F
LEGACY = TAU_GRIDS[1]


def write(path, f, z):
    np.savetxt(path, np.c_[f, z.real, z.imag], fmt="%.17g")
    return str(path)


def zarc(r, tau, n=0.95):
    return r / (1 + (1j * W * tau) ** n)


def peak_positions(e, frac=0.05):
    g = np.r_[0.0, e.gamma, 0.0]
    i = np.flatnonzero((g[1:-1] > g[:-2]) & (g[1:-1] >= g[2:]) & (g[1:-1] > frac * g.max()))
    return e.out_tau_vec[i]


@pytest.mark.parametrize("name", ["two", "two_L", "three"])
@pytest.mark.parametrize("case, kw", [
    ("default", {}), ("noL", dict(induct_idx=0)), ("2nd", dict(derivative="2nd order")), ("Im", dict(data_used="Im Data")),
    ("lam1e-2", dict(lambda_reg=1e-2)), ("rbf_C2 Matern", dict(discretization="C2 Matern")),
    ("rbf_Inverse Quadratic", dict(discretization="Inverse Quadratic"))])
def test_legacy_grid_reproduces_v1_10(tmp_path, name, case, kw):
    if case == "noL" and name == "two_L":
        pytest.skip("有电感的谱不带电感拟合，本来就拟合不好，不作比较")
    ref = np.load(REF)
    e = drt_core.run_one_file(write(tmp_path / "a.txt", ref[f"{name}|f"], ref[f"{name}|z"]),
                              DRTParams(tau_grid=LEGACY, **kw))
    old = ref[f"{case}|{name}|gamma"]
    new = np.interp(np.log(ref[f"{name}|tau"]), np.log(e.out_tau_vec), e.gamma, left=0, right=0)
    assert np.abs(new - old).max() < 0.02 * old.max()
    if case != "Im":                                      # 只用虚部时定不出 R∞
        assert e.R == pytest.approx(float(ref[f"{case}|{name}|R"]), abs=0.15)


def test_default_grid_finds_fast_process(tmp_path):
    """最高频 100 kHz，过程的 τ = 3 µs：旧网格从 10 µs 开始，放不对位置；默认网格可以。"""
    p = write(tmp_path / "a.txt", F, 2 + zarc(5, 3e-6) + zarc(20, 1e-3))
    new = drt_core.run_one_file(p, DRTParams(induct_idx=0))
    old = drt_core.run_one_file(p, DRTParams(induct_idx=0, tau_grid=LEGACY))
    fast_new, fast_old = peak_positions(new).min(), peak_positions(old).min()
    assert abs(np.log10(fast_new / 3e-6)) < 0.15 < abs(np.log10(fast_old / 3e-6))
    assert new.R == pytest.approx(2, abs=0.2)
    for e in (new, old):                                  # 测量范围中间的峰，两种网格一样
        assert np.abs(np.log10(peak_positions(e) / 1e-3)).min() < 0.05


@pytest.mark.parametrize("rbf", DISCRETIZATIONS)
def test_every_discretization_runs(tmp_path, rbf):
    e = drt_core.run_one_file(write(tmp_path / "a.txt", F, 3 + zarc(20, 1e-3) + zarc(60, 0.1)), DRTParams(discretization=rbf))
    assert np.abs(np.log10(peak_positions(e, 0.3) / 0.1)).min() < 0.1 and np.isfinite(e.gamma).all()


def test_real_part_only_works(tmp_path):
    """v1.10.0 及以前选 Re Data 必定报错（旧库里写错了变量名）。"""
    e = drt_core.run_one_file(write(tmp_path / "a.txt", F, 3 + zarc(20, 1e-3) + zarc(60, 0.1)), DRTParams(data_used="Re Data"))
    assert e.R == pytest.approx(3, abs=0.2)


@pytest.mark.parametrize("method", [m for m in LAMBDA_METHODS if m != "custom"])
def test_automatic_lambda(tmp_path, method):
    rng = np.random.default_rng(1)
    z = 3 + zarc(20, 1e-3) + zarc(60, 0.1)
    z = z + abs(z) * 0.005 * (rng.standard_normal(71) + 1j * rng.standard_normal(71))
    e = drt_core.run_one_file(write(tmp_path / "a.txt", F, z), DRTParams(param_select=method))
    assert 1e-8 <= e.lambda_value <= 1e2 and np.abs(np.log10(peak_positions(e, 0.3) / 0.1)).min() < 0.15


def test_discard_inductive_points(tmp_path):
    z = 3 + zarc(20, 1e-3) + 1j * W * 1e-5
    e = drt_core.run_one_file(write(tmp_path / "a.txt", F, z), DRTParams(induct_idx=2))
    assert len(e.freq) == len(e.Z_prime) == len(e.mu_Z_re) < 71 and e.Z_double_prime[0] < 0


def test_unsorted_and_repeated_frequencies(tmp_path):
    z = 3 + zarc(20, 1e-3) + zarc(60, 0.1)
    base = drt_core.run_one_file(write(tmp_path / "a.txt", F, z), DRTParams())
    i = np.random.default_rng(0).permutation(np.r_[np.arange(71), 5, 40])
    e = drt_core.run_one_file(write(tmp_path / "b.txt", F[i], z[i]), DRTParams())
    assert np.allclose(e.gamma, base.gamma, rtol=1e-6, atol=1e-6 * base.gamma.max())
    assert any("重复" in m for m in e.warnings) and any("重新排列" in m for m in e.warnings)
    with pytest.raises(ValueError, match="不是正数"):
        drt_core.run_one_file(write(tmp_path / "c.txt", np.r_[0.0, F[1:]], z), DRTParams())


def test_bad_combination_stops_before_the_batch(tmp_path):
    write(tmp_path / "a.txt", F, 3 + zarc(20, 1e-3))
    with pytest.raises(ValueError, match="不能这样组合"):
        drt_core.process_folder(str(tmp_path), str(tmp_path / "o.zip"),
                                DRTParams(data_used="Im Data", param_select="re-im"), log=lambda *_: None)
    with pytest.raises(ValueError, match="τ 网格"):
        drt_core.ridge_options(DRTParams(tau_grid="x"))


def test_hints_are_reported_in_chinese(tmp_path):
    """最低频 0.01 Hz，慢过程 τ = 100 s 没测完整：日志用中文说明，英文原文写进 parameters.txt。"""
    import zipfile
    (tmp_path / "in").mkdir()
    write(tmp_path / "in" / "a.txt", F, 3 + zarc(20, 1e-3) + zarc(200, 100))
    logs = []
    drt_core.process_folder(str(tmp_path / "in"), str(tmp_path / "o.zip"), DRTParams(), log=logs.append)
    assert any("1 条谱：τ 最大的一端还有峰" in x for x in logs)
    with zipfile.ZipFile(tmp_path / "o.zip") as zf:
        rec = zf.read("in_DRT/parameters.txt").decode("utf-8")
    assert "[提示 1 个文件]" in rec and "slowest collocation time" in rec and "tau_grid = 1/(2pi f)" in rec
