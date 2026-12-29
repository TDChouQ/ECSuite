# -*- coding: utf-8 -*-
"""
EIS 拟合页面的可交互 matplotlib 画布（Nyquist / Bode / 残差 + 参数趋势）。

特性：
- SpectrumPlotCanvas：
  - Nyquist（等比例坐标轴），参与拟合点实心、被排除点空心、平滑拟合线
  - 分界点用竖虚线与高亮点标出，支持鼠标拖动并吸附到最近的数据点
  - Bode（|Z| 与 −Phase 双纵轴）与相对残差图（%）
- TrendPlotCanvas：
  - 主要电阻 / 勾选参数随电位（按分组分色）或序号变化
  - 点击数据点发出 spectrum_clicked(pos) 信号，跳转到对应谱
- 浅色 / 深色主题跟随 theme.current() 实时重画
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

import matplotlib
import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PyQt5 import QtCore, QtWidgets

from ..core.eisfit.circuit import Spectrum, TEMPLATES
from ..core.eisfit.fit import FitResult
from ..core.eisfit.export import apply_cjk_font
from ..core.figio import AUX
from . import theme

_PLOT_RC = {"axes.unicode_minus": False}     # 中文字体见 apply_cjk_font（不改全局字体设置）

_GROUP_COLORS_LIGHT = {
    "initial": "#3C5488",
    "charge": "#E64B35",
    "discharge": "#00A087",
}
_GROUP_COLORS_DARK = {
    "initial": "#7AA2F7",
    "charge": "#F7768E",
    "discharge": "#41C7A8",
}
_PALETTE_LIGHT = ["#2F6FED", "#E64B35", "#00A087", "#B7791F", "#7E6148", "#8491B4"]
_PALETTE_DARK = ["#6E9BF3", "#F7768E", "#41C7A8", "#E0B050", "#C8A27A", "#A9B6D6"]
_MARKERS = ["o", "s", "^", "D", "v", "P"]


def _style_axis(ax, c: dict) -> None:
    ax.set_facecolor(c["card"])
    ax.tick_params(colors=c["text"], which="both", labelsize=8.5)
    ax.xaxis.label.set_color(c["text"])
    ax.yaxis.label.set_color(c["text"])
    ax.title.set_color(c["text"])
    for spine in ax.spines.values():
        spine.set_color(c["border_strong"])
    ax.grid(True, which="major", linestyle=":", alpha=0.45, color=c["border_strong"])


def _style_legend(ax, c: dict, **kwargs):
    leg = ax.legend(**kwargs)
    if leg is not None:
        frame = leg.get_frame()
        frame.set_facecolor(c["card"])
        frame.set_edgecolor(c["border"])
        frame.set_alpha(0.9)
        for txt in leg.get_texts():
            txt.set_color(c["text"])
    return leg


class SpectrumPlotCanvas(FigureCanvasQTAgg):
    """单谱交互画布：Nyquist（可拖动分界点）+ Bode（|Z| / 相位）+ 残差图。"""

    split_changed = QtCore.pyqtSignal(int, int)      # (分界槽位下标, 新数据点下标)
    split_dragging = QtCore.pyqtSignal(int, int)     # 拖动过程中的实时预览

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        self.fig = Figure(figsize=(7.6, 5.4), dpi=100)
        super().__init__(self.fig)
        self.setParent(parent)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.setMinimumSize(420, 380)

        self._spectrum: Optional[Spectrum] = None
        self._result: Optional[FitResult] = None
        self._mask: Optional[np.ndarray] = None
        self._splits: list[int] = []
        self._dragging_slot: Optional[int] = None
        self._drag_origin_idx: Optional[int] = None
        self._ax_ny = None

        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("button_release_event", self._on_release)

        self.redraw()

    def draw(self) -> None:
        apply_cjk_font(self.fig)
        with matplotlib.rc_context(_PLOT_RC):
            super().draw()

    def paintEvent(self, event) -> None:
        with matplotlib.rc_context(_PLOT_RC):
            super().paintEvent(event)

    def set_data(
        self,
        spectrum: Optional[Spectrum],
        result: Optional[FitResult] = None,
        mask: Optional[np.ndarray] = None,
        splits: Optional[Sequence[int]] = None,
    ) -> None:
        self._spectrum = spectrum
        self._result = result
        if mask is not None:
            self._mask = np.asarray(mask, dtype=bool)
        elif result is not None:
            self._mask = np.asarray(result.mask, dtype=bool)
        elif spectrum is not None:
            self._mask = np.ones(spectrum.freq.size, dtype=bool)
        else:
            self._mask = None

        if splits is not None:
            self._splits = [int(s) for s in splits]
        elif result is not None and result.arc_split is not None:
            self._splits = [int(s) for s in result.arc_split.splits]
        else:
            self._splits = []

        self._dragging_slot = None
        self.redraw()

    def set_splits(self, splits: Sequence[int]) -> None:
        self._splits = [int(s) for s in splits]
        self.redraw()

    def redraw(self) -> None:
        c = theme.current()
        self.fig.clear()
        self.fig.patch.set_facecolor(c["card"])
        self._ax_ny = None

        with matplotlib.rc_context(_PLOT_RC):
            if self._spectrum is None or self._spectrum.freq.size == 0:
                ax = self.fig.add_subplot(111)
                ax.set_facecolor(c["card"])
                ax.axis("off")
                ax.text(
                    0.5, 0.5, "导入阻抗谱后，此处显示 Nyquist、Bode 与残差图",
                    ha="center", va="center", fontsize=11, color=c["muted"],
                    transform=ax.transAxes,
                )
                self.draw_idle()
                return

            gs = self.fig.add_gridspec(
                2, 2, width_ratios=[1.18, 1.0], height_ratios=[1.08, 0.92],
                wspace=0.46, hspace=0.40,
            )
            ax_ny = self.fig.add_subplot(gs[:, 0])
            ax_bode = self.fig.add_subplot(gs[0, 1])
            ax_res = self.fig.add_subplot(gs[1, 1])
            self._ax_ny = ax_ny

            spec = self._spectrum
            res = self._result
            mask = self._mask if (self._mask is not None and self._mask.size == spec.freq.size) else np.ones(spec.freq.size, dtype=bool)

            z_re = spec.z.real
            neg_im = -spec.z.imag
            freq = spec.freq

            c_data = c["plot_pos"]
            c_fit = c["danger"]
            c_phase = c["success"]
            c_split = c["warn"]

            # ---- Nyquist（等比例坐标轴）
            if np.any(mask):
                ax_ny.scatter(
                    z_re[mask], neg_im[mask], s=24, color=c_data,
                    label="实测点", zorder=3,
                )
            if np.any(~mask):
                ax_ny.scatter(
                    z_re[~mask], neg_im[~mask], s=28, facecolors="none",
                    edgecolors=c["muted"], linewidths=1.1, label="不参与拟合", zorder=2,
                )
            if res is not None and res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
                ax_ny.plot(
                    res.z_smooth.real, -res.z_smooth.imag, color=c_fit,
                    linewidth=1.9, label=f"拟合 ({res.circuit.normalized_cdc})", zorder=4,
                )

            valid_splits = [s for s in self._splits if 0 <= s < z_re.size]
            if valid_splits:
                ax_ny.scatter(
                    z_re[valid_splits], neg_im[valid_splits], s=66, marker="D",
                    color=c_split, edgecolors=c["text"], linewidths=1.0,
                    label="分界点（可拖动）", zorder=6, gid=AUX,
                )
                for k, s_idx in enumerate(valid_splits, start=1):
                    ax_ny.axvline(z_re[s_idx], color=c_split, linestyle="--", linewidth=1.0, alpha=0.85, zorder=1, gid=AUX)
                    ax_ny.annotate(
                        f"S{k}",
                        xy=(z_re[s_idx], neg_im[s_idx]),
                        xytext=(0, 8),
                        textcoords="offset points",
                        ha="center",
                        fontsize=8,
                        fontweight="bold",
                        color=c_split,
                        zorder=7,
                        gid=AUX,
                    )

            _style_axis(ax_ny, c)
            ax_ny.set_aspect("equal", adjustable="box")
            ax_ny.set_anchor("C")
            x_min, x_max = float(np.min(z_re)), float(np.max(z_re))
            y_min, y_max = float(np.min(neg_im)), float(np.max(neg_im))
            if res is not None and res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
                x_min = min(x_min, float(np.min(res.z_smooth.real)))
                x_max = max(x_max, float(np.max(res.z_smooth.real)))
                y_min = min(y_min, float(np.min(-res.z_smooth.imag)))
                y_max = max(y_max, float(np.max(-res.z_smooth.imag)))
            span = max(x_max - x_min, y_max - y_min, 1e-6)
            pad = 0.06 * span
            ax_ny.set_xlim(x_min - pad, x_max + pad)
            ax_ny.set_ylim(min(0.0, y_min) - pad, y_max + pad)
            ax_ny.set_xlabel("Z' / Ω", fontsize=9)
            ax_ny.set_ylabel("-Z'' / Ω", fontsize=9)
            v_tag = (
                f" ({spec.voltage:.3f}V)"
                if math.isfinite(spec.voltage) and f"{spec.voltage:.2f}" not in spec.name
                else ""
            )
            short_name = spec.name if len(spec.name) <= 22 else spec.name[:19] + "…"
            st_tag = f" · {res.status}" if res is not None else ""
            ax_ny.set_title(f"Nyquist — {short_name}{v_tag}{st_tag}", fontsize=9.0, pad=6, gid=AUX)
            _style_legend(ax_ny, c, fontsize=7.8, loc="best")

            # ---- Bode（|Z| + 相位双纵轴）
            z_mod = np.abs(spec.z)
            neg_phase = -np.angle(spec.z, deg=True)
            if np.any(mask):
                ax_bode.loglog(freq[mask], z_mod[mask], "o", ms=3.2, color=c_data, label="|Z|")
            if np.any(~mask):
                ax_bode.loglog(freq[~mask], z_mod[~mask], "o", ms=3.4, mfc="none", mec=c["muted"])
            if res is not None and res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
                ax_bode.loglog(res.freq_smooth, np.abs(res.z_smooth), "-", lw=1.4, color=c_fit)
            _style_axis(ax_bode, c)
            ax_bode.set_ylabel("|Z| / Ω", fontsize=8.5, color=c_data)
            ax_bode.tick_params(axis="y", labelcolor=c_data)
            ax_bode.set_title("Bode（|Z| 与相位）", fontsize=9.2, gid=AUX)

            ax_ph = ax_bode.twinx()
            ax_ph.set_facecolor("none")
            if np.any(mask):
                ax_ph.semilogx(freq[mask], neg_phase[mask], "^", ms=3.0, color=c_phase, alpha=0.85)
            if res is not None and res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
                ax_ph.semilogx(res.freq_smooth, -np.angle(res.z_smooth, deg=True), "--", lw=1.2, color=c_phase)
            ax_ph.set_ylabel("-Phase / °", fontsize=8.5, color=c_phase)
            ax_ph.tick_params(axis="y", colors=c_phase, labelsize=8.5)
            for spine in ax_ph.spines.values():
                spine.set_color(c["border_strong"])

            # ---- 残差图（相对 |Z| 的 %）
            _style_axis(ax_res, c)
            ax_res.axhline(0.0, color=c["muted"], lw=0.9, ls="--")
            if res is not None and res.status != "失败" and np.any(mask):
                ax_res.semilogx(
                    freq[mask], res.residual_real_pct[mask], "o-", ms=2.8, lw=0.9,
                    color=c_data, label="实部 %",
                )
                ax_res.semilogx(
                    freq[mask], res.residual_imag_pct[mask], "s-", ms=2.8, lw=0.9,
                    color=c_fit, label="虚部 %",
                )
                _style_legend(ax_res, c, fontsize=7.5, loc="best")
                rms_str = f"（RMS {res.rms_pct:.2f}%）" if math.isfinite(res.rms_pct) else ""
                ax_res.set_title(f"相对残差{rms_str}", fontsize=9.2, gid=AUX)
            else:
                ax_res.set_xscale("log")
                if freq.size >= 2:
                    ax_res.set_xlim(float(np.min(freq)), float(np.max(freq)))
                ax_res.text(
                    0.5, 0.5, "拟合后显示残差分布",
                    ha="center", va="center", fontsize=8.5, color=c["muted"],
                    transform=ax_res.transAxes,
                )
                ax_res.set_title("相对残差", fontsize=9.2)
            ax_res.set_xlabel("f / Hz", fontsize=8.5)
            ax_res.set_ylabel("残差 / %", fontsize=8.5)

            self.fig.subplots_adjust(left=0.09, right=0.91, top=0.92, bottom=0.11)
            self.draw_idle()

    redraw_figure = redraw                  # 右键菜单换浅色重画时用，见 figure_menu.py

    # ---- 分界点拖动（吸附到最近数据点）
    def _on_press(self, event) -> None:
        if event.button != 1 or event.inaxes is not self._ax_ny:
            return
        if self._spectrum is None or not self._splits:
            return
        z_re = self._spectrum.z.real
        neg_im = -self._spectrum.z.imag
        pts_data = np.column_stack([z_re, neg_im])
        pts_disp = self._ax_ny.transData.transform(pts_data)

        best_slot = None
        best_dist = 15.0  # 像素拾取半径
        for slot, s_idx in enumerate(self._splits):
            if not (0 <= s_idx < pts_disp.shape[0]):
                continue
            dx = pts_disp[s_idx, 0] - event.x
            dy = pts_disp[s_idx, 1] - event.y
            dist = math.hypot(dx, dy)
            if dist < best_dist:
                best_dist = dist
                best_slot = slot
        if best_slot is not None:
            self._dragging_slot = best_slot
            self._drag_origin_idx = self._splits[best_slot]

    def _on_motion(self, event) -> None:
        if self._dragging_slot is None or event.inaxes is not self._ax_ny or self._spectrum is None:
            return
        if event.x is None or event.y is None:
            return
        z_re = self._spectrum.z.real
        neg_im = -self._spectrum.z.imag
        n = z_re.size
        if n < 3:
            return

        slot = self._dragging_slot
        lo = (self._splits[slot - 1] + 1) if slot > 0 else 1
        hi = (self._splits[slot + 1] - 1) if slot + 1 < len(self._splits) else (n - 2)
        if lo > hi:
            return

        pts_disp = self._ax_ny.transData.transform(np.column_stack([z_re[lo : hi + 1], neg_im[lo : hi + 1]]))
        dists = np.hypot(pts_disp[:, 0] - event.x, pts_disp[:, 1] - event.y)
        new_idx = lo + int(np.argmin(dists))
        if new_idx != self._splits[slot]:
            self._splits[slot] = new_idx
            self.redraw()
            self.split_dragging.emit(slot, new_idx)

    def _on_release(self, _event) -> None:
        if self._dragging_slot is None:
            return
        slot = self._dragging_slot
        new_idx = self._splits[slot]
        origin = self._drag_origin_idx
        self._dragging_slot = None
        self._drag_origin_idx = None
        if new_idx != origin:
            self.split_changed.emit(slot, new_idx)


class TrendPlotCanvas(FigureCanvasQTAgg):
    """参数趋势画布：支持按电位（分组分色）或序号绘制，点击点跳转到对应谱。"""

    spectrum_clicked = QtCore.pyqtSignal(int)        # 0-based 谱下标

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        self.fig = Figure(figsize=(7.6, 5.0), dpi=100)
        super().__init__(self.fig)
        self.setParent(parent)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.setMinimumSize(420, 340)

        self._spectra: list[Spectrum] = []
        self._results: list[Optional[FitResult]] = []
        self._selected_params: list[str] = []
        self._ax = None
        self._pick_points: list[tuple[float, float, int]] = []  # (x, y, spec_pos)

        self.mpl_connect("button_press_event", self._on_click)
        self.redraw()

    def draw(self) -> None:
        apply_cjk_font(self.fig)
        with matplotlib.rc_context(_PLOT_RC):
            super().draw()

    def paintEvent(self, event) -> None:
        with matplotlib.rc_context(_PLOT_RC):
            super().paintEvent(event)

    def set_data(
        self,
        spectra: Sequence[Spectrum],
        results: Sequence[Optional[FitResult]],
        selected_params: Sequence[str],
    ) -> None:
        self._spectra = list(spectra)
        self._results = list(results)
        self._selected_params = list(selected_params)
        self.redraw()

    @staticmethod
    def _param_value(res: FitResult, key: str) -> Optional[float]:
        """按别名（Rs/Rsei/Rct…）或原始参数名/派生量名取值。"""
        if res.aliases:
            amap = res.aliases
        elif res.template_key in TEMPLATES:
            amap = TEMPLATES[res.template_key].aliases
        else:
            amap = {}
            for tmpl in TEMPLATES.values():
                if tmpl.cdc and tmpl.cdc == res.circuit.normalized_cdc:
                    amap = tmpl.aliases
                    break
        for pname, alias in amap.items():
            if alias == key:
                v = res.params.get(pname)
                return float(v) if (v is not None and math.isfinite(v)) else None
        if key in res.params:
            v = res.params[key]
            return float(v) if math.isfinite(v) else None
        if key in res.derived:
            v = res.derived[key]
            return float(v) if math.isfinite(v) else None
        return None

    def redraw(self) -> None:
        c = theme.current()
        dark = c["name"] == "dark"
        self.fig.clear()
        self.fig.patch.set_facecolor(c["card"])
        self._ax = None
        self._pick_points = []

        valid = [
            (pos, sp, r)
            for pos, (sp, r) in enumerate(zip(self._spectra, self._results))
            if r is not None and r.status != "失败"
        ]

        with matplotlib.rc_context(_PLOT_RC):
            ax = self.fig.add_subplot(111)
            self._ax = ax
            if len(valid) < 2 or not self._selected_params:
                ax.set_facecolor(c["card"])
                ax.axis("off")
                msg = (
                    "请勾选上方至少一个参数以显示趋势"
                    if len(valid) >= 2
                    else "完成至少 2 条谱的拟合后，此处显示参数变化趋势（点击点可跳转）"
                )
                ax.text(
                    0.5, 0.5, msg,
                    ha="center", va="center", fontsize=10.5, color=c["muted"],
                    transform=ax.transAxes,
                )
                self.draw_idle()
                return

            has_voltage = sum(1 for _, sp, _ in valid if math.isfinite(sp.voltage)) >= 2
            g_colors = _GROUP_COLORS_DARK if dark else _GROUP_COLORS_LIGHT
            palette = _PALETTE_DARK if dark else _PALETTE_LIGHT
            plotted = False

            if has_voltage:
                groups = list(dict.fromkeys((sp.group or "") for _, sp, _ in valid if math.isfinite(sp.voltage)))
                multi_group = len(groups) > 1 or (len(groups) == 1 and groups[0] != "")
                for p_i, pname in enumerate(self._selected_params):
                    marker = _MARKERS[p_i % len(_MARKERS)]
                    ls = "-" if p_i == 0 else ("--" if p_i == 1 else ":")
                    for g_i, grp in enumerate(groups):
                        xs, ys, positions = [], [], []
                        for pos, sp, r in valid:
                            if (sp.group or "") != grp or not math.isfinite(sp.voltage):
                                continue
                            val = self._param_value(r, pname)
                            if val is not None:
                                xs.append(float(sp.voltage))
                                ys.append(val)
                                positions.append(pos)
                        if not xs:
                            continue
                        color = (
                            g_colors.get(grp, palette[g_i % len(palette)])
                            if multi_group
                            else palette[p_i % len(palette)]
                        )
                        label = f"{grp} {pname}" if grp else pname
                        ax.plot(xs, ys, marker=marker, linestyle=ls, lw=1.6, ms=5.5, color=color, label=label)
                        for x_v, y_v, pos in zip(xs, ys, positions):
                            self._pick_points.append((x_v, y_v, pos))
                        plotted = True
            else:
                for p_i, pname in enumerate(self._selected_params):
                    xs, ys, positions = [], [], []
                    for pos, sp, r in valid:
                        val = self._param_value(r, pname)
                        if val is not None:
                            xs.append(float(sp.index if sp.index > 0 else pos + 1))
                            ys.append(val)
                            positions.append(pos)
                    if not xs:
                        continue
                    ax.plot(
                        xs, ys, marker=_MARKERS[p_i % len(_MARKERS)], lw=1.6, ms=5.5,
                        color=palette[p_i % len(palette)], label=pname,
                    )
                    for x_v, y_v, pos in zip(xs, ys, positions):
                        self._pick_points.append((x_v, y_v, pos))
                    plotted = True

            _style_axis(ax, c)
            ax.set_xlabel("电位 E / V" if has_voltage else "测量序号", fontsize=9.5)
            ax.set_ylabel("参数值", fontsize=9.5)
            ax.set_title("拟合参数趋势（点击数据点可跳转到对应谱）", fontsize=10, gid=AUX)
            if plotted:
                _style_legend(ax, c, fontsize=8.5, loc="best", ncol=2 if len(self._selected_params) > 3 else 1)
            self.fig.subplots_adjust(left=0.11, right=0.96, top=0.90, bottom=0.12)
            self.draw_idle()

    redraw_figure = redraw

    def _on_click(self, event) -> None:
        if event.button != 1 or event.inaxes is not self._ax or not self._pick_points:
            return
        if event.x is None or event.y is None:
            return
        coords = np.asarray([(x, y) for x, y, _ in self._pick_points], dtype=float)
        disp = self._ax.transData.transform(coords)
        dists = np.hypot(disp[:, 0] - event.x, disp[:, 1] - event.y)
        best = int(np.argmin(dists))
        if dists[best] <= 14.0:
            self.spectrum_clicked.emit(self._pick_points[best][2])
