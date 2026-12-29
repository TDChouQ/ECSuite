# -*- coding: utf-8 -*-
"""
“数据处理方法说明.txt”：把这次导出实际用到的设置写成可以改进论文的中英文段落，附参考文献。

规则：
- 数值都从结果对象和设置里取，不写死；没用到的功能不写。
- 只写程序做了什么，不评价结果。程序不知道的实验条件（电极配方、振幅、恒温等）列在“需要自己补充”里。
- 文献只放教程“引用”一节里核对过的。
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np

from .. import __version__

FILE_NAME = "数据处理方法说明.txt"

REFS = {
    "drt1": "Wan, T. H., Saccoccio, M., Chen, C., & Ciucci, F. Electrochim. Acta 2015, 184, 483–499. https://doi.org/10.1016/j.electacta.2015.09.097",
    "drt2": "Saccoccio, M., Wan, T. H., Chen, C., & Ciucci, F. Electrochim. Acta 2014, 147, 470–482. https://doi.org/10.1016/j.electacta.2014.09.058",
    "lambda": "Maradesa, A., Py, B., Wan, T. H., Effat, M. B., & Ciucci, F. J. Electrochem. Soc. 2023, 170, 030502. https://doi.org/10.1149/1945-7111/acbca4",
    "hsu": "Hsu, C. H., & Mansfeld, F. Corrosion 2001, 57 (9), 747–748.",
    "kk1": "Boukamp, B. A. J. Electrochem. Soc. 1995, 142 (6), 1885–1894. https://doi.org/10.1149/1.2044210",
    "kk2": "Schönleber, M., Klotz, D., & Ivers-Tiffée, E. Electrochim. Acta 2014, 131, 20–27. https://doi.org/10.1016/j.electacta.2014.01.034",
    "gitt": "Weppner, W., & Huggins, R. A. J. Electrochem. Soc. 1977, 124 (10), 1569–1578. https://doi.org/10.1149/1.2133112",
    "b1": "Lindström, H., et al. J. Phys. Chem. B 1997, 101, 7717. https://doi.org/10.1021/jp970490q",
    "b2": "Wang, J., et al. J. Phys. Chem. C 2007, 111, 14925. https://doi.org/10.1021/jp074464w",
}


class _Doc:
    """中英文成对地加句子；文献按出现顺序编号。"""

    def __init__(self, title):
        self.title, self.zh, self.en, self.refs, self.todo = title, [], [], [], []

    def cite(self, *keys):
        for k in keys:
            if k not in self.refs:
                self.refs.append(k)
        return "[" + ",".join(str(self.refs.index(k) + 1) for k in keys) + "]"

    def add(self, zh, en):
        self.zh.append(zh)
        self.en.append(en)

    def text(self):
        out = [f"数据处理方法说明（{self.title}）", f"由 ECSuite {__version__} 按这次导出的实际设置生成。写进论文前请自己核对，并按期刊的格式改写。", "",
               "【中文】", "".join(self.zh), "", "【English】", " ".join(self.en), ""]
        if self.refs:
            out += ["【参考文献】"] + [f"[{i}] {REFS[k]}" for i, k in enumerate(self.refs, 1)] + [""]
        if self.todo:
            out += ["【需要自己补充】"] + [f"- {t}" for t in self.todo] + [""]
        return "\n".join(out)


def write(folder, text: str) -> str:
    """写到 folder/数据处理方法说明.txt（UTF-8 带 BOM，记事本能直接打开）。"""
    p = Path(folder) / FILE_NAME
    p.write_text(text, encoding="utf-8-sig", newline="\r\n")
    return str(p)


def attach(folder, log, make, *args, **kw) -> None:
    """导出时附带说明文件；写不成只记日志，不影响正式结果。"""
    try:
        write(folder, make(*args, **kw))
    except Exception as e:
        log(f"没有写出{FILE_NAME}：{type(e).__name__}: {e}")


def _hz(f):
    for k, u in ((1e6, "MHz"), (1e3, "kHz")):
        if f >= k:
            return f"{f / k:.3g} {u}"
    return f"{f:.3g} Hz"


def _join(items, sep="、"):
    return sep.join(items)


# ------------------------------------------------------------------ 充放电
def cycler(results, opts) -> str:
    d = _Doc("充放电分析")
    src = {"land": ("蓝电", "LAND"), "neware": ("新威", "Neware")}
    names = sorted({src.get(r.cell.source, (r.cell.source,) * 2) for r in results})
    d.add(f"充放电数据由{_join([n[0] for n in names])}电池测试系统采集，用 ECSuite {__version__} 直接读取原始文件并处理。",
          f"Galvanostatic charge–discharge data were collected on {' and '.join(n[1] for n in names)} battery test systems, "
          f"and the raw files were read and processed with ECSuite {__version__}.")
    with_mass = [r for r in results if r.mass]
    if with_mass:
        d.add("比容量按活性物质质量计算（" + _join([f"{r.name}：{r.mass * 1000:.4g} mg" for r in with_mass], "；") + "）。",
              "Specific capacities were calculated from the mass of active material ("
              + "; ".join(f"{r.name}: {r.mass * 1000:.4g} mg" for r in with_mass) + ").")
    if len(with_mass) < len(results):
        d.add("没有填写质量的样品给出的是容量（mAh）。", "Capacities are given in mAh for cells without an entered active mass.")
    for lead, zh, en in (("discharge", "充电容量与同一圈放电容量之比（先放电后充电）", "the ratio of charge to discharge capacity in the same cycle (discharge first)"),
                         ("charge", "放电容量与同一圈充电容量之比（先充电后放电）", "the ratio of discharge to charge capacity in the same cycle (charge first)")):
        who = [r.name for r in results if (r.summary.attrs.get("lead") or "charge") == lead]
        if who:
            tag_zh = "" if len(who) == len(results) else f"（{_join(who)}）"
            tag_en = "" if len(who) == len(results) else f" ({', '.join(who)})"
            d.add(f"库仑效率{tag_zh}为{zh}。", f"The Coulombic efficiency{tag_en} is {en}.")
    refs = sorted({int(r.summary.attrs["retention_ref"]) for r in results if r.summary.attrs.get("retention_ref")})
    if refs:
        d.add(f"容量保持率以第 {_join([str(x) for x in refs])} 圈为基准。",
              f"Capacity retention is relative to cycle {', '.join(map(str, refs))}.")
    if any(r.dqdv for r in results):
        q = opts.dqdv
        smooth = q.smooth_window > 2
        d.add(f"dQ/dV 曲线由电压单调化后的数据在 {q.dv_mV:g} mV 等间距电压网格上插值求导得到"
              + (f"，再用 Savitzky–Golay 滤波平滑（窗口 {q.smooth_window} 点，{q.smooth_order} 阶）。" if smooth else "，没有平滑。"),
              f"dQ/dV curves were obtained by interpolating the capacity onto a uniform {q.dv_mV:g} mV voltage grid and differentiating"
              + (f", followed by Savitzky–Golay smoothing ({q.smooth_window}-point window, polynomial order {q.smooth_order})." if smooth
                 else ", without smoothing."))
    g = [r for r in results if r.gitt is not None and len(r.gitt)]
    if g:
        s = opts.gitt
        c = d.cite("gitt")
        dEt = ((f"脉冲期间 E 对 √t 线性拟合得到（取脉冲时间的 {s.fit_lo:g}–{s.fit_hi:g}）",
                f"obtained from a linear fit of E versus √t over {s.fit_lo:g}–{s.fit_hi:g} of the pulse duration") if s.dEt_method == "sqrt"
               else ("取脉冲第一个点和最后一个点的电压差", "taken as the voltage difference between the first and last points of the pulse"))
        L = {"electrode": ("L = m/(ρS)" if s.density_g_cm3 else "L = mV_M/(MS)",) * 2,
             "particle": ("L = r/3" + (f"（r = {s.radius_um:g} µm）" if s.radius_um else ""), "L = r/3" + (f" (r = {s.radius_um:g} µm)" if s.radius_um else "")),
             "direct": (f"L = {s.length_cm:g} cm" if s.length_cm else "L",) * 2}[s.length_mode]
        done = [r for r in g if r.gitt["log10 D"].notna().any()]
        if done:
            d.add(f"GITT 扩散系数按 Weppner–Huggins 简化式 D = 4/(πτ)·L²·(ΔEs/ΔEt)² 计算{c}，τ 为脉冲时长，ΔEs 为相邻两次静置末的电压差，"
                  f"ΔEt {dEt[0]}，扩散长度 {L[0]}。",
                  f"Diffusion coefficients from GITT were calculated with the simplified Weppner–Huggins equation, D = 4/(πτ)·L²·(ΔEs/ΔEt)² {c}, "
                  f"where τ is the pulse duration, ΔEs the difference between the voltages at the end of successive rests, and ΔEt was {dEt[1]}; "
                  f"the diffusion length was {L[1]}.")
            d.todo.append("GITT：脉冲电流和静置时间；公式要求 τ ≪ L²/D，请核对是否满足。")
    d.todo += ["电极配方、载量、对电极、电解液、电压范围、测试温度。", "电流密度或倍率（以及 1C 对应的比容量）。"]
    return d.text()


# ------------------------------------------------------------------ EIS 拟合
def eis_fit(spectra, results, kk=None, drt_cmp=None) -> str:
    d = _Doc("EIS 拟合")
    used = [(s, r) for s, r in zip(spectra, results) if r is not None and r.status != "失败"]
    if not used:
        d.add("没有拟合成功的谱。", "No spectrum was fitted successfully.")
        return d.text()
    lo = min(float(np.min(s.freq[r.mask])) for s, r in used)
    hi = max(float(np.max(s.freq[r.mask])) for s, r in used)
    cir = Counter(r.circuit.normalized_cdc for _, r in used)
    many = len(cir) > 1
    d.add(f"阻抗谱用 ECSuite {__version__} 做等效电路拟合（复数非线性最小二乘），共 {len(used)} 条，参与拟合的频率范围为 {_hz(lo)}–{_hz(hi)}。"
          "等效电路为 " + _join([f"{c}（{n} 条）" if many else c for c, n in cir.most_common()]) + "。",
          f"The impedance spectra ({len(used)} in total) were fitted with equivalent circuits by complex nonlinear least squares using ECSuite "
          f"{__version__}, in the frequency range {_hz(lo)}–{_hz(hi)}. The equivalent circuit was "
          + ", ".join(f"{c} ({n} spectra)" if many else c for c, n in cir.most_common()) + ".")
    if any("自动识别" in n for _, r in used for n in r.notes):
        d.add("单弧和双弧电路按校正的赤池信息准则（AICc）选择。",
              "Circuits with one or two arcs were compared with the corrected Akaike information criterion (AICc).")
    W = {"modulus": ("残差按模型阻抗的模值加权", "Residuals were weighted by the modulus of the calculated impedance"),
         "proportional": ("实部和虚部残差分别按实测值加权", "Real and imaginary residuals were weighted by the respective measured values"),
         "unit": ("残差不加权", "Unit weighting was used")}
    ws = list(dict.fromkeys(r.weighting for _, r in used))
    d.add("；".join(W.get(w, (w, w))[0] for w in ws) + "。", "; ".join(W.get(w, (w, w))[1] for w in ws) + ".")
    if any(r.exclude_inductive and not r.mask.all() for _, r in used):
        d.add("高频感抗点（Z″ > 0）不参与拟合。", "High-frequency inductive points (Z″ > 0) were excluded.")
    if any(k.startswith("C_eff") for _, r in used for k in r.derived):
        c = d.cite("hsu")
        d.add(f"常相位元件的有效电容按 Hsu–Mansfeld 公式 C_eff = (T·R^(1−P))^(1/P) 换算{c}。",
              f"Effective capacitances of the constant phase elements were calculated with the Hsu–Mansfeld equation, C_eff = (T·R^(1−P))^(1/P) {c}.")
    multi = [r for _, r in used if "Rsei" in r.aliases.values() or "R_HF" in r.aliases.values()]
    if multi:
        d.add("多个弧的电阻按特征频率从高到低命名。", "The resistances of the arcs were assigned in order of decreasing characteristic frequency.")
    d.add("参数的误差为拟合的标准误差。", "Parameter uncertainties are the standard errors of the fit.")
    done = [r for r in kk or [] if hasattr(r, "limit")]
    if done:
        from .eis_check import OK, RC_PER_DECADE
        c, n_bad = d.cite("kk1", "kk2"), sum(r.level != OK for r in done)
        lim = "、".join(sorted({f"{r.limit:g}%" for r in done}))
        d.add(f"数据的自洽性用线性 Kramers–Kronig 检验核对{c}（时间常数固定，每个数量级 {RC_PER_DECADE} 个，残差限值 {lim}），"
              f"{len(done)} 条谱中有 {n_bad} 条存在超过限值的点。",
              f"Data consistency was checked with a linear Kramers–Kronig test {c} ({RC_PER_DECADE} fixed time constants per decade, residual limit "
              f"{lim.replace('、', ', ')}); {n_bad} of {len(done)} spectra contained points exceeding the limit.")
    if drt_cmp is not None:
        d.todo.append("拟合电阻和 DRT 峰面积做过对照；如果写进论文，DRT 的参数见 DRT 导出里的说明。")
    d.todo += ["Rsei、Rct 是按频率高低起的名字，是否真对应 SEI 和电荷转移，要结合体系判断后再写。",
               "测试条件：仪器型号、交流振幅、测试前的静置时间、荷电状态或电位、温度。"]
    return d.text()


# ------------------------------------------------------------------ DRT
def drt(params, version, n_ok, f_range=None, peaks=True) -> str:
    d = _Doc("DRT 分析")
    p, c = params, d.cite("drt1", "drt2")
    data = {"Combined Re-Im Data": ("实部和虚部", "both the real and imaginary parts"), "Re Data": ("实部", "the real part"),
            "Im Data": ("虚部", "the imaginary part")}[p.data_used]
    ind = {0: ("不考虑电感", "without an inductive term"), 1: ("计入串联电感", "with a series inductance"),
           2: ("去掉感抗数据点", "after discarding inductive data points")}[int(p.induct_idx)]
    order = p.derivative.split()[0]
    order_zh = {"1st": "一阶", "2nd": "二阶"}.get(order, order)
    order_en = {"1st": "first", "2nd": "second"}.get(order, order)
    basis = ("分段线性函数离散", "piecewise linear discretization") if p.discretization == "PWL" else (
        f"{p.discretization} 径向基函数离散（{p.rbf_shape} = {p.fwhm:g}）", f"{p.discretization} radial basis functions ({p.rbf_shape} = {p.fwhm:g})")
    rng = f"（{_hz(f_range[0])}–{_hz(f_range[1])}）" if f_range else ""
    rng_en = f" ({_hz(f_range[0])}–{_hz(f_range[1])})" if f_range else ""
    d.add(f"弛豫时间分布（DRT）用 pyDRTtools {version} 计算{c}，由 ECSuite {__version__} 批量处理，共 {n_ok} 条谱{rng}。{basis[0]}，"
          f"拟合所用数据为{data[0]}，{ind[0]}，{order_zh}导数 Tikhonov 正则化，",
          f"The distribution of relaxation times (DRT) was calculated with pyDRTtools {version} {c}, run through ECSuite {__version__} on {n_ok} spectra{rng_en}, "
          f"using {basis[1]}, fitting {data[1]} of the data {ind[1]}, with Tikhonov regularization on the {order_en} derivative and")
    if p.param_select == "custom":
        d.add(f"正则化参数 λ = {float(p.lambda_reg):g}。", f"a regularization parameter λ = {float(p.lambda_reg):g}.")
    else:
        c2 = d.cite("lambda")
        d.add(f"正则化参数用 {p.param_select} 方法对每条谱分别选取{c2}（取值见 parameters.txt）。",
              f"the regularization parameter selected for each spectrum by the {p.param_select} method {c2}.")
    if p.tau_grid == "1/f":
        d.add("基函数的中心取在 τ = 1/f。", "Basis functions were centred at τ = 1/f.")
    if peaks:
        d.add("各峰的电阻由相邻峰之间最低点分界、对 γ(τ) 关于 ln τ 分段积分得到。",
              "Peak resistances were obtained by integrating γ(τ) over ln τ between the minima separating neighbouring peaks.")
    d.todo += ["pyDRTtools 要求引用上面列出的文献，并写明版本。", "测试条件：仪器型号、交流振幅、荷电状态或电位、温度。"]
    return d.text()


# ------------------------------------------------------------------ CV 动力学
def cv_kinetics(r) -> str:
    d = _Doc("CV 动力学分析")
    c, c2 = d.cite("b1", "b2"), d.cite("b2")
    v = ", ".join(f"{x:g}" for x in r.rates)
    d.add(f"不同扫速（{v.replace(', ', '、')} mV/s）的循环伏安曲线用 ECSuite {__version__} 处理。",
          f"Cyclic voltammograms at scan rates of {v} mV s⁻¹ were processed with ECSuite {__version__}.")
    if any(r.b_raw.values()):
        d.add(f"b 值由实测峰电流（不扣基线）按 i_p = a·v^b 做 lg|i_p| 对 lg v 的线性拟合得到{c}。",
              f"The b values were obtained from linear fits of log|i_p| versus log v (i_p = a·v^b) using the measured peak currents without baseline subtraction {c}.")
    if r.quality != "bad":
        d.add(f"电容贡献按 i(V) = k₁v + k₂v^(1/2) 在每个电位处拟合{c2}，取 k₁v 围成的面积与实测曲线面积之比。",
              f"Capacitive contributions were determined by fitting i(V) = k₁v + k₂v^(1/2) at each potential {c2} and taking the ratio of the area enclosed by "
              "k₁v to that of the measured voltammogram.")
    if r.quality == "qualitative":
        d.todo.append("电容贡献只能定性看（峰位随扫速移动明显），写进论文时要说明。")
    elif r.quality == "bad":
        d.todo.append("电容贡献这次不可引用（算出的电容电流超出了实测曲线），所以上面没有写。")
    d.todo.append("电极、电解液、电位窗口、每个扫速取的是第几圈。")
    return d.text()


# ------------------------------------------------------------------ 活化能
def arrhenius(results) -> str:
    from .arrhenius import GAS
    d = _Doc("活化能")
    form = results[0].form
    t = sorted({float(x) for q in results for x in q.t_c})
    d.add(f"表观活化能由 {len(t)} 个温度（{_join([f'{x:g}' for x in t])} °C）下的电阻按 Arrhenius 关系求得：以 ln({form}) 对 1/T 线性拟合，"
          f"斜率为 −Ea/R_g（R_g = {GAS:.4g} J mol⁻¹ K⁻¹），误差为斜率的标准误差。",
          f"Apparent activation energies were obtained from the resistances at {len(t)} temperatures ({', '.join(f'{x:g}' for x in t)} °C) with the Arrhenius "
          f"relation, by linear regression of ln({form}) against 1/T (slope = −Ea/R_g, R_g = {GAS:.4g} J mol⁻¹ K⁻¹); uncertainties are standard errors of the slope.")
    d.todo += ["每个温度的恒温时间、荷电状态。", "和文献比较前，先确认对方用的是 ln(1/R) 还是 ln(T/R)：后者的 Ea 约大 2.5 kJ/mol。"]
    return d.text()
