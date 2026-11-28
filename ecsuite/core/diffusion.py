# -*- coding: utf-8 -*-
"""
扩散系数计算（Randles–Ševčík，25 ℃）：i_p = 2.69e5 · n^(3/2) · A · C · √(D·v)
对 i_p 与 √v 做线性拟合，由斜率反推 D。计算逻辑与原 ECTools 一致，不依赖界面。
"""
import re
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from pandas import read_excel

CONST = 2.69e5
REQUIRED_COLS = ("Segment", "Max_Pos_I(A)", "Min_Neg_I(A)")


class InputError(ValueError):
    """用户输入有问题（界面上直接提示这句话）。"""


@dataclass
class Fit:
    ok: bool = False
    slope: Optional[float] = None
    intercept: Optional[float] = None
    D: Optional[float] = None


@dataclass
class DiffusionResult:
    sqrt_v: np.ndarray
    pos_ips: np.ndarray
    neg_ips: np.ndarray
    pos: Fit = field(default_factory=Fit)
    neg: Fit = field(default_factory=Fit)

    def text(self) -> str:
        lines = []
        if self.pos.ok:
            lines.append(f"阳极峰拟合：Ip_pos = {self.pos.slope:.4e} · sqrt(v) + {self.pos.intercept:.4e}  (A)")
            lines.append(f"阳极对应扩散系数：D_pos = {self.pos.D:.4e} cm²/s")
        else:
            lines.append("阳极峰：有效数据点不足，未进行拟合。")
        lines.append("")
        if self.neg.ok:
            lines.append(f"阴极峰拟合：Ip_neg = {self.neg.slope:.4e} · sqrt(v) + {self.neg.intercept:.4e}  (A)")
            lines.append(f"阴极对应扩散系数：D_neg = {self.neg.D:.4e} cm²/s")
        else:
            lines.append("阴极峰：有效数据点不足，未进行拟合。")
        return "\n".join(lines) + "\n"


def parse_number_list(text, cast=float):
    return [cast(x) for x in re.split(r"\s+", text.strip()) if x.strip()]


def calc_diffusion(extrema_path, v_text, seg_text, n_text, A_text, C_text) -> DiffusionResult:
    """读取 segment_extrema.xlsx 并拟合。输入不合法时抛 InputError（消息与原版提示一致）。"""
    try:
        df = read_excel(extrema_path)
    except Exception as e:
        raise InputError(f"读取 {getattr(extrema_path, 'name', extrema_path)} 失败：{e}")

    for col in REQUIRED_COLS:
        if col not in df.columns:
            raise InputError(f"segment_extrema.xlsx 中缺少 '{col}' 列。")

    if not v_text.strip() or not seg_text.strip():
        raise InputError("请填写扫速列表和对应的 Segment 列表。")
    try:
        v_list = parse_number_list(v_text, float)
        seg_list = parse_number_list(seg_text, int)
    except ValueError:
        raise InputError("扫速或 Segment 列表中存在无法解析的数字。")
    if len(v_list) != len(seg_list):
        raise InputError("扫速列表与 Segment 列表长度不一致。")
    if len(v_list) < 2:
        raise InputError("线性拟合至少需要两个数据点。")

    pos_ips, neg_ips = [], []
    v_arr = np.array(v_list, dtype=float)
    for seg in seg_list:
        rows = df[df["Segment"] == seg]
        if rows.empty:
            raise InputError(f"在 segment_extrema.xlsx 中找不到 Segment = {seg} 的行。")
        row = rows.iloc[0]
        pos_ips.append(row["Max_Pos_I(A)"])
        neg_ips.append(row["Min_Neg_I(A)"])      # 阴极峰取最小负值

    pos_ips = np.array(pos_ips, dtype=float)
    neg_ips = np.array(neg_ips, dtype=float)
    sqrt_v = np.sqrt(v_arr)

    try:
        n, A, C = float(n_text.strip()), float(A_text.strip()), float(C_text.strip())
    except ValueError:
        raise InputError("请正确填写 n、A、C（必须为数字）。")
    if n <= 0 or A <= 0 or C <= 0:
        raise InputError("n、A、C 必须为正数。")

    def fit_and_calc(ip_array):
        mask = ~np.isnan(ip_array)
        if mask.sum() < 2:
            return Fit()
        slope, intercept = np.polyfit(sqrt_v[mask], ip_array[mask], 1)
        denom = CONST * (n ** 1.5) * A * C
        if denom == 0:
            raise ZeroDivisionError("公式分母为 0")
        # i_p = const·n^1.5·A·C·sqrt(D)·sqrt(v)  =>  D = (|slope| / denom)^2
        return Fit(True, float(slope), float(intercept), float((abs(slope) / denom) ** 2))

    res = DiffusionResult(sqrt_v, pos_ips, neg_ips, fit_and_calc(pos_ips), fit_and_calc(neg_ips))
    if not res.pos.ok and not res.neg.ok:
        raise InputError("阳极和阴极的数据中均存在 NaN 或点数不足，无法进行拟合。")
    return res


def draw_fit(fig, res: DiffusionResult, colors=None):
    """把拟合图画到给定的 Figure 上。colors 为 None 时用 matplotlib 默认配色（与原版保存的图一致）。"""
    fig.clear()
    ax = fig.add_subplot(111)
    c = colors or {}
    if c:
        fig.set_facecolor(c["bg"])
        ax.set_facecolor(c["bg"])
        for sp in ax.spines.values():
            sp.set_color(c["grid"])
        ax.tick_params(colors=c["fg"])
        ax.xaxis.label.set_color(c["fg"])
        ax.yaxis.label.set_color(c["fg"])
        ax.title.set_color(c["fg"])

    def one(ips, fit, label, marker, ls, key):
        if not fit.ok:
            return
        mask = ~np.isnan(ips)
        x, y = res.sqrt_v[mask], ips[mask]
        kw = {"color": c[key]} if c else {}
        ax.scatter(x, y, label=f"{label} peak data ({'Max_Pos' if key == 'pos' else 'Min_Neg'})",
                   marker=marker, **kw)
        x_line = np.linspace(x.min(), x.max(), 100)
        ax.plot(x_line, fit.slope * x_line + fit.intercept, label=f"{label} fit", linestyle=ls, **kw)

    one(res.pos_ips, res.pos, "Anodic", "o", "-", "pos")
    one(res.neg_ips, res.neg, "Cathodic", "s", "--", "neg")

    ax.set_xlabel(r"sqrt(v)  /  (V s$^{-1}$)$^{1/2}$")
    ax.set_ylabel(r"$i_p$  /  A")
    ax.set_title("Ip vs sqrt(v) fit")
    if c:
        ax.grid(True, color=c["grid"], linewidth=0.6)
        leg = ax.legend(facecolor=c["bg"], edgecolor=c["grid"])
        for t in leg.get_texts():
            t.set_color(c["fg"])
    else:
        ax.grid(True)
        ax.legend()
    return ax


def save_fit_figure(res: DiffusionResult, path):
    """保存拟合图（浅色、默认配色、dpi=300，与原版一致）。"""
    import matplotlib
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    with matplotlib.rc_context({"axes.unicode_minus": False}):
        fig = Figure(figsize=(6, 4), dpi=100, tight_layout=True)
        FigureCanvasAgg(fig)
        draw_fit(fig, res)
        fig.savefig(path, dpi=300, bbox_inches="tight")
