# -*- coding: utf-8 -*-
"""峰电流扣基线、b 值、电容贡献：用已知答案的合成数据检验。"""
import json
import zipfile

import numpy as np
import pytest
from pandas import read_excel

from ecsuite.core import cv_kinetics as K
from ecsuite.core import cv_map as M
from test_core import FakeOrigin
from test_cv_map import wait, win  # noqa: F401  win 是 fixture

RATES = [0.1, 0.2, 0.5, 1.0]


def make(b=0.5, slope=0.0, cap=0.0, shift=0.0, peak=1.0, rates=RATES):
    """每个扫速一圈：高斯峰 ∝ v^b + 电容电流 cap·v + 倾斜基线 slope·v·(E − 2.4)。"""
    up = np.linspace(2.5, 4.2, 600)
    dn = up[::-1][1:]
    g = lambda e, c: np.exp(-((e - c) / 0.08) ** 2)
    out = []
    for n, v in enumerate(rates, 1):
        ia = peak * v ** b * g(up, 3.5 + shift * v) + cap * v + slope * v * (up - 2.4)
        ic = -0.8 * peak * v ** b * g(dn, 3.35 - shift * v) - cap * v - slope * v * (4.3 - dn)
        out.append(M.Loop(n, "s.txt", np.r_[up, dn], np.r_[ia, ic] / 1000, v, True, True))
    return out


@pytest.mark.parametrize("b", [0.5, 0.75, 1.0])
def test_b_value(b):
    r = K.analyze(make(b))
    for kind in M.KINDS:
        assert r.b_raw[kind].b == pytest.approx(b, abs=2e-3)
        assert r.b_raw[kind].r2 > 0.9999


def test_baseline_removed():
    """扣掉倾斜基线后，峰电流回到真值。主结果 b 用实测电流，等于直接回归。"""
    r = K.analyze(make(0.5, slope=0.3))
    for kind in M.KINDS:
        ip = [abs(p.raw) for p in r.peaks[kind]]
        assert r.b_raw[kind].b == pytest.approx(np.polyfit(np.log10(RATES), np.log10(ip), 1)[0], abs=1e-9)
        assert r.b_raw[kind].b > 0.55
        assert r.b_net[kind].b == pytest.approx(0.5, abs=0.01)
    for p, v in zip(r.peaks["anodic"], RATES):
        assert p.net == pytest.approx(v ** 0.5, rel=0.01)


def simulate_diffusion(v, d=1e-10, c0=1e-2, lo=3.05, hi=3.85, nt=1500, n=250):
    """可逆反应、半无限扩散的 CV：隐式差分解扩散方程，能斯特边界，1 cm²。v 用 mV/s，电流 A。没有用到 b。"""
    from scipy.linalg import solve_banded
    f = 96485.33212 / (8.314462618 * 298.15)
    total = 2 * (hi - lo) / (v / 1000)
    dt = total / nt
    e = lo + (hi - lo) * (1 - np.abs(1 - np.arange(1, nt + 1) / nt * 2))
    x = np.sqrt(d * dt) / 5 * np.sinh(np.linspace(0, 1, n) * 8) / np.sinh(8 / (n - 1)) * 1.0
    x *= max(1.0, 6 * np.sqrt(d * total) / x[-1])
    h = np.diff(x)
    w = np.r_[h[0] / 2, (h[1:] + h[:-1]) / 2, h[-1] / 2]
    k, ab = d * dt / h, np.zeros((3, n))
    ab[1] = w
    ab[1, :-1] += k
    ab[1, 1:] += k
    ab[0, 1:], ab[2, :-1] = -k, -k
    ab[1, 0] = ab[1, -1] = 1
    ab[0, 1] = ab[2, -2] = 0
    c, cur = np.ones(n), []
    for ee in e:
        b = w * c
        b[0], b[-1] = 1 / (1 + np.exp(f * (ee - 3.45))), 1
        new = solve_banded((1, 1), ab, b)
        cur.append(96485.33212 * c0 * (d * (new[1] - new[0]) / h[0] + w[0] * (c[0] - new[0]) / dt))
        c = new
    return e, np.array(cur), 0.4463 * 96485.33212 * c0 * np.sqrt(f * v / 1000 * d)


