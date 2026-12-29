# -*- coding: utf-8 -*-
"""
由不同温度下的电阻求表观活化能（Arrhenius，无界面依赖）。

    form="1/R"：ln(1/R) = ln A − Ea / (R_g T)
    form="T/R"：ln(T/R) = ln A − Ea / (R_g T)

两种写法文献里都有人用。对同一组数据，T/R 的结果比 1/R 大约 R_g·T（室温附近约 2.5 kJ/mol），
所以比较不同文献的数值前要看清用的是哪一种。R 用 Ω 还是 Ω·cm² 只影响 ln A，不影响 Ea。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

GAS = 8.314462618              # J/(mol·K)
FORMS = {"1/R": "ln(1/R) 对 1/T", "T/R": "ln(T/R) 对 1/T"}


@dataclass
class ArrheniusResult:
    name: str
    form: str
    t_c: np.ndarray
    r: np.ndarray
    ea: float                  # kJ/mol
    ea_se: float
    ea_ci95: float             # 95% 置信区间的半宽
    ln_a: float
    r2: float
    warnings: list = field(default_factory=list)

    @property
    def x(self):
        return 1000 / (self.t_c + 273.15)

    @property
    def y(self):
        return np.log((self.t_c + 273.15 if self.form == "T/R" else 1.0) / self.r)

    @property
    def ea_text(self):
        """“58.0 ± 1.2”；误差很小时多留一位小数，不写成 ± 0.0。"""
        d = 1 if self.ea_se >= 0.095 else 2
        return f"{self.ea:.{d}f} ± {self.ea_se:.{d}f}"

    def line(self, x):
        return self.ln_a - self.ea * np.asarray(x) / GAS      # x = 1000/T，Ea 单位 kJ/mol


def fit_arrhenius(t_c, r, name="R", form="1/R") -> ArrheniusResult:
    """t_c：温度 / °C；r：电阻。空值（NaN）自动跳过。至少要 3 个不同温度，否则抛 ValueError。"""
    from scipy.stats import t as student
    if form not in FORMS:
        raise ValueError(f"form 只能是 {'、'.join(FORMS)}。")
    t_c, r = np.asarray(t_c, float).ravel(), np.asarray(r, float).ravel()
    if len(t_c) != len(r):
        raise ValueError("温度和电阻的个数不一致。")
    ok = np.isfinite(t_c) & np.isfinite(r)
    t_c, r = t_c[ok], r[ok]
    if (r <= 0).any():
        raise ValueError(f"{name}：电阻要大于 0。")
    if (t_c <= -273.15).any():
        raise ValueError("温度低于绝对零度，请检查单位（这里用 °C）。")
    if len(np.unique(t_c)) < 3:
        raise ValueError(f"{name}：至少要 3 个不同温度的数据，现在 {len(np.unique(t_c))} 个。")
    o = np.argsort(t_c)
    res = ArrheniusResult(name, form, t_c[o], r[o], 0, 0, 0, 0, 0)
    x, y = res.x, res.y
    n, sxx = len(x), float(((x - x.mean()) ** 2).sum())
    slope = float(((x - x.mean()) * (y - y.mean())).sum() / sxx)
    icpt = float(y.mean() - slope * x.mean())
    sse, sst = float(((y - icpt - slope * x) ** 2).sum()), float(((y - y.mean()) ** 2).sum())
    se = math.sqrt(sse / (n - 2) / sxx)
    res.ea, res.ln_a = -slope * GAS, icpt
    res.ea_se = se * GAS
    res.ea_ci95 = float(student.ppf(0.975, n - 2)) * res.ea_se
    res.r2 = 1 - sse / sst if sst > 0 else float("nan")
    w = res.warnings
    if n < 4:
        w.append("只有 3 个温度点，误差范围很宽，建议至少测 4～5 个温度。")
    if t_c.max() - t_c.min() < 20:
        w.append(f"温度范围只有 {t_c.max() - t_c.min():.3g} °C，结果对测量误差很敏感。")
    if res.ea <= 0:
        w.append("电阻随温度升高而增大，不符合 Arrhenius 规律，请检查数据或弧的归属。")
    elif res.r2 < 0.98:
        w.append(f"线性不好（R² = {res.r2:.3f}），可能换了控制步骤，或某个温度的数据有问题。")
    return res


_TEMP = re.compile(r"(?<![\d.])([-−+]?\d+(?:\.\d+)?)\s*(?:°\s*C|℃|度|deg\s*C?|C)(?![A-Za-z0-9])", re.I)


def temperature_from_name(name: str):
    """
    从文件名里认温度，例如 “25C”“-10℃”“45 °C”；认不出或有多个不同的数时返回 None。
    只写 C 时可能是倍率（0.5C、1C、10C），所以要是 15 以上的整数或负数才算温度。
    """
    vals = set()
    for m in _TEMP.finditer(name.replace("_", " ")):
        s = m.group(1).replace("−", "-")
        # “LFP-25C” 里的横线是分隔符，不是负号：前面紧挨着字母或数字时按正数算
        if s[0] in "-+" and m.start(1) > 0 and name[m.start(1) - 1].isalnum():
            s = s[1:]
        v = float(s)
        bare = m.group(0)[len(m.group(1)):].strip().upper() == "C"
        if not bare or v < 0 or (v >= 15 and "." not in s):
            vals.add(v)
    vals = {v for v in vals if -100 <= v <= 300}
    return vals.pop() if len(vals) == 1 else None


def frames(results):
    import pandas as pd
    summ = pd.DataFrame([{"名称": q.name, "Ea (kJ/mol)": q.ea, "标准误差 (kJ/mol)": q.ea_se,
                          "95% 置信区间 ± (kJ/mol)": q.ea_ci95, "Ea (eV)": q.ea / 96.48533212, "ln A": q.ln_a,
                          "R²": q.r2, "温度点数": len(q.t_c), "写法": FORMS[q.form],
                          "提醒": " ".join(q.warnings)} for q in results])
    pts = pd.concat([pd.DataFrame({"名称": q.name, "温度 (°C)": q.t_c, "电阻 R": q.r, "1000/T (1/K)": q.x,
                                   f"ln({q.form})": q.y, "拟合直线": q.line(q.x)}) for q in results], ignore_index=True)
    notes = pd.DataFrame([["公式", "斜率 = −Ea / R_g，R_g = 8.314 J/(mol·K)"],
                          ["写法", "T/R 的结果比 1/R 大约 R_g·T（室温附近约 2.5 kJ/mol），发表时请写明用的是哪一种"],
                          ["误差", "只反映各点偏离直线的程度，不包括拟合电阻本身的误差"]], columns=["项目", "内容"])
    return {"活化能": summ, "数据点": pts, "说明": notes}


def draw(ax, results, colors=("#2563EB", "#DC2626", "#059669", "#D97706", "#7C3AED")):
    for k, q in enumerate(results):
        c = colors[k % len(colors)]
        ax.plot(q.x, q.y, "o", ms=6, color=c)
        xs = np.linspace(q.x.min(), q.x.max(), 50)
        ax.plot(xs, q.line(xs), "-", lw=1.4, color=c, label=f"{q.name}：{q.ea_text} kJ/mol")
    ax.set_xlabel("1000/T (1/K)")
    ax.set_ylabel(f"ln({results[0].form})" if results else "")
    ax.legend(frameon=False, fontsize=9)


def export(path_xlsx, results):
    """写 Excel（活化能 / 数据点 / 说明）和同名 PNG。返回两个路径。"""
    import pandas as pd
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from . import describe
    from .figio import savefig
    from matplotlib.figure import Figure
    from .eisfit.export import apply_cjk_font
    with pd.ExcelWriter(path_xlsx) as w:
        for name, df in frames(results).items():
            df.to_excel(w, sheet_name=name, index=False)
        pd.DataFrame({"数据处理方法说明": describe.arrhenius(results).splitlines()}).to_excel(w, sheet_name="方法说明", index=False)
    fig = Figure(figsize=(5.4, 4.4), dpi=300)
    FigureCanvasAgg(fig)
    draw(fig.add_subplot(111), results)
    apply_cjk_font(fig)
    fig.tight_layout()
    png = re.sub(r"\.xlsx$", "", str(path_xlsx), flags=re.I) + ".png"
    savefig(fig, png)
    return [str(path_xlsx), png]
