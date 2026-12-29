# -*- coding: utf-8 -*-
"""等效电路拟合核心引擎测试（E1 电路引擎 + E2 分段 / 初值 / 拟合）。"""
import math
import time

import numpy as np
import pytest

from ecsuite.core.eisfit import (
    ArcSplit,
    CDCParseError,
    Circuit,
    FitResult,
    Spectrum,
    TEMPLATES,
    detect_arcs,
    fit_spectrum,
    initial_guess,
    parse_cdc,
    z_capacitor,
    z_cpe,
    z_inductor,
    z_resistor,
    z_warburg,
    z_warburg_open,
    z_warburg_short,
)


# ------------------------------------------------------------------ 辅助：合成带噪阻抗谱
def make_noisy_spectrum(
    name: str,
    cdc: str,
    true_params: dict[str, float],
    freq: np.ndarray,
    noise_rel: float = 0.005,
    seed: int = 42,
) -> tuple[Spectrum, Circuit]:
    circ = parse_cdc(cdc)
    z_clean = circ.impedance(freq, true_params)
    if noise_rel > 0.0:
        rng = np.random.default_rng(seed)
        sigma = noise_rel * np.abs(z_clean)
        z_noisy = z_clean + rng.normal(0.0, sigma) + 1j * rng.normal(0.0, sigma)
    else:
        z_noisy = z_clean
    return Spectrum(name=name, freq=freq, z=z_noisy), circ


# 各固定模板的参数回收测试样例（典型锂电参数，固定随机种子）
TEMPLATE_CASES = [
    (
        "single_arc",
        np.logspace(5, -1, 61),
        {"R1": 5.0, "CPE1-T": 2.0e-5, "CPE1-P": 0.85, "R2": 50.0},
        ["R1", "R2"],
        101,
    ),
    (
        "randles_w",
        np.logspace(5, -2, 71),
        {"R1": 4.0, "CPE1-T": 3.0e-5, "CPE1-P": 0.85, "R2": 40.0, "W1-σ": 12.0},
        ["R1", "R2", "W1-σ"],
        102,
    ),
    (
        "single_wo",
        np.logspace(5, -2, 71),
        {
            "R1": 3.5,
            "CPE1-T": 2.5e-5,
            "CPE1-P": 0.86,
            "R2": 45.0,
            "Wo1-R": 30.0,
            "Wo1-T": 4.0,
            "Wo1-P": 0.48,
        },
        ["R1", "R2", "Wo1-R", "Wo1-T"],
        103,
    ),
    (
        "double_w",
        np.logspace(5, -2, 71),
        {
            "R1": 3.0,
            "CPE1-T": 5.0e-6,
            "CPE1-P": 0.88,
            "R2": 20.0,
            "CPE2-T": 8.0e-4,
            "CPE2-P": 0.82,
            "R3": 60.0,
            "W1-σ": 10.0,
        },
        ["R1", "R2", "R3", "W1-σ"],
        104,
    ),
    (
        "double_wo",
        np.logspace(5, -2, 71),
        {
            "R1": 3.0,
            "CPE1-T": 5.0e-6,
            "CPE1-P": 0.88,
            "R2": 22.0,
            "CPE2-T": 6.0e-4,
            "CPE2-P": 0.83,
            "R3": 55.0,
            "Wo1-R": 35.0,
            "Wo1-T": 5.0,
            "Wo1-P": 0.47,
        },
        ["R1", "R2", "R3", "Wo1-R", "Wo1-T"],
        105,
    ),
    (
        "double_wo_l",
        np.logspace(5, -2, 71),
        {
            "L1": 3.0e-6,
            "R1": 3.0,
            "CPE1-T": 5.0e-6,
            "CPE1-P": 0.88,
            "R2": 22.0,
            "CPE2-T": 6.0e-4,
            "CPE2-P": 0.83,
            "R3": 55.0,
            "Wo1-R": 35.0,
            "Wo1-T": 5.0,
            "Wo1-P": 0.47,
        },
        ["L1", "R1", "R2", "R3", "Wo1-R", "Wo1-T"],
        106,
    ),
    (
        "triple_w",
        np.logspace(6, -2, 81),
        {
            "R1": 2.5,
            "CPE1-T": 1.5e-6,
            "CPE1-P": 0.90,
            "R2": 15.0,
            "CPE2-T": 8.0e-5,
            "CPE2-P": 0.85,
            "R3": 30.0,
            "CPE3-T": 4.0e-3,
            "CPE3-P": 0.82,
            "R4": 60.0,
            "W1-σ": 8.0,
        },
        ["R1", "R2", "R3", "R4", "W1-σ"],
        107,
    ),
]


