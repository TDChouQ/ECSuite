# -*- coding: utf-8 -*-
"""
等效电路复数非线性最小二乘（CNLS）拟合与诊断（无界面依赖）。

按 Spec 第 3 节实现：
- FitResult：拟合结果、统计量、误差/置信区间/相关性、残差、平滑曲线、派生量与中文诊断
- fit_spectrum(spectrum, circuit, ...) -> FitResult
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Optional, Union

import numpy as np
from scipy.optimize import OptimizeResult, least_squares

from .circuit import (
    ArcInfo,
    Circuit,
    CircuitNode,
    ElementNode,
    ParallelNode,
    SeriesNode,
    Spectrum,
    TEMPLATES,
    parse_cdc,
)
from .guess import (
    ArcSplit,
    detect_arcs,
    first_capacitive_index,
    generate_seeds,
    initial_guess,
)

VALID_WEIGHTINGS = ("modulus", "proportional", "unit")
RMS_WARN_PCT = 3.0          # 残差有规律且均方根超过它（%）时判“警告”
AUTO_CANDIDATES = ("single_wo", "double_wo")
AUTO_AICC_MARGIN = 10.0     # 自动识别：双弧的 AICc 至少比单弧低这么多才选双弧
ARC_ORDER_CHI2_TOL = 4.0    # 弧重排时允许的加权残差平方和增量 Δχ²（不超过 4 时认为统计上分不出好坏）
DIFFUSION_AICC_MARGIN = 10.0  # 有限扩散与半无限 Warburg 对照的 AICc 余量（低这么多才认为拐点可辨识）
INDUCTANCE_AICC_MARGIN = 10.0 # 加串联电感对照的 AICc 余量（低这么多才考虑电感影响）
INDUCTANCE_WSS_RATIO = 0.5    # 加电感后加权残差平方和至少降到原来的这么多才算（电路本身选错时加电感只会好一点点）
INDUCTANCE_XL_RANGE = (0.01, 2.0)  # 最高频率处感抗 2πfL 与 |Z| 之比的合理范围；超出时对照拟合多半跑到了别的解
AUTO_W_FALLBACK = {"single_wo": "randles_w", "double_wo": "double_w"}


@dataclass
class FitResult:
    """单条阻抗谱的等效电路拟合结果。"""

    circuit: Circuit
    template_key: str
    params: dict[str, float]
    stderr: dict[str, float]
    stderr_pct: dict[str, float]
    ci95: dict[str, tuple[float, float]]
    corr_matrix: np.ndarray
    chi2: float
    wss: float
    aicc: float
    dof: int
    n_used: int
    mask: np.ndarray
    residual_real_pct: np.ndarray
    residual_imag_pct: np.ndarray
    freq_fit: np.ndarray
    z_fit: np.ndarray
    freq_smooth: np.ndarray
    z_smooth: np.ndarray
    derived: dict[str, float]
    fixed: dict[str, float]
    weighting: str
    seed_index: int
    arc_split: Optional[ArcSplit]
    status: str  # "成功" | "警告" | "失败"
    warnings: list[str] = field(default_factory=list)   # 会让状态变成“警告”的问题
    notes: list[str] = field(default_factory=list)      # 仅供参考的提示（不影响状态）
    rms_pct: float = float("nan")                       # 参与拟合各点 |Z_fit − Z_exp| / |Z_exp| 的均方根（%）
    diffusion_unresolved: list[str] = field(default_factory=list)  # 低频未测到拐点导致 R、T 定不出来的 Wo/Ws 元件名
    inductance_hint: Optional[float] = None                        # 电路不含 L 时对照拟合检出的串联电感（H）
    aliases: dict[str, str] = field(default_factory=dict)          # {参数名: 别名}，多弧电阻按特征频率从高到低分配
    f_range: Optional[tuple[Optional[float], Optional[float]]] = None  # 拟合时用的频率范围（无限制时为 None）
    exclude_inductive: Optional[bool] = None                           # 拟合时实际是否排除了 Z'' > 0 的点


# ------------------------------------------------------------------ 内部工具函数
def _resolve_circuit(
    spectrum: Spectrum,
    circuit: Union[Circuit, str],
    f_range: Optional[tuple[Optional[float], Optional[float]]],
    splits: Optional[Union[ArcSplit, Sequence[int]]],
) -> tuple[Circuit, str, Optional[ArcSplit]]:
    """解析 circuit 参数（Circuit 实例、模板 key、"auto" 或 CDC 字符串）。"""
    if isinstance(circuit, Circuit):
        # 检查是否与某个预置模板完全一致
        tkey = ""
        for key, tmpl in TEMPLATES.items():
            if tmpl.cdc and tmpl.cdc == circuit.normalized_cdc:
                tkey = key
                break
        return circuit, tkey, splits if isinstance(splits, ArcSplit) else None

    if not isinstance(circuit, str):
        raise TypeError(f"circuit 必须是 Circuit 对象或字符串，实际收到：{type(circuit)!r}")

    key = circuit.strip()
    if key == "auto":
        spec_det = _slice_spectrum_by_frange(spectrum, f_range)
        detected = detect_arcs(spec_det, n_arcs=None)
        chosen_key = "double_wo" if len(detected.peaks) >= 2 else "single_wo"
        resolved = parse_cdc(TEMPLATES[chosen_key].cdc)
        return resolved, chosen_key, detected

    if key in TEMPLATES and TEMPLATES[key].cdc:
        return parse_cdc(TEMPLATES[key].cdc), key, splits if isinstance(splits, ArcSplit) else None

    resolved = parse_cdc(key)
    return resolved, "", splits if isinstance(splits, ArcSplit) else None


def _slice_spectrum_by_frange(
    spectrum: Spectrum,
    f_range: Optional[tuple[Optional[float], Optional[float]]],
) -> Spectrum:
    if f_range is None:
        return spectrum
    f_lo, f_hi = f_range
    m = np.isfinite(spectrum.freq) & (spectrum.freq > 0.0)
    if f_lo is not None:
        m &= spectrum.freq >= float(f_lo)
    if f_hi is not None:
        m &= spectrum.freq <= float(f_hi)
    if not np.any(m):
        return spectrum
    return Spectrum(
        name=spectrum.name,
        freq=spectrum.freq[m],
        z=spectrum.z[m],
        index=spectrum.index,
        group=spectrum.group,
        voltage=spectrum.voltage,
        source=spectrum.source,
    )


def _build_mask(
    freq: np.ndarray,
    z: np.ndarray,
    f_range: Optional[tuple[Optional[float], Optional[float]]],
    exclude_inductive: bool,
) -> np.ndarray:
    """构造参与拟合的数据点掩码（频率范围 + 高频感抗点排除）。"""
    mask = (
        np.isfinite(freq)
        & (freq > 0.0)
        & np.isfinite(z.real)
        & np.isfinite(z.imag)
    )
    if f_range is not None:
        f_lo, f_hi = f_range
        if f_lo is not None:
            mask &= freq >= float(f_lo)
        if f_hi is not None:
            mask &= freq <= float(f_hi)

    if exclude_inductive and np.any(mask):
        # 高频端感抗点（Z'' > 0）：排除所有高频至主容抗区之前的 Z'' > 0 点
        cap_start = first_capacitive_index(z)
        inductive = np.zeros(freq.size, dtype=bool)
        if cap_start > 0:
            inductive[:cap_start] = z.imag[:cap_start] > 0.0
        # 若容抗区起始附近仍有零星 Z'' > 0 噪声点，在高频半段内一并排除
        valid_neg = -z.imag[mask]
        if valid_neg.size > 0 and np.max(valid_neg) > 0.0:
            peak_pos = int(np.argmax(-z.imag))
            inductive[:peak_pos] |= z.imag[:peak_pos] > 0.0
        else:
            inductive |= z.imag > 0.0
        mask &= ~inductive

    return mask


def _p_to_u(p_vals: np.ndarray, is_log: np.ndarray) -> np.ndarray:
    u = p_vals.astype(float, copy=True)
    u[is_log] = np.log(np.maximum(u[is_log], 1e-300))
    return u


def _u_to_p(u_vals: np.ndarray, is_log: np.ndarray) -> np.ndarray:
    p = u_vals.astype(float, copy=True)
    p[is_log] = np.exp(p[is_log])
    return p


def _make_residual_fn(
    circuit: Circuit,
    freq_fit: np.ndarray,
    z_exp: np.ndarray,
    p_template: np.ndarray,
    free_idx: np.ndarray,
    free_is_log: np.ndarray,
    weighting: str,
    floor: float,
):
    w_prop_re = np.maximum(np.abs(z_exp.real), floor)
    w_prop_im = np.maximum(np.abs(z_exp.imag), floor)
    n_res = 2 * freq_fit.size

    def residual(u: np.ndarray) -> np.ndarray:
        p_full = p_template.copy()
        p_full[free_idx] = _u_to_p(u, free_is_log)
        z_model = circuit.impedance(freq_fit, p_full)
        if not np.all(np.isfinite(z_model)):
            return np.full(n_res, 1e6, dtype=float)
        diff = z_model - z_exp
        if weighting == "modulus":
            w = np.maximum(np.abs(z_model), floor)
            res = np.concatenate([diff.real / w, diff.imag / w])
        elif weighting == "proportional":
            res = np.concatenate([diff.real / w_prop_re, diff.imag / w_prop_im])
        elif weighting == "unit":
            res = np.concatenate([diff.real, diff.imag])
        else:  # pragma: no cover
            raise ValueError(f"不支持的权重类型：{weighting}")
        if not np.all(np.isfinite(res)):
            return np.full(n_res, 1e6, dtype=float)
        return res

    return residual


def _find_boundary_hits(
    p_full: np.ndarray,
    free_idx: np.ndarray,
    circuit: Circuit,
) -> list[str]:
    """检测自由参数中触及优化上下界的参数名。"""
    hits: list[str] = []
    for i in free_idx:
        idx = int(i)
        name = circuit.param_names[idx]
        val = float(p_full[idx])
        lo = float(circuit.lower_bounds[idx])
        hi = float(circuit.upper_bounds[idx])
        if circuit.is_log_param[idx]:
            u = math.log(max(val, 1e-300))
            if u <= math.log(lo) + 1e-2 or u >= math.log(hi) - 1e-2:
                hits.append(name)
        else:
            if val <= lo + 1e-4 or val >= hi - 1e-4:
                hits.append(name)
    return hits


def _runs_test_fails(seq: np.ndarray, z_crit: float = -2.58) -> bool:
    """
    Wald-Wolfowitz 游程检验（单侧：检验游程数是否显著偏少，即残差存在系统性连续偏移）。
    默认阈值 z < -2.58（单侧 p < 0.005），兼顾灵敏度与高斯噪声下的低误报率。
    """
    signs = np.sign(seq)
    nonzero = signs[signs != 0.0]
    n = nonzero.size
    if n < 10:
        return False
    n_pos = int(np.sum(nonzero > 0.0))
    n_neg = int(np.sum(nonzero < 0.0))
    if n_pos == 0 or n_neg == 0:
        return True
    if n_pos < 3 or n_neg < 3:
        return False
    runs = 1 + int(np.sum(nonzero[1:] != nonzero[:-1]))
    mu = 1.0 + (2.0 * n_pos * n_neg) / n
    var = (2.0 * n_pos * n_neg * (2.0 * n_pos * n_neg - n)) / (n * n * (n - 1.0))
    if var <= 0.0:
        return False
    z_stat = (runs - mu) / math.sqrt(var)
    return z_stat < z_crit


def _arc_characteristic_freq(arc: ArcInfo, params: Mapping[str, float]) -> float:
    """计算单个并联弧的特征频率 f_c（Hz）；参数非正或非法时返回 NaN。"""
    r_val = float(params[arc.resistor.param_names[0]])
    cap = arc.capacitive
    if cap.symbol == "Q":
        t_val = float(params[cap.param_names[0]])
        p_val = float(params[cap.param_names[1]])
        if r_val > 0.0 and t_val > 0.0 and p_val > 0.0:
            return 1.0 / (2.0 * math.pi * ((r_val * t_val) ** (1.0 / p_val)))
        return float("nan")
    if cap.symbol == "C":
        c_val = float(params[cap.param_names[0]])
        if r_val > 0.0 and c_val > 0.0:
            return 1.0 / (2.0 * math.pi * r_val * c_val)
        return float("nan")
    return float("nan")


def _compute_derived(circuit: Circuit, params: dict[str, float]) -> dict[str, float]:
    """
    计算每个并联弧的派生量（Spec 3）：
    - R–Q 弧：C_eff = (T · R^(1−P))^(1/P)（Hsu–Mansfeld 公式），f_c = 1 / (2π (R·T)^(1/P))
    - R–C 弧：f_c = 1 / (2π R C)
    """
    derived: dict[str, float] = {}
    for k, arc in enumerate(circuit.arcs, start=1):
        r_val = float(params[arc.resistor.param_names[0]])
        cap = arc.capacitive
        f_c = _arc_characteristic_freq(arc, params)
        if cap.symbol == "Q":
            t_val = float(params[cap.param_names[0]])
            p_val = float(params[cap.param_names[1]])
            if r_val > 0.0 and t_val > 0.0 and p_val > 0.0:
                c_eff = (t_val * (r_val ** (1.0 - p_val))) ** (1.0 / p_val)
            else:
                c_eff = float("nan")
            derived[f"C_eff{k}"] = float(c_eff)
            derived[f"f_c{k}"] = float(f_c)
        elif cap.symbol == "C":
            derived[f"f_c{k}"] = float(f_c)
    return derived


def _name_derived_by_alias(circuit: Circuit, derived: dict[str, float], aliases: Mapping[str, str]) -> None:
    """
    给有别名的弧再加一份按含义命名的派生量：C_eff_sei / f_c_sei、C_eff_ct / f_c_ct、C_eff_HF……
    编号的 C_eff1、f_c1 跟着电路里的位置走，单弧和双弧混在一张表里时同一列含义不同；按含义命名的不会。
    """
    for k, arc in enumerate(circuit.arcs, start=1):
        alias = aliases.get(arc.resistor.param_names[0], "")
        suffix = alias[1:].lstrip("_") if alias.startswith("R") else ""
        if not suffix:
            continue
        for q in ("C_eff", "f_c"):
            if f"{q}{k}" in derived:
                derived[f"{q}_{suffix}"] = derived[f"{q}{k}"]


def _aliases_for_circuit(circuit: Circuit, template_key: str) -> dict[str, str]:
    """沿用 export.py 的做法，取得电路模板的电阻别名映射。"""
    if template_key and template_key in TEMPLATES:
        return dict(TEMPLATES[template_key].aliases)
    for tmpl in TEMPLATES.values():
        if tmpl.cdc and tmpl.cdc == circuit.normalized_cdc:
            return dict(tmpl.aliases)
    return {}


def _resolve_aliases_by_frequency(
    circuit: Circuit,
    template_key: str,
    params: Mapping[str, float],
) -> dict[str, str]:
    """
    计算拟合结果的 {参数名: 别名} 映射。
    多弧电路且各弧电阻都在模板别名表内、特征频率均为有限正数时，
    按各弧特征频率从高到低重新分配模板里的弧电阻别名；其余情况沿用模板别名表。
    """
    base = _aliases_for_circuit(circuit, template_key)
    arcs = circuit.arcs
    if len(arcs) < 2 or not base:
        return base
    arc_r_names = [arc.resistor.param_names[0] for arc in arcs]
    if not all(rn in base for rn in arc_r_names):
        return base
    fcs = [_arc_characteristic_freq(arc, params) for arc in arcs]
    if any(not (math.isfinite(fc) and fc > 0.0) for fc in fcs):
        return base
    ordered_aliases = [base[rn] for rn in arc_r_names]
    freq_order = sorted(range(len(arcs)), key=lambda i: fcs[i], reverse=True)
    resolved = dict(base)
    for rank, arc_idx in enumerate(freq_order):
        resolved[arc_r_names[arc_idx]] = ordered_aliases[rank]
    return resolved


def _format_freq_hz(freq: float) -> str:
    if freq < 10.0:
        return f"{freq:.2f} Hz"
    if freq < 100.0:
        return f"{freq:.1f} Hz"
    if freq < 10000.0:
        return f"{freq:.0f} Hz"
    return f"{freq:.3g} Hz"


def _compute_aicc(wss: float, n_obs: int, n_free: int) -> float:
    """计算小样本校正赤池信息准则 AICc。"""
    if n_obs > 0 and n_obs - n_free - 1 > 0:
        aic = n_obs * math.log(max(wss / n_obs, 1e-300)) + 2.0 * n_free
        return aic + (2.0 * n_free * (n_free + 1.0)) / (n_obs - n_free - 1.0)
    return float("inf")


def _format_node_replace_elem(
    node: CircuitNode,
    *,
    parent_is_series: bool,
    is_root: bool = False,
    replace_name: str,
    replace_symbol: str,
) -> str:
    """把电路 AST 中指定名称的元件替换为目标符号后格式化为 CDC。"""
    if isinstance(node, ElementNode):
        if node.element.name == replace_name:
            return replace_symbol
        return node.element.symbol
    if isinstance(node, SeriesNode):
        inner = "".join(
            _format_node_replace_elem(
                ch,
                parent_is_series=True,
                replace_name=replace_name,
                replace_symbol=replace_symbol,
            )
            for ch in node.children
        )
        if is_root or parent_is_series:
            return inner
        return f"({inner})"
    if isinstance(node, ParallelNode):
        inner = "".join(
            _format_node_replace_elem(
                ch,
                parent_is_series=False,
                replace_name=replace_name,
                replace_symbol=replace_symbol,
            )
            for ch in node.children
        )
        return f"({inner})"
    raise TypeError(f"未知的电路节点类型：{type(node)!r}")


def _format_inductance(l_h: float) -> str:
    def _num(x: float) -> str:
        return f"{x:.0f}" if x >= 100.0 else f"{x:.2g}"

    if l_h >= 1e-3:
        return f"{_num(l_h * 1e3)} mH"
    if l_h >= 1e-6:
        return f"{_num(l_h * 1e6)} µH"
    if l_h >= 1e-9:
        return f"{_num(l_h * 1e9)} nH"
    return f"{l_h:.2g} H"


def _format_signed_pct(pct: float) -> str:
    rounded = round(pct)
    if rounded == 0:
        return f"+{pct:.1f}%" if pct >= 0 else f"−{abs(pct):.1f}%"
    return f"+{rounded}%" if rounded > 0 else f"−{abs(rounded)}%"


def _run_stage2_refine(res_fn, p_init, free_idx, free_is_log, u_lo, u_hi) -> Optional[OptimizeResult]:
    u0 = np.clip(_p_to_u(p_init[free_idx], free_is_log), u_lo, u_hi)
    try:
        opt = least_squares(
            res_fn,
            u0,
            bounds=(u_lo, u_hi),
            method="trf",
            x_scale="jac",
            ftol=1e-10,
            xtol=1e-10,
            gtol=1e-10,
            max_nfev=2500,
        )
    except Exception:
        return None
    if not np.all(np.isfinite(opt.x)) or not np.all(np.isfinite(opt.fun)):
        return None
    return opt


def _check_unresolved_diffusion(
    *,
    circuit: Circuit,
    p_full: np.ndarray,
    res_vec: np.ndarray,
    n_free: int,
    fixed_map: Mapping[str, float],
    freq_used: np.ndarray,
    z_used: np.ndarray,
    weighting: str,
    floor: float,
) -> tuple[list[str], list[str]]:
    """
    对每个 R、T 都自由的 Wo / Ws 元件，将其换成半无限 Warburg（W）做一次对照精修。
    当前电路 AICc 没有比对照低出 DIFFUSION_AICC_MARGIN 时，判定 R、T 定不出来。
    """
    candidates = [
        e for e in circuit.diffusions
        if e.symbol in ("Wo", "Ws")
        and e.param_names[0] not in fixed_map
        and e.param_names[1] not in fixed_map
    ]
    if not candidates:
        return [], []

    n_obs = int(res_vec.size)
    wss_now = float(np.sum(np.square(res_vec)))
    aicc_now = _compute_aicc(wss_now, n_obs, n_free)
    if not math.isfinite(aicc_now):
        return [], []

    unresolved: list[str] = []
    warnings: list[str] = []

    for elem in candidates:
        r_val = float(p_full[elem.param_indices[0]])
        t_val = float(p_full[elem.param_indices[1]])
        if not (math.isfinite(r_val) and r_val > 0.0 and math.isfinite(t_val) and t_val > 0.0):
            continue
        sigma_init = r_val / math.sqrt(2.0 * t_val)
        try:
            ctrl_cdc = _format_node_replace_elem(
                circuit.root,
                parent_is_series=True,
                is_root=True,
                replace_name=elem.name,
                replace_symbol="W",
            )
            ctrl_circ = parse_cdc(ctrl_cdc)
        except Exception:
            continue

        if len(ctrl_circ.elements) != len(circuit.elements):
            continue

        ctrl_p = np.zeros(ctrl_circ.n_params, dtype=float)
        ctrl_fixed: dict[str, float] = {}
        for orig_e, ctrl_e in zip(circuit.elements, ctrl_circ.elements):
            if orig_e.name == elem.name:
                ctrl_p[ctrl_e.param_indices[0]] = sigma_init
            else:
                for op_name, op_idx, cp_name, cp_idx in zip(
                    orig_e.param_names, orig_e.param_indices,
                    ctrl_e.param_names, ctrl_e.param_indices,
                ):
                    ctrl_p[cp_idx] = float(p_full[op_idx])
                    if op_name in fixed_map:
                        ctrl_fixed[cp_name] = float(fixed_map[op_name])

        ctrl_p = np.clip(ctrl_p, ctrl_circ.lower_bounds, ctrl_circ.upper_bounds)
        ctrl_free_list = [i for i, n in enumerate(ctrl_circ.param_names) if n not in ctrl_fixed]
        if not ctrl_free_list or n_obs - len(ctrl_free_list) - 1 <= 0:
            continue
        ctrl_free_idx = np.asarray(ctrl_free_list, dtype=int)
        ctrl_free_log = np.asarray([ctrl_circ.is_log_param[i] for i in ctrl_free_list], dtype=bool)
        ctrl_u_lo = _p_to_u(ctrl_circ.lower_bounds[ctrl_free_idx], ctrl_free_log)
        ctrl_u_hi = _p_to_u(ctrl_circ.upper_bounds[ctrl_free_idx], ctrl_free_log)
        ctrl_res_fn = _make_residual_fn(
            ctrl_circ, freq_used, z_used, ctrl_p, ctrl_free_idx, ctrl_free_log, weighting, floor
        )
        opt_w = _run_stage2_refine(ctrl_res_fn, ctrl_p, ctrl_free_idx, ctrl_free_log, ctrl_u_lo, ctrl_u_hi)
        if opt_w is None:
            continue
        wss_w = float(np.sum(np.square(opt_w.fun)))
        aicc_w = _compute_aicc(wss_w, n_obs, ctrl_free_idx.size)
        if math.isfinite(aicc_w) and aicc_now > aicc_w - DIFFUSION_AICC_MARGIN:
            unresolved.append(elem.name)
            warnings.append(
                f"低频没有测到扩散的拐点，{elem.name}-R、{elem.name}-T 定不出来"
                "（换成半无限 Warburg 拟合得一样好）。这两个数不要用；主要电阻不受影响。"
                "需要扩散参数时改用带 Warburg（W）的模板。"
            )

    return unresolved, warnings


def _check_inductance_effect(
    *,
    circuit: Circuit,
    template_key: str,
    p_full: np.ndarray,
    res_vec: np.ndarray,
    n_free: int,
    fixed_map: Mapping[str, float],
    freq_used: np.ndarray,
    z_used: np.ndarray,
    weighting: str,
    floor: float,
) -> tuple[Optional[float], list[str]]:
    """
    电路不含电感 L 时，在顶层串联最前面加一个 L 做一次对照精修。
    三条都满足才给警告：对照的 AICc 低 INDUCTANCE_AICC_MARGIN 以上；加权残差平方和降到原来的
    INDUCTANCE_WSS_RATIO 以下；最高频率处的感抗与 |Z| 之比在 INDUCTANCE_XL_RANGE 之内。
    """
    if circuit.has_inductor or freq_used.size == 0:
        return None, []

    n_obs = int(res_vec.size)
    wss_now = float(np.sum(np.square(res_vec)))
    aicc_now = _compute_aicc(wss_now, n_obs, n_free)
    if not math.isfinite(aicc_now):
        return None, []

    try:
        ctrl_circ = parse_cdc("L" + circuit.normalized_cdc)
    except Exception:
        return None, []

    ctrl_p = np.zeros(ctrl_circ.n_params, dtype=float)
    for i, name in enumerate(ctrl_circ.param_names):
        if name == "L1":
            ctrl_p[i] = 1e-7
        elif name in circuit.param_names:
            ctrl_p[i] = float(p_full[circuit.param_names.index(name)])
        else:
            return None, []

    ctrl_p = np.clip(ctrl_p, ctrl_circ.lower_bounds, ctrl_circ.upper_bounds)
    ctrl_free_list = [i for i, n in enumerate(ctrl_circ.param_names) if n not in fixed_map]
    if not ctrl_free_list or n_obs - len(ctrl_free_list) - 1 <= 0:
        return None, []
    ctrl_free_idx = np.asarray(ctrl_free_list, dtype=int)
    ctrl_free_log = np.asarray([ctrl_circ.is_log_param[i] for i in ctrl_free_list], dtype=bool)
    ctrl_u_lo = _p_to_u(ctrl_circ.lower_bounds[ctrl_free_idx], ctrl_free_log)
    ctrl_u_hi = _p_to_u(ctrl_circ.upper_bounds[ctrl_free_idx], ctrl_free_log)
    ctrl_res_fn = _make_residual_fn(
        ctrl_circ, freq_used, z_used, ctrl_p, ctrl_free_idx, ctrl_free_log, weighting, floor
    )
    opt_l = _run_stage2_refine(ctrl_res_fn, ctrl_p, ctrl_free_idx, ctrl_free_log, ctrl_u_lo, ctrl_u_hi)
    if opt_l is None:
        return None, []

    p_ctrl = ctrl_p.copy()
    p_ctrl[ctrl_free_idx] = _u_to_p(opt_l.x, ctrl_free_log)
    if not np.all(np.isfinite(p_ctrl)):
        return None, []

    wss_ctrl = float(np.sum(np.square(opt_l.fun)))
    aicc_ctrl = _compute_aicc(wss_ctrl, n_obs, ctrl_free_idx.size)
    if not (math.isfinite(aicc_ctrl) and aicc_ctrl < aicc_now - INDUCTANCE_AICC_MARGIN):
        return None, []
    if not (wss_ctrl <= INDUCTANCE_WSS_RATIO * wss_now):
        return None, []

    l_val = float(p_ctrl[ctrl_circ.param_names.index("L1")])
    idx_fmax = int(np.argmax(freq_used))
    f_max = float(freq_used[idx_fmax])
    z_mod_fmax = float(np.abs(z_used[idx_fmax]))
    if not (math.isfinite(l_val) and l_val > 0.0 and z_mod_fmax > 0.0):
        return None, []
    xl_ratio = 2.0 * math.pi * f_max * l_val / z_mod_fmax
    if not (INDUCTANCE_XL_RANGE[0] <= xl_ratio <= INDUCTANCE_XL_RANGE[1]):
        return None, []

    # 别名按特征频率定（和结果里的 aliases 一致），这样弧顺序相反时写出来的名字也对
    aliases = _resolve_aliases_by_frequency(
        circuit, template_key, {n: float(p_full[i]) for i, n in enumerate(circuit.param_names)}
    )
    rs_elem = circuit.series_resistor
    # 受电感影响最大的是特征频率最高的那个弧
    params_now = {n: float(p_full[i]) for i, n in enumerate(circuit.param_names)}
    arc_fcs = [(_arc_characteristic_freq(arc, params_now), k) for k, arc in enumerate(circuit.arcs)]
    arc_fcs = [(fc, k) for fc, k in arc_fcs if math.isfinite(fc)]
    arc_r_elem = circuit.arcs[max(arc_fcs)[1]].resistor if arc_fcs else (
        circuit.arcs[0].resistor if circuit.arcs else None)

    def _shift(elem) -> tuple[str, Optional[float]]:
        """返回（电阻的名字，当前拟合相对带电感对照的偏差 %）；算不出来时偏差为 None。"""
        if elem is None:
            return "", None
        r_name = elem.param_names[0]
        r_cur = float(p_full[elem.param_indices[0]])
        r_ctrl = float(p_ctrl[ctrl_circ.param_names.index(r_name)])
        if not (math.isfinite(r_cur) and math.isfinite(r_ctrl) and r_ctrl > 0.0):
            return aliases.get(r_name, r_name), None
        return aliases.get(r_name, r_name), (r_cur - r_ctrl) / r_ctrl * 100.0

    rs_lbl, rs_pct = _shift(rs_elem)
    arc_lbl, arc_pct = _shift(arc_r_elem)
    shifts = [(lbl, pct) for lbl, pct in ((rs_lbl, rs_pct), (arc_lbl, arc_pct)) if lbl]
    # 两次拟合的电阻差得太多时（加了电感后 Rs 和高频弧互相顶替等），百分比没有意义，只说会明显改变
    comparable = bool(shifts) and all(pct is not None and abs(pct) <= 50.0 for _, pct in shifts)

    l_str = _format_inductance(l_val)
    names = "、".join(lbl for lbl, _ in shifts)
    if comparable:
        nums = "，".join(f"{lbl} 约 {_format_signed_pct(pct)}" for lbl, pct in shifts)
        detail = f"电路里没有电感时，高频段的电阻会被带偏（这条谱和带电感的拟合相比：{nums}）。"
    elif names:
        detail = f"带上电感后 {names} 会明显改变，现在这两处的数值不可靠。" if len(shifts) > 1 else \
                 f"带上电感后 {names} 会明显改变，现在的数值不可靠。"
    else:
        detail = ""

    msg = (
        f"高频段有电感的影响（加一个串联电感 L ≈ {l_str} 后残差明显变小）。"
        f"{detail}建议改用带电感的电路重新拟合。"
    )
    return l_val, [msg]


def _reorder_arcs_by_frequency(
    *,
    circuit: Circuit,
    template_key: str,
    p_final: np.ndarray,
    opt_final: OptimizeResult,
    free_idx: np.ndarray,
    free_is_log: np.ndarray,
    fixed_map: Mapping[str, float],
    res_fn_stage2,
    u_lo: np.ndarray,
    u_hi: np.ndarray,
    dof: int,
) -> tuple[np.ndarray, np.ndarray, Optional[np.ndarray], list[str], Optional[list[float]], bool]:
    """
    多弧电路的弧顺序整理：检查各弧特征频率是否按 CDC 顺序从高到低排列。
    顺序相反且满足条件时，重排各弧的 R 与 Q/C 参数并用阶段二设置再精修一次；
    残差增量在 ARC_ORDER_CHI2_TOL（Δχ² <= 4）以内且排序正确则采用新解并记提示，
    否则保留原解并返回各弧特征频率，由 _assemble_result 在算完别名后生成提示。
    最后一个返回值表示采用的解是否收敛（status != 0）。
    """
    orig_converged = getattr(opt_final, "status", 1) != 0
    arcs = circuit.arcs
    if len(arcs) < 2:
        return p_final, opt_final.fun, opt_final.jac, [], None, orig_converged

    params_orig = {name: float(p_final[i]) for i, name in enumerate(circuit.param_names)}
    fcs = [_arc_characteristic_freq(arc, params_orig) for arc in arcs]
    if any(not (math.isfinite(fc) and fc > 0.0) for fc in fcs):
        return p_final, opt_final.fun, opt_final.jac, [], None, orig_converged

    if all(fcs[i] >= fcs[i + 1] for i in range(len(fcs) - 1)):
        return p_final, opt_final.fun, opt_final.jac, [], None, orig_converged

    aliases = _aliases_for_circuit(circuit, template_key)
    labels = [
        aliases.get(arc.resistor.param_names[0], arc.resistor.param_names[0])
        for arc in arcs
    ]

    cap_symbols = {arc.capacitive.symbol for arc in arcs}
    same_cap_type = len(cap_symbols) == 1 and next(iter(cap_symbols)) in ("Q", "C")
    has_fixed_arc_param = any(
        (arc.resistor.param_names[0] in fixed_map)
        or any(pn in fixed_map for pn in arc.capacitive.param_names)
        for arc in arcs
    )

    if same_cap_type and not has_fixed_arc_param:
        groups = [
            (
                float(p_final[arc.resistor.param_indices[0]]),
                tuple(float(p_final[idx]) for idx in arc.capacitive.param_indices),
            )
            for arc in arcs
        ]
        order = sorted(range(len(arcs)), key=lambda i: fcs[i], reverse=True)
        p_swapped = p_final.copy()
        for dst_i, src_i in enumerate(order):
            r_val, cap_vals = groups[src_i]
            dst_arc = arcs[dst_i]
            p_swapped[dst_arc.resistor.param_indices[0]] = r_val
            for idx, val in zip(dst_arc.capacitive.param_indices, cap_vals):
                p_swapped[idx] = val

        u_swap = np.clip(_p_to_u(p_swapped[free_idx], free_is_log), u_lo, u_hi)
        opt_new: Optional[OptimizeResult] = None
        try:
            opt_new = least_squares(
                res_fn_stage2,
                u_swap,
                bounds=(u_lo, u_hi),
                method="trf",
                x_scale="jac",
                ftol=1e-10,
                xtol=1e-10,
                gtol=1e-10,
                max_nfev=2500,
            )
        except Exception:
            opt_new = None

        if (
            opt_new is not None
            and np.all(np.isfinite(opt_new.x))
            and np.all(np.isfinite(opt_new.fun))
        ):
            p_new = p_final.copy()
            p_new[free_idx] = _u_to_p(opt_new.x, free_is_log)
            if np.all(np.isfinite(p_new)):
                params_new = {name: float(p_new[i]) for i, name in enumerate(circuit.param_names)}
                fcs_new = [_arc_characteristic_freq(arc, params_new) for arc in arcs]
                ordered_ok = (
                    all(math.isfinite(fc) and fc > 0.0 for fc in fcs_new)
                    and all(fcs_new[i] >= fcs_new[i + 1] for i in range(len(fcs_new) - 1))
                )
                wss_orig = float(np.sum(np.square(opt_final.fun)))
                wss_new = float(np.sum(np.square(opt_new.fun)))
                dof_safe = max(int(dof), 1)
                chi2_ok = wss_new <= wss_orig * (1.0 + ARC_ORDER_CHI2_TOL / dof_safe)
                if ordered_ok and chi2_ok:
                    diff_pct = (
                        abs(wss_new - wss_orig) / wss_orig * 100.0
                        if wss_orig > 0.0
                        else 0.0
                    )
                    diff_str = f"{diff_pct:.2f}%" if 0.0 < diff_pct < 0.1 else f"{diff_pct:.1f}%"
                    names_str = "、".join(labels)
                    if len(arcs) == 2:
                        msg = (
                            f"两个弧（{names_str}）已按特征频率从高到低排列"
                            f"（对调前后的残差相差 {diff_str}，统计上分不出好坏）。"
                        )
                    else:
                        msg = (
                            f"{len(arcs)} 个弧（{names_str}）已按特征频率从高到低排列"
                            f"（重排前后的残差相差 {diff_str}，统计上分不出好坏）。"
                        )
                    return p_new, opt_new.fun, opt_new.jac, [msg], None, (getattr(opt_new, "status", 1) != 0)

    return p_final, opt_final.fun, opt_final.jac, [], fcs, orig_converged


def _compute_statistics_and_covariance(
    circuit: Circuit,
    p_full: np.ndarray,
    free_idx: np.ndarray,
    free_is_log: np.ndarray,
    res_vec: np.ndarray,
    jac: Optional[np.ndarray],
) -> tuple[
    float,
    float,
    float,
    int,
    dict[str, float],
    dict[str, float],
    dict[str, tuple[float, float]],
    np.ndarray,
]:
    """基于 Jacobian 的 SVD 伪逆计算协方差、标准误、95% 置信区间与相关系数矩阵。"""
    n_obs = int(res_vec.size)
    n_free = int(free_idx.size)
    n_params = circuit.n_params
    wss = float(np.sum(np.square(res_vec)))
    dof = n_obs - n_free
    chi2 = wss / dof if dof > 0 else float("inf")
    aicc = _compute_aicc(wss, n_obs, n_free)

    stderr_vec = np.zeros(n_params, dtype=float)
    corr_full = np.eye(n_params, dtype=float)

    if n_free > 0:
        if jac is None or dof <= 0 or not np.all(np.isfinite(jac)):
            stderr_vec[free_idx] = float("nan")
        else:
            try:
                _, s, vt = np.linalg.svd(jac, full_matrices=False)
                if s.size == 0 or s[0] <= 0.0:
                    stderr_vec[free_idx] = float("nan")
                else:
                    s2 = wss / dof
                    inv_s2 = np.zeros_like(s, dtype=float)
                    valid_s = s > s[0] * 1e-12
                    inv_s2[valid_s] = 1.0 / (s[valid_s] * s[valid_s])
                    cov_u = s2 * (vt.T * inv_s2) @ vt
                    se_u = np.sqrt(np.maximum(np.diag(cov_u), 0.0))

                    # 有方向被截断时，检查各自由参数在被丢掉方向上的分量平方和；> 1e-6 时标准误记为 NaN
                    dropped_mask = ~valid_s
                    if np.any(dropped_mask):
                        dropped_weight = np.sum(np.square(vt[dropped_mask, :]), axis=0)
                        unident = dropped_weight > 1e-6
                    else:
                        unident = np.zeros(n_free, dtype=bool)

                    # 对数空间标准误换算回原参数空间：σ_p = p · σ_u（线性参数 σ_p = σ_u）
                    scale = np.where(free_is_log, p_full[free_idx], 1.0)
                    se_p = se_u * scale
                    se_p[unident] = float("nan")
                    stderr_vec[free_idx] = se_p

                    # 相关系数矩阵（正定尺度变换不改变相关系数）
                    denom = np.outer(se_u, se_u)
                    corr_u = np.divide(cov_u, denom, out=np.zeros_like(cov_u), where=denom > 0.0)
                    corr_u = np.clip(corr_u, -1.0, 1.0)
                    np.fill_diagonal(corr_u, 1.0)
                    for a, ia in enumerate(free_idx):
                        for b, ib in enumerate(free_idx):
                            corr_full[int(ia), int(ib)] = float(corr_u[a, b])
            except Exception:
                stderr_vec[free_idx] = float("nan")

    stderr_dict: dict[str, float] = {}
    stderr_pct_dict: dict[str, float] = {}
    ci95_dict: dict[str, tuple[float, float]] = {}
    free_set = set(int(i) for i in free_idx)

    for idx, name in enumerate(circuit.param_names):
        val = float(p_full[idx])
        se = float(stderr_vec[idx])
        stderr_dict[name] = se
        if idx not in free_set:
            stderr_pct_dict[name] = 0.0
            ci95_dict[name] = (val, val)
        else:
            pct = abs(se) / max(abs(val), 1e-30) * 100.0 if math.isfinite(se) else float("nan")
            stderr_pct_dict[name] = float(pct)
            if math.isfinite(se):
                ci95_dict[name] = (val - 1.96 * se, val + 1.96 * se)
            else:
                ci95_dict[name] = (float("nan"), float("nan"))

    return chi2, wss, aicc, dof, stderr_dict, stderr_pct_dict, ci95_dict, corr_full


def _make_failed_result(
    spectrum: Spectrum,
    circuit: Circuit,
    template_key: str,
    mask: np.ndarray,
    fixed_map: dict[str, float],
    weighting: str,
    arc_split: Optional[ArcSplit],
    reason: str,
    f_range: Optional[tuple[Optional[float], Optional[float]]] = None,
    exclude_inductive: Optional[bool] = None,
) -> FitResult:
    n = spectrum.freq.size
    nan_params = {name: float("nan") for name in circuit.param_names}
    nan_ci = {name: (float("nan"), float("nan")) for name in circuit.param_names}
    freq_smooth = (
        np.geomspace(float(np.max(spectrum.freq)), float(np.min(spectrum.freq)), 200)
        if n > 0 and np.all(spectrum.freq > 0)
        else np.array([], dtype=float)
    )
    return FitResult(
        circuit=circuit,
        template_key=template_key,
        params=nan_params,
        stderr=dict(nan_params),
        stderr_pct=dict(nan_params),
        ci95=nan_ci,
        corr_matrix=np.full((circuit.n_params, circuit.n_params), float("nan"), dtype=float),
        chi2=float("nan"),
        wss=float("nan"),
        aicc=float("nan"),
        dof=0,
        n_used=int(mask.sum()),
        mask=mask,
        residual_real_pct=np.full(n, float("nan"), dtype=float),
        residual_imag_pct=np.full(n, float("nan"), dtype=float),
        freq_fit=spectrum.freq.copy(),
        z_fit=np.full(n, complex(float("nan"), float("nan")), dtype=np.complex128),
        freq_smooth=freq_smooth,
        z_smooth=np.full(freq_smooth.size, complex(float("nan"), float("nan")), dtype=np.complex128),
        derived={},
        fixed=dict(fixed_map),
        weighting=weighting,
        seed_index=-1,
        arc_split=arc_split,
        status="失败",
        warnings=[reason],
        aliases=_aliases_for_circuit(circuit, template_key),
        f_range=f_range,
        exclude_inductive=exclude_inductive,
    )


# ------------------------------------------------------------------ 主拟合函数
def fit_spectrum(
    spectrum: Spectrum,
    circuit: Union[Circuit, str],
    *,
    init: Optional[Union[Mapping[str, float], Sequence[float], np.ndarray]] = None,
    fixed: Optional[Mapping[str, float]] = None,
    weighting: str = "modulus",
    f_range: Optional[tuple[Optional[float], Optional[float]]] = None,
    exclude_inductive: Optional[bool] = None,
    splits: Optional[Union[ArcSplit, Sequence[int]]] = None,
    warm_start: Optional[Union[FitResult, Mapping[str, float], Sequence[float], np.ndarray]] = None,
) -> FitResult:
    """
    对单条阻抗谱执行等效电路复数非线性最小二乘（CNLS）拟合（Spec 第 3 节）。

    参数：
    - spectrum：Spectrum 对象（频率从高到低，物理符号复数）
    - circuit：Circuit 对象、模板 key（含 "auto"）或 CDC 字符串
    - init：可选初值（参数字典或与 circuit.param_names 等长的序列）
    - fixed：可选固定参数字典 {param_name: value}，不参与优化且从自由度中扣除
    - weighting：权重模式，"modulus"（默认，|Z_model|）/ "proportional" / "unit"
    - f_range：可选频率上下限 (f_min, f_max)
    - exclude_inductive：是否排除高频感抗点（Z'' > 0）；None 时无 L 默认 True、有 L 默认 False
    - splits：可选自动或手动分界点（ArcSplit 或下标序列），仅影响初值估计
    - warm_start：可选上一条谱的拟合结果（FitResult 或参数映射/序列），作第 0 号起点
    """
    if weighting not in VALID_WEIGHTINGS:
        raise ValueError(
            f"不支持的权重模式 {weighting!r}，可选值为：{', '.join(VALID_WEIGHTINGS)}。"
        )

    if isinstance(circuit, str) and circuit.strip() == "auto":
        return _fit_auto(spectrum, init=init, fixed=fixed, weighting=weighting, f_range=f_range,
                         exclude_inductive=exclude_inductive, splits=splits, warm_start=warm_start)

    # 1. 解析电路与自动模式
    circ, template_key, pre_split = _resolve_circuit(spectrum, circuit, f_range, splits)

    # 2. 校验固定参数
    fixed_map: dict[str, float] = {}
    if fixed:
        for k, v in fixed.items():
            if k not in circ.param_names:
                raise ValueError(f"未知的固定参数：{k}（电路 {circ.normalized_cdc} 不含该参数）。")
            fv = float(v)
            if not math.isfinite(fv):
                raise ValueError(f"固定参数 {k} 的值必须为有限实数，不能为 {v!r}。")
            p_idx = circ.param_names.index(k)
            if circ.is_log_param[p_idx] and fv <= 0.0:
                raise ValueError(f"固定参数 {k} 必须为正数，不能为 {fv}。")
            fixed_map[k] = fv

    # 3. 数据点掩码
    f_range_used: Optional[tuple[Optional[float], Optional[float]]] = (
        None
        if f_range is None or (f_range[0] is None and f_range[1] is None)
        else (
            float(f_range[0]) if f_range[0] is not None else None,
            float(f_range[1]) if f_range[1] is not None else None,
        )
    )
    excl_ind = (not circ.has_inductor) if exclude_inductive is None else bool(exclude_inductive)
    mask = _build_mask(spectrum.freq, spectrum.z, f_range_used, excl_ind)
    n_used = int(mask.sum())

    free_idx_list = [i for i, name in enumerate(circ.param_names) if name not in fixed_map]
    free_idx = np.asarray(free_idx_list, dtype=int)
    free_is_log = np.asarray([circ.is_log_param[i] for i in free_idx_list], dtype=bool)
    n_free = free_idx.size
    n_obs = 2 * n_used

    # 确定分段信息（仅用于初值与返回记录）
    arc_split: Optional[ArcSplit] = pre_split
    if arc_split is None:
        if isinstance(splits, ArcSplit):
            arc_split = splits
        elif splits is None:
            spec_for_guess = _slice_spectrum_by_frange(spectrum, f_range)
            arc_split = detect_arcs(spec_for_guess, n_arcs=len(circ.arcs))

    if n_used < 2 or (n_free > 0 and n_obs <= n_free):
        n_pos = int(np.sum(spectrum.z.imag > 0))
        sign_hint = ""
        if excl_ind and n_pos > 0.5 * spectrum.z.size:      # 大多数点因 Z″ > 0 被当成感抗点排除
            sign_hint = (f"{spectrum.z.size} 个点里有 {n_pos} 个 Z″ > 0，被当成感抗点排除了；"
                         "可能是虚部符号反了，请检查“虚部符号”设置。")
        return _make_failed_result(
            spectrum,
            circ,
            template_key,
            mask,
            fixed_map,
            weighting,
            arc_split,
            f"有效数据点数量不足（可用 {n_used} 点、自由参数 {n_free} 个），无法拟合。" + sign_hint,
            f_range=f_range_used,
            exclude_inductive=excl_ind,
        )

    freq_used = spectrum.freq[mask]
    z_used = spectrum.z[mask]
    floor = max(float(np.median(np.abs(z_used))) * 1e-4, 1e-12)

    # 4. 构造基础初值与多起点
    if init is None:
        spec_for_guess = _slice_spectrum_by_frange(spectrum, f_range) if (f_range is not None and splits is None) else spectrum
        base_dict = initial_guess(spec_for_guess, circ, splits=splits if splits is not None else arc_split)
        base_vec = circ.params_to_array(base_dict)
    elif isinstance(init, Mapping):
        if len(init) < circ.n_params:
            auto_dict = initial_guess(spectrum, circ, splits=splits if splits is not None else arc_split)
            merged = dict(auto_dict)
            merged.update({k: float(v) for k, v in init.items()})
            base_vec = circ.params_to_array(merged)
        else:
            base_vec = circ.params_to_array(init)
    else:
        base_vec = circ.params_to_array(init)

    # 处理 warm_start
    ws_params: Optional[Union[Mapping[str, float], Sequence[float], np.ndarray]] = None
    if warm_start is not None:
        if isinstance(warm_start, FitResult):
            if warm_start.status != "失败" and warm_start.circuit.normalized_cdc == circ.normalized_cdc:
                ws_params = warm_start.params
        else:
            ws_params = warm_start

    seeds = generate_seeds(circ, base_vec, warm_start=ws_params)

    # 将固定参数写入每个起点模板
    p_template = np.clip(base_vec.copy(), circ.lower_bounds, circ.upper_bounds)
    for k, fv in fixed_map.items():
        p_template[circ.param_names.index(k)] = fv

    for s in seeds:
        for k, fv in fixed_map.items():
            s[circ.param_names.index(k)] = fv

    # 5. 若全部参数都被固定，直接计算残差与曲线
    if n_free == 0:
        res_fn = _make_residual_fn(circ, freq_used, z_used, p_template, free_idx, free_is_log, weighting, floor)
        res_vec = res_fn(np.array([], dtype=float))
        return _assemble_result(
            spectrum=spectrum,
            circuit=circ,
            template_key=template_key,
            p_full=p_template,
            free_idx=free_idx,
            free_is_log=free_is_log,
            res_vec=res_vec,
            jac=None,
            mask=mask,
            fixed_map=fixed_map,
            weighting=weighting,
            seed_index=0,
            arc_split=arc_split,
            f_range=f_range_used,
            exclude_inductive=excl_ind,
        )

    # 6. 两阶段多起点 CNLS 优化（Spec 2.3 & 3）
    u_lo = _p_to_u(circ.lower_bounds[free_idx], free_is_log)
    u_hi = _p_to_u(circ.upper_bounds[free_idx], free_is_log)

    res_fn_stage1 = _make_residual_fn(
        circ, freq_used, z_used, p_template, free_idx, free_is_log, "modulus", floor
    )

    dof = max(n_obs - n_free, 1)
    best_s1: Optional[OptimizeResult] = None
    best_score = float("inf")
    best_seed_idx = -1

    for s_idx, seed_p in enumerate(seeds):
        u0 = np.clip(_p_to_u(seed_p[free_idx], free_is_log), u_lo, u_hi)
        try:
            opt = least_squares(
                res_fn_stage1,
                u0,
                bounds=(u_lo, u_hi),
                method="trf",
                x_scale="jac",
                ftol=1e-8,
                xtol=1e-8,
                gtol=1e-8,
                max_nfev=800,
            )
        except Exception:
            continue

        if not np.all(np.isfinite(opt.x)) or not np.all(np.isfinite(opt.fun)):
            continue

        p_cand = p_template.copy()
        p_cand[free_idx] = _u_to_p(opt.x, free_is_log)
        if not np.all(np.isfinite(p_cand)):
            continue

        chi2_s1 = float(np.sum(np.square(opt.fun))) / dof
        n_hits = len(_find_boundary_hits(p_cand, free_idx, circ))
        score = chi2_s1 * (1.0 + 10.0 * n_hits) + 1e-6 * n_hits
        if score < best_score:
            best_score = score
            best_s1 = opt
            best_seed_idx = s_idx

    if best_s1 is None:
        return _make_failed_result(
            spectrum,
            circ,
            template_key,
            mask,
            fixed_map,
            weighting,
            arc_split,
            "所有起点均未收敛或出现非有限数值，拟合失败。",
            f_range=f_range_used,
            exclude_inductive=excl_ind,
        )

    # 阶段二：从最优起点出发用所选权重精修
    res_fn_stage2 = _make_residual_fn(
        circ, freq_used, z_used, p_template, free_idx, free_is_log, weighting, floor
    )
    u_start = np.clip(best_s1.x.copy(), u_lo, u_hi)
    try:
        opt_final = least_squares(
            res_fn_stage2,
            u_start,
            bounds=(u_lo, u_hi),
            method="trf",
            x_scale="jac",
            ftol=1e-10,
            xtol=1e-10,
            gtol=1e-10,
            max_nfev=2500,
        )
    except Exception:
        opt_final = best_s1 if weighting == "modulus" else None

    if opt_final is None or not np.all(np.isfinite(opt_final.x)) or not np.all(np.isfinite(opt_final.fun)):
        return _make_failed_result(
            spectrum,
            circ,
            template_key,
            mask,
            fixed_map,
            weighting,
            arc_split,
            "精修阶段未收敛或出现非有限数值，拟合失败。",
            f_range=f_range_used,
            exclude_inductive=excl_ind,
        )

    p_final = p_template.copy()
    p_final[free_idx] = _u_to_p(opt_final.x, free_is_log)
    if not np.all(np.isfinite(p_final)):
        return _make_failed_result(
            spectrum,
            circ,
            template_key,
            mask,
            fixed_map,
            weighting,
            arc_split,
            "拟合参数出现非有限值，拟合失败。",
            f_range=f_range_used,
            exclude_inductive=excl_ind,
        )

    p_out, res_out, jac_out, order_notes, order_inverted_fcs, converged_out = _reorder_arcs_by_frequency(
        circuit=circ,
        template_key=template_key,
        p_final=p_final,
        opt_final=opt_final,
        free_idx=free_idx,
        free_is_log=free_is_log,
        fixed_map=fixed_map,
        res_fn_stage2=res_fn_stage2,
        u_lo=u_lo,
        u_hi=u_hi,
        dof=dof,
    )

    diff_unresolved, diff_warnings = _check_unresolved_diffusion(
        circuit=circ,
        p_full=p_out,
        res_vec=res_out,
        n_free=n_free,
        fixed_map=fixed_map,
        freq_used=freq_used,
        z_used=z_used,
        weighting=weighting,
        floor=floor,
    )
    ind_hint, ind_warnings = _check_inductance_effect(
        circuit=circ,
        template_key=template_key,
        p_full=p_out,
        res_vec=res_out,
        n_free=n_free,
        fixed_map=fixed_map,
        freq_used=freq_used,
        z_used=z_used,
        weighting=weighting,
        floor=floor,
    )

    return _assemble_result(
        spectrum=spectrum,
        circuit=circ,
        template_key=template_key,
        p_full=p_out,
        free_idx=free_idx,
        free_is_log=free_is_log,
        res_vec=res_out,
        jac=jac_out,
        mask=mask,
        fixed_map=fixed_map,
        weighting=weighting,
        seed_index=best_seed_idx,
        arc_split=arc_split,
        extra_notes=order_notes,
        extra_warnings=diff_warnings + ind_warnings,
        diffusion_unresolved=diff_unresolved,
        inductance_hint=ind_hint,
        not_converged=(not converged_out),
        order_inverted_fcs=order_inverted_fcs,
        f_range=f_range_used,
        exclude_inductive=excl_ind,
    )


# 单弧 R(Q(RWo)) 的参数在双弧 R(QR)(Q(RWo)) 里对应哪个（都是电荷转移那个弧）
_SINGLE_TO_DOUBLE = {"R2": "R3", "CPE1-T": "CPE2-T", "CPE1-P": "CPE2-P"}


def _fit_auto(spectrum, *, init, fixed, weighting, f_range, exclude_inductive, splits, warm_start) -> FitResult:
    """
    自动识别：单弧 R(Q(RWo)) 与双弧 R(QR)(Q(RWo)) 都拟合一遍，按 AICc 选。
    只看峰的个数会把重叠的两个弧（如石墨负极的 SEI + 电荷转移）当成一个，所以用拟合结果来判断。
    手动分界点只影响初值：1 个分界点既可能是“弧 | 扩散尾”，也可能是“弧 | 弧”，两个电路照样都拟合；
    2 个以上只可能是双弧。
    固定参数和初值按单弧电路的名字理解（R2 = Rct），用到双弧电路时换成同一含义的参数（R3）；
    含有只有双弧才有的名字（R3、CPE2-…）时，按双弧的名字理解，只拟合双弧。
    """
    n_manual = None
    if isinstance(splits, ArcSplit):
        n_manual = len(splits.peaks) or len(splits.splits)
    elif splits is not None:
        n_manual = len(list(splits))
    keys = AUTO_CANDIDATES
    if n_manual is not None:
        keys = AUTO_CANDIDATES if n_manual <= 1 else (AUTO_CANDIDATES[1],)

    single_names = parse_cdc(TEMPLATES[AUTO_CANDIDATES[0]].cdc).param_names

    def for_key(mapping, key):
        """单弧电路的参数名 → 双弧电路里同一含义的参数名。"""
        if not isinstance(mapping, Mapping) or key != AUTO_CANDIDATES[1] or not all(k in single_names for k in mapping):
            return mapping
        return {_SINGLE_TO_DOUBLE.get(k, k): v for k, v in mapping.items()}

    def usable(mapping, circ_names):
        return mapping if mapping and all(k in circ_names for k in mapping) else None

    fits: dict[str, FitResult] = {}
    for key in keys:
        names = parse_cdc(TEMPLATES[key].cdc).param_names
        ws = warm_start
        if isinstance(ws, FitResult) and ws.template_key != key:
            ws = None
        elif ws is not None and not isinstance(ws, FitResult):
            ws = usable(ws, names) if isinstance(ws, Mapping) else None
        fx = usable(dict(for_key(fixed, key)), names) if fixed else None
        if fixed and fx is None and len(keys) > 1:
            continue                           # 固定参数只适用于其中一个电路
        it = usable(dict(for_key(init, key)), names) if isinstance(init, Mapping) else None
        fits[key] = fit_spectrum(spectrum, key, init=it, fixed=fx, weighting=weighting, f_range=f_range,
                                 exclude_inductive=exclude_inductive, splits=splits, warm_start=ws)
    if not fits:
        raise ValueError("固定参数与自动识别的两个电路都不匹配，请先选定电路。")

    single, double = fits.get(AUTO_CANDIDATES[0]), fits.get(AUTO_CANDIDATES[1])
    chosen = single or double
    auto_notes: list[str] = []
    if single is not None and double is not None:
        double_ok = (double.status != "失败"
                     and not any("取值上下限" in w for w in double.warnings))
        if single.status == "失败" or (double_ok and double.aicc < single.aicc - AUTO_AICC_MARGIN):
            chosen = double
        auto_notes.append(
            f"自动识别：单弧 AICc = {single.aicc:.1f}，双弧 AICc = {double.aicc:.1f}，"
            f"选用{'双弧' if chosen is double else '单弧'}。"
        )
        if (
            chosen is single
            and double.status != "失败"
            and math.isfinite(double.aicc)
            and math.isfinite(single.aicc)
            and double.aicc < single.aicc
        ):
            diff_aicc = single.aicc - double.aicc
            auto_notes.append(
                f"双弧的 AICc 更低，但差得不够多（差 {diff_aicc:.1f}）："
                "单弧、双弧难以区分，这里的 Rct 可能包含了另一个弧的电阻。"
            )

    if chosen is double and fixed:
        moved = [f"{k}（现为 {v}）" for k, v in _SINGLE_TO_DOUBLE.items()
                 if k in fixed and v in for_key(fixed, AUTO_CANDIDATES[1]) and v not in fixed]
        if moved:
            auto_notes.append("固定的参数按单弧电路的含义对应到双弧电路：" + "、".join(moved) + "。")

    if chosen.diffusion_unresolved and chosen.template_key in AUTO_W_FALLBACK:
        w_key = AUTO_W_FALLBACK[chosen.template_key]
        w_names = parse_cdc(TEMPLATES[w_key].cdc).param_names
        ws_w = warm_start
        if isinstance(ws_w, FitResult) and ws_w.template_key != w_key:
            ws_w = None
        elif ws_w is not None and not isinstance(ws_w, FitResult):
            ws_w = usable(ws_w, w_names) if isinstance(ws_w, Mapping) else None
        # 换了扩散元件后参数名不全相同：新电路里有的照样固定 / 作初值，没有的丢掉
        ck = chosen.template_key
        fx_w = ({k: v for k, v in dict(for_key(fixed, ck)).items() if k in w_names} or None) if fixed else None
        it_w = (({k: v for k, v in dict(for_key(init, ck)).items() if k in w_names} or None)
                if isinstance(init, Mapping) else None)
        res_w = fit_spectrum(
            spectrum,
            w_key,
            init=it_w,
            fixed=fx_w,
            weighting=weighting,
            f_range=f_range,
            exclude_inductive=exclude_inductive,
            splits=splits,
            warm_start=ws_w,
        )
        if res_w.status != "失败":
            res_w.notes = (
                auto_notes
                + ["低频没有测到扩散的拐点，扩散元件改用半无限 Warburg（W）。"]
                + res_w.notes
            )
            return res_w

    if auto_notes:
        chosen.notes = auto_notes + chosen.notes
    return chosen


def _assemble_result(
    *,
    spectrum: Spectrum,
    circuit: Circuit,
    template_key: str,
    p_full: np.ndarray,
    free_idx: np.ndarray,
    free_is_log: np.ndarray,
    res_vec: np.ndarray,
    jac: Optional[np.ndarray],
    mask: np.ndarray,
    fixed_map: dict[str, float],
    weighting: str,
    seed_index: int,
    arc_split: Optional[ArcSplit],
    extra_notes: Optional[Sequence[str]] = None,
    extra_warnings: Optional[Sequence[str]] = None,
    diffusion_unresolved: Optional[Sequence[str]] = None,
    inductance_hint: Optional[float] = None,
    not_converged: bool = False,
    order_inverted_fcs: Optional[Sequence[float]] = None,
    f_range: Optional[tuple[Optional[float], Optional[float]]] = None,
    exclude_inductive: Optional[bool] = None,
) -> FitResult:
    params_dict = {name: float(p_full[i]) for i, name in enumerate(circuit.param_names)}
    chi2, wss, aicc, dof, stderr_dict, stderr_pct_dict, ci95_dict, corr_matrix = (
        _compute_statistics_and_covariance(circuit, p_full, free_idx, free_is_log, res_vec, jac)
    )

    # 拟合曲线（同频点 + 200 点对数均匀平滑曲线）
    z_fit = circuit.impedance(spectrum.freq, p_full)
    f_high = float(np.max(spectrum.freq[mask]))
    f_low = float(np.min(spectrum.freq[mask]))
    freq_smooth = np.geomspace(f_high, f_low, 200)
    z_smooth = circuit.impedance(freq_smooth, p_full)

    z_mod = np.maximum(np.abs(spectrum.z), 1e-30)
    res_re_pct = (z_fit.real - spectrum.z.real) / z_mod * 100.0
    res_im_pct = (z_fit.imag - spectrum.z.imag) / z_mod * 100.0

    derived = _compute_derived(circuit, params_dict)
    aliases = _resolve_aliases_by_frequency(circuit, template_key, params_dict)
    _name_derived_by_alias(circuit, derived, aliases)

    # 诊断与状态判定（Spec 3）。分两级：
    #   warnings —— 会让状态变成“警告”：主要电阻（各 R 元件）误差 > 30%、正值参数碰到上下限（参数退化）、
    #               主要电阻与其他元件参数强相关、残差有规律且整体偏大（RMS > RMS_WARN_PCT）。
    #   notes    —— 只作提示：其余参数误差 > 30%、指数 P 碰到上下限、同一元件内部的强相关、
    #               残差有规律但整体很小。真实数据几乎都会有这类提示，不能据此判为不可靠。
    warnings_list: list[str] = list(extra_warnings) if extra_warnings else []
    notes_list: list[str] = list(extra_notes) if extra_notes else []
    if order_inverted_fcs is not None:
        arcs = circuit.arcs
        freq_desc = "，".join(
            f"第 {i + 1} 个弧 {_format_freq_hz(float(fc))}"
            for i, fc in enumerate(order_inverted_fcs)
        )
        arc_r_names = [arc.resistor.param_names[0] for arc in arcs]
        if aliases and all(rn in aliases for rn in arc_r_names):
            base_aliases = _aliases_for_circuit(circuit, template_key)
            ordered_alias_names = [base_aliases[rn] for rn in arc_r_names]
            rev_aliases = {v: k for k, v in aliases.items()}
            mapping_str = "，".join(
                f"{a} = {rev_aliases[a]}" for a in ordered_alias_names if a in rev_aliases
            )
            alias_names_str = "、".join(ordered_alias_names)
            has_diff = any(arc.diffusion is not None for arc in arcs)
            has_fixed_arc = any(
                (arc.resistor.param_names[0] in fixed_map)
                or any(pn in fixed_map for pn in arc.capacitive.param_names)
                for arc in arcs
            )
            same_cap_type = len({arc.capacitive.symbol for arc in arcs}) == 1
            if has_diff and not has_fixed_arc and same_cap_type:
                notes_list.append(
                    f"这条谱把扩散元件挂在高频弧上拟合得更好（{freq_desc}）。"
                    f"{alias_names_str} 仍按特征频率命名：{mapping_str}。"
                )
            else:
                notes_list.append(
                    f"弧的先后和特征频率顺序相反（{freq_desc}）。"
                    f"{alias_names_str} 仍按特征频率命名：{mapping_str}。"
                )
        else:
            r_names_str = "、".join(arc_r_names)
            notes_list.append(
                f"弧的先后和特征频率顺序相反（{freq_desc}）："
                f"{r_names_str} 是按电路里的位置编号的，对照特征频率使用。"
            )
    free_names = [circuit.param_names[int(i)] for i in free_idx]
    primary = {e.param_names[0] for e in circuit.elements if e.symbol == "R"}
    n_used = int(mask.sum())
    used = np.asarray(mask, dtype=bool)
    rel = np.hypot(res_re_pct[used], res_im_pct[used])
    rms_pct = float(np.sqrt(np.mean(rel * rel))) if rel.size else float("nan")

    # 1) 参数误差 > 30%
    high_err = [
        name for name in free_names
        if (not math.isfinite(stderr_pct_dict[name])) or stderr_pct_dict[name] > 30.0
    ]
    err_main = [n for n in high_err if n in primary]
    err_other = [n for n in high_err if n not in primary]
    if err_main:
        warnings_list.append(f"主要电阻的相对误差超过 30%：{', '.join(err_main)}")
    if err_other:
        notes_list.append(f"以下参数相对误差超过 30%，数值仅供参考：{', '.join(err_other)}")

    # 2) 参数触及边界：正值参数（R、C、T、σ…）碰到 1e-15 / 1e12 说明该元件退化，判警告；
    #    任何指数碰到下限 0.3 或 Wo/Ws 碰到上限 1.0 判警告；CPE 指数碰到上限 1.0 仍只提示。
    owner_elem = {}
    for e in circuit.elements:
        for pi in e.param_indices:
            owner_elem[pi] = e
    bound_hits = _find_boundary_hits(p_full, free_idx, circuit)
    log_hits = [n for n in bound_hits if circuit.is_log_param[circuit.param_names.index(n)]]
    exp_hits = [n for n in bound_hits if n not in log_hits]
    if log_hits:
        warnings_list.append(f"参数碰到取值上下限（该元件可能多余或电路不合适）：{', '.join(log_hits)}")
    if exp_hits:
        exp_warn_hits: list[str] = []
        exp_note_hits: list[str] = []
        for n in exp_hits:
            p_idx = circuit.param_names.index(n)
            val = float(p_full[p_idx])
            lo = float(circuit.lower_bounds[p_idx])
            elem = owner_elem.get(p_idx)
            sym = elem.symbol if elem is not None else ""
            if val <= lo + 1e-4 or sym in ("Wo", "Ws"):
                exp_warn_hits.append(f"{n} = {val:.2f}")
            else:
                exp_note_hits.append(f"{n} = {val:.2f}")
        if exp_warn_hits:
            warnings_list.append(
                f"指数碰到取值范围的边界（{', '.join(exp_warn_hits)}）："
                "这个元件多半没有在描述它该描述的过程，它的参数不要用。"
            )
        if exp_note_hits:
            notes_list.append(f"CPE 指数碰到上限 1.0（{', '.join(exp_note_hits)}），相当于理想电容。")

    # 3) 强相关 |r| > 0.98。同一元件内部（CPE 的 T–P、Wo/Ws 的 R–T–P）的耦合是公式本身决定的，只提示；
    #    完整相关矩阵原样保存在 corr_matrix 中。
    owner = {}
    for e in circuit.elements:
        for pi in e.param_indices:
            owner[pi] = e.name
    corr_main: list[str] = []
    corr_other: list[str] = []
    for a in range(free_idx.size):
        ia = int(free_idx[a])
        for b in range(a + 1, free_idx.size):
            ib = int(free_idx[b])
            r_val = abs(float(corr_matrix[ia, ib]))
            if not (math.isfinite(r_val) and r_val > 0.98):
                continue
            na, nb = circuit.param_names[ia], circuit.param_names[ib]
            if owner.get(ia) == owner.get(ib) and circuit.elements and any(
                    e.symbol == "Q" and ia in e.param_indices for e in circuit.elements):
                continue                       # CPE 的 T–P：T 锚定在 ω=1 rad/s，高频弧必然强相关，不提示
            text = f"{na}–{nb}({r_val:.3f})"
            if owner.get(ia) != owner.get(ib) and (na in primary or nb in primary):
                corr_main.append(text)
            else:
                corr_other.append(text)
    if corr_main:
        warnings_list.append(f"主要电阻与其他参数强相关（|r| > 0.98），难以单独确定：{', '.join(corr_main[:4])}")
    if corr_other:
        notes_list.append(f"参数间强相关（|r| > 0.98）：{', '.join(corr_other[:4])}")

    # 4) 残差游程检验（实部和虚部分别按频率顺序检验；无噪精确拟合的机器浮点舍入残差不误报）
    rms_res = math.sqrt(wss / max(res_vec.size, 1)) if math.isfinite(wss) else float("nan")
    if math.isfinite(rms_res) and rms_res > 1e-6:
        res_re_used = res_vec[:n_used]
        res_im_used = res_vec[n_used:]
        if _runs_test_fails(res_re_used) or _runs_test_fails(res_im_used):
            if math.isfinite(rms_pct) and rms_pct > RMS_WARN_PCT:
                warnings_list.append(f"残差有明显规律且偏大（均方根 {rms_pct:.1f}%），等效电路可能不合适。")
            else:
                notes_list.append(f"残差有轻微规律（均方根 {rms_pct:.1f}%）。")

    if not_converged:
        warnings_list.append("精修到了迭代上限仍没有收敛，结果可能不是最优解。")

    status = "警告" if warnings_list else "成功"

    return FitResult(
        circuit=circuit,
        template_key=template_key,
        params=params_dict,
        stderr=stderr_dict,
        stderr_pct=stderr_pct_dict,
        ci95=ci95_dict,
        corr_matrix=corr_matrix,
        chi2=float(chi2),
        wss=float(wss),
        aicc=float(aicc),
        dof=int(dof),
        n_used=n_used,
        mask=mask,
        residual_real_pct=res_re_pct,
        residual_imag_pct=res_im_pct,
        freq_fit=spectrum.freq.copy(),
        z_fit=z_fit,
        freq_smooth=freq_smooth,
        z_smooth=z_smooth,
        derived=derived,
        fixed=dict(fixed_map),
        weighting=weighting,
        seed_index=int(seed_index),
        arc_split=arc_split,
        status=status,
        warnings=warnings_list,
        notes=notes_list,
        rms_pct=rms_pct,
        diffusion_unresolved=list(diffusion_unresolved) if diffusion_unresolved else [],
        inductance_hint=inductance_hint,
        aliases=aliases,
        f_range=f_range,
        exclude_inductive=exclude_inductive,
    )
