# -*- coding: utf-8 -*-
"""
多扫速 CV 的动力学分析：峰电流扣基线、b 值、电容贡献（Dunn 法）。不依赖界面。

输入是 cv_map 里选好的圈（每个扫速一圈，至少 3 个扫速）：
    r = analyze(loops)                               # 也可以用 ranges={"anodic": (3.3, 3.8)} 指定峰所在的电位范围
    export_kinetics(loops, out_dir, name)            # Excel + PNG + Origin 脚本，打包成 ZIP

方法：
- 峰：每一支（氧化 = 电位升高，还原 = 电位降低）里最突出的峰。电流在电位边界处最大、没有回落的不算峰。
- 基线：在峰所在的那一段同号电流里，从下方托住曲线的直线（下凸包）在峰电位处的值。电流平缓倾斜时等于两侧谷底的连线。
  扣基线的峰电流 = 峰电流 − 基线。原来的 segment_extrema.xlsx（不扣基线）不受影响。
- b 值：i_p = a·v^b，实测峰电流的 lg|i_p| 对 lg v 线性拟合。b ≈ 0.5 是半无限扩散控制，b ≈ 1 是表面（电容）控制。
  依据：Lindström 等 J. Phys. Chem. B 1997, 101, 7717 的式 (3)；Wang 等 J. Phys. Chem. C 2007, 111, 14925 的式 (4)。
  两篇拟合 b 都用实测电流。扣基线会把电容电流也扣掉一部分，b 偏向 0.5，所以扣基线的 b 只作参考；
  扣基线的峰电流用于 Randles–Ševčík 求扩散系数。
- 电容贡献（Dunn 法，Wang 等 2007 的式 (7)、(8)）：每个电位处 i(v) = k1·v + k2·v^½，用 i/v^½ 对 v^½ 线性拟合得到 k1、k2；
  某扫速的电容贡献 = k1·v 曲线围成的面积 / 实测 CV 围成的面积。
  前提是各扫速的峰位基本不动。峰位随扫速移动（极化）时，峰附近的 k1、k2 会失真，结果只能定性看；
  算出的电容电流明显超出实测 CV（物理上不可能）时，标为不可用。
单位：扫速 mV/s，电流 mA（Loop 里是 A），k1 为 mA/(mV/s)，k2 为 mA/(mV/s)^½。
"""
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
from pandas import DataFrame, ExcelWriter

from .cv_map import KINDS, RAINBOW, SelectError, _branches, chosen, loop_number

N_E = 400                # 电容贡献沿电位方向的点数
MIN_RATES = 3            # b 值和电容贡献至少要这么多个扫速
MIN_PROMINENCE = 0.05    # 峰要比两侧高出这一支电流范围的这个比例
SHIFT_WARN = 0.03        # 峰位随扫速移动超过这么多（V）时提醒电容贡献只能定性看
OUTSIDE_BAD = 0.10       # 电容电流超出实测 CV 的面积达到这个比例时，电容贡献不可用
B_RANGE = (0.45, 1.05)   # b 在这个范围以外时提醒：不能直接按扩散 / 电容解释
B_R2_WARN = 0.98         # lg–lg 拟合的 R² 低于它时提醒点子不在一条直线上
SCRIPT_NAME = "CV_Kinetics_Origin.py"
EXTREMA_NAME = "segment_extrema_扣基线.xlsx"
QUALITY = {"ok": "", "qualitative": "（只能定性看）", "bad": "（不可引用）"}
SIGN = {"anodic": 1.0, "cathodic": -1.0}


@dataclass
class Peak:
    rate: float              # mV/s
    seg: int
    e: float                 # 峰电位 V
    raw: float               # 峰电流 mA（带符号，不扣基线）
    base: float              # 峰电位处的基线电流 mA（带符号）
    line_e: tuple            # 基线这一段的两个端点：电位 V
    line_i: tuple            # 和电流 mA

    @property
    def net(self) -> float:
        return self.raw - self.base