# ------------------------------------------------------------------ 1. 元件公式
class TestElementFormulas:
    def test_basic_elements_exact(self):
        freq = np.logspace(5, -2, 60)
        omega = 2.0 * np.pi * freq

        # R
        r = 12.34
        zr = z_resistor(omega, r)
        assert np.allclose(zr, r + 0j, rtol=1e-12, atol=0.0)

        # C
        c = 4.7e-6
        zc = z_capacitor(omega, c)
        zc_exact = 1.0 / (1j * omega * c)
        assert np.max(np.abs(zc - zc_exact) / np.abs(zc_exact)) < 1e-12
        assert np.all(zc.imag < 0)

        # L
        l_val = 2.5e-6
        zl = z_inductor(omega, l_val)
        zl_exact = 1j * omega * l_val
        assert np.max(np.abs(zl - zl_exact) / np.abs(zl_exact)) < 1e-12
        assert np.all(zl.imag > 0)

        # Q / CPE
        t_val, p_val = 3.2e-5, 0.82
        zq = z_cpe(omega, t_val, p_val)
        zq_exact = 1.0 / (t_val * (1j * omega) ** p_val)
        assert np.max(np.abs(zq - zq_exact) / np.abs(zq_exact)) < 1e-12
        assert np.all(zq.imag < 0)

        # W（半无限 Warburg）
        sigma = 15.6
        zw = z_warburg(omega, sigma)
        zw_exact = sigma * np.sqrt(2.0) / np.sqrt(1j * omega)
        assert np.max(np.abs(zw - zw_exact) / np.abs(zw_exact)) < 1e-12
        assert np.allclose(zw.real, -zw.imag, rtol=1e-12)

    def test_warburg_open_and_short_exact_and_stability(self):
        freq = np.logspace(4, -2, 50)
        omega = 2.0 * np.pi * freq
        r, t, p = 35.0, 2.5, 0.48
        x = (1j * omega * t) ** p

        # 中等范围与直接解析式对比
        z_wo = z_warburg_open(omega, r, t, p)
        z_wo_exact = r * (np.cosh(x) / np.sinh(x)) / x
        mid = (np.abs(x) > 1e-3) & (x.real < 20.0)
        assert np.any(mid)
        assert np.max(np.abs(z_wo[mid] - z_wo_exact[mid]) / np.abs(z_wo_exact[mid])) < 1e-12

        z_ws = z_warburg_short(omega, r, t, p)
        z_ws_exact = r * np.tanh(x) / x
        assert np.max(np.abs(z_ws[mid] - z_ws_exact[mid]) / np.abs(z_ws_exact[mid])) < 1e-12

        # 极端频率：|x| < 1e-8 和 |x| > 50（高频/低频均不溢出、无 NaN）
        omega_extreme = np.array([1e-18, 1e-10, 1e-5, 1e2, 1e8, 1e14])
        z_wo_ext = z_warburg_open(omega_extreme, r, 1.0, 0.5)
        z_ws_ext = z_warburg_short(omega_extreme, r, 1.0, 0.5)
        assert np.all(np.isfinite(z_wo_ext))
        assert np.all(np.isfinite(z_ws_ext))

        # 极小 x 时：Wo -> R*(1/x^2 + 1/3)，Ws -> R
        x_tiny = (1j * omega_extreme[0] * 1.0) ** 0.5
        wo_asymp = r * (1.0 / (x_tiny ** 2) + 1.0 / 3.0)
        assert abs(z_wo_ext[0] - wo_asymp) / abs(wo_asymp) < 1e-12
        assert abs(z_ws_ext[0] - r) / r < 1e-12

        # 极大 x（Re(x) > 25）时：Wo -> R/x，Ws -> R/x
        x_huge = (1j * omega_extreme[-1] * 1.0) ** 0.5
        asymp_huge = r / x_huge
        assert abs(z_wo_ext[-1] - asymp_huge) / abs(asymp_huge) < 1e-12
        assert abs(z_ws_ext[-1] - asymp_huge) / abs(asymp_huge) < 1e-12


# ------------------------------------------------------------------ 2. CDC 解析与模板
class TestCDCParserAndTemplates:
    def test_all_templates_parse_and_structure(self):
        expected_keys = [
            "auto",
            "single_arc",
            "randles_w",
            "single_wo",
            "double_w",
            "double_wo",
            "double_wo_l",
            "triple_w",
            "custom",
        ]
        assert list(TEMPLATES.keys()) == expected_keys
        for key, tmpl in TEMPLATES.items():
            assert tmpl.key == key
            assert tmpl.label
            assert tmpl.description
            if tmpl.cdc:
                circ = parse_cdc(tmpl.cdc)
                assert isinstance(circ, Circuit)
                assert circ.normalized_cdc == tmpl.cdc
                for pname in tmpl.aliases:
                    assert pname in circ.param_names

        assert len(parse_cdc(TEMPLATES["single_arc"].cdc).arcs) == 1
        assert len(parse_cdc(TEMPLATES["randles_w"].cdc).arcs) == 1
        assert len(parse_cdc(TEMPLATES["single_wo"].cdc).arcs) == 1
        assert len(parse_cdc(TEMPLATES["double_w"].cdc).arcs) == 2
        assert len(parse_cdc(TEMPLATES["double_wo"].cdc).arcs) == 2
        assert len(parse_cdc(TEMPLATES["double_wo_l"].cdc).arcs) == 2
        assert parse_cdc(TEMPLATES["double_wo_l"].cdc).has_inductor is True
        assert len(parse_cdc(TEMPLATES["triple_w"].cdc).arcs) == 3

    def test_numbering_units_and_impedance_equivalence(self):
        c1 = parse_cdc("R(QR)(QR)")
        assert [e.name for e in c1.elements] == ["R1", "CPE1", "R2", "CPE2", "R3"]
        assert c1.param_names == [
            "R1", "CPE1-T", "CPE1-P", "R2", "CPE2-T", "CPE2-P", "R3"
        ]
        assert c1.units == [
            "Ω", "F·s^(P−1)", "无量纲", "Ω", "F·s^(P−1)", "无量纲", "Ω"
        ]

        # [...] 显式串联 与 (...) 交替括号等价，CPE 与 Q 等价，忽略空格
        freq = np.logspace(5, -1, 40)
        ca = parse_cdc("R(Q(RW))")
        cb = parse_cdc(" R ( CPE [ R W ] ) ")
        assert ca.normalized_cdc == "R(Q(RW))"
        assert cb.normalized_cdc == "R(Q(RW))"
        assert ca.param_names == cb.param_names
        params = [5.0, 2e-5, 0.85, 30.0, 10.0]
        za = ca.impedance(freq, params)
        zb = cb.impedance(freq, params)
        assert np.allclose(za, zb, rtol=1e-14, atol=0.0)

        # 与直接解析式逐点核对 R(Q(RW))
        omega = 2.0 * np.pi * freq
        z_ref = 5.0 + 1.0 / (
            1.0 / z_cpe(omega, 2e-5, 0.85) + 1.0 / (30.0 + z_warburg(omega, 10.0))
        )
        assert np.max(np.abs(za - z_ref) / np.abs(z_ref)) < 1e-12

    @pytest.mark.parametrize(
        "bad_cdc,expected_substr",
        [
            ("", "不能为空"),
            ("   ", "不能为空"),
            ("R(QR", "括号不匹配"),
            ("R(QR))", "括号不匹配"),
            ("R(QR]", "括号不匹配"),
            ("R[QR)", "括号不匹配"),
            ("R(XR)", "未知元件 X"),
            ("r(QR)", "未知元件 r"),
            ("R(Wa)", "未知元件 Wa"),
            ("R(Q)", "至少要有两个元件"),
            ("R()", "不能为空"),
            ("R[]", "不能为空"),
        ],
    )
    def test_cdc_parse_errors_chinese(self, bad_cdc, expected_substr):
        with pytest.raises(CDCParseError) as exc_info:
            parse_cdc(bad_cdc)
        msg = str(exc_info.value)
        assert expected_substr in msg
        if bad_cdc.strip():
            assert "第" in msg and "字符" in msg

    def test_spectrum_sorts_high_to_low(self):
        freq_asc = np.logspace(-2, 5, 20)
        z_asc = 5.0 + 1.0 / (1j * 2 * np.pi * freq_asc * 1e-4)
        spec = Spectrum(name="s1", freq=freq_asc, z=z_asc)
        assert np.all(spec.freq[:-1] >= spec.freq[1:])
        assert spec.freq[0] == pytest.approx(1e5)
        assert spec.z[0] == z_asc[-1]


