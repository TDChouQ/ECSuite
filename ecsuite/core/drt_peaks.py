# -*- coding: utf-8 -*-
"""
DRT 曲线的峰分析（无界面依赖，不导入 pyDRTtools）。

峰面积 = γ 对 ln τ 的积分，单位 Ω，就是这个过程的电阻。做法是在相邻两峰之间的最低点切开，分段积分，
各段相加正好等于整条曲线的面积。没有用高斯峰拟合：电池里常见的压扁圆弧（CPE）在 DRT 里不是高斯形，
用高斯拟合时面积偏小 9%～13%（合成谱试算），分段积分在同样的谱上误差在 6% 以内。
有扩散尾时紧挨着它的峰会偏大，扩散本身会变成低频侧的一串峰（见导出表的“说明”）。

测量范围两端的峰没有测完整，标成“不可靠”：τ 大于 1/(2π f_min) 的 1/3（低频扩散尾），
或小于 1/(2π f_max) 的 3 倍。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MIN_PROMINENCE = 0.03          # 比最突出的峰矮这么多倍以下的起伏不算峰
MIN_AREA = 0.04                # 面积不到相邻峰这么多倍的小峰当作正则化的振荡，面积并回相邻的峰
EDGE_FACTOR = 3.0
TRACK_DECADES = 0.45           # 相邻两条谱的峰位差在这么多个数量级以内，才认作同一个峰
MATCH_DECADES = 0.7            # 和等效电路的弧对照时允许的特征时间差
COMPARE_LIMIT = 25.0           # %，电阻相差超过它就提醒

LOW, HIGH = "低频没测完整", "高频没测完整"


@dataclass
class Peak:
    tau: float                 # s
    height: float              # Ω
    area: float                # Ω
    tau_from: float
    tau_to: float
    problem: str = ""          # 空：可靠
    label: str = ""            # 跨谱编号 P1、P2…

    @property
    def freq(self) -> float:
        return 1 / (2 * np.pi * self.tau)

    @property
    def reliable(self) -> bool:
        return not self.problem


def find_drt_peaks(tau, gamma, f_min, f_max) -> list[Peak]:
    """找出一条 DRT 曲线的峰，按 τ 从小到大排列。"""
    from scipy.signal import find_peaks
    tau, gamma = np.asarray(tau, float).ravel(), np.asarray(gamma, float).ravel()
    o = np.argsort(tau)
    tau, g = tau[o], gamma[o]
    if len(tau) < 5 or not np.isfinite(g).all() or g.max() <= 0:
        return []
    x = np.log(tau)
    t_low, t_high = 1 / (2 * np.pi * f_min) / EDGE_FACTOR, 1 / (2 * np.pi * f_max) * EDGE_FACTOR
    idx, prop = find_peaks(np.r_[0.0, g, 0.0], prominence=0)
    idx, prom = idx - 1, prop["prominences"]
    inside = (tau[idx] <= t_low) & (tau[idx] >= t_high)
    # 低频扩散尾常比其他峰高几百倍，拿它作标准会把真正的峰都当成起伏，所以范围内、范围外各用各的标准
    keep = np.zeros(len(idx), bool)
    for sel in (inside, ~inside):
        if sel.any():
            keep |= sel & (prom >= MIN_PROMINENCE * prom[sel].max())

    def split(ii):
        cuts = [0] + [a + int(np.argmin(g[a:b + 1])) for a, b in zip(ii[:-1], ii[1:])] + [len(g) - 1]
        return cuts, [float(np.trapezoid(g[a:b + 1], x[a:b + 1])) for a, b in zip(cuts[:-1], cuts[1:])]

    idx = idx[keep]
    while True:
        cuts, areas = split(idx)
        ok = (tau[idx] <= t_low) & (tau[idx] >= t_high)
        # 主峰两侧常有正则化引起的小峰（合成谱上约为主峰的 2%～3%）。只和测量范围内的相邻峰比，
        # 不和扩散尾比，否则扩散尾旁边的真峰会被去掉
        ratio = [areas[k] / max((areas[m] for m in (k - 1, k + 1) if 0 <= m < len(idx) and ok[m]), default=0) if
                 ok[k] and any(0 <= m < len(idx) and ok[m] for m in (k - 1, k + 1)) else 1.0 for k in range(len(idx))]
        if not ratio or min(ratio) >= MIN_AREA:
            break
        idx = np.delete(idx, int(np.argmin(ratio)))
    return [Peak(float(tau[i]), float(g[i]), a, float(tau[lo]), float(tau[hi]),
                 LOW if tau[i] > t_low else HIGH if tau[i] < t_high else "")
            for i, a, lo, hi in zip(idx, areas, cuts[:-1], cuts[1:])]


def track_peaks(peaks_list, groups=None) -> list[str]:
    """
    给一串谱（按测量顺序）里的峰编号：相邻谱里位置接近的算同一个峰。编号按 τ 从小到大是 P1、P2…。
    直接写进每个 Peak 的 label，返回全部编号。只按位置认，位置移动很大或两峰交叉时可能认错。
    """
    from scipy.optimize import linear_sum_assignment
    tracks = []                                    # 每条：[最近一次的 lg τ, [Peak, …]]
    for peaks in peaks_list:
        if not peaks:
            continue
        x = np.array([np.log10(p.tau) for p in peaks])
        free = set(range(len(peaks)))
        if tracks:
            d = np.abs(x[:, None] - np.array([t[0] for t in tracks])[None, :])
            for i, j in zip(*linear_sum_assignment(np.where(d <= TRACK_DECADES, d, 1e3))):
                if d[i, j] <= TRACK_DECADES:
                    tracks[j][0] = x[i]
                    tracks[j][1].append(peaks[i])
                    free.discard(i)
        tracks += [[x[i], [peaks[i]]] for i in sorted(free)]
    tracks.sort(key=lambda t: np.median([np.log10(p.tau) for p in t[1]]))
    for k, t in enumerate(tracks, 1):
        for p in t[1]:
            p.label = f"P{k}"
    return [f"P{k}" for k in range(1, len(tracks) + 1)]


# ---------------------------------------------------------------- 和等效电路拟合对照
def compare_with_fit(peaks, res, f_min, f_max) -> list[dict]:
    """
    把 DRT 峰面积和拟合出的弧电阻放在一起比较。每个可靠的峰归到特征时间最近的弧，同一条弧的峰面积相加。
    res：eisfit 的 FitResult；f_min、f_max：测量频率范围。返回每条弧一行。
    """
    arcs = []
    for i, arc in enumerate(res.circuit.arcs, 1):
        if arc.resistor is None:
            continue
        name = arc.resistor.param_names[0]
        fc, r = res.derived.get(f"f_c{i}"), res.params.get(name)
        if fc and r and np.isfinite(fc) and np.isfinite(r) and fc > 0:
            arcs.append(dict(param=name, name=res.aliases.get(name, name), R=float(r), f_c=float(fc), got=[]))
    for p in peaks:
        if not p.reliable or not arcs:
            continue
        d = [abs(np.log10(p.freq / a["f_c"])) for a in arcs]
        if min(d) <= MATCH_DECADES:
            arcs[int(np.argmin(d))]["got"].append(p)
    rows = []
    for a in sorted(arcs, key=lambda a: -a["f_c"]):
        area = sum(p.area for p in a["got"])
        diff = (area - a["R"]) / a["R"] * 100 if a["got"] else float("nan")
        if not a["got"]:
            edge = a["f_c"] < EDGE_FACTOR * f_min or a["f_c"] > f_max / EDGE_FACTOR
            note = "特征频率在测量范围边上，DRT 无法核对" if edge else "DRT 在这个位置没有可靠的峰"
        elif abs(diff) > COMPARE_LIMIT:
            note = f"相差超过 {COMPARE_LIMIT:g}%，这条弧的分法不确定"
        else:
            note = "两种方法一致"
        rows.append({"弧": a["name"], "拟合电阻 (Ω)": a["R"], "拟合特征频率 (Hz)": a["f_c"],
                     "DRT 峰": "+".join(p.label or f"{p.freq:.3g} Hz" for p in a["got"]),
                     "DRT 面积 (Ω)": area if a["got"] else float("nan"),
                     "DRT 峰频率 (Hz)": max(a["got"], key=lambda p: p.area).freq if a["got"] else float("nan"),
                     "相差 (%)": diff, "说明": note})
    return rows


def naming_jumps(tables) -> list[tuple[str, str, str, list[int]]]:
    """
    找出名称跳变：同一个 DRT 峰，在多数谱里对应 Rct，在少数谱里却对应 Rsei（或反过来）。
    tables：{谱序号: compare_with_fit 的结果}。返回 [(峰, 多数谱里的名称, 这几条里的名称, 谱序号列表)]。
    """
    seen = {}
    for idx, rows in tables.items():
        for row in rows:
            if row["DRT 峰"] and "+" not in row["DRT 峰"]:
                seen.setdefault(row["DRT 峰"], {}).setdefault(row["弧"], []).append(idx)
    out = []
    for peak, names in seen.items():
        if len(names) > 1:
            main = max(names, key=lambda n: len(names[n]))
            out += [(peak, main, n, v) for n, v in names.items() if n != main]
    return out


# ---------------------------------------------------------------- 导出
def frames(items):
    """items：[dict(index, name, group, voltage, peaks)]。返回 峰表、面积趋势、峰位趋势、说明。"""
    import pandas as pd
    labels = sorted({p.label for it in items for p in it["peaks"] if p.reliable}, key=lambda s: int(s[1:] or 0))
    head = lambda it: {"序号": it["index"], "名称": it["name"], "分组": it["group"], "电位 (V)": it["voltage"]}
    long, area, pos = [], [], []
    for it in items:
        for p in it["peaks"]:
            long.append({**head(it), "峰": p.label, "τ (s)": p.tau, "频率 (Hz)": p.freq, "峰高 γ (Ω)": p.height,
                         "面积 = 电阻 (Ω)": p.area, "积分起点 τ (s)": p.tau_from, "积分终点 τ (s)": p.tau_to,
                         "是否测完整": "是" if p.reliable else f"否：{p.problem}"})
        by = {p.label: p for p in it["peaks"]}
        area.append({**head(it), **{f"{k} (Ω)": by[k].area if k in by and by[k].reliable else None for k in labels}})
        pos.append({**head(it), **{f"{k} (s)": by[k].tau if k in by and by[k].reliable else None for k in labels}})
    notes = [["面积", "γ 对 ln τ 的积分，在相邻两峰之间的最低点切开。单位 Ω，等于这个过程的电阻"],
             ["编号", "相邻谱里位置接近的峰算同一个，按 τ 从小到大编号。自动编号只看位置，用前请对照曲线核对"],
             ["没测完整", "峰在测量频率范围的边上。峰表里保留，趋势表里留空"],
             ["扩散", "扩散斜线在 DRT 里会变成低频侧的一串峰，越往高频越小（常在 1 s 前后），不是电荷转移，不能当成某个电阻"],
             ["误差", "合成谱试算（两个弧，噪声 0.2%）：没有扩散时在 6% 以内；扩散尾和弧差不多大时约 10%～20%，"
                      "紧挨扩散的峰偏大；扩散尾是弧的十几倍时可以偏大一倍，这时以等效电路拟合为准"],
             ["λ", "λ 会影响峰的分合，比较同一批谱时请用同一个 λ"]]
    return {"峰表": pd.DataFrame(long), "面积趋势": pd.DataFrame(area), "峰位趋势": pd.DataFrame(pos),
            "说明": pd.DataFrame(notes, columns=["项目", "内容"])}


def save_trend(path, items):
    """峰面积和峰位随序号变化的图；只画可靠、且至少在两条谱里出现的峰。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from .figio import savefig
    from matplotlib.figure import Figure
    from .eisfit.export import apply_cjk_font
    series = {}
    for n, it in enumerate(items):
        for p in it["peaks"]:
            if p.reliable:
                # 没有这个峰的谱留空（NaN），线在那里断开，不让人以为是连续变化
                v = series.setdefault(p.label, np.column_stack([[x["index"] for x in items], np.full((len(items), 2), np.nan)]))
                v[n, 1:] = p.area, p.tau
    series = {k: v for k, v in series.items() if np.isfinite(v[:, 1]).sum() >= 2}
    if not series:
        return False
    fig = Figure(figsize=(7, 6.4), dpi=150)
    FigureCanvasAgg(fig)
    a1, a2 = fig.subplots(2, 1, sharex=True)
    for k in sorted(series, key=lambda s: int(s[1:])):
        v = series[k]
        a1.plot(v[:, 0], v[:, 1], "-o", ms=4, label=k)
        a2.semilogy(v[:, 0], v[:, 2], "-o", ms=4, label=k)
    if max(np.nanmax(v[:, 1]) for v in series.values()) > 30 * min(np.nanmin(v[:, 1]) for v in series.values()):
        a1.set_yscale("log")
    volts = [(it["index"], it["voltage"]) for it in items if it["voltage"] == it["voltage"]]
    if len(volts) == len(items) and len(items) <= 40:
        step = max(1, len(volts) // 12)
        a2.set_xticks([i for i, _ in volts[::step]])
        a2.set_xticklabels([f"{i}\n{v:.2f} V" for i, v in volts[::step]], fontsize=7)
    a1.set_ylabel("峰面积 (Ω)")
    a2.set_ylabel("峰位 τ (s)")
    a2.set_xlabel("谱序号")
    a1.legend(frameon=False, ncol=4, fontsize=8)
    apply_cjk_font(fig)
    fig.tight_layout()
    savefig(fig, path)
    return True
