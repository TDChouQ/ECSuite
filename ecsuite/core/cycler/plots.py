# -*- coding: utf-8 -*-
"""
充放电分析的图：界面画布和导出 PNG 共用同一套画法。
每个函数都是 draw_xxx(fig, ..., style=None)：先清空 fig 再画；style 为 None 时用白底出版样式。
中文字体由调用方在画完后用 apply_cjk_font 指定。
"""
from __future__ import annotations

import matplotlib
import numpy as np
from matplotlib import cm
from matplotlib.colors import Normalize

from .analysis import capacity_for_plot

KIND_LABELS = {"charge": "充电", "discharge": "放电"}
PALETTE = ["#2F6FED", "#E64B35", "#00A087", "#B7791F", "#7E6148", "#8491B4", "#DC0000", "#4DBBD5"]
COLOR_NAMES = dict(zip(PALETTE, ("蓝", "橙红", "绿", "土黄", "棕", "灰蓝", "大红", "浅蓝")))
PRINT_STYLE = {"card": "#FFFFFF", "text": "#1F2328", "border": "#D0D7DE", "border_strong": "#8C959F"}


def next_color(used) -> str:
    """给新加的文件挑颜色：调色板里用得最少的，一样少就取靠前的。"""
    used = [str(c).upper() for c in used if c]
    return min(PALETTE, key=lambda c: (used.count(c), PALETTE.index(c)))


def file_colors(results) -> list[str]:
    """每个文件的颜色：设了就用设的，没设的按顺序补，同一批里尽量不重复。"""
    out, used = [], [r.settings.color for r in results if r.settings.color]
    for r in results:
        c = r.settings.color or next_color(used)
        if not r.settings.color:
            used.append(c)
        out.append(c)
    return out


def _shades(color, cycles):
    """多个文件、每个文件又有好几圈：用文件自己的颜色，圈数越靠后越浅。"""
    from matplotlib.colors import to_rgb
    rgb, n = np.array(to_rgb(color)), max(len(cycles) - 1, 1)
    return {c: tuple(rgb + (1 - rgb) * 0.6 * k / n) for k, c in enumerate(cycles)}


def _style(ax, st):
    ax.set_facecolor(st["card"])
    ax.tick_params(colors=st["text"], which="both", labelsize=8.5, direction="in", top=True, right=True)
    ax.xaxis.label.set_color(st["text"])
    ax.yaxis.label.set_color(st["text"])
    ax.title.set_color(st["text"])
    for sp in ax.spines.values():
        sp.set_color(st["border_strong"])


def _legend(ax, st, **kw):
    h, _ = ax.get_legend_handles_labels()
    if not h:
        return None
    kw.setdefault("fontsize", 8)
    kw.setdefault("frameon", True)
    leg = ax.legend(**kw)
    fr = leg.get_frame()
    fr.set_facecolor(st["card"]); fr.set_edgecolor(st["border"]); fr.set_alpha(0.9)
    for t in leg.get_texts():
        t.set_color(st["text"])
    return leg