def test_b_from_diffusion_theory():
    """由扩散方程算出的 CV：峰电流符合 Randles–Ševčík，b = 0.5，没有电容贡献。"""
    loops = []
    for n, v in enumerate(RATES, 1):
        e, i, ip = simulate_diffusion(v)
        assert i.max() == pytest.approx(ip, rel=0.01)
        loops.append(M.Loop(n, "s", e, i, v, True, True))
    r = K.analyze(loops)
    for kind in M.KINDS:
        assert r.b_raw[kind].b == pytest.approx(0.5, abs=2e-3)
    assert np.abs(r.cap).max() < 0.5 and r.quality == "ok"


def test_b_from_surface_theory():
    """表面可逆反应的解析式 i ∝ v·x/(1+x)²：b = 1，全部是电容贡献。"""
    up = np.linspace(3.05, 3.85, 800)
    e = np.r_[up, up[::-1][1:]]
    x = np.exp(38.92 * (e - 3.45))
    s = np.where(np.arange(e.size) < up.size, 1, -1)
    r = K.analyze([M.Loop(n, "s", e, 1e-3 * v * s * x / (1 + x) ** 2, v, True, True) for n, v in enumerate(RATES, 1)])
    for kind in M.KINDS:
        assert r.b_raw[kind].b == pytest.approx(1.0, abs=1e-6)
    np.testing.assert_allclose(r.cap, 100, atol=0.01)


def test_capacitive_share():
    r = K.analyze(make(0.5, cap=0.2))
    v = np.array(RATES)
    q_cap, q_dif = 0.4 * 1.7 * v, np.sqrt(np.pi) * 0.08 * 1.8 * np.sqrt(v)
    np.testing.assert_allclose(r.cap, 100 * q_cap / (q_cap + q_dif), atol=0.1)
    np.testing.assert_allclose(r.k1["anodic"], 0.2, atol=1e-6)
    assert r.quality == "ok" and not r.notes
    for kind in M.KINDS:                            # 换向点的电流突跳不能带偏基线
        assert r.b_net[kind].b == pytest.approx(0.5, abs=2e-3)


def test_moving_peak_is_flagged():
    r = K.analyze(make(0.5, shift=0.15))
    assert r.quality == "bad"
    assert any("不要引用" in n for n in r.notes)
    assert "不可引用" in K.summary(r)


def test_current_rising_to_edge_is_not_a_peak():
    e = np.linspace(0.01, 2, 500)
    assert K.find_peak(e, -np.exp(-e / 0.1), "cathodic") is None
    r = K.analyze(make(peak=0.0, cap=0.2))
    assert r.b_raw == r.b_net == {"anodic": None, "cathodic": None}
    assert sum("没有找到峰" in n for n in r.notes) == 2


def test_range_picks_the_other_peak():
    loops = make(0.5)
    for lp in loops:
        n = 600
        lp.i[:n] += 0.4e-3 * lp.rate * np.exp(-((lp.e[:n] - 2.9) / 0.06) ** 2)
    assert K.analyze(loops).peaks["anodic"][0].e == pytest.approx(3.5, abs=0.01)
    r = K.analyze(loops, {"anodic": (2.7, 3.1)})
    assert r.peaks["anodic"][0].e == pytest.approx(2.9, abs=0.01)
    assert r.b_net["anodic"].b == pytest.approx(1.0, abs=0.01)


def test_needs_three_rates():
    with pytest.raises(M.SelectError, match="至少需要 3 个"):
        K.analyze(make(rates=[0.1, 0.2]))


