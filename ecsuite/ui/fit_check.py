# -*- coding: utf-8 -*-
"""EIS 拟合页的“核对”标签页：KK 检验、和 DRT 对照。只负责显示，计算由 fit_page 放在后台线程里做。"""
from __future__ import annotations

import math

import matplotlib
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from ..core import eis_check
from ..core.eis_check import KKResult
from ..core.eisfit.export import apply_cjk_font
from . import theme
from .widgets import button, muted

LEVEL_COLOR = {eis_check.OK: "success", eis_check.CAREFUL: "warn", eis_check.BAD: "danger"}
OVER_COLS = ("#", "电位", "KK 检验", "最大残差", "和 DRT 对照")
CMP_COLS = ("弧", "拟合 (Ω)", "DRT 面积 (Ω)", "DRT 峰", "相差", "说明")
INTRO = ("“检查数据”用 KK 检验看阻抗谱自身是否一致，不需要先拟合；只标记，不删点，"
         "能查出噪声、跳点和较大的漂移，10% 左右的缓慢变化查不出来。"
         "“和 DRT 对照”把每条弧的拟合电阻和 DRT 峰面积放在一起比（用默认的 DRT 参数），要先拟合。"
         "做过的核对会一起导出到压缩包的 check 文件夹。")


def _num(v):
    return "—" if v is None or not math.isfinite(v) else f"{v:.4g}"


def _table(cols):
    t = QtWidgets.QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().hide()
    t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    t.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
    h = t.horizontalHeader()
    h.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
    h.setSectionResizeMode(len(cols) - 1, QtWidgets.QHeaderView.Stretch)
    return t