# ------------------------------------------------------------------ 3. 自动分段与初值
class TestAutoSegmentationAndGuess:
    def test_detect_single_arc_no_tail(self):
        spec, _ = make_noisy_spectrum(
            "single_no_tail",
            "R(QR)",
            {"R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0},
            np.logspace(5, -1, 61),
            noise_rel=0.005,
            seed=201,
        )
        split = detect_arcs(spec)
        assert isinstance(split, ArcSplit)
        assert len(split.peaks) == 1
        assert split.has_tail is False
        assert split.splits == []

    def test_detect_single_arc_with_tail(self):
        spec, _ = make_noisy_spectrum(
            "single_tail",
            "R(Q(RW))",
            {"R1": 4.0, "CPE1-T": 3e-5, "CPE1-P": 0.85, "R2": 40.0, "W1-σ": 12.0},
            np.logspace(5, -2, 71),
            noise_rel=0.005,
            seed=202,
        )
        split = detect_arcs(spec)
        assert len(split.peaks) == 1
        assert split.has_tail is True
        assert len(split.splits) == 1
        assert split.peaks[0] < split.splits[0] < spec.freq.size - 1
        # 尾部点数 >= 6
        assert spec.freq.size - split.splits[0] >= 6

    def test_detect_double_arc_and_split_between_peaks(self):
        # 双弧 + 有限扩散
        spec_tail, _ = make_noisy_spectrum(
            "double_tail",
            "R(QR)(Q(RWo))",
            {
                "R1": 3.0,
                "CPE1-T": 5e-6,
                "CPE1-P": 0.88,
                "R2": 22.0,
                "CPE2-T": 6e-4,
                "CPE2-P": 0.83,
                "R3": 55.0,
                "Wo1-R": 35.0,
                "Wo1-T": 5.0,
                "Wo1-P": 0.47,
            },
            np.logspace(5, -2, 71),
            noise_rel=0.005,
            seed=203,
        )
        sp1 = detect_arcs(spec_tail)
        assert len(sp1.peaks) == 2
        assert sp1.has_tail is True
        assert len(sp1.splits) == 2
        assert sp1.peaks[0] < sp1.splits[0] < sp1.peaks[1] < sp1.splits[1]

        # 双弧无尾部
        spec_no_tail, _ = make_noisy_spectrum(
            "double_no_tail",
            "R(QR)(QR)",
            {
                "R1": 3.0,
                "CPE1-T": 5e-6,
                "CPE1-P": 0.88,
                "R2": 22.0,
                "CPE2-T": 6e-4,
                "CPE2-P": 0.83,
                "R3": 55.0,
            },
            np.logspace(5, -2, 71),
            noise_rel=0.005,
            seed=204,
        )
        sp2 = detect_arcs(spec_no_tail)
        assert len(sp2.peaks) == 2
        assert sp2.has_tail is False
        assert len(sp2.splits) == 1
        assert sp2.peaks[0] < sp2.splits[0] < sp2.peaks[1]

    def test_detect_triple_arc(self):
        spec, _ = make_noisy_spectrum(
            "triple",
            "R(QR)(QR)(Q(RW))",
            {
                "R1": 2.5,
                "CPE1-T": 1.5e-6,
                "CPE1-P": 0.90,
                "R2": 15.0,
                "CPE2-T": 8.0e-5,
                "CPE2-P": 0.85,
                "R3": 30.0,
                "CPE3-T": 4.0e-3,
                "CPE3-P": 0.82,
                "R4": 60.0,
                "W1-σ": 8.0,
            },
            np.logspace(6, -2, 81),
            noise_rel=0.005,
            seed=205,
        )
        sp = detect_arcs(spec)
        assert len(sp.peaks) == 3
        assert sp.has_tail is True
        assert len(sp.splits) == 3
        assert sp.peaks[0] < sp.splits[0] < sp.peaks[1] < sp.splits[1] < sp.peaks[2] < sp.splits[2]

    def test_forced_n_arcs_split_and_merge(self):
        # 单弧强制拆成 2 弧
        spec1, _ = make_noisy_spectrum(
            "s1",
            "R(QR)",
            {"R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0},
            np.logspace(5, -1, 61),
            noise_rel=0.0,
        )
        sp_up = detect_arcs(spec1, n_arcs=2)
        assert len(sp_up.peaks) == 2
        assert len(sp_up.splits) == 1
        assert sp_up.peaks[0] < sp_up.splits[0] < sp_up.peaks[1]

        # 三弧强制合并成 2 弧
        spec3, _ = make_noisy_spectrum(
            "s3",
            "R(QR)(QR)(Q(RW))",
            {
                "R1": 2.5,
                "CPE1-T": 1.5e-6,
                "CPE1-P": 0.90,
                "R2": 15.0,
                "CPE2-T": 8.0e-5,
                "CPE2-P": 0.85,
                "R3": 30.0,
                "CPE3-T": 4.0e-3,
                "CPE3-P": 0.82,
                "R4": 60.0,
                "W1-σ": 8.0,
            },
            np.logspace(6, -2, 81),
            noise_rel=0.0,
        )
        sp_down = detect_arcs(spec3, n_arcs=2)
        assert len(sp_down.peaks) == 2
        assert sp_down.peaks[0] < sp_down.splits[0] < sp_down.peaks[1]

    def test_initial_guess_inductive_rs_interpolation_and_custom_circuit(self):
        # 含高频电感时 Rs 由 Z'' 过零插值，L 由最高频 Z''/ω 估计
        spec, circ = make_noisy_spectrum(
            "ind",
            "LR(CR)",
            {"L1": 5e-6, "R1": 4.0, "C1": 1e-5, "R2": 40.0},
            np.logspace(5, -1, 61),
            noise_rel=0.0,
        )
        g = initial_guess(spec, circ)
        assert abs(g["R1"] - 4.0) / 4.0 < 0.2
        assert abs(g["L1"] - 5e-6) / 5e-6 < 0.2
        assert abs(g["R2"] - 40.0) / 40.0 < 0.2

        # 自定义含 Ws 和额外串联 R 的电路能生成合理有限初值
        circ_custom = parse_cdc("R(QR)WsR")
        g_custom = initial_guess(spec, circ_custom)
        assert list(g_custom.keys()) == circ_custom.param_names
        assert all(math.isfinite(v) and v > 0 for v in g_custom.values())


# ------------------------------------------------------------------ 4. 参数回收与 ×3 偏移初值
class TestParameterRecovery:
    @pytest.mark.parametrize("key,freq,true_params,primary_keys,seed", TEMPLATE_CASES)
    def test_template_recovery_auto_guess(self, key, freq, true_params, primary_keys, seed):
        cdc = TEMPLATES[key].cdc
        spec, circ = make_noisy_spectrum(key, cdc, true_params, freq, noise_rel=0.005, seed=seed)

        t0 = time.perf_counter()
        res = fit_spectrum(spec, circ)
        elapsed = time.perf_counter() - t0

        assert isinstance(res, FitResult)
        assert res.status != "失败", f"{key} 拟合失败：{res.warnings}"
        assert elapsed < 2.0, f"{key} 单条谱拟合耗时 {elapsed:.2f}s 超过 2s 要求"

        # 主要参数偏差 < 3%，CPE-P 偏差 < 0.03
        for pname in primary_keys:
            rel_err = abs(res.params[pname] - true_params[pname]) / abs(true_params[pname])
            assert rel_err < 0.03, (
                f"{key} 参数 {pname} 回收偏差过大：真值={true_params[pname]}, "
                f"拟合={res.params[pname]:.6g}, 误差={rel_err*100:.2f}%"
            )
        for pname, tval in true_params.items():
            if pname.endswith("-P") and pname.startswith("CPE"):
                abs_err = abs(res.params[pname] - tval)
                assert abs_err < 0.03, (
                    f"{key} 参数 {pname} 偏差过大：真值={tval}, 拟合={res.params[pname]:.4f}"
                )

        # 检查派生量与曲线长度
        assert res.freq_smooth.size == 200
        assert res.z_smooth.size == 200
        assert res.z_fit.size == spec.freq.size
        assert res.mask.size == spec.freq.size
        assert sum(k[-1].isdigit() for k in res.derived) == 2 * len(circ.arcs)      # 另有按含义命名的一份

    @pytest.mark.parametrize("key,freq,true_params,primary_keys,seed", TEMPLATE_CASES)
    def test_template_recovery_perturbed_3x_init(self, key, freq, true_params, primary_keys, seed):
        cdc = TEMPLATES[key].cdc
        spec, circ = make_noisy_spectrum(key, cdc, true_params, freq, noise_rel=0.005, seed=seed)

        # 正值参数故意偏 ×3，指数参数也加偏移（限在 [0.4, 0.95]）
        bad_init: dict[str, float] = {}
        for name, is_log in zip(circ.param_names, circ.is_log_param):
            if is_log:
                bad_init[name] = true_params[name] * 3.0
            else:
                bad_init[name] = float(np.clip(true_params[name] - 0.15, 0.4, 0.95))

        res = fit_spectrum(spec, circ, init=bad_init)
        assert res.status != "失败", f"{key} 偏移初值拟合失败：{res.warnings}"
        for pname in primary_keys:
            rel_err = abs(res.params[pname] - true_params[pname]) / abs(true_params[pname])
            assert rel_err < 0.03, (
                f"{key} (×3初值) 参数 {pname} 偏差={rel_err*100:.2f}%"
            )
        for pname, tval in true_params.items():
            if pname.endswith("-P") and pname.startswith("CPE"):
                assert abs(res.params[pname] - tval) < 0.03


# ------------------------------------------------------------------ 5. 固定参数、权重、诊断与自动模式
class TestFixedParamsWeightingAndDiagnostics:
    def test_fixed_rs_recovery_and_dof(self):
        true_p = {
            "R1": 3.0,
            "CPE1-T": 5.0e-6,
            "CPE1-P": 0.88,
            "R2": 22.0,
            "CPE2-T": 6.0e-4,
            "CPE2-P": 0.83,
            "R3": 55.0,
            "Wo1-R": 35.0,
            "Wo1-T": 5.0,
            "Wo1-P": 0.47,
        }
        freq = np.logspace(5, -2, 71)
        spec, circ = make_noisy_spectrum("fix_rs", "R(QR)(Q(RWo))", true_p, freq, noise_rel=0.005, seed=105)

        res_free = fit_spectrum(spec, circ)
        res_fixed = fit_spectrum(spec, circ, fixed={"R1": 3.0})

        assert res_fixed.status != "失败"
        assert res_fixed.params["R1"] == pytest.approx(3.0, rel=0.0, abs=0.0)
        assert res_fixed.stderr["R1"] == 0.0
        assert res_fixed.stderr_pct["R1"] == 0.0
        assert res_fixed.ci95["R1"] == (3.0, 3.0)

        # 自由度比全自由多 1（扣除 1 个固定参数，n_free 减 1 -> dof 加 1）
        assert res_fixed.dof == 2 * res_fixed.n_used - (circ.n_params - 1)
        assert res_fixed.dof == res_free.dof + 1

        # 其余主要参数仍能准确回收
        for pname in ("R2", "R3", "Wo1-R", "Wo1-T"):
            assert abs(res_fixed.params[pname] - true_p[pname]) / true_p[pname] < 0.03

        # 全部参数固定时也能正常评估残差与拟合曲线
        res_all_fixed = fit_spectrum(spec, circ, fixed=true_p)
        assert res_all_fixed.status != "失败"
        assert res_all_fixed.dof == 2 * res_all_fixed.n_used
        assert all(v == 0.0 for v in res_all_fixed.stderr.values())

        # 未知固定参数名应报中文错
        with pytest.raises(ValueError, match="未知的固定参数"):
            fit_spectrum(spec, circ, fixed={"NoSuchParam": 1.0})

    @pytest.mark.parametrize("weighting", ["modulus", "proportional", "unit"])
    def test_all_weightings(self, weighting):
        true_p = {"R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0}
        freq = np.logspace(5, -1, 61)
        circ = parse_cdc("R(QR)")
        z_clean = circ.impedance(freq, true_p)
        rng = np.random.default_rng(302)
        if weighting == "proportional":
            # 比例加权对应实部/虚部分别按各自幅值比例含噪的场景
            z_noisy = (
                z_clean.real * (1.0 + rng.normal(0.0, 0.005, size=freq.size))
                + 1j * z_clean.imag * (1.0 + rng.normal(0.0, 0.005, size=freq.size))
            )
            spec = Spectrum(name="w_proportional", freq=freq, z=z_noisy)
        else:
            spec, circ = make_noisy_spectrum(f"w_{weighting}", "R(QR)", true_p, freq, noise_rel=0.005, seed=302)
        res = fit_spectrum(spec, circ, weighting=weighting)
        assert res.status != "失败"
        assert res.weighting == weighting
        assert abs(res.params["R1"] - 5.0) / 5.0 < 0.03
        assert abs(res.params["R2"] - 50.0) / 50.0 < 0.03

    def test_auto_template_selection_and_warm_start(self):
        freq = np.logspace(5, -2, 71)
        p_single = {
            "R1": 3.5, "CPE1-T": 2.5e-5, "CPE1-P": 0.86,
            "R2": 45.0, "Wo1-R": 30.0, "Wo1-T": 4.0, "Wo1-P": 0.48,
        }
        spec1, _ = make_noisy_spectrum("auto1", "R(Q(RWo))", p_single, freq, noise_rel=0.005, seed=303)
        res1 = fit_spectrum(spec1, "auto")
        assert res1.template_key == "single_wo"
        assert res1.status != "失败"

        p_double = {
            "R1": 3.0, "CPE1-T": 5e-6, "CPE1-P": 0.88, "R2": 22.0,
            "CPE2-T": 6e-4, "CPE2-P": 0.83, "R3": 55.0,
            "Wo1-R": 35.0, "Wo1-T": 5.0, "Wo1-P": 0.47,
        }
        spec2, circ2 = make_noisy_spectrum("auto2", "R(QR)(Q(RWo))", p_double, freq, noise_rel=0.005, seed=304)
        res2 = fit_spectrum(spec2, "auto")
        assert res2.template_key == "double_wo"
        assert res2.status != "失败"

        # 暖启动：相近谱以 res2 作起点，应快速收敛且精度达标
        p_double_next = dict(p_double, R3=58.0)
        spec3, _ = make_noisy_spectrum("auto3", "R(QR)(Q(RWo))", p_double_next, freq, noise_rel=0.005, seed=305)
        res3 = fit_spectrum(spec3, circ2, warm_start=res2)
        assert res3.status != "失败"
        assert abs(res3.params["R3"] - 58.0) / 58.0 < 0.03

    def test_exclude_inductive_and_frange(self):
        # 含高频电感的谱用不含 L 的电路拟合，默认排除 Z'' > 0 点
        true_l = {"L1": 4e-6, "R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0}
        freq = np.logspace(5, -1, 61)
        spec, _ = make_noisy_spectrum("with_l", "LR(QR)", true_l, freq, noise_rel=0.0, seed=306)
        assert np.any(spec.z.imag > 0)

        circ_no_l = parse_cdc("R(QR)")
        res_excl = fit_spectrum(spec, circ_no_l)
        assert np.all(spec.z.imag[res_excl.mask] <= 0)
        assert res_excl.n_used < spec.freq.size

        # 含 L 电路默认保留感抗点
        circ_with_l = parse_cdc("LR(QR)")
        res_keep = fit_spectrum(spec, circ_with_l)
        assert res_keep.n_used == spec.freq.size

        # f_range 过滤
        res_range = fit_spectrum(spec, circ_with_l, f_range=(1.0, 1e4))
        assert np.all((spec.freq[res_range.mask] >= 1.0) & (spec.freq[res_range.mask] <= 1e4))

    def test_derived_quantities_and_warnings_and_failure(self):
        # 验证派生量公式（Hsu–Mansfeld C_eff 与特征频率 f_c）
        true_p = {"R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0}
        spec, circ = make_noisy_spectrum("drv", "R(QR)", true_p, np.logspace(5, -1, 61), noise_rel=0.0)
        res = fit_spectrum(spec, circ)
        assert res.status == "成功"
        c_eff_expected = (2e-5 * (50.0 ** (1.0 - 0.85))) ** (1.0 / 0.85)
        fc_expected = 1.0 / (2.0 * math.pi * ((50.0 * 2e-5) ** (1.0 / 0.85)))
        assert res.derived["C_eff1"] == pytest.approx(c_eff_expected, rel=1e-4)
        assert res.derived["f_c1"] == pytest.approx(fc_expected, rel=1e-4)

        # 验证 R-C 弧派生量 f_c = 1/(2πRC) 与自定义 R(Q(RWs)) 拟合
        spec_rc, circ_rc = make_noisy_spectrum(
            "rc", "R(CR)", {"R1": 5.0, "C1": 1e-5, "R2": 50.0}, np.logspace(5, -1, 51), noise_rel=0.0
        )
        res_rc = fit_spectrum(spec_rc, circ_rc)
        assert res_rc.status == "成功"
        assert res_rc.derived["f_c1"] == pytest.approx(1.0 / (2.0 * math.pi * 50.0 * 1e-5), rel=1e-4)
        assert "C_eff1" not in res_rc.derived

        # 手动传入分界点列表与自定义 Ws 电路拟合
        tp_ws = {
            "R1": 4.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 30.0,
            "Ws1-R": 40.0, "Ws1-T": 3.0, "Ws1-P": 0.5,
        }
        spec_ws, circ_ws = make_noisy_spectrum(
            "ws", "R(Q(RWs))", tp_ws, np.logspace(5, -2, 71), noise_rel=0.005, seed=309
        )
        res_ws = fit_spectrum(spec_ws, circ_ws, splits=[45])
        assert res_ws.status != "失败"
        assert abs(res_ws.params["R2"] - 30.0) / 30.0 < 0.03
        assert abs(res_ws.params["Ws1-R"] - 40.0) / 40.0 < 0.03

        # 用单弧电路强行拟合双弧谱，应触发游程检验警告
        p_double = {
            "R1": 3.0, "CPE1-T": 5e-6, "CPE1-P": 0.9, "R2": 30.0,
            "CPE2-T": 1e-3, "CPE2-P": 0.9, "R3": 60.0,
        }
        spec_d, _ = make_noisy_spectrum("mismatch", "R(QR)(QR)", p_double, np.logspace(5, -2, 71), noise_rel=0.002, seed=307)
        res_warn = fit_spectrum(spec_d, "R(QR)")
        assert res_warn.status == "警告"
        assert any("残差有明显规律" in w for w in res_warn.warnings)
        assert res_warn.rms_pct > 3.0

        # 重叠双弧触发强相关（|r| > 0.98）警告
        p_overlap = {
            "R1": 3.0, "CPE1-T": 5e-5, "CPE1-P": 0.85, "R2": 25.0,
            "CPE2-T": 2e-4, "CPE2-P": 0.85, "R3": 25.0,
        }
        spec_ov, circ_ov = make_noisy_spectrum("overlap", "R(QR)(QR)", p_overlap, np.logspace(5, -1, 61), noise_rel=0.005, seed=308)
        res_ov = fit_spectrum(spec_ov, circ_ov)
        assert res_ov.status == "警告"
        assert any("主要电阻与其他参数强相关" in w for w in res_ov.warnings)

        # 点数不足应返回失败状态而非抛异常
        tiny_spec = Spectrum(name="tiny", freq=np.array([100.0, 10.0]), z=np.array([5.0 - 1j, 10.0 - 5j]))
        res_fail = fit_spectrum(tiny_spec, "R(QR)(Q(RWo))")
        assert res_fail.status == "失败"
        assert len(res_fail.warnings) >= 1


def test_auto_picks_double_for_overlapping_arcs_and_notes_do_not_warn():
    """重叠的两个弧：只看峰会当成单弧，自动识别要靠 AICc 选出双弧；同元件内部的耦合只作提示。"""
    truth = {"R1": 2.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 6.0,
             "CPE2-T": 2e-4, "CPE2-P": 0.85, "R3": 20.0, "Wo1-R": 30.0, "Wo1-T": 5.0, "Wo1-P": 0.5}
    spec, _ = make_noisy_spectrum("overlap_auto", "R(QR)(Q(RWo))", truth, np.logspace(5, -1, 61),
                                  noise_rel=0.003, seed=411)
    res = fit_spectrum(spec, "auto")
    assert res.template_key == "double_wo"
    assert any("自动识别" in n for n in res.notes)
    assert abs(res.params["R2"] - 6.0) / 6.0 < 0.1 and abs(res.params["R3"] - 20.0) / 20.0 < 0.05
    assert res.rms_pct < 1.5
    # 低频没到阻塞区时 Wo 的 R–T 强相关只出现在提示里
    assert not any("Wo1-R–Wo1-T" in w for w in res.warnings)

    # 手动分界点只影响初值：给一个分界点不会把双弧变成单弧
    res1 = fit_spectrum(spec, "auto", splits=[40])
    assert res1.template_key == "double_wo"
    assert abs(res1.params["R2"] - 6.0) / 6.0 < 0.1 and abs(res1.params["R3"] - 20.0) / 20.0 < 0.05


def test_auto_fixed_param_keeps_its_meaning_in_double_circuit():
    """单弧里的 R2 是 Rct；自动识别选了双弧时，固定的应是 Rct（R3），不是 Rsei（R2）。"""
    truth = {"R1": 3.0, "CPE1-T": 1e-5, "CPE1-P": 0.9, "R2": 20.0,
             "CPE2-T": 5e-4, "CPE2-P": 0.9, "R3": 60.0, "Wo1-R": 30.0, "Wo1-T": 5.0, "Wo1-P": 0.5}
    spec, _ = make_noisy_spectrum("fix_auto", "R(QR)(Q(RWo))", truth, np.logspace(5, -2, 71),
                                  noise_rel=0.003, seed=77)
    res = fit_spectrum(spec, "auto", fixed={"R2": 60.0})
    assert res.template_key == "double_wo" and res.aliases["R3"] == "Rct"
    assert res.fixed == {"R3": 60.0} or set(res.fixed) == {"R3"}
    assert res.params["R3"] == 60.0 and abs(res.params["R2"] - 20.0) / 20.0 < 0.05
    assert any("对应到双弧" in n for n in res.notes)
    # 用双弧才有的名字时按双弧理解
    res3 = fit_spectrum(spec, "auto", fixed={"R2": 20.0, "R3": 60.0})
    assert res3.template_key == "double_wo" and res3.params["R2"] == 20.0 and res3.params["R3"] == 60.0


def test_derived_named_by_meaning_single_double_and_reversed():
    """C_eff_ct、f_c_ct 在单弧、双弧、弧顺序相反时都指电荷转移那个弧。"""
    freq = np.logspace(5, -2, 71)
    s1, _ = make_noisy_spectrum("s", "R(Q(RWo))", {"R1": 3.0, "CPE1-T": 5e-4, "CPE1-P": 0.9, "R2": 60.0,
                                "Wo1-R": 30.0, "Wo1-T": 5.0, "Wo1-P": 0.5}, freq, noise_rel=0.002, seed=1)
    r1 = fit_spectrum(s1, "single_wo")
    assert r1.derived["C_eff_ct"] == r1.derived["C_eff1"] and "C_eff_sei" not in r1.derived
    truth = {"R1": 3.0, "CPE1-T": 1e-5, "CPE1-P": 0.9, "R2": 20.0,
             "CPE2-T": 5e-4, "CPE2-P": 0.9, "R3": 60.0, "Wo1-R": 30.0, "Wo1-T": 5.0, "Wo1-P": 0.5}
    s2, _ = make_noisy_spectrum("d", "R(QR)(Q(RWo))", truth, freq, noise_rel=0.002, seed=2)
    r2 = fit_spectrum(s2, "double_wo")
    k = {v: i for i, v in ((1, r2.aliases["R2"]), (2, r2.aliases["R3"]))}
    for a, suf in (("Rsei", "sei"), ("Rct", "ct")):
        assert r2.derived[f"C_eff_{suf}"] == r2.derived[f"C_eff{k[a]}"]
        assert r2.derived[f"f_c_{suf}"] == r2.derived[f"f_c{k[a]}"]
    assert r2.derived["f_c_sei"] > r2.derived["f_c_ct"]
    assert abs(r1.derived["f_c_ct"] / r2.derived["f_c_ct"] - 1) < 0.1      # 同一个弧，单双弧里含义相同


def test_wrong_imag_sign_is_named_in_failure_message():
    spec, _ = make_noisy_spectrum("sign", "R(QR)", {"R1": 3.0, "CPE1-T": 5e-4, "CPE1-P": 0.9, "R2": 60.0},
                                  np.logspace(5, -1, 61), noise_rel=0.0, seed=1)
    spec.z = np.conj(spec.z)
    res = fit_spectrum(spec, "auto")
    assert res.status == "失败" and any("虚部符号" in w for w in res.warnings)


def _arc_reorder_truth():
    def cpe_t(r: float, fc: float, p: float) -> float:
        return ((1.0 / (2.0 * math.pi * fc)) ** p) / r

    return {
        "R1": 3.0,
        "R2": 20.0,
        "CPE1-P": 0.9,
        "CPE1-T": cpe_t(20.0, 2000.0, 0.9),
        "R3": 60.0,
        "CPE2-P": 0.8,
        "CPE2-T": cpe_t(60.0, 20.0, 0.8),
        "Wo1-R": 40.0,
        "Wo1-T": 20.0,
        "Wo1-P": 0.5,
    }


@pytest.mark.parametrize("seed", [1, 3, 19, 32, 34])
def test_double_arc_reordered_by_characteristic_frequency(seed: int):
    """修改前这些种子在 2% 噪声下会把两个弧对调（f_c1 < f_c2，状态仍为成功）。"""
    truth = _arc_reorder_truth()
    freq = np.logspace(5, -2, 71)
    spec, circ = make_noisy_spectrum(f"swap_{seed}", "R(QR)(Q(RWo))", truth, freq, noise_rel=0.02, seed=seed)
    res = fit_spectrum(spec, circ)
    assert res.status != "失败"
    assert res.derived["f_c1"] > res.derived["f_c2"]
    assert abs(res.params["R2"] - 20.0) / 20.0 <= 0.20
    assert abs(res.params["R3"] - 60.0) / 60.0 <= 0.20
    assert any("按特征频率" in n for n in res.notes)


def test_double_arc_already_ordered_unchanged():
    """本来就按高频到低频排好的双弧谱，不触发重排提示或顺序警告。"""
    truth = _arc_reorder_truth()
    freq = np.logspace(5, -2, 71)
    spec, circ = make_noisy_spectrum("ordered", "R(QR)(Q(RWo))", truth, freq, noise_rel=0.005, seed=105)
    res = fit_spectrum(spec, circ)
    assert res.status != "失败"
    assert res.derived["f_c1"] > res.derived["f_c2"]
    assert not any("按特征频率" in n for n in res.notes)
    assert not any("特征频率顺序相反" in w for w in res.warnings)


def test_double_arc_order_note_and_aliases_when_fixed():
    """把第 1 个弧的参数固定在低频值时无法重排，应保留原解、按频率分配别名并只作提示。"""
    truth = _arc_reorder_truth()
    freq = np.logspace(5, -2, 71)
    spec, circ = make_noisy_spectrum("fixed_swap", "R(QR)(Q(RWo))", truth, freq, noise_rel=0.005, seed=105)
    fixed = {"R2": truth["R3"], "CPE1-T": truth["CPE2-T"]}
    res = fit_spectrum(spec, circ, fixed=fixed)
    assert res.derived["f_c1"] < res.derived["f_c2"]
    assert res.aliases == {"R1": "Rs", "R2": "Rct", "R3": "Rsei"}
    assert not any("顺序相反" in w for w in res.warnings)
    assert any("Rsei = R3" in n and "Rct = R2" in n for n in res.notes)


def test_aliases_by_frequency_double_single_custom_and_triple():
    from ecsuite.core.eisfit.fit import _resolve_aliases_by_frequency

    truth = _arc_reorder_truth()
    freq = np.logspace(5, -2, 71)

    # 顺序正常的双弧
    spec_d, circ_d = make_noisy_spectrum("alias_double", "R(QR)(Q(RWo))", truth, freq, noise_rel=0.005, seed=105)
    res_d = fit_spectrum(spec_d, circ_d)
    assert res_d.aliases == {"R1": "Rs", "R2": "Rsei", "R3": "Rct"}

    # 单弧模板
    spec_s, _ = make_noisy_spectrum(
        "alias_single", "R(QR)", {"R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0},
        np.logspace(5, -1, 61), noise_rel=0.0,
    )
    res_s = fit_spectrum(spec_s, "single_arc")
    assert res_s.aliases == {"R1": "Rs", "R2": "Rct"}

    # 自定义电路无别名
    spec_c, _ = make_noisy_spectrum(
        "alias_custom", "R(CR)", {"R1": 5.0, "C1": 1e-5, "R2": 50.0},
        np.logspace(5, -1, 51), noise_rel=0.0,
    )
    res_c = fit_spectrum(spec_c, "R(CR)")
    assert res_c.aliases == {}

    # 三弧模板按特征频率分配 R_HF / R_MF / Rct（构造反序参数直接验证内部函数）
    circ_t = parse_cdc(TEMPLATES["triple_w"].cdc)
    p_triple = {
        "R1": 3.0,
        "R2": 50.0, "CPE1-T": ((1.0 / (2.0 * math.pi * 10.0)) ** 0.85) / 50.0, "CPE1-P": 0.85,     # 最低频 10 Hz
        "R3": 20.0, "CPE2-T": ((1.0 / (2.0 * math.pi * 5000.0)) ** 0.9) / 20.0, "CPE2-P": 0.9,    # 最高频 5000 Hz
        "R4": 35.0, "CPE3-T": ((1.0 / (2.0 * math.pi * 200.0)) ** 0.85) / 35.0, "CPE3-P": 0.85,   # 中频 200 Hz
        "W1-σ": 10.0,
    }
    aliases_t = _resolve_aliases_by_frequency(circ_t, "triple_w", p_triple)
    assert aliases_t == {"R1": "Rs", "R2": "Rct", "R3": "R_HF", "R4": "R_MF"}


def _single_wo_truth(wo_t: float) -> dict[str, float]:
    cpe_t = ((1.0 / (2.0 * math.pi * 100.0)) ** 0.85) / 50.0
    return {
        "R1": 3.0,
        "CPE1-T": cpe_t,
        "CPE1-P": 0.85,
        "R2": 50.0,
        "Wo1-R": 40.0,
        "Wo1-T": wo_t,
        "Wo1-P": 0.5,
    }


@pytest.mark.parametrize("seed", [11, 22, 33])
def test_unresolved_diffusion_warns_and_auto_switches_to_w(seed: int):
    truth = _single_wo_truth(wo_t=200.0)
    freq = np.logspace(5, 0, 51)
    spec, _ = make_noisy_spectrum(f"wo_unres_{seed}", "R(Q(RWo))", truth, freq, noise_rel=0.005, seed=seed)

    res_wo = fit_spectrum(spec, "single_wo")
    assert res_wo.diffusion_unresolved == ["Wo1"]
    assert res_wo.status == "警告"
    assert abs(res_wo.params["R2"] - 50.0) / 50.0 <= 0.05
    assert any("定不出来" in w for w in res_wo.warnings)

    res_auto = fit_spectrum(spec, "auto")
    assert res_auto.template_key == "randles_w"
    assert abs(res_auto.params["W1-σ"] - 2.0) / 2.0 <= 0.15
    assert abs(res_auto.params["R2"] - 50.0) / 50.0 <= 0.05


def test_resolved_diffusion_keeps_single_wo():
    truth = _single_wo_truth(wo_t=20.0)
    freq = np.logspace(5, -2, 71)
    spec, _ = make_noisy_spectrum("wo_res", "R(Q(RWo))", truth, freq, noise_rel=0.005, seed=44)

    res_wo = fit_spectrum(spec, "single_wo")
    assert res_wo.diffusion_unresolved == []

    res_auto = fit_spectrum(spec, "auto")
    assert res_auto.template_key == "single_wo"


def test_svd_dropped_direction_gives_nan_stderr():
    from ecsuite.core.eisfit.fit import _compute_statistics_and_covariance

    circ = parse_cdc("R(QR)")
    p_full = circ.params_to_array({"R1": 5.0, "CPE1-T": 1e-5, "CPE1-P": 0.85, "R2": 50.0})
    free_idx = np.arange(circ.n_params, dtype=int)
    free_is_log = np.asarray(circ.is_log_param, dtype=bool)
    res_vec = np.full(20, 0.01, dtype=float)

    rng = np.random.default_rng(123)
    jac = rng.normal(0.0, 1.0, size=(20, circ.n_params))
    jac[:, 2] = 0.0  # 第 3 个参数（CPE1-P）方向完全奇异
    _, _, _, _, stderr, stderr_pct, _, _ = _compute_statistics_and_covariance(
        circ, p_full, free_idx, free_is_log, res_vec, jac
    )
    assert math.isnan(stderr["CPE1-P"])
    assert math.isnan(stderr_pct["CPE1-P"])
    assert math.isfinite(stderr["R1"])
    assert math.isfinite(stderr["R2"])


def test_inductance_hint_detection():
    base = _arc_reorder_truth()
    freq = np.logspace(5, -2, 71)

    truth_l = dict(base, L1=0.5e-6)
    spec_l, _ = make_noisy_spectrum("with_ind", "LR(QR)(Q(RWo))", truth_l, freq, noise_rel=0.005, seed=501)
    res_no_l = fit_spectrum(spec_l, "double_wo")
    assert res_no_l.inductance_hint is not None
    assert abs(res_no_l.inductance_hint - 0.5e-6) / 0.5e-6 <= 0.30
    assert res_no_l.status == "警告"
    assert any("电感" in w for w in res_no_l.warnings)

    res_with_l = fit_spectrum(spec_l, "double_wo_l")
    assert res_with_l.inductance_hint is None
    assert not any("电感" in w for w in res_with_l.warnings)

    spec_plain, _ = make_noisy_spectrum("no_ind", "R(QR)(Q(RWo))", base, freq, noise_rel=0.005, seed=502)
    res_plain = fit_spectrum(spec_plain, "double_wo")
    assert res_plain.inductance_hint is None
    assert not any("电感" in w for w in res_plain.warnings)


def test_stage2_non_convergence_warns(monkeypatch):
    import ecsuite.core.eisfit.fit as fit_mod

    orig_ls = fit_mod.least_squares

    def wrapped_ls(*args, **kwargs):
        opt = orig_ls(*args, **kwargs)
        if kwargs.get("max_nfev") == 2500:
            opt.status = 0
        return opt

    monkeypatch.setattr(fit_mod, "least_squares", wrapped_ls)
    spec, circ = make_noisy_spectrum(
        "nonconv", "R(QR)", {"R1": 5.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 50.0},
        np.logspace(5, -1, 61), noise_rel=0.005, seed=601,
    )
    res = fit_spectrum(spec, circ)
    assert res.status == "警告"
    assert any("迭代上限" in w for w in res.warnings)