def test_export_and_origin_script(tmp_path):
    from ecsuite.core import cv_kinetics_origin_script as S
    from ecsuite.core import diffusion
    res = K.export_kinetics(make(0.5, slope=0.3), tmp_path, "样品", log=lambda *a: None)
    with zipfile.ZipFile(res["zip_path"]) as zf:
        zf.extractall(tmp_path / "x")
    x = tmp_path / "x"
    assert set(read_excel(x / "CV_kinetics.xlsx", sheet_name=None)) == {"峰电流", "b 值", "电容贡献", "氧化 k1 k2", "还原 k1 k2", "说明"}
    code = (x / "origin" / K.SCRIPT_NAME).read_text(encoding="utf-8")
    assert "@@DATA@@" not in code
    compile(code, K.SCRIPT_NAME, "exec")
    data = json.loads(json.dumps(K.pack_origin(res["result"])))
    made = S.build_project(FakeOrigin(), data)
    assert made["graphs"] == ["CV_b_value", "CV_ip_sqrt_v", "CV_capacitive", "CV_contribution"]
    # 扣基线的极值表能直接给扩散系数用：斜率 = 1 mA/(mV/s)^½
    p = K.save_extrema(res["result"], tmp_path, "样品")
    lists = M.diffusion_lists(make())
    d = diffusion.calc_diffusion(p, lists["v_text"], lists["seg_text"], "1", "1", "0.01")
    assert d.pos.slope == pytest.approx(1e-3 * np.sqrt(1000), rel=0.01)


def donghua(tmp_path):
    lines = []
    for lp in make(0.5, slope=0.3):
        lines += [f"Segment{lp.seg}(循环伏安法(Multiple CV))", "E(V),I(A)"] + [f"{a:.5f},{b:.6e}" for a, b in zip(lp.e, lp.i)]
    p = tmp_path / "cv.txt"
    p.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return p


def test_cli(tmp_path, capsys):
    from ecsuite import cli
    p = donghua(tmp_path)
    base = ["cv-kinetics", str(p), "--rates", *map(str, RATES), "--counts", "1"]
    assert cli.main(base) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["outputs"] == [] and out["result"]["b"]["anodic"]["baseline_corrected"]["b"] == pytest.approx(0.5, abs=0.01)
    assert out["result"]["b"]["anodic"]["raw"]["b"] > 0.55
    assert cli.main([*base, "-o", str(tmp_path / "o"), "--ox-range", "3.2", "3.8"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["outputs"]) == 2 and all((tmp_path / "o" / q).exists() for q in out["outputs"])
    assert cli.main([*base, "--ox-range", "3", "3"]) == 2


def test_ui(win, qapp, tmp_path):  # noqa: F811
    page = win.cv_page
    page.ed_xlsx.setText(str(donghua(tmp_path)))
    page.ed_out.setText(str(tmp_path / "out"))
    lc, kc = page.loop_card, page.kin_card
    assert not kc.bt_calc.isEnabled()
    lc.ed_rates.setText("0.1 0.2 0.5 1")
    lc.ed_counts.setText("1")
    lc.load()
    wait(qapp, lambda: not lc.is_running() and lc.loops and kc.bt_calc.isEnabled())
    kc.ed_range["anodic"].setText("3.2")
    kc.calc()
    assert kc.result is None and "两个不同的数" in kc.lb_result.text()
    kc.ed_range["anodic"].setText("")
    kc.calc()
    assert "扣基线后 0.50" in kc.lb_result.text() and kc.bt_export.isEnabled()
    win.toggle_theme()                              # 换深浅色不能丢结果
    assert kc.result is not None and kc.plot.isVisibleTo(kc)
    win.toggle_theme()
    kc._to_diffusion()
    assert "扣基线" in win.diff_page.ed_extrema.text() and win.diff_page.ed_seg.text() == "1 2 3 4"
    done = []
    kc.exported.connect(done.append)
    kc.export()
    wait(qapp, lambda: done and not kc.is_running())
    assert (tmp_path / "out" / "cv_CV动力学.zip").exists()
    lc.table.item(0, 0).setCheckState(0)          # 改了选圈，旧结果要作废
    wait(qapp, lambda: kc.result is None)
    assert not kc.bt_export.isEnabled()