def _top_legend(fig, handles, labels, st, ncol):
    """图例放在图上方（不挡数据点）；返回给 tight_layout 用的 rect。"""
    if not handles:
        return None
    ncol = max(1, min(ncol, len(labels)))
    rows = -(-len(labels) // ncol)
    leg = fig.legend(handles, labels, loc="upper center", ncol=ncol, fontsize=7.5, frameon=False,
                     handletextpad=0.3, columnspacing=1.2)
    for t in leg.get_texts():
        t.set_color(st["text"])
    return (0, 0, 1, max(0.6, 0.985 - 0.042 * rows))


def _finish(fig, rect=None):
    """先给所有文字指定中文字体，再排版（排版时就要用到字体）。"""
    from ..eisfit.export import apply_cjk_font
    apply_cjk_font(fig)
    with matplotlib.rc_context({"axes.unicode_minus": False}):
        try:
            fig.tight_layout(rect=rect) if rect else fig.tight_layout()
        except Exception:                      # 窗口太小时 tight_layout 可能失败，不影响画图
            pass


def _prep(fig, style):
    st = style or PRINT_STYLE
    fig.clear()
    fig.set_facecolor(st["card"])
    return st


def _message(fig, st, text):
    ax = fig.add_subplot(111)
    _style(ax, st)
    ax.set_xticks([]); ax.set_yticks([])
    ax.text(0.5, 0.5, text, ha="center", va="center", color=st["text"], transform=ax.transAxes, fontsize=10)
    _finish(fig)


def auto_vrange(pairs, frac=0.03, margin=0.05):
    """dQ/dV 有明显信号的电压范围：|dQ/dV| 超过全局最大值 frac 的区间，两边各留一点。
    pairs 是 [(电压数组, dQ/dV 数组), ...]；找不到时返回 None。"""
    vs, ds = [], []
    for v, d in pairs:
        v = np.asarray(v, float); d = np.abs(np.asarray(d, float))
        ok = np.isfinite(v) & np.isfinite(d)
        vs.append(v[ok]); ds.append(d[ok])
    if not vs or not sum(len(v) for v in vs):
        return None
    v = np.concatenate(vs); d = np.concatenate(ds)
    top = np.percentile(d, 99.5) if len(d) > 20 else d.max()
    sel = v[d >= frac * top]
    if not len(sel):
        return None
    lo, hi = float(sel.min()), float(sel.max())
    span = max(hi - lo, 0.05)
    lo, hi = max(lo - margin * span, float(v.min())), min(hi + margin * span, float(v.max()))
    return (lo, hi) if hi > lo else None


def _cycle_colors(cycles):
    norm = Normalize(min(cycles), max(cycles))
    return {c: cm.viridis(norm(c) * 0.92) for c in cycles}


def _cap_label(results):
    units = {r.cap_unit for r in results}
    return "比容量 (mAh g$^{-1}$)" if units == {"mAh/g"} else ("容量 (mAh)" if units == {"mAh"} else "容量（各文件单位不同）")


# ------------------------------------------------------------------ 循环性能
def draw_cycling(fig, results, style=None, show_charge=True, show_discharge=True, show_ce=True):
    st = _prep(fig, style)
    results = [r for r in results if len(r.summary)]
    if not results:
        return _message(fig, st, "没有数据")
    ax = fig.add_subplot(111)
    _style(ax, st)
    ax2 = ax.twinx() if show_ce else None
    if ax2 is not None:
        _style(ax2, st)
    for r, col in zip(results, file_colors(results)):
        df = r.summary
        x = df["cycle"].to_numpy()
        spec = bool(r.mass)
        pre = f"{r.name} " if len(results) > 1 else ""
        if show_discharge:      # 最后一圈没跑完的那半圈不画（见 analysis.capacity_for_plot）
            ax.plot(x, capacity_for_plot(df, "dchg", spec), "o", ms=3.5, color=col, label=f"{pre}放电")
        if show_charge:
            ax.plot(x, capacity_for_plot(df, "chg", spec), "o", ms=3.5, mfc="none", mew=0.9, color=col,
                    label=f"{pre}充电")
        if ax2 is not None:
            ax2.plot(x, df["ce"], "^", ms=3, color=col, alpha=0.55, label=f"{pre}库仑效率")
    ax.set_xlabel("循环圈数")
    ax.set_ylabel(_cap_label(results))
    ax.set_ylim(bottom=0)
    if ax2 is not None:
        ax2.set_ylabel("库仑效率 (%)")
        ce = np.concatenate([r.summary["ce"].to_numpy(float) for r in results])
        ce = ce[np.isfinite(ce)]
        if len(ce):
            lo = max(0.0, min(np.percentile(ce, 2) - 5, 90.0))
            ax2.set_ylim(lo, min(max(105.0, np.percentile(ce, 99.5) + 2), 130))
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels() if ax2 is not None else ([], [])
    per = len(h1) // len(results) if results else 0
    hs, ls = [], []
    for i in range(len(results)):                     # 按文件排：放电、充电、库仑效率
        hs += h1[i * per:(i + 1) * per] + h2[i:i + 1]
        ls += l1[i * per:(i + 1) * per] + l2[i:i + 1]
    _finish(fig, _top_legend(fig, hs, ls, st, ncol=max(per + (1 if h2 else 0), 1) if len(results) > 1 else 4))


# ------------------------------------------------------------------ 倍率
def draw_rate(fig, results, style=None):
    st = _prep(fig, style)
    results = [r for r in results if len(r.summary)]
    if not results:
        return _message(fig, st, "没有数据")
    ax = fig.add_subplot(111)
    _style(ax, st)
    for r, col in zip(results, file_colors(results)):
        df = r.summary
        ax.plot(df["cycle"], df["rev"], "o", ms=4, color=col, label=r.name)
    ax.set_xlabel("循环圈数")
    ax.set_ylabel(_cap_label(results).replace("比容量", "可逆比容量").replace("容量 (mAh)", "可逆容量 (mAh)"))
    ax.set_ylim(bottom=0)
    ref = next((r for r in results if r.rate.is_rate_test), None)
    if ref is not None:
        top = np.nanmax(np.concatenate([r.summary["rev"].to_numpy(float) for r in results]))
        ax.set_ylim(0, top * 1.18)
        for _, s in ref.rate.segments.iterrows():
            ax.text((s["起始圈"] + s["结束圈"]) / 2, top * 1.07, s["倍率"], ha="center", va="center",
                    fontsize=8.5, color=st["text"])
            ax.axvline(s["结束圈"] + 0.5, color=st["border_strong"], lw=0.6, ls=":")
    h, lab = ax.get_legend_handles_labels()
    _finish(fig, _top_legend(fig, h, lab, st, ncol=3) if len(results) > 1 else None)


# ------------------------------------------------------------------ 曲线 / dQ/dV
def _overlay(fig, results, getter, xlab, ylab, style, xlim=None):
    st = _prep(fig, style)
    items = [(r, c) for r in results for c in getter(r)]
    if not items:
        return _message(fig, st, "所选圈没有数据")
    ax = fig.add_subplot(111)
    _style(ax, st)
    multi = len(results) > 1
    seen = set()
    for i, (r, fcol) in enumerate(zip(results, file_colors(results))):
        curves = getter(r)
        cycles = sorted({c.cycle for c in curves})
        cols = _shades(fcol, cycles) if multi or len(cycles) == 1 else _cycle_colors(cycles)
        ls = ["-", "--", ":", "-."][i % 4] if multi else "-"
        for c in curves:
            lab = (f"{r.name} " if multi else "") + f"第 {c.cycle} 圈"
            ax.plot(c.x if hasattr(c, "x") else c.v, c.y if hasattr(c, "y") else c.d, ls, lw=1.2, color=cols[c.cycle],
                    label=None if lab in seen else lab)
            seen.add(lab)
    ax.set_xlabel(xlab)
    ax.set_ylabel(ylab)
    if xlim:
        ax.set_xlim(*xlim)
    _legend(ax, st, loc="best", ncol=1 if len(seen) <= 8 else 2)
    _finish(fig)
    return ax


def draw_curves(fig, results, style=None):
    unit = _cap_label(results)
    _overlay(fig, results, lambda r: r.curves, unit, "电压 (V)", style)


def draw_dqdv(fig, results, style=None, vlim=None):
    unit = "mAh g$^{-1}$ V$^{-1}$" if all(r.mass for r in results) else "mAh V$^{-1}$"
    if vlim is None:
        vlim = auto_vrange([(c.v, c.d) for r in results for c in r.dqdv])
    ax = _overlay(fig, results, lambda r: r.dqdv, "电压 (V)", f"dQ/dV ({unit})", style, xlim=vlim)
    if ax is not None:
        ax.axhline(0, color=(style or PRINT_STYLE)["border_strong"], lw=0.6)


# ------------------------------------------------------------------ 峰位
def draw_peaks(fig, r, style=None):
    st = _prep(fig, style)
    tr = r.peaks
    if not tr.windows or not len(tr.cycles):
        return _message(fig, st, "没有找到 dQ/dV 峰（可在峰窗口表里手动添加）")
    ax1 = fig.add_subplot(121)
    ax2 = fig.add_subplot(122)
    for ax in (ax1, ax2):
        _style(ax, st)
    mk = {"charge": "o", "discharge": "s"}
    for j, w in enumerate(tr.windows):
        col = PALETTE[j % len(PALETTE)]
        ax1.plot(tr.cycles, tr.pos[:, j], mk[w.kind], ms=3, color=col, label=w.name,
                 mfc=col if w.kind == "discharge" else "none")
        ax2.plot(tr.cycles, tr.height[:, j], mk[w.kind], ms=3, color=col, label=w.name,
                 mfc=col if w.kind == "discharge" else "none")
    ax1.set_xlabel("循环圈数"); ax1.set_ylabel("峰位 (V)")
    unit = "mAh g$^{-1}$ V$^{-1}$" if r.mass else "mAh V$^{-1}$"
    ax2.set_xlabel("循环圈数"); ax2.set_ylabel(f"峰高 |dQ/dV| ({unit})")
    h, lab = ax1.get_legend_handles_labels()
    _finish(fig, _top_legend(fig, h, lab, st, ncol=7))


def draw_heatmap(fig, r, style=None, vlim=None, cmap="viridis"):
    st = _prep(fig, style)
    maps = [(k, r.heatmaps.get(k)) for k in ("charge", "discharge")]
    maps = [(k, h) for k, h in maps if h is not None]
    if not maps:
        return _message(fig, st, "没有可画热图的圈")
    unit = "mAh g$^{-1}$ V$^{-1}$" if r.mass else "mAh V$^{-1}$"
    from matplotlib.ticker import MaxNLocator
    for i, (k, h) in enumerate(maps):
        ax = fig.add_subplot(1, len(maps), i + 1)
        _style(ax, st)
        z = np.ma.masked_invalid(h.z)
        cmap_obj = matplotlib.colormaps[cmap].with_extremes(bad=st["border"])     # 没有数据的格子
        y = np.asarray(h.cycles, float)
        even = len(y) < 3 or bool(np.allclose(np.diff(y), y[1] - y[0]))
        if even:
            im = ax.pcolormesh(h.v, y, z, shading="nearest", cmap=cmap_obj, vmin=h.vmin, vmax=h.vmax, rasterized=True)
            ax.set_ylabel("循环圈数")
            ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        else:
            # 圈号间隔不均匀（如 1,2,5,50）：按圈号画的话，相邻的圈会被拉宽去填空档，看起来像中间每圈都有数据。
            # 改成一圈一行、等高排列，刻度上写真实圈号。
            rows = np.arange(len(y), dtype=float)
            im = ax.pcolormesh(h.v, rows, z, shading="nearest", cmap=cmap_obj, vmin=h.vmin, vmax=h.vmax,
                               rasterized=True)
            pick = np.unique(np.round(np.linspace(0, len(y) - 1, min(len(y), 10))).astype(int))
            ax.set_yticks(rows[pick])
            ax.set_yticklabels([str(int(y[j])) for j in pick])
            ax.set_ylabel("循环圈数（不连续，一圈一行）")
        ax.set_xlabel("电压 (V)")
        ax.set_title(f"{KIND_LABELS[k]} |dQ/dV|", fontsize=10)
        lim = vlim or auto_vrange([(h.v, row) for row in h.z])
        if lim:
            ax.set_xlim(*lim)
        cb = fig.colorbar(im, ax=ax, pad=0.02)
        cb.set_label(unit, color=st["text"])
        cb.ax.tick_params(colors=st["text"], labelsize=8)
        cb.outline.set_edgecolor(st["border_strong"])
    _finish(fig)


# ------------------------------------------------------------------ GITT
def draw_gitt(fig, results, style=None, x_axis="voltage"):
    st = _prep(fig, style)
    results = [r for r in results if r.gitt is not None and len(r.gitt)]
    if not results:
        return _message(fig, st, "没有 GITT 数据（需要“脉冲 + 不短于脉冲的静置”的工步）")
    from .gitt import voltage_time
    ax0 = fig.add_subplot(131)
    ax1 = fig.add_subplot(132)
    ax2 = fig.add_subplot(133)
    for ax in (ax0, ax1, ax2):
        _style(ax, st)
    r0 = results[0]
    t, v = voltage_time(r0.cell)
    colors = file_colors(results)
    ax0.plot(t, v, lw=0.7, color=colors[0])
    ax0.set_xlabel("时间 (h)"); ax0.set_ylabel("电压 (V)")
    ax0.set_title(r0.name if len(results) == 1 else f"{r0.name}（第一个文件）", fontsize=9)
    xcol = "Es (V)" if x_axis == "voltage" else "比容量 (mAh/g)"
    for r, col in zip(results, colors):
        df = r.gitt
        pre = f"{r.name} " if len(results) > 1 else ""
        for kind, mk in (("放电", "s"), ("充电", "o")):
            d = df[df["方向"] == kind]
            if not len(d):
                continue
            mfc = col if kind == "放电" else "none"
            ax1.plot(d[xcol], d["log10 D"], mk + "-", ms=4, lw=0.8, color=col, mfc=mfc, label=f"{pre}{kind}")
            ax2.plot(d[xcol], d["欧姆内阻 (Ω)"], mk, ms=4, color=col, mfc=mfc, label=f"{pre}{kind}")
    xl = "Es (V)" if x_axis == "voltage" else "比容量 (mAh g$^{-1}$)"
    ax1.set_xlabel(xl); ax1.set_ylabel("log$_{10}$ D (cm$^2$ s$^{-1}$)")
    ax2.set_xlabel(xl); ax2.set_ylabel("欧姆内阻 IR/I (Ω)")
    if np.all([r.gitt["log10 D"].isna().all() for r in results]):
        ax1.text(0.5, 0.5, "填写电极参数后\n才能计算 D", ha="center", va="center", transform=ax1.transAxes,
                 color=st["text"])
    _legend(ax1, st, loc="best", fontsize=7)
    _finish(fig)