@dataclass
class BFit:
    b: float
    se: float                # b 的标准误差
    a: float                 # lg|i_p| = b·lg v + a（i_p 用 mA，v 用 mV/s）
    r2: float
    n: int


@dataclass
class Kinetics:
    rates: np.ndarray
    segs: list
    peaks: dict              # kind -> [Peak 或 None]，和 rates 一一对应
    b_raw: dict              # kind -> BFit 或 None（实测峰电流，文献通用的 b 值）
    b_net: dict              # kind -> BFit 或 None（扣基线，只作参考）
    e: np.ndarray            # 电容贡献的电位网格
    cur: dict                # kind -> 实测电流 mA，每行一个扫速
    k1: dict
    k2: dict
    r2: dict                 # kind -> 每个电位处线性拟合的 R²
    cap: np.ndarray          # 每个扫速的电容贡献，%
    outside: np.ndarray      # 每个扫速的电容电流超出实测 CV 的面积比例（0～1）
    quality: str = "ok"      # 电容贡献是否可信："ok" / "qualitative"（只能定性）/ "bad"（不可用）
    notes: list = field(default_factory=list)

    def cap_current(self, kind, j):
        return self.k1[kind] * self.rates[j]


def _hull_below(x, y):
    """下凸包的顶点下标（x 严格递增）。"""
    idx = []
    for k in range(len(x)):
        while len(idx) >= 2:
            a, b = idx[-2], idx[-1]
            if (y[b] - y[a]) * (x[k] - x[a]) >= (y[k] - y[a]) * (x[b] - x[a]):
                idx.pop()
            else:
                break
        idx.append(k)
    return idx