class CheckTab(QtWidgets.QWidget):
    run_kk = QtCore.pyqtSignal()
    run_drt = QtCore.pyqtSignal()
    selected = QtCore.pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._spectra, self._kk, self._cmp, self._pos = [], None, None, -1
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(8)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.bt_kk = button("检查数据（KK）", "accent-outline", on_click=self.run_kk.emit)
        self.bt_drt = button("和 DRT 对照", "accent-outline", on_click=self.run_drt.emit)
        self.lb_sum = muted("", wrap=False)
        row.addWidget(self.bt_kk)
        row.addWidget(self.bt_drt)
        row.addWidget(self.lb_sum, 1)
        lay.addLayout(row)
        self.lb_intro = muted(INTRO)
        lay.addWidget(self.lb_intro)
        self.lb_jump = QtWidgets.QLabel("")
        self.lb_jump.setWordWrap(True)
        self.lb_jump.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lb_jump.hide()
        lay.addWidget(self.lb_jump)

        self.tbl_all = _table(OVER_COLS)
        self.tbl_all.setMinimumHeight(120)
        self.tbl_all.currentCellChanged.connect(lambda r, *_: r >= 0 and r != self._pos and self.selected.emit(r))
        lay.addWidget(self.tbl_all, 3)

        self.lb_cur = QtWidgets.QLabel("")
        self.lb_cur.setWordWrap(True)
        lay.addWidget(self.lb_cur)
        self.fig = Figure(figsize=(6, 2.2), dpi=100)
        self.canvas = FigureCanvasQTAgg(self.fig)
        self.canvas.setMinimumHeight(170)
        lay.addWidget(self.canvas, 4)
        self.tbl_cmp = _table(CMP_COLS)
        self.tbl_cmp.setFixedHeight(120)
        lay.addWidget(self.tbl_cmp)
        self._show_current()

    # ------------------------------------------------------------ 数据
    def set_data(self, spectra, kk, cmp, pos):
        self._spectra, self._kk, self._cmp, self._pos = spectra, kk, cmp, pos
        self._refresh()

    def set_current(self, pos):
        self._pos = pos
        self.tbl_all.blockSignals(True)
        if 0 <= pos < self.tbl_all.rowCount():
            self.tbl_all.selectRow(pos)
        self.tbl_all.blockSignals(False)
        self._show_current()

    def _refresh(self):
        c = theme.current()
        has = bool(self._kk) or self._cmp is not None
        self.lb_intro.setVisible(not has)
        self.tbl_all.blockSignals(True)
        self.tbl_all.setRowCount(len(self._spectra) if has else 0)
        counts = {}
        for i, s in enumerate(self._spectra if has else []):
            r = self._kk[i] if self._kk else None
            level = r.level if isinstance(r, KKResult) else ("不能检验" if r else "—")
            if self._kk:
                counts[level] = counts.get(level, 0) + 1
            rows = self._cmp.tables.get(i) if self._cmp is not None else None
            cells = [str(s.index or i + 1), f"{s.voltage:.3f}V" if math.isfinite(s.voltage) else "—", level,
                     f"{r.max_strict:.2g}%" if isinstance(r, KKResult) else "—", self._cmp_text(rows)]
            for j, text in enumerate(cells):
                it = QtWidgets.QTableWidgetItem(text)
                if j == 2:
                    it.setForeground(QtGui.QBrush(QtGui.QColor(c[LEVEL_COLOR.get(level, "muted")])))
                if j == 4 and rows and any(x["说明"].startswith("相差") for x in rows):
                    it.setForeground(QtGui.QBrush(QtGui.QColor(c["warn"])))
                it.setToolTip(r if isinstance(r, str) else text)
                self.tbl_all.setItem(i, j, it)
        self.tbl_all.blockSignals(False)
        self.lb_sum.setText("　".join(f"{k} {v} 条" for k, v in counts.items()))
        jumps = self._cmp.jump_texts(self._spectra) if self._cmp is not None else []
        self.lb_jump.setText("<br>".join("⚠ " + t for t in jumps))
        self.lb_jump.setStyleSheet(f"color: {c['warn']};")
        self.lb_jump.setVisible(bool(jumps))
        self.set_current(self._pos)

    @staticmethod
    def _cmp_text(rows):
        if not rows:
            return "—"
        out = []
        for x in rows:
            d = x["相差 (%)"]
            out.append(f"{x['弧']} {d:+.0f}%" if math.isfinite(d) else f"{x['弧']} 无法核对")
        return "，".join(out)

    def _show_current(self):
        c = theme.current()
        ok = 0 <= self._pos < len(self._spectra)
        r = self._kk[self._pos] if ok and self._kk else None
        rows = (self._cmp.tables.get(self._pos) if ok and self._cmp is not None else None) or []
        if r is None:
            text = ""
        elif isinstance(r, str):
            text = f"当前谱没有检验：{r}"
        else:
            text = f"<b>当前谱：{r.level}</b>。{r.describe()}"
        self.lb_cur.setText(text)
        self.lb_cur.setVisible(bool(text))
        self.canvas.setVisible(isinstance(r, KKResult))
        self.fig.clear()
        self.fig.patch.set_facecolor(c["card"])
        if isinstance(r, KKResult):
            with matplotlib.rc_context({"axes.unicode_minus": False}):
                ax = self.fig.add_subplot(111)
                ax.set_facecolor(c["card"])
                eis_check.draw_residual(ax, r, (c["plot_pos"], c["plot_neg"]))
                for sp in ax.spines.values():
                    sp.set_color(c["border_strong"])
                ax.tick_params(colors=c["muted"], labelsize=8)
                ax.xaxis.label.set_color(c["text"])
                ax.yaxis.label.set_color(c["text"])
                leg = ax.legend(fontsize=7.5, ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.2), frameon=False)
                for t in leg.get_texts():
                    t.set_color(c["text"])
                apply_cjk_font(self.fig)
                self.fig.subplots_adjust(left=0.11, right=0.98, top=0.86, bottom=0.24)
                self.canvas.draw()
        self.tbl_cmp.setVisible(bool(rows))
        self.tbl_cmp.setRowCount(len(rows))
        for i, x in enumerate(rows):
            d = x["相差 (%)"]
            for j, text in enumerate((x["弧"], _num(x["拟合电阻 (Ω)"]), _num(x["DRT 面积 (Ω)"]), x["DRT 峰"] or "—",
                                      f"{d:+.0f}%" if math.isfinite(d) else "—", x["说明"])):
                it = QtWidgets.QTableWidgetItem(text)
                it.setToolTip(text)
                self.tbl_cmp.setItem(i, j, it)

    redraw_figure = _show_current           # 右键菜单换浅色重画时用

    def theme_changed(self):
        self._refresh()