def find_peak(e, i, kind, window=None) -> Optional[tuple]:
    """在一支里找峰。e 递增（V），i 是电流（任意单位，带符号）。window = (低, 高) 时只在这个范围里找，基线也只用这一段。
    返回 (峰电位, 峰电流, 基线电流, (E1, E2), (I1, I2))；没有峰时返回 None。"""
    from scipy.signal import find_peaks, savgol_filter
    if window is not None:
        lo, hi = sorted(window)
        m = (e >= lo) & (e <= hi)
        e, i = e[m], i[m]
    if len(e) < 7:
        return None
    y = SIGN[kind] * i
    w = max(5, len(y) // 100 * 2 + 1)
    s = savgol_filter(y, w, 2)
    span = np.ptp(s)
    if not span > 1e-6 * np.abs(s).max():              # 平的电流，只剩舍入误差
        return None
    pk, prop = find_peaks(s, prominence=MIN_PROMINENCE * span)
    # 换向点电流突跳，平滑后会在边界旁边冒出假峰，所以离边界不到一个平滑窗口的不算
    ok = [(p, k) for k, p in zip(pk, prop["prominences"]) if y[k] > 0 and w <= k < len(y) - w]
    if not ok:
        return None
    k = max(ok)[1]
    a, b = max(0, k - w), min(len(y), k + w + 1)
    k = a + int(np.argmax(y[a:b]))                      # 平滑只用来找位置，峰电流取原始数据
    # 只用峰两侧同号的那一段：负极半电池氧化支开头的电流还是还原电流，不能拿来当基线
    neg = np.flatnonzero(y <= 0)
    left = neg[neg < k]
    right = neg[neg > k]
    a = max(left[-1] + 1 if len(left) else 0, min(w, k - 1))                    # 边界旁边一个平滑窗口也不用，理由同上
    b = min(right[0] if len(right) else len(y), max(len(y) - w, k + 2))
    ee, yy = e[a:b], s[a:b].copy()
    yy = np.maximum(np.minimum(yy, y[k]), 0.0)
    h = _hull_below(ee, yy)
    j = min(max(int(np.searchsorted(ee[h], e[k], side="left")), 1), len(h) - 1) if len(h) > 1 else 0
    if j == 0:
        return None
    p, q = h[j - 1], h[j]
    base = float(np.interp(e[k], [ee[p], ee[q]], [yy[p], yy[q]]))
    g = SIGN[kind]
    return (float(e[k]), float(i[k]), g * base, (float(ee[p]), float(ee[q])), (g * float(yy[p]), g * float(yy[q])))


def fit_b(rates, ip) -> Optional[BFit]:
    """lg|i_p| 对 lg v 线性拟合；有效点少于 MIN_RATES 个时返回 None。"""
    rates, ip = np.asarray(rates, float), np.abs(np.asarray(ip, float))
    m = np.isfinite(ip) & (ip > 0)
    n = int(m.sum())
    if n < MIN_RATES:
        return None
    x, y = np.log10(rates[m]), np.log10(ip[m])
    b, a = np.polyfit(x, y, 1)
    res = y - (b * x + a)
    ss, sxx = float(res @ res), float(((x - x.mean()) ** 2).sum())
    tot = float(((y - y.mean()) ** 2).sum())
    return BFit(float(b), float(np.sqrt(ss / (n - 2) / sxx)), float(a), 1 - ss / tot if tot > 0 else float("nan"), n)


def _dunn(rates, cur):
    """cur 每行一个扫速。返回每个电位处的 k1、k2、R²（对 i/v^½ – v^½ 的线性拟合）。"""
    x = np.sqrt(rates)
    y = cur / x[:, None]
    xm, ym = x.mean(), y.mean(axis=0)
    k1 = ((x - xm)[:, None] * (y - ym)).sum(axis=0) / ((x - xm) ** 2).sum()
    k2 = ym - k1 * xm
    fit = k1[None, :] * rates[:, None] + k2[None, :] * x[:, None]
    tot = ((cur - cur.mean(axis=0)) ** 2).sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        r2 = np.where(tot > 0, 1 - ((cur - fit) ** 2).sum(axis=0) / tot, np.nan)
    return k1, k2, r2


def _area(e, y):
    return float(np.sum((y[1:] + y[:-1]) / 2 * np.diff(e)))


def analyze(loops, ranges=None) -> Kinetics:
    """ranges：{"anodic": (低, 高), "cathodic": (低, 高)}，可以只给一个；不给就在整支里自动找峰。"""
    items, notes = chosen(loops)
    if len(items) < MIN_RATES:
        raise SelectError(f"b 值和电容贡献至少需要 {MIN_RATES} 个不同的扫速，现在选了 {len(items)} 个。")
    rates = np.array([lp.rate for lp in items], dtype=float)
    segs = [lp.seg for lp in items]
    br = {k: [_branches(lp.e, lp.i * 1000)[k] for lp in items] for k in KINDS}
    peaks, b_net, b_raw, shift = {}, {}, {}, 0.0
    for kind, name in KINDS.items():
        win = (ranges or {}).get(kind)
        got = [find_peak(e, i, kind, win) for e, i in br[kind]]
        peaks[kind] = [None if g is None else Peak(float(r), s, *g) for g, r, s in zip(got, rates, segs)]
        ps = [p for p in peaks[kind] if p]
        b_net[kind] = fit_b(rates, [p.net if p else np.nan for p in peaks[kind]])
        b_raw[kind] = fit_b(rates, [p.raw if p else np.nan for p in peaks[kind]])
        miss = [f"{r:g}" for r, p in zip(rates, peaks[kind]) if p is None]
        if len(miss) == len(rates):
            notes.append(f"{name}支没有找到峰（电流在电位边界处最大，或峰太弱），不给{name}峰的 b 值。")
            continue
        if miss:
            notes.append(f"{name}支在 {'、'.join(miss)} mV/s 没有找到峰，拟合时没有用。")
        pos = np.array([p.e for p in ps])
        shift = max(shift, float(np.ptp(pos)))
        if len(pos) > 1 and np.abs(np.diff(pos)).max() > 0.15:
            notes.append(f"{name}峰的电位在相邻扫速之间跳了 {np.abs(np.diff(pos)).max() * 1000:.0f} mV，"
                         f"可能认成了不同的峰，请填{name}峰的电位范围。")
    both = [b for v in br.values() for b in v]
    lo, hi = max(b[0][0] for b in both), min(b[0][-1] for b in both)
    if hi <= lo:
        raise SelectError("选中的几圈电位范围没有重叠，不能算电容贡献。")
    e = np.linspace(lo, hi, N_E)
    cur, k1, k2, r2 = {}, {}, {}, {}
    for kind in KINDS:
        cur[kind] = np.array([np.interp(e, b[0], b[1]) for b in br[kind]])
        k1[kind], k2[kind], r2[kind] = _dunn(rates, cur[kind])
    total = np.array([_area(e, cur["anodic"][j] - cur["cathodic"][j]) for j in range(len(rates))])
    if not (total > 0).all():
        raise SelectError("有的扫速氧化支电流低于还原支，CV 围成的面积不是正数，不能算电容贡献。")
    cap = _area(e, k1["anodic"] - k1["cathodic"]) * rates / total * 100
    # 只算同方向上比实测更大的部分；换向后实测电流会暂时保持原来的方向，那里电容电流为 0 是正常的
    outside = np.array([_area(e, np.maximum(k1["anodic"] * v - np.maximum(cur["anodic"][j], 0), 0)
                              + np.maximum(np.minimum(cur["cathodic"][j], 0) - k1["cathodic"] * v, 0)
                              + np.maximum((k1["cathodic"] - k1["anodic"]) * v, 0)) for j, v in enumerate(rates)]) / total
    for kind, name in KINDS.items():
        f = b_raw[kind]
        if f and not B_RANGE[0] <= f.b <= B_RANGE[1]:
            notes.append(f"{name}峰 b = {f.b:.2f}，不在 0.5～1 之间，不能直接按扩散或电容控制解释；低于 0.5 常见于高扫速下欧姆降和极化太大。")
        if f and f.r2 < B_R2_WARN:
            notes.append(f"{name}峰的 lg|ip| – lg v 不太成直线（R² = {f.r2:.3f}），b 值只是平均斜率；高扫速下极化大时常见。")
    quality = "ok"
    if outside.max() > OUTSIDE_BAD or (cap < -0.05).any() or (cap > 100.05).any():
        quality = "bad"
        notes.append(f"算出的电容电流超出了实测 CV（最多占面积的 {outside.max() * 100:.0f}%），物理上不可能，"
                     "说明 Dunn 法不适合这组数据，电容贡献不要引用。"
                     + (f"峰位随扫速移动了 {shift * 1000:.0f} mV，这是常见原因。" if shift > SHIFT_WARN else ""))
    elif shift > SHIFT_WARN:
        quality = "qualitative"
        notes.append(f"峰位随扫速移动了 {shift * 1000:.0f} mV。Dunn 法假设峰位不动，电容贡献只能定性看。")
    return Kinetics(rates, segs, peaks, b_raw, b_net, e, cur, k1, k2, r2, cap, outside, quality, notes)


def summary(r: Kinetics) -> str:
    """结果的几行文字（界面和日志用）。"""
    lines = []
    for kind, name in KINDS.items():
        f, g = r.b_raw[kind], r.b_net[kind]
        if f:
            lines.append(f"{name}峰 b = {f.b:.3f} ± {f.se:.3f}（R² = {f.r2:.4f}，{f.n} 个扫速）" + (f"；参考：扣基线后 {g.b:.3f}" if g else ""))
        else:
            lines.append(f"{name}峰：找到峰的扫速少于 {MIN_RATES} 个，没有 b 值")
    lines.append(f"电容贡献{QUALITY[r.quality]}：" + "，".join(f"{v:g} mV/s {c:.1f}%" for v, c in zip(r.rates, r.cap)))
    return "\n".join(lines)


def extrema_table(r: Kinetics) -> DataFrame:
    """和 segment_extrema.xlsx 同样的三列（A），峰电流已扣基线，可以直接给扩散系数页用。没有峰的留空。"""
    get = lambda kind: [np.nan if p is None else p.net / 1000 for p in r.peaks[kind]]
    return DataFrame({"Segment": r.segs, "Max_Pos_I(A)": get("anodic"), "Min_Neg_I(A)": get("cathodic")})


def draw(fig, r: Kinetics, j=None, colors=None) -> None:
    """四联图：曲线和基线、lg i – lg v、第 j 个扫速的电容电流（默认最高扫速）、各扫速的电容贡献。"""
    from matplotlib.colors import ListedColormap
    j = len(r.rates) - 1 if j is None else j
    cmap, span = ListedColormap(RAINBOW), r.rates[-1] - r.rates[0]
    two = {"anodic": "#c0392b", "cathodic": "#2e75b6"}
    fig.clear()
    ax = fig.subplots(2, 2)
    a = ax[0, 0]
    for n, v in enumerate(r.rates):
        c = cmap(0.1 + 0.8 * (v - r.rates[0]) / span)
        for kind in KINDS:
            a.plot(r.e, r.cur[kind][n], lw=1.1, color=c, label=f"{v:g} mV/s" if kind == "anodic" else None)
            p = r.peaks[kind][n]
            if p:
                a.plot(p.line_e, p.line_i, lw=0.9, ls="--", color=c)
                a.plot([p.e, p.e], [p.base, p.raw], lw=0.8, ls=":", color=c)
                a.plot([p.e], [p.raw], "o", ms=3, color=c)
    a.set_xlabel("E (V)"); a.set_ylabel("I (mA)"); a.legend(fontsize=7, frameon=False)
    a = ax[0, 1]
    for kind, name in (("anodic", "Oxidation"), ("cathodic", "Reduction")):
        f = r.b_raw[kind]
        if not f:
            continue
        ps = [p for p in r.peaks[kind] if p]
        x = np.log10([p.rate for p in ps])
        a.plot(x, np.log10(np.abs([p.raw for p in ps])), "o", ms=5, color=two[kind])
        a.plot(x, f.b * x + f.a, lw=1.2, color=two[kind], label=f"{name}  b = {f.b:.2f}")
    a.set_xlabel("lg v (mV/s)"); a.set_ylabel("lg |ip| (mA)")
    if a.lines:
        a.legend(fontsize=8, frameon=False)
    a = ax[1, 0]
    for kind in KINDS:
        a.plot(r.e, r.cur[kind][j], lw=1.2, color=two["cathodic"], label="Total" if kind == "anodic" else None)
    a.fill_between(r.e, r.cap_current("anodic", j), r.cap_current("cathodic", j), color=two["anodic"], alpha=0.45, lw=0,
                   label=f"Capacitive {r.cap[j]:.1f}%" + ("" if r.quality == "ok" else " (not reliable)" if r.quality == "bad" else " (qualitative)"))
    a.set_xlabel("E (V)"); a.set_ylabel("I (mA)"); a.set_title(f"{r.rates[j]:g} mV/s", fontsize=9); a.legend(fontsize=8, frameon=False)
    a = ax[1, 1]
    x = np.arange(len(r.rates))
    a.bar(x, r.cap, 0.62, color=two["anodic"], alpha=0.75, label="Capacitive")
    a.bar(x, 100 - r.cap, 0.62, bottom=r.cap, color=two["cathodic"], alpha=0.55, label="Diffusion")
    for k, c in zip(x, r.cap):
        a.text(k, min(max(c / 2, 4), 96), f"{c:.0f}", ha="center", va="center", fontsize=8)
    a.set_xticks(x, [f"{v:g}" for v in r.rates]); a.set_ylim(0, 125); a.set_yticks(range(0, 101, 20))
    a.set_xlabel("Scan rate (mV/s)"); a.set_ylabel("Contribution (%)"); a.legend(fontsize=8, frameon=False, ncol=2, loc="upper center")
    if colors:
        fig.set_facecolor(colors["bg"])
        for a in fig.axes:
            a.set_facecolor(colors["bg"]); a.tick_params(colors=colors["fg"])
            for t in (a.xaxis.label, a.yaxis.label, a.title, *(a.get_legend().get_texts() if a.get_legend() else ()), *a.texts):
                t.set_color(colors["fg"])
            for sp in a.spines.values():
                sp.set_color(colors["grid"])


def pack_origin(r: Kinetics) -> dict:
    """整理成 Origin 脚本里内嵌的数据（JSON）。"""
    lst = lambda a: [float(f"{v:.6g}") if np.isfinite(v) else None for v in np.asarray(a, dtype=float)]
    out = dict(rates=lst(r.rates), e=lst(r.e), cap=lst(r.cap), quality=r.quality, curves=[], peaks={})
    for j, v in enumerate(r.rates):
        out["curves"].append(dict(rate=float(v), ox=lst(r.cur["anodic"][j]), red=lst(r.cur["cathodic"][j]),
                                  cap_ox=lst(r.cap_current("anodic", j)), cap_red=lst(r.cap_current("cathodic", j))))
    for kind in KINDS:
        f, ps = r.b_raw[kind], [p for p in r.peaks[kind] if p]
        out["peaks"][kind] = None if not f else dict(b=f.b, a=f.a, r2=f.r2, rate=lst([p.rate for p in ps]),
                                                     net=lst([p.net for p in ps]), raw=lst([p.raw for p in ps]))
    return out


README_TEXT = """在 Origin 里生成 CV 动力学图
================================

需要 Origin 2021 或更高版本，不用另外安装任何东西。

1. 打开 Origin，新建一个空项目。
2. 菜单 Window → Script Window（或 Alt+3），输入下面一行后回车，路径换成实际位置：

   run -pyf "D:\\你的文件夹\\origin\\CV_Kinetics_Origin.py"

3. 等几秒，工作簿和图就建好了，另存为 .opju 即可。

生成的图：
  CV_b_value              lg|ip| 对 lg v，斜率是 b 值（实测峰电流，和文献算法一致）
  CV_ip_sqrt_v            扣基线的峰电流对 v^1/2
  CV_capacitive           最高扫速的 CV，阴影是电容电流 k1·v
  CV_contribution         各扫速的电容 / 扩散贡献
工作簿 CV_kinetics_map 里有每个扫速的总电流和电容电流，换别的扫速时用。

电容贡献用 Dunn 法算，前提是峰位基本不随扫速移动；峰位移动明显时只能定性看。
"""


def export_kinetics(loops, out_dir, name, ranges=None, log=print) -> dict:
    """导出 out_dir/<name>_CV动力学.zip。返回 dict(zip_path, result, notes)。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from . import describe
    from .figio import savefig
    from .origin_export import write_origin_package

    r = analyze(loops, ranges)
    for n in r.notes:
        log(n)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{name}_CV动力学.zip"
    by_seg = {lp.seg: lp for lp in loops}
    with tempfile.TemporaryDirectory(prefix="cv_kin_") as tmp:
        tmp = Path(tmp)
        with ExcelWriter(tmp / "CV_kinetics.xlsx") as xw:
            rows = []
            for kind, title in KINDS.items():
                for v, s, p in zip(r.rates, r.segs, r.peaks[kind]):
                    row = {"峰": title, "扫速 (mV/s)": v, "Segment": s, "文件": by_seg[s].file, "该扫速第几圈": loop_number(loops, by_seg[s])}
                    row.update({} if p is None else {"峰电位 (V)": p.e, "峰电流 (mA)": p.raw, "基线 (mA)": p.base, "扣基线峰电流 (mA)": p.net,
                                                     "基线起点 (V)": p.line_e[0], "基线终点 (V)": p.line_e[1]})
                    rows.append(row)
            DataFrame(rows).to_excel(xw, sheet_name="峰电流", index=False)
            rows = [{"峰": KINDS[k], "峰电流": t, "b": f.b, "b 的标准误差": f.se, "截距 lg a": f.a, "R²": f.r2, "扫速个数": f.n}
                    for k in KINDS for t, f in (("实测（文献通用）", r.b_raw[k]), ("扣基线（参考）", r.b_net[k])) if f]
            DataFrame(rows or [{"峰": "没有找到足够的峰"}]).to_excel(xw, sheet_name="b 值", index=False)
            DataFrame({"扫速 (mV/s)": r.rates, "电容贡献 (%)": r.cap, "扩散贡献 (%)": 100 - r.cap, "电容电流超出实测的面积 (%)": r.outside * 100,
                       "可信程度": {"ok": "可用", "qualitative": "只能定性看", "bad": "不可引用"}[r.quality]}
                      ).to_excel(xw, sheet_name="电容贡献", index=False)
            for kind, title in KINDS.items():
                d = {"E (V)": r.e, "k1 (mA/(mV/s))": r.k1[kind], "k2 (mA/(mV/s)^0.5)": r.k2[kind], "R²": r.r2[kind]}
                for j, v in enumerate(r.rates):
                    d[f"总电流 {v:g} mV/s (mA)"] = r.cur[kind][j]
                    d[f"电容电流 {v:g} mV/s (mA)"] = r.cap_current(kind, j)
                DataFrame(d).to_excel(xw, sheet_name=f"{title} k1 k2", index=False)
            notes = ["峰电流：每一支里最突出的峰；基线是从下方托住曲线的直线在峰电位处的值。",
                     "b 值：实测峰电流 lg|ip| 对 lg v 线性拟合的斜率（Lindström 1997, 10.1021/jp970490q；Wang 2007, 10.1021/jp074464w）。扣基线的 b 只作参考。",
                     "电容贡献：Dunn 法 i = k1·v + k2·v^0.5，k1·v 围成的面积除以实测 CV 的面积；前提是峰位基本不随扫速移动。"]
            for kind, title in KINDS.items():
                w = (ranges or {}).get(kind)
                notes.append(f"{title}峰电位范围：" + (f"{min(w):g} ~ {max(w):g} V" if w else "自动"))
            DataFrame({"说明": notes + [f"注意：{n}" for n in r.notes]}).to_excel(xw, sheet_name="说明", index=False)
        extrema_table(r).to_excel(tmp / EXTREMA_NAME, index=False)
        fig = Figure(figsize=(10, 7.4), layout="constrained")
        FigureCanvasAgg(fig)
        draw(fig, r)
        savefig(fig, tmp / "CV_kinetics.png", dpi=200)
        describe.attach(tmp, log, describe.cv_kinetics, r)
        write_origin_package(str(tmp), pack_origin(r), template="cv_kinetics_origin_script.py",
                             script_name=SCRIPT_NAME, readme_text=README_TEXT)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(tmp.rglob("*")):
                if f.is_file():
                    zf.write(f, arcname=str(f.relative_to(tmp)))
    log(summary(r))
    log(f"完成：{zip_path}")
    return dict(zip_path=str(zip_path), result=r, notes=r.notes)


def save_extrema(r: Kinetics, out_dir, name) -> str:
    """把扣过基线的极值表写成 out_dir/<name>_segment_extrema_扣基线.xlsx，给扩散系数页用。返回路径。"""
    out = Path(out_dir) / f"{name}_{EXTREMA_NAME}"
    out.parent.mkdir(parents=True, exist_ok=True)
    extrema_table(r).to_excel(out, index=False)
    return str(out)
