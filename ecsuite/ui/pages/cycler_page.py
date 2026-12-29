# -*- coding: utf-8 -*-
"""
充放电分析页（蓝电 .cex / 新威 .ndax、.nda）。

左栏：文件表（勾选的文件参与叠加对比和导出）、当前文件设置（质量、面积、CE 方向、标称比容量、保持率参考圈）、导出。
右栏标签页：循环性能 | 倍率 | 充放电曲线 | dQ/dV | 峰位 / 热图 | GITT | 汇总表 | 日志。
读取和计算都在后台线程；参数改动后 300 ms 自动重算。
"""
from __future__ import annotations

import copy
import datetime as _dt
import math
import os
import re
from pathlib import Path
from typing import Optional

import matplotlib
import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from ...core.cycler import SUPPORTED_EXTS, load_cell
from ...core.cycler import plots
from ...core.cycler.analysis import CE_MODE_LABELS, COLUMNS, CellSettings
from ...core.cycler.curves import PeakWindow, quick_cycles
from ...core.cycler.export import export_cycler, rate_table, summary_table
from ...core.cycler.project import AnalysisOptions, analyze, gitt_settings_for
from .. import theme
from ..widgets import Banner, Card, LogView, Msg, Page, button, log_card, muted, reveal_in_explorer
from ..workers import FuncWorker

TABS = ("循环性能", "倍率", "充放电曲线", "dQ/dV", "峰位 / 热图", "GITT", "汇总表", "日志")
# 各视图在侧边栏里的键（和 TABS 一一对应）。标签栏不显示，由主窗口侧边栏切换
VIEW_KEYS = ("cycling", "rate", "curves", "dqdv", "peaks", "gitt", "table", "log")
VIEW_ICONS = ("cycling", "rate", "cycler", "dqdv", "peaks", "gitt", "table", "log")
LENGTH_MODES = [("电极：L = m/(ρS)", "electrode"), ("颗粒：L = r/3", "particle"), ("直接输入 L", "direct")]


def _num(text: str) -> Optional[float]:
    try:
        v = float(str(text).strip().replace("，", "."))
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _fmt(v, nd=4) -> str:
    if v is None:
        return ""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    if not math.isfinite(v):
        return ""
    return f"{v:.{nd}g}"


class _ColumnScroll(QtWidgets.QScrollArea):
    """左栏：只竖向滚动；最窄 = 内容最窄 + 竖滚动条（按当前样式实时计算，横向不裁切），最宽 470。"""
    MAX_W = 470

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)

    def _min_w(self):
        w = self.widget()
        return (w.minimumSizeHint().width() if w else 0) + self.verticalScrollBar().sizeHint().width() + 2

    def minimumSizeHint(self):
        return QtCore.QSize(self._min_w(), super().minimumSizeHint().height())

    def sizeHint(self):
        return QtCore.QSize(max(self._min_w(), min(self.MAX_W, 400)), super().sizeHint().height())

    def event(self, e):
        if e.type() in (QtCore.QEvent.StyleChange, QtCore.QEvent.LayoutRequest, QtCore.QEvent.Show):
            self.setMinimumWidth(self._min_w())
            self.setMaximumWidth(max(self.MAX_W, self._min_w()))
        return super().event(e)


class PlotCanvas(QtWidgets.QWidget):
    """matplotlib 画布；draw_fn(fig, style) 负责画。"""

    def __init__(self, parent=None, min_h=360):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.fig = Figure(figsize=(7.5, 5), dpi=100)
        self.canvas = FigureCanvasQTAgg(self.fig)
        self.canvas.setMinimumHeight(min_h)
        self.canvas.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        lay.addWidget(self.canvas, 1)

        self._draw_fn = None

    def redraw_figure(self):
        """换主题后按同样内容重画（复制、保存论文图时用）。"""
        if self._draw_fn is not None:
            self.render(self._draw_fn)

    def render(self, draw_fn):
        self._draw_fn = draw_fn
        c = theme.current()
        style = {"card": c["card"], "text": c["text"], "border": c["border"], "border_strong": c["border_strong"]}
        with matplotlib.rc_context({"axes.unicode_minus": False}):
            try:
                draw_fn(self.fig, style)
            except Exception as e:                       # 画图出错只提示，不影响界面
                self.fig.clear()
                ax = self.fig.add_subplot(111)
                ax.text(0.5, 0.5, f"画图出错：{e}", ha="center", va="center", transform=ax.transAxes)
            self.canvas.draw_idle()


class CyclerPage(Page):
    view_changed = QtCore.pyqtSignal(str)       # 当前视图（VIEW_KEYS 之一）变了

    def __init__(self, settings: QtCore.QSettings, instrument: str = "land"):
        super().__init__("充放电分析",
                         "读取蓝电 .cex、新威 .ndax / .nda 原始数据：循环性能、库仑效率、倍率、充放电曲线、"
                         "dQ/dV（含峰位随圈数变化和热图）、GITT 扩散系数，可多文件对比并导出 Excel / Origin。")
        self.settings = settings
        self.entries: list[dict] = []          # {"cell", "settings": CellSettings, "result", "checked"}
        self.current = -1
        self.worker: Optional[FuncWorker] = None
        self._mode = ""
        self._pending = None                   # 待重算：None | "all" | 文件 key 的集合
        self._export_after: Optional[str] = None   # 等重算完成后要导出到的路径
        self._export_skipped: list = []            # 最近一次导出里勾选了但没有结果的文件名
        self._gen = 0
        self._syncing = False
        self._pending_project_load: Optional[dict] = None
        self.last_zip: Optional[str] = None
        self.opts = AnalysisOptions()
        self.instrument = instrument
        self.setAcceptDrops(True)

        self.banner = Banner()
        self.body.addWidget(self.banner)
        split = QtWidgets.QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setMinimumHeight(560)
        self.body.addWidget(split, 1)

        # ---------------- 左栏
        left = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        ll.setSpacing(10)
        self._build_files_card(ll)
        self._build_cell_card(ll)
        self._build_export_card(ll)
        ll.addStretch(1)
        scroll = _ColumnScroll()                     # 窗口矮时左栏滚动，不挤压输入框
        scroll.setWidget(left)
        split.addWidget(scroll)

        # ---------------- 右栏
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().hide()                   # 视图在主窗口侧边栏里切换
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        self._build_cycling_tab()
        self._build_rate_tab()
        self._build_curves_tab()
        self._build_dqdv_tab()
        self._build_peaks_tab()
        self._build_gitt_tab()
        self._build_table_tab()
        self.log = LogView()
        self.tabs.addTab(log_card(self.log), "日志")
        self.tabs.currentChanged.connect(lambda *_: self.redraw())
        self.tabs.currentChanged.connect(self._on_view_changed)
        self._on_view_changed(self.tabs.currentIndex())

        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._run_analysis)
        self._load_settings()
        self._sync_enabled()

    # ================================================================ 视图
    def view(self) -> str:
        return VIEW_KEYS[max(self.tabs.currentIndex(), 0)]

    def show_view(self, key: str):
        self.tabs.setCurrentIndex(VIEW_KEYS.index(key))

    def _on_view_changed(self, i):
        if i < 0:
            return
        self.lb_title.setText(f"充放电分析 · {TABS[i]}")
        self.view_changed.emit(VIEW_KEYS[i])

    # ================================================================ 左栏
    def _build_files_card(self, ll):
        card = Card("数据文件", "勾选的文件参与对比和导出")
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(button("添加文件…", on_click=self.pick_files))
        row.addWidget(button("添加文件夹…", on_click=self.pick_folder))
        row.addStretch(1)
        self.bt_remove = button("删除", "ghost", on_click=self.remove_current)
        self.bt_clear = button("清空", "ghost", on_click=self.clear_files)
        row.addWidget(self.bt_remove)
        row.addWidget(self.bt_clear)
        card.add(row)
        self.tbl_files = QtWidgets.QTableWidget(0, 5)
        self.tbl_files.setHorizontalHeaderLabels(["", "名称", "仪器", "质量 (mg)", "圈数"])
        self.tbl_files.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.tbl_files.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.tbl_files.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_files.verticalHeader().setVisible(False)
        self.tbl_files.verticalHeader().setDefaultSectionSize(24)
        self.tbl_files.setMinimumHeight(120)
        self.tbl_files.setMaximumHeight(200)
        hh = self.tbl_files.horizontalHeader()
        for k, mode in enumerate((QtWidgets.QHeaderView.ResizeToContents, QtWidgets.QHeaderView.Stretch,
                                  QtWidgets.QHeaderView.ResizeToContents, QtWidgets.QHeaderView.ResizeToContents,
                                  QtWidgets.QHeaderView.ResizeToContents)):
            hh.setSectionResizeMode(k, mode)
        self.tbl_files.currentCellChanged.connect(lambda r, *_: self._select(r))
        self.tbl_files.itemChanged.connect(self._on_file_item_changed)
        self.tbl_files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl_files.customContextMenuRequested.connect(self._show_color_menu)
        card.add(self.tbl_files)
        self.lb_info = muted("拖入或添加蓝电 .cex、新威 .ndax / .nda 文件。")
        self.lb_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.add(self.lb_info)
        ll.addWidget(card)

    def _build_cell_card(self, ll):
        card = Card("当前文件设置", "改动后自动重算")
        form = QtWidgets.QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        self.ed_name = QtWidgets.QLineEdit()
        self.ed_mass = QtWidgets.QLineEdit()
        self.ed_mass.setPlaceholderText("未填写时只算容量 (mAh)")
        self.bt_mass_reset = button("用文件里的", "link", on_click=self._reset_mass)
        mrow = QtWidgets.QHBoxLayout()
        mrow.addWidget(self.ed_mass, 1)
        mrow.addWidget(self.bt_mass_reset)
        self.ed_area = QtWidgets.QLineEdit()
        self.ed_area.setPlaceholderText("可选：面积容量、GITT 要用")
        self.cb_ce = QtWidgets.QComboBox()
        for key in ("auto", "discharge_first", "charge_first"):
            self.cb_ce.addItem(CE_MODE_LABELS[key], key)
        self.cb_ce.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cb_ce.setMinimumContentsLength(8)
        self.ed_nominal = QtWidgets.QLineEdit()
        self.ed_nominal.setPlaceholderText("用于把电流换算成 C 倍率")
        self.ed_nominal.setToolTip("只在文件里没有设定倍率时用到：按 电流 / (质量 × 标称比容量) 换算成 C。\n"
                                   "文件里有设定倍率时按设定倍率标注，这个值不起作用。")
        self.sp_ref = QtWidgets.QSpinBox()
        self.sp_ref.setRange(1, 100000)
        form.addRow("名称", self.ed_name)
        form.addRow("活性物质 (mg)", mrow)
        form.addRow("电极面积 (cm²)", self.ed_area)
        form.addRow("库仑效率方向", self.cb_ce)
        form.addRow("标称比容量 (mAh/g)", self.ed_nominal)
        form.addRow("保持率参考圈", self.sp_ref)
        card.add(form)
        self.lb_ce = muted("")
        card.add(self.lb_ce)
        for ed in (self.ed_name, self.ed_mass, self.ed_area, self.ed_nominal):
            ed.editingFinished.connect(self._on_cell_edit)
        self.cb_ce.currentIndexChanged.connect(self._on_cell_edit)
        self.sp_ref.valueChanged.connect(self._on_cell_edit)
        self.card_cell = card
        ll.addWidget(card)

    def _build_export_card(self, ll):
        card = Card("导出")
        self.chk_origin = QtWidgets.QCheckBox("同时生成 Origin 脚本")
        self.chk_origin.setChecked(True)
        card.add(self.chk_origin)
        row = QtWidgets.QHBoxLayout()
        self.bt_export = button("导出 Excel / Origin…", "primary", on_click=self.export_zip)
        self.bt_open = button("打开文件夹", "ghost", on_click=lambda: self.last_zip and reveal_in_explorer(self.last_zip))
        self.bt_open.setEnabled(False)
        row.addWidget(self.bt_export, 1)
        row.addWidget(self.bt_open)
        card.add(row)
        self.pbar = QtWidgets.QProgressBar()
        self.pbar.setRange(0, 1)
        self.pbar.setTextVisible(False)
        self.pbar.setFixedHeight(6)
        card.add(self.pbar)
        ll.addWidget(card)

    # ================================================================ 右栏
    def _tab(self, title):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)
        self.tabs.addTab(w, title)
        return lay

    def _row(self, lay):
        r = QtWidgets.QHBoxLayout()
        r.setSpacing(8)
        lay.addLayout(r)
        return r

    def _build_cycling_tab(self):
        lay = self._tab("循环性能")
        r = self._row(lay)
        self.chk_dchg = QtWidgets.QCheckBox("放电容量"); self.chk_dchg.setChecked(True)
        self.chk_chg = QtWidgets.QCheckBox("充电容量"); self.chk_chg.setChecked(True)
        self.chk_ce = QtWidgets.QCheckBox("库仑效率"); self.chk_ce.setChecked(True)
        for c in (self.chk_dchg, self.chk_chg, self.chk_ce):
            c.toggled.connect(lambda *_: self.redraw())
            r.addWidget(c)
        r.addStretch(1)
        self.lb_cyc = muted("", wrap=False)
        r.addWidget(self.lb_cyc)
        self.lb_cyc_notes = muted("")              # 末圈没跑完、开头不成圈的工步等说明
        self.lb_cyc_notes.setVisible(False)
        lay.addWidget(self.lb_cyc_notes)
        self.cv_cycling = PlotCanvas()
        lay.addWidget(self.cv_cycling, 1)

    def _build_rate_tab(self):
        lay = self._tab("倍率")
        self.lb_rate = muted("")
        lay.addWidget(self.lb_rate)
        self.tbl_rate = QtWidgets.QTableWidget(0, 0)
        self.tbl_rate.verticalHeader().setVisible(False)
        self.tbl_rate.setMaximumHeight(200)
        self.tbl_rate.itemChanged.connect(self._on_rate_label_edit)
        lay.addWidget(self.tbl_rate)
        r = self._row(lay)
        r.addWidget(muted("双击“倍率”一格可以改标签（只改名字，不改分段）。", wrap=False))
        r.addStretch(1)
        r.addWidget(button("恢复自动标签", "ghost", on_click=self._reset_rate_labels))
        self.cv_rate = PlotCanvas(min_h=300)
        lay.addWidget(self.cv_rate, 1)

    def _cycles_row(self, lay):
        r = self._row(lay)
        r.addWidget(QtWidgets.QLabel("圈号"))
        ed = QtWidgets.QLineEdit()
        ed.setPlaceholderText("如 1,2,5,10-100:10")
        ed.setToolTip("逗号分隔；a-b 表示连续；a-b:k 表示每隔 k 圈")
        ed.editingFinished.connect(lambda e=ed: self._on_cycles_text(e.text()))
        r.addWidget(ed, 1)
        chk = QtWidgets.QCheckBox("叠加勾选的文件")
        chk.toggled.connect(lambda *_: self.redraw())
        r.addWidget(chk)
        r2 = self._row(lay)
        r2.addWidget(muted("快捷：", wrap=False))
        for text, key in (("前 3 圈", "first3"), ("每 10 圈", "every10"), ("首末圈", "first_last"),
                          ("各倍率段末圈", "rate_last")):
            r2.addWidget(button(text, "ghost", on_click=lambda k=key: self._quick_cycles(k)))
        r2.addStretch(1)
        return ed, chk

    def _build_curves_tab(self):
        lay = self._tab("充放电曲线")
        self.ed_cycles, self.chk_overlay_curves = self._cycles_row(lay)
        self.lb_cyc_note = muted("")
        lay.addWidget(self.lb_cyc_note)
        self.cv_curves = PlotCanvas()
        lay.addWidget(self.cv_curves, 1)

    def _build_dqdv_tab(self):
        lay = self._tab("dQ/dV")
        self.ed_cycles2, self.chk_overlay_dqdv = self._cycles_row(lay)
        r = self._row(lay)
        r.addWidget(QtWidgets.QLabel("电压间隔 (mV)"))
        self.sp_dv = QtWidgets.QDoubleSpinBox()
        self.sp_dv.setRange(0.5, 50); self.sp_dv.setDecimals(1); self.sp_dv.setSingleStep(1)
        r.addWidget(self.sp_dv)
        r.addWidget(QtWidgets.QLabel("平滑窗口 (点)"))
        self.sp_win = QtWidgets.QSpinBox()
        self.sp_win.setRange(1, 51); self.sp_win.setSingleStep(2)
        self.sp_win.setToolTip("Savitzky–Golay 平滑，窗口取奇数（填偶数会自动 +1）；1 或 3 = 不平滑")
        r.addWidget(self.sp_win)
        self.chk_neg = QtWidgets.QCheckBox("放电取负")
        r.addWidget(self.chk_neg)
        r.addStretch(1)
        r = self._row(lay)
        r.addWidget(QtWidgets.QLabel("横轴范围 (V)"))
        self.ed_vlo = QtWidgets.QLineEdit(); self.ed_vlo.setPlaceholderText("自动"); self.ed_vlo.setMaximumWidth(60)
        self.ed_vhi = QtWidgets.QLineEdit(); self.ed_vhi.setPlaceholderText("自动"); self.ed_vhi.setMaximumWidth(60)
        r.addWidget(self.ed_vlo); r.addWidget(QtWidgets.QLabel("–")); r.addWidget(self.ed_vhi)
        r.addStretch(1)
        self.sp_dv.valueChanged.connect(self._on_opts_edit)
        self.sp_win.valueChanged.connect(self._on_opts_edit)
        self.chk_neg.toggled.connect(self._on_opts_edit)
        self.ed_vlo.editingFinished.connect(self.redraw)
        self.ed_vhi.editingFinished.connect(self.redraw)
        self.cv_dqdv = PlotCanvas()
        lay.addWidget(self.cv_dqdv, 1)

    def _build_peaks_tab(self):
        lay = self._tab("峰位 / 热图")
        r = self._row(lay)
        r.addWidget(QtWidgets.QLabel("圈号"))
        self.ed_heat = QtWidgets.QLineEdit()
        self.ed_heat.setPlaceholderText("空 = 全部完整圈")
        self.ed_heat.editingFinished.connect(self._on_opts_edit)
        r.addWidget(self.ed_heat, 1)
        r.addWidget(QtWidgets.QLabel("找峰参考圈"))
        self.sp_peak_ref = QtWidgets.QSpinBox(); self.sp_peak_ref.setRange(1, 100000)
        self.sp_peak_ref.valueChanged.connect(self._on_opts_edit)
        r.addWidget(self.sp_peak_ref)
        r = self._row(lay)
        r.addWidget(QtWidgets.QLabel("色标去掉两端 (%)"))
        self.sp_clip = QtWidgets.QDoubleSpinBox(); self.sp_clip.setRange(0, 10); self.sp_clip.setDecimals(1)
        self.sp_clip.valueChanged.connect(self._on_opts_edit)
        r.addWidget(self.sp_clip)
        r.addWidget(QtWidgets.QLabel("显示"))
        self.cb_peak_view = QtWidgets.QComboBox()
        self.cb_peak_view.addItems(["峰位 / 峰高", "热图"])
        self.cb_peak_view.currentIndexChanged.connect(lambda *_: self.redraw())
        r.addWidget(self.cb_peak_view)

        r2 = self._row(lay)
        self.tbl_peaks = QtWidgets.QTableWidget(0, 4)
        self.tbl_peaks.setHorizontalHeaderLabels(["方向", "窗口下限 (V)", "窗口上限 (V)", "参考峰位 (V)"])
        self.tbl_peaks.verticalHeader().setVisible(False)
        self.tbl_peaks.setMaximumHeight(150)
        self.tbl_peaks.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.tbl_peaks.itemChanged.connect(self._on_peak_edit)
        r2.addWidget(self.tbl_peaks, 1)
        col = QtWidgets.QVBoxLayout()
        col.addWidget(button("重新找峰", "ghost", on_click=self._reset_peaks))
        col.addWidget(button("添加窗口", "ghost", on_click=self._add_peak))
        col.addWidget(button("删除窗口", "ghost", on_click=self._del_peak))
        col.addStretch(1)
        r2.addLayout(col)
        self.cv_peaks = PlotCanvas(min_h=320)
        lay.addWidget(self.cv_peaks, 1)

    def _build_gitt_tab(self):
        lay = self._tab("GITT")
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.cb_len = QtWidgets.QComboBox()
        for text, key in LENGTH_MODES:
            self.cb_len.addItem(text, key)
        self.ed_rho = QtWidgets.QLineEdit(); self.ed_rho.setPlaceholderText("g/cm³")
        self.ed_M = QtWidgets.QLineEdit(); self.ed_M.setPlaceholderText("g/mol")
        self.ed_VM = QtWidgets.QLineEdit(); self.ed_VM.setPlaceholderText("cm³/mol")
        self.ed_r = QtWidgets.QLineEdit(); self.ed_r.setPlaceholderText("µm")
        self.ed_L = QtWidgets.QLineEdit(); self.ed_L.setPlaceholderText("cm")
        self.cb_dEt = QtWidgets.QComboBox()
        self.cb_dEt.addItem("脉冲首末点", "endpoints")
        self.cb_dEt.addItem("E–√t 线性拟合", "sqrt")
        self.sp_flo = QtWidgets.QDoubleSpinBox(); self.sp_flo.setRange(0, 0.95); self.sp_flo.setSingleStep(0.05)
        self.sp_fhi = QtWidgets.QDoubleSpinBox(); self.sp_fhi.setRange(0.05, 1); self.sp_fhi.setSingleStep(0.05)
        self.sp_pulse = QtWidgets.QDoubleSpinBox(); self.sp_pulse.setRange(0.01, 48); self.sp_pulse.setSuffix(" h")
        self.cb_gx = QtWidgets.QComboBox()
        self.cb_gx.addItem("横轴：Es (V)", "voltage")
        self.cb_gx.addItem("横轴：比容量", "capacity")
        for cb in (self.cb_len, self.cb_dEt, self.cb_gx):          # 下拉框不按最长选项撑宽
            cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(8)
        fw = QtWidgets.QHBoxLayout(); fw.addWidget(self.sp_flo); fw.addWidget(QtWidgets.QLabel("–")); fw.addWidget(self.sp_fhi)
        cells = [  # (行, 列, 标签, 控件)
            (0, 0, "扩散长度", self.cb_len), (0, 1, "密度 ρ", self.ed_rho), (0, 2, "半径 r", self.ed_r),
            (1, 0, "ΔEt 取法", self.cb_dEt), (1, 1, "或 M", self.ed_M), (1, 2, "V_M", self.ed_VM),
            (2, 0, "拟合窗口 (τ)", fw), (2, 1, "脉冲最长", self.sp_pulse), (2, 2, "L", self.ed_L),
        ]
        for row, col, text, w in cells:
            g.addWidget(QtWidgets.QLabel(text), row, 2 * col, Qt.AlignRight | Qt.AlignVCenter)
            (g.addLayout if isinstance(w, QtWidgets.QLayout) else g.addWidget)(w, row, 2 * col + 1)
        for col in (1, 3, 5):
            g.setColumnStretch(col, 1)
        g.addWidget(self.cb_gx, 3, 1)
        lay.addLayout(g)
        self.lb_gitt_L = QtWidgets.QLabel("")          # 当前文件实际用的扩散长度：L² 直接进 D，要一眼能看到
        self.lb_gitt_L.setWordWrap(True)
        self.lb_gitt_L.setTextFormat(Qt.RichText)
        lay.addWidget(self.lb_gitt_L)
        self.lb_gitt = muted("质量和电极面积用左边“当前文件设置”里的值。D = 4/(πτ)·L²·(ΔEs/ΔEt)²")
        lay.addWidget(self.lb_gitt)
        for w in (self.ed_rho, self.ed_M, self.ed_VM, self.ed_r, self.ed_L):
            w.editingFinished.connect(self._on_opts_edit)
        for w in (self.cb_len, self.cb_dEt):
            w.currentIndexChanged.connect(self._on_opts_edit)
        for w in (self.sp_flo, self.sp_fhi, self.sp_pulse):
            w.valueChanged.connect(self._on_opts_edit)
        self.cb_gx.currentIndexChanged.connect(lambda *_: self.redraw())
        sp = QtWidgets.QSplitter(Qt.Vertical)
        self.cv_gitt = PlotCanvas(min_h=280)
        sp.addWidget(self.cv_gitt)
        self.tbl_gitt = QtWidgets.QTableWidget(0, 0)
        self.tbl_gitt.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_gitt.verticalHeader().setVisible(False)
        sp.addWidget(self.tbl_gitt)
        sp.setStretchFactor(0, 3)
        sp.setStretchFactor(1, 2)
        lay.addWidget(sp, 1)

    def _build_table_tab(self):
        lay = self._tab("汇总表")
        self.lb_table = muted("")
        lay.addWidget(self.lb_table)
        self.tbl_summary = QtWidgets.QTableWidget(0, 0)
        self.tbl_summary.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_summary.verticalHeader().setVisible(False)
        self.tbl_summary.setAlternatingRowColors(True)
        lay.addWidget(self.tbl_summary, 1)

    # ================================================================ 设置
    def _load_settings(self):
        s = self.settings
        self._syncing = True
        try:
            o = self.opts
            o.cycles_text = str(s.value("cycler/cycles", "1,2,3"))
            o.dqdv.dv_mV = float(s.value("cycler/dv_mV", 5.0))
            o.dqdv.smooth_window = int(s.value("cycler/smooth", 7))
            o.dqdv.negate_discharge = str(s.value("cycler/negate", "true")).lower() == "true"
            o.peaks.ref_cycle = int(s.value("cycler/peak_ref", 2))
            o.heat_clip = float(s.value("cycler/heat_clip", 1.0))
            g = o.gitt
            g.length_mode = str(s.value("cycler/gitt_len", "electrode"))
            g.density_g_cm3 = _num(s.value("cycler/gitt_rho", ""))
            g.molar_mass_g_mol = _num(s.value("cycler/gitt_M", ""))
            g.molar_volume_cm3_mol = _num(s.value("cycler/gitt_VM", ""))
            g.radius_um = _num(s.value("cycler/gitt_r", ""))
            g.length_cm = _num(s.value("cycler/gitt_L", ""))
            g.dEt_method = str(s.value("cycler/gitt_dEt", "endpoints"))
            g.fit_lo = float(s.value("cycler/gitt_flo", 0.1))
            g.fit_hi = float(s.value("cycler/gitt_fhi", 0.9))
            g.max_pulse_h = float(s.value("cycler/gitt_pulse", 4.0))
            self.chk_origin.setChecked(str(s.value("cycler/origin", "true")).lower() == "true")
            self._opts_to_ui()
        finally:
            self._syncing = False

    def _save_settings(self):
        s, o, g = self.settings, self.opts, self.opts.gitt
        vals = {
            "cycles": o.cycles_text, "dv_mV": o.dqdv.dv_mV, "smooth": o.dqdv.smooth_window,
            "negate": "true" if o.dqdv.negate_discharge else "false", "peak_ref": o.peaks.ref_cycle,
            "heat_clip": o.heat_clip, "gitt_len": g.length_mode, "gitt_dEt": g.dEt_method,
            "gitt_rho": _fmt(g.density_g_cm3, 8), "gitt_M": _fmt(g.molar_mass_g_mol, 8),
            "gitt_VM": _fmt(g.molar_volume_cm3_mol, 8), "gitt_r": _fmt(g.radius_um, 8), "gitt_L": _fmt(g.length_cm, 8),
            "gitt_flo": g.fit_lo, "gitt_fhi": g.fit_hi, "gitt_pulse": g.max_pulse_h,
            "origin": "true" if self.chk_origin.isChecked() else "false",
        }
        for k, v in vals.items():
            s.setValue(f"cycler/{k}", v)

    def _opts_to_ui(self):
        o, g = self.opts, self.opts.gitt
        self.ed_cycles.setText(o.cycles_text)
        self.ed_cycles2.setText(o.cycles_text)
        self.sp_dv.setValue(o.dqdv.dv_mV)
        self.sp_win.setValue(o.dqdv.smooth_window)
        self.chk_neg.setChecked(o.dqdv.negate_discharge)
        self.ed_heat.setText(o.heat_cycles_text)
        self.sp_peak_ref.setValue(o.peaks.ref_cycle)
        self.sp_clip.setValue(o.heat_clip)
        self.cb_len.setCurrentIndex(max(0, self.cb_len.findData(g.length_mode)))
        self.ed_rho.setText(_fmt(g.density_g_cm3, 8))
        self.ed_M.setText(_fmt(g.molar_mass_g_mol, 8))
        self.ed_VM.setText(_fmt(g.molar_volume_cm3_mol, 8))
        self.ed_r.setText(_fmt(g.radius_um, 8))
        self.ed_L.setText(_fmt(g.length_cm, 8))
        self.cb_dEt.setCurrentIndex(max(0, self.cb_dEt.findData(g.dEt_method)))
        self.sp_flo.setValue(g.fit_lo)
        self.sp_fhi.setValue(g.fit_hi)
        self.sp_pulse.setValue(g.max_pulse_h)

    def _ui_to_opts(self):
        o, g = self.opts, self.opts.gitt
        o.dqdv.dv_mV = self.sp_dv.value()
        win = self.sp_win.value()
        if win % 2 == 0:                               # Savitzky–Golay 窗口要奇数：偶数按 +1 用，框里也改过来
            win += 1
            self._set_quietly(self.sp_win, win)
        o.dqdv.smooth_window = win
        o.dqdv.negate_discharge = self.chk_neg.isChecked()
        o.heat_cycles_text = self.ed_heat.text().strip()
        o.peaks.ref_cycle = self.sp_peak_ref.value()
        o.heat_clip = self.sp_clip.value()
        g.length_mode = self.cb_len.currentData()
        g.density_g_cm3 = _num(self.ed_rho.text())
        g.molar_mass_g_mol = _num(self.ed_M.text())
        g.molar_volume_cm3_mol = _num(self.ed_VM.text())
        g.radius_um = _num(self.ed_r.text())
        g.length_cm = _num(self.ed_L.text())
        g.dEt_method = self.cb_dEt.currentData()
        g.fit_lo = self.sp_flo.value()
        g.fit_hi = max(self.sp_fhi.value(), g.fit_lo + 0.05)
        if abs(g.fit_hi - self.sp_fhi.value()) > 1e-9:  # 上限不能小于下限 + 0.05：框里显示实际用的值
            self._set_quietly(self.sp_fhi, g.fit_hi)
        g.max_pulse_h = self.sp_pulse.value()

    def _set_quietly(self, spin, value):
        was = self._syncing
        self._syncing = True
        try:
            spin.setValue(value)
        finally:
            self._syncing = was

    def _on_opts_edit(self, *_):
        if self._syncing:
            return
        self._ui_to_opts()
        self._save_settings()
        self.schedule()

    def _on_cycles_text(self, text):
        if self._syncing:
            return
        self.opts.cycles_text = text.strip()
        self._syncing = True
        self.ed_cycles.setText(self.opts.cycles_text)
        self.ed_cycles2.setText(self.opts.cycles_text)
        self._syncing = False
        self._save_settings()
        self.schedule()

    def _quick_cycles(self, kind):
        r = self._result()
        if r is None:
            return
        cyc = quick_cycles(kind, r.cell.n_cycles, r.summary["complete"].to_numpy(), r.rate.segments)
        if kind == "rate_last" and not r.rate.is_rate_test:
            self.banner.show_message("当前文件不是倍率测试，已按“首末圈”选。", "info")
            cyc = quick_cycles("first_last", r.cell.n_cycles, r.summary["complete"].to_numpy())
        self._on_cycles_text(",".join(map(str, cyc)))

    # ================================================================ 文件
    def pick_files(self):
        d = str(self.settings.value("cycler/last_dir", ""))
        land, neware = "蓝电 (*.cex)", "新威 (*.ndax *.nda)"
        first = [land, neware] if self.instrument == "land" else [neware, land]
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "选择充放电数据", d, ";;".join(first + ["蓝电和新威 (*.cex *.ndax *.nda)", "所有文件 (*.*)"]))
        if files:
            self.add_paths(files)

    def pick_folder(self):
        d = str(self.settings.value("cycler/last_dir", ""))
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "选择文件夹", d)
        if folder:
            self.add_paths([folder])

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.add_paths(paths)

    def add_paths(self, paths):
        files = []
        for p in map(Path, paths):
            if p.is_dir():
                files += sorted(q for q in p.iterdir() if q.suffix.lower() in SUPPORTED_EXTS)
            elif p.suffix.lower() in SUPPORTED_EXTS:
                files.append(p)
        have = {e["key"] for e in self.entries}
        files = [f for f in files if _key(f) not in have]
        if not files:
            Msg.warn(self, "没有找到新的蓝电 .cex 或新威 .ndax / .nda 文件。")
            return 0
        self.settings.setValue("cycler/last_dir", str(files[0].parent))
        if self.is_running():
            self._timer.stop()
            self.worker.wait()

        def job(log, progress, should_stop):
            cells, errors = [], []
            for k, f in enumerate(files):
                if should_stop():
                    break
                try:
                    c = load_cell(f)
                    cells.append((_key(f), c))
                    log(f"已读取 {f.name}：{len(c)} 个数据点，{c.n_cycles} 圈，"
                        f"质量 {_fmt(c.mass_g * 1000) + ' mg' if c.mass_g else '未知'}")
                    for w in c.warnings:
                        log(f"  提示：{w}")
                except Exception as e:
                    errors.append(f"{f.name}：{e}")
                    log(f"读取失败 {f.name}：{e}")
                progress(k + 1, len(files))
            return cells, errors

        self._start(job, self._on_loaded, "load", f"正在读取 {len(files)} 个文件…")
        return len(files)

    def _on_loaded(self, payload):
        cells, errors = payload
        pending = self._pending_project_load
        self._pending_project_load = None
        first_new = len(self.entries)
        for key, c in cells:
            if key in {e["key"] for e in self.entries}:
                continue
            if pending is not None and key in pending["by_key"]:
                checked, cs = pending["by_key"][key]
                if not cs.name:
                    cs.name = c.name
                self.entries.append({"key": key, "cell": c, "settings": cs, "result": None, "checked": checked})
            else:
                self.entries.append({"key": key, "cell": c, "settings": CellSettings.from_cell(c), "result": None,
                                     "checked": True})
        self._refresh_files()
        if pending is not None:
            cur = pending.get("current", 0)
            if not self.entries:
                cur = -1
            elif not (0 <= cur < len(self.entries)):
                cur = 0
            self._select(cur)
            if cur >= 0:
                self.tbl_files.selectRow(cur)
        elif cells:
            self._select(first_new if self.current < 0 else self.current)
            self.tbl_files.selectRow(self.current)
        if errors:
            self.banner.show_message("<b>有文件没有读成</b>：" + "<br>".join(errors), "error")
        elif cells and pending is None:
            self.banner.hide()
        if cells:
            self._pending = "all"

    def remove_current(self):
        if not (0 <= self.current < len(self.entries)) or self.is_running():
            return
        del self.entries[self.current]
        self.current = min(self.current, len(self.entries) - 1)
        self._refresh_files()
        self._select(self.current)
        self.redraw()

    def clear_files(self):
        if self.is_running():
            return
        self.entries.clear()
        self.current = -1
        self._refresh_files()
        self._select(-1)
        self.redraw()

    # ---------- 每个文件的颜色
    def _show_color_menu(self, pt):
        row = self.tbl_files.rowAt(pt.y())
        if 0 <= row < len(self.entries):
            self._color_menu(row).exec_(self.tbl_files.viewport().mapToGlobal(pt))

    def _color_menu(self, row):
        m = QtWidgets.QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        now = self.entries[row]["settings"].color.upper()
        for c in plots.PALETTE:
            pix = QtGui.QPixmap(16, 16); pix.fill(QtGui.QColor(c))
            a = m.addAction(QtGui.QIcon(pix), plots.COLOR_NAMES[c] + ("（现在用的）" if c.upper() == now else ""))
            a.triggered.connect(lambda _=False, col=c: self.set_file_color(row, col))
        m.addSeparator()
        m.addAction("其他颜色…").triggered.connect(lambda: self._pick_color(row))
        return m

    def _pick_color(self, row):
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor(self.entries[row]["settings"].color), self, "选择颜色")
        if c.isValid():
            self.set_file_color(row, c.name().upper())

    def set_file_color(self, row, color):
        """换颜色只重画，不用重算。"""
        e = self.entries[row]
        e["settings"].color = color
        if e["result"] is not None:
            e["result"].settings.color = color
        self._refresh_files()
        self.redraw()

    def _refresh_files(self):
        for e in self.entries:                       # 新加的文件在这里分到颜色，之后不再变
            if not e["settings"].color:
                e["settings"].color = plots.next_color([x["settings"].color for x in self.entries])
        self._syncing = True
        t = self.tbl_files
        t.setRowCount(len(self.entries))
        for i, e in enumerate(self.entries):
            c, s = e["cell"], e["settings"]
            chk = QtWidgets.QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            chk.setCheckState(Qt.Checked if e["checked"] else Qt.Unchecked)
            t.setItem(i, 0, chk)
            name = QtWidgets.QTableWidgetItem(s.name or c.name)
            pix = QtGui.QPixmap(12, 12); pix.fill(QtGui.QColor(s.color))
            name.setIcon(QtGui.QIcon(pix))
            tip = c.path + "\n色块是这个文件在各张图里的颜色，点右键可以换。"
            if c.warnings:
                name.setForeground(QtCore.Qt.darkYellow)
                tip += "\n" + "\n".join(c.warnings)
            name.setToolTip(tip)
            t.setItem(i, 1, name)
            t.setItem(i, 2, QtWidgets.QTableWidgetItem(c.info.get("仪器", c.source)))
            t.setItem(i, 3, QtWidgets.QTableWidgetItem(_fmt(s.mass_g * 1000, 5) if s.mass_g else "—"))
            n_cyc = e["result"].cell.n_cycles if e["result"] is not None else c.n_cycles
            t.setItem(i, 4, QtWidgets.QTableWidgetItem(str(n_cyc)))
        self._syncing = False
        self._sync_enabled()

    def _on_file_item_changed(self, item):
        if self._syncing or item.column() != 0:
            return
        r = item.row()
        if 0 <= r < len(self.entries):
            self.entries[r]["checked"] = item.checkState() == Qt.Checked
            self.redraw()

    def _select(self, row):
        self.current = row if 0 <= row < len(self.entries) else -1
        e = self._entry()
        self._syncing = True
        try:
            if e is None:
                self.lb_info.setText("拖入或添加蓝电 .cex、新威 .ndax / .nda 文件。")
                for ed in (self.ed_name, self.ed_mass, self.ed_area, self.ed_nominal):
                    ed.clear()
                self.lb_ce.setText("")
                return
            c, s = e["cell"], e["settings"]
            info = [f"{k}：{v}" for k, v in c.info.items()]
            info.append(f"{len(c)} 个数据点，{c.n_cycles} 圈，第一个工步：{'放电' if c.first_direction == 'discharge' else '充电'}")
            if c.mass_g:
                info.append(f"文件里的活性物质质量：{c.mass_g * 1000:.5g} mg")
            info += [f"⚠ {w}" for w in c.warnings]
            self.lb_info.setText("\n".join(info))
            self.ed_name.setText(s.name)
            self.ed_mass.setText(_fmt(s.mass_g * 1000, 6) if s.mass_g else "")
            self.ed_area.setText(_fmt(s.area_cm2, 6) if s.area_cm2 else "")
            self.ed_nominal.setText(_fmt(s.nominal_mAh_g, 6) if s.nominal_mAh_g else "")
            self.cb_ce.setCurrentIndex(max(0, self.cb_ce.findData(s.ce_mode)))
            self.sp_ref.setValue(max(1, int(s.retention_ref)))
            self.bt_mass_reset.setEnabled(bool(c.mass_g))
        finally:
            self._syncing = False
        self._update_ce_label()
        self.redraw()

    def _reset_mass(self):
        e = self._entry()
        if e and e["cell"].mass_g:
            e["settings"].mass_g = e["cell"].mass_g          # 用文件里的原值，不经过文本框的 6 位有效数字
            self._syncing = True
            self.ed_mass.setText(_fmt(e["cell"].mass_g * 1000, 6))
            self._syncing = False
            self._on_cell_edit()

    def _on_cell_edit(self, *_):
        if self._syncing:
            return
        e = self._entry()
        if e is None:
            return
        s = e["settings"]
        s.name = self.ed_name.text().strip() or e["cell"].name
        # 文本框显示的是 6 位有效数字。只有文本真的改过才写回，否则任何一个框失去焦点
        # 都会把文件里的质量（如 1.21759996 mg）换成显示值，来源也从“文件”变成“手动”。
        if self.ed_mass.text().strip() != (_fmt(s.mass_g * 1000, 6) if s.mass_g else ""):
            m = _num(self.ed_mass.text())
            s.mass_g = m / 1000 if m and m > 0 else None
        if self.ed_area.text().strip() != (_fmt(s.area_cm2, 6) if s.area_cm2 else ""):
            a = _num(self.ed_area.text())
            s.area_cm2 = a if a and a > 0 else None
        if self.ed_nominal.text().strip() != (_fmt(s.nominal_mAh_g, 6) if s.nominal_mAh_g else ""):
            n = _num(self.ed_nominal.text())
            s.nominal_mAh_g = n if n and n > 0 else None
        s.ce_mode = self.cb_ce.currentData()
        s.retention_ref = self.sp_ref.value()
        self._refresh_files()
        self.tbl_files.selectRow(self.current)
        self._update_ce_label()
        self.schedule("current")

    def _update_ce_label(self):
        e = self._entry()
        if e is None:
            self.lb_ce.setText("")
            return
        s, c = e["settings"], e["cell"]
        lead = c.first_direction if s.ce_mode == "auto" else ("discharge" if s.ce_mode == "discharge_first" else "charge")
        if lead == "discharge":
            txt = "按“先放电”计算：CE = 充电容量 / 放电容量，可逆容量取充电容量（负极半电池常用）。"
        else:
            txt = "按“先充电”计算：CE = 放电容量 / 充电容量，可逆容量取放电容量（正极半电池、全电池常用）。"
        self.lb_ce.setText(txt)

    # ================================================================ 计算
    def _entry(self):
        return self.entries[self.current] if 0 <= self.current < len(self.entries) else None

    def _result(self):
        e = self._entry()
        return e["result"] if e else None

    def _checked_results(self):
        out = [e["result"] for e in self.entries if e["checked"] and e["result"] is not None]
        return out

    def schedule(self, which="all"):
        """安排重算。which="current" 记下的是此刻选中的那个文件（按 key），
        之后再切换文件也不会算错对象；"all" 重算全部。"""
        if not self.entries:
            return
        if which == "all":
            self._pending = "all"
        elif self._pending != "all":
            e = self._entry()
            if e is None:
                return
            self._pending = (self._pending or set()) | {e["key"]}
        self._timer.start()

    def _run_analysis(self):
        if self._pending is None or not self.entries:
            self._pending = None
            self._export_if_waiting()
            return
        if self.is_running():
            self._timer.start()
            return
        which = self._pending
        self._pending = None
        if which == "all":
            idx = list(range(len(self.entries)))
        else:
            idx = [i for i, e in enumerate(self.entries) if e["key"] in which]
        if not idx:
            self._export_if_waiting()
            return
        jobs = [(i, self.entries[i]["cell"], copy.deepcopy(self.entries[i]["settings"])) for i in idx]
        opts = copy.deepcopy(self.opts)
        self._gen += 1
        gen = self._gen

        def job(log, progress, should_stop):
            out = []
            for k, (i, cell, cs) in enumerate(jobs):
                if should_stop():
                    break
                out.append((i, cell, analyze(cell, cs, opts)))
                progress(k + 1, len(jobs))
            return gen, out

        self._start(job, self._on_analyzed, "analyze", "正在计算…")

    def _on_analyzed(self, payload):
        gen, out = payload
        for i, cell, res in out:
            if i < len(self.entries) and self.entries[i]["cell"] is cell:
                self.entries[i]["result"] = res
                res.settings.color = self.entries[i]["settings"].color      # 计算期间可能换过颜色
                for n in list(res.cycle_notes) + list(res.summary.attrs.get("notes", [])):
                    self.log.append(f"{res.name}：{n}")
                it = self.tbl_files.item(i, 4)          # 手动指定库仑效率方向后圈数可能变
                if it is not None:
                    self._syncing = True
                    it.setText(str(res.cell.n_cycles))
                    self._syncing = False
        self.status.emit("充放电分析：计算完成")
        self.redraw()

    def is_running(self):
        return bool(self.worker and self.worker.isRunning())

    def stop_and_wait(self):
        self._timer.stop()
        self._export_after = None
        if self.is_running():
            self.worker.stop()
            self.worker.wait()

    def _start(self, job, on_done, mode, msg):
        self._mode = mode
        self.pbar.setRange(0, 0)
        self.status.emit(msg)
        self.worker = FuncWorker(job, self, quiet_errors=(ValueError,))
        self.worker.log.connect(self.log.append)
        self.worker.progress.connect(lambda d, t: (self.pbar.setRange(0, max(t, 1)), self.pbar.setValue(d)))
        self.worker.done.connect(on_done)
        self.worker.error.connect(self._on_error)
        self.worker.finished.connect(self._on_finished)
        self._sync_enabled()
        self.worker.start()

    def _on_error(self, msg):
        self.banner.show_message(f"<b>出错了</b>：{msg}", "error")
        self.status.emit("充放电分析：出错")
        if self._mode == "export":
            self.notify.emit("导出未完成", msg, False)
        elif self._mode == "analyze" and self._export_after is not None:
            self._export_after = None            # 重算没成功：不拿旧结果去导出
            self.notify.emit("导出未完成", f"计算出错，没有导出：{msg}", False)

    def _on_finished(self):
        self._mode = ""
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self._sync_enabled()
        if self._pending is not None:
            self._timer.start()
        else:
            self._export_if_waiting()

    def _export_if_waiting(self):
        """等重算做完再导出（见 export_zip）。"""
        if self._export_after is None or self._pending is not None:
            return
        path, self._export_after = self._export_after, None
        self._do_export(path)

    def _sync_enabled(self):
        busy = self.is_running()
        has = bool(self.entries)
        self.bt_export.setEnabled(has and not busy)
        self.bt_remove.setEnabled(has and not busy)
        self.bt_clear.setEnabled(has and not busy)
        self.card_cell.setEnabled(self.current >= 0)

    # ================================================================ 画图
    def _results_for(self, overlay: bool):
        r = self._result()
        if overlay:
            rs = self._checked_results()
            if r is not None and r not in rs:
                rs = [r] + rs
            return rs
        return [r] if r is not None else []

    def redraw(self, *_):
        tab = TABS[self.tabs.currentIndex()] if self.tabs.currentIndex() >= 0 else ""
        r = self._result()
        if tab == "循环性能":
            rs = self._checked_results() or ([r] if r else [])
            self.cv_cycling.render(lambda f, st: plots.draw_cycling(
                f, rs, st, show_charge=self.chk_chg.isChecked(), show_discharge=self.chk_dchg.isChecked(),
                show_ce=self.chk_ce.isChecked()))
            if r is not None:
                ov = r.overview
                ice = ov.get("首圈库仑效率 (%)")
                self.lb_cyc.setText(f"{r.name}：{r.cell.n_cycles} 圈；首圈库仑效率 {_fmt(ice)} %；"
                                    f"最大可逆容量 {_fmt([v for k, v in ov.items() if k.startswith('最大可逆')][0])} {r.cap_unit}")
                notes = "".join(r.summary.attrs.get("notes", []))
            else:
                self.lb_cyc.setText("")
                notes = ""
            self.lb_cyc_notes.setText(notes)
            self.lb_cyc_notes.setVisible(bool(notes))
        elif tab == "倍率":
            self._fill_rate_table(r)
            rs = [x for x in self._checked_results() if x.rate.is_rate_test] or ([r] if r else [])
            self.cv_rate.render(lambda f, st: plots.draw_rate(f, rs, st))
        elif tab == "充放电曲线":
            rs = self._results_for(self.chk_overlay_curves.isChecked())
            self.lb_cyc_note.setText("；".join(r.cycle_notes) if r else "")
            self.cv_curves.render(lambda f, st: plots.draw_curves(f, rs, st))
        elif tab == "dQ/dV":
            rs = self._results_for(self.chk_overlay_dqdv.isChecked())
            lo, hi = _num(self.ed_vlo.text()), _num(self.ed_vhi.text())
            vlim = (lo, hi) if lo is not None and hi is not None and hi > lo else None
            self.cv_dqdv.render(lambda f, st: plots.draw_dqdv(f, rs, st, vlim=vlim))
        elif tab == "峰位 / 热图":
            self._fill_peak_table(r)
            if r is None:
                self.cv_peaks.render(lambda f, st: plots.draw_cycling(f, [], st))
            elif self.cb_peak_view.currentIndex() == 1:
                lo, hi = _num(self.ed_vlo.text()), _num(self.ed_vhi.text())
                vlim = (lo, hi) if lo is not None and hi is not None and hi > lo else None
                self.cv_peaks.render(lambda f, st: plots.draw_heatmap(f, r, st, vlim=vlim))
            else:
                self.cv_peaks.render(lambda f, st: plots.draw_peaks(f, r, st))
        elif tab == "GITT":
            rs = [x for x in self._checked_results() if x.gitt is not None] or ([r] if r else [])
            if r is not None and r.gitt is not None and r in rs:
                rs = [r] + [x for x in rs if x is not r]
            self.lb_gitt.setText((r.gitt_note if r is not None and r.gitt is not None else
                                  "当前文件没有 GITT 脉冲。") + "  质量和电极面积用左边“当前文件设置”里的值。")
            self.lb_gitt_L.setText(self._gitt_length_text(r))
            self.cv_gitt.render(lambda f, st: plots.draw_gitt(f, rs, st, x_axis=self.cb_gx.currentData()))
            self._fill_df_table(self.tbl_gitt, r.gitt if r is not None else None)
        elif tab == "汇总表":
            if r is None:
                self._fill_df_table(self.tbl_summary, None)
                self.lb_table.setText("")
            else:
                self._fill_df_table(self.tbl_summary, summary_table(r))
                self.lb_table.setText(f"{r.name}；{r.rate.note}" + "".join(r.summary.attrs.get("notes", [])))

    def _gitt_length_text(self, r) -> str:
        """GITT 页上方的一行：当前文件的扩散长度，以及“这些参数对所有文件通用”的提醒。"""
        if r is None or r.gitt is None:
            return ""
        _, how = gitt_settings_for(self.opts, r.settings).diffusion_length_cm()
        shared = "ρ、M、V_M、r、L 对所有文件通用，并记住上次填的值，换材料时请核对。"
        if r.gitt.attrs.get("L_cm") is None:
            return f"<b>还不能算扩散系数</b>：{how}。{shared}"
        return f"<b>当前文件的扩散长度 {how}</b>。{shared}"

    def _fill_df_table(self, tbl, df):
        tbl.clear()
        if df is None or not len(df):
            tbl.setRowCount(0)
            tbl.setColumnCount(0)
            return
        tbl.setColumnCount(len(df.columns))
        tbl.setHorizontalHeaderLabels([str(c) for c in df.columns])
        tbl.setRowCount(len(df))
        vals = df.to_numpy(dtype=object)
        for i in range(len(df)):
            for j in range(len(df.columns)):
                v = vals[i, j]
                txt = _fmt(v, 6) if isinstance(v, (float, np.floating)) else str(v)
                tbl.setItem(i, j, QtWidgets.QTableWidgetItem(txt))
        tbl.resizeColumnsToContents()

    # ---------------- 倍率标签
    def _fill_rate_table(self, r):
        self._syncing = True
        try:
            if r is None:
                self.lb_rate.setText("")
                self._fill_df_table(self.tbl_rate, None)
                return
            self.lb_rate.setText(f"{r.name}：{r.rate.note}")
            seg = r.rate.segments
            self._fill_df_table(self.tbl_rate, rate_table(r))
            auto = r.summary.set_index("cycle")["rate_auto"]
            for i in range(len(seg)):
                for j in range(self.tbl_rate.columnCount()):
                    it = self.tbl_rate.item(i, j)
                    if j == 1:
                        it.setFlags(it.flags() | Qt.ItemIsEditable)
                        it.setData(Qt.UserRole, str(auto.get(int(seg["起始圈"].iloc[i]), "")))
                    else:
                        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            self.tbl_rate.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked |
                                          QtWidgets.QAbstractItemView.EditKeyPressed)
        finally:
            self._syncing = False

    def _on_rate_label_edit(self, item):
        if self._syncing or item.column() != 1:
            return
        e = self._entry()
        auto = item.data(Qt.UserRole)
        if e is None or not auto:
            return
        new = item.text().strip()
        if new and new != auto:
            e["settings"].rate_label_map[auto] = new
        else:
            e["settings"].rate_label_map.pop(auto, None)
        self.schedule("current")

    def _reset_rate_labels(self):
        e = self._entry()
        if e:
            e["settings"].rate_label_map = {}
            self.schedule("current")

    # ---------------- 峰窗口
    def _fill_peak_table(self, r):
        self._syncing = True
        try:
            t = self.tbl_peaks
            wins = r.peak_windows if r is not None else []
            t.setRowCount(len(wins))
            for i, w in enumerate(wins):
                t.setItem(i, 0, QtWidgets.QTableWidgetItem("充电" if w.kind == "charge" else "放电"))
                t.setItem(i, 1, QtWidgets.QTableWidgetItem(f"{w.lo:.4f}"))
                t.setItem(i, 2, QtWidgets.QTableWidgetItem(f"{w.hi:.4f}"))
                it = QtWidgets.QTableWidgetItem(f"{w.ref_v:.4f}")
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                t.setItem(i, 3, it)
        finally:
            self._syncing = False

    def _windows_from_table(self):
        r = self._result()
        old = r.peak_windows if r is not None else []
        out = []
        for i in range(self.tbl_peaks.rowCount()):
            kind_t = (self.tbl_peaks.item(i, 0).text() if self.tbl_peaks.item(i, 0) else "").strip()
            kind = "charge" if kind_t.startswith("充") or kind_t.lower().startswith("c") else "discharge"
            lo = _num(self.tbl_peaks.item(i, 1).text()) if self.tbl_peaks.item(i, 1) else None
            hi = _num(self.tbl_peaks.item(i, 2).text()) if self.tbl_peaks.item(i, 2) else None
            if lo is None or hi is None:
                continue
            lo, hi = min(lo, hi), max(lo, hi)
            prev = old[i] if i < len(old) else None
            same = prev is not None and prev.kind == kind and abs(prev.lo - lo) < 1e-9 and abs(prev.hi - hi) < 1e-9
            out.append(PeakWindow(kind, lo, hi, prev.ref_v if same else (lo + hi) / 2, prev.ref_h if same else 0.0))
        return out

    def _on_peak_edit(self, *_):
        if self._syncing:
            return
        e = self._entry()
        if e is None:
            return
        e["settings"].peak_windows = self._windows_from_table()
        self.schedule("current")

    def _reset_peaks(self):
        e = self._entry()
        if e:
            e["settings"].peak_windows = None
            self.schedule("current")

    def _add_peak(self):
        e = self._entry()
        if e is None:
            return
        wins = self._windows_from_table()
        wins.append(PeakWindow("discharge", 0.05, 0.10, 0.075, 0.0))
        e["settings"].peak_windows = wins
        self.schedule("current")

    def _del_peak(self):
        e = self._entry()
        row = self.tbl_peaks.currentRow()
        if e is None or row < 0:
            return
        wins = self._windows_from_table()
        if row < len(wins):
            del wins[row]
        e["settings"].peak_windows = wins
        self.schedule("current")

    # ================================================================ 导出
    def export_zip(self, out_path=None):
        """导出勾选的文件。有改动还没重算完（防抖中、正在算）时，等算完再导出，
        保证导出的结果和界面上的设置一致。"""
        if self.is_running() and self._mode != "analyze":
            return                                   # 正在读取或导出
        if not any(e["checked"] for e in self.entries):
            return Msg.warn(self, "没有可导出的结果：请先添加文件，并勾选要导出的文件。")
        if out_path is None:
            d = str(self.settings.value("cycler/export_dir", self.settings.value("cycler/last_dir", "")))
            name = f"充放电分析_{_dt.datetime.now():%Y%m%d_%H%M}.zip"
            out_path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "导出", os.path.join(d, name), "ZIP (*.zip)")
            if not out_path:
                return
        if self.is_running() and self._mode != "analyze":
            return
        if self._pending is not None or self.is_running():
            self._export_after = str(out_path)
            self.status.emit("充放电分析：等待计算完成后导出…")
            if not self.is_running():
                self._timer.stop()                   # 不再等防抖，马上重算
                self._run_analysis()
            return
        self._do_export(out_path)

    def _do_export(self, out_path):
        rs = self._checked_results()
        # 勾选了但没有结果的文件（计算出错或被中止）：不能悄悄跳过
        self._export_skipped = [e["settings"].name or e["cell"].name
                                for e in self.entries if e["checked"] and e["result"] is None]
        if not rs:
            if self._export_skipped:
                return Msg.warn(self, "勾选的文件都还没有计算结果，没有导出：" + "、".join(self._export_skipped))
            return Msg.warn(self, "没有可导出的结果：请先添加文件，并勾选要导出的文件。")
        if self._export_skipped:
            self.log.append("导出：以下勾选的文件没有计算结果，未包含在内：" + "、".join(self._export_skipped))
        self.settings.setValue("cycler/export_dir", str(Path(out_path).parent))
        self._save_settings()
        opts = copy.deepcopy(self.opts)
        origin = self.chk_origin.isChecked()

        def job(log, progress, should_stop):
            return str(export_cycler(rs, out_path, opts, origin=origin, log=log, title=Path(out_path).stem))

        self._start(job, self._on_exported, "export", "正在导出…")

    def _on_exported(self, path):
        self.last_zip = path
        self.bt_open.setEnabled(True)
        skipped = self._export_skipped
        if skipped:
            self.banner.show_message(f"<b>已导出</b>：{path}<br>有 {len(skipped)} 个勾选的文件没有计算结果，"
                                     f"未包含在内：{'、'.join(skipped)}", "warn",
                                     actions=[("打开所在文件夹", lambda: reveal_in_explorer(path))])
        else:
            self.banner.show_message(f"<b>已导出</b>：{path}", "success",
                                     actions=[("打开所在文件夹", lambda: reveal_in_explorer(path))])
        self.status.emit("充放电分析：导出完成")
        self.notify.emit("导出完成", path if not skipped else f"{path}（{len(skipped)} 个文件没有结果，未包含）", True)

    def set_instrument(self, name: str):
        """蓝电 / 新威：只影响“添加文件”对话框默认的文件类型，两种文件都能读。"""
        self.instrument = name

    def theme_changed(self):
        self.redraw()

    # ================================================================ 工程保存 / 恢复
    def project_state(self, ref):
        if not self.entries:
            return None
        files_data = []
        for e in self.entries:
            c, s = e["cell"], e["settings"]
            pw_data = None
            if s.peak_windows is not None:
                pw_data = [
                    {
                        "kind": w.kind,
                        "lo": float(w.lo),
                        "hi": float(w.hi),
                        "ref_v": float(w.ref_v),
                        "ref_h": float(w.ref_h),
                        "min_h": float(getattr(w, "min_h", 0.0)),
                    }
                    for w in s.peak_windows
                ]
            files_data.append({
                "file": ref(c.path, kind="file"),
                "checked": bool(e["checked"]),
                "settings": {
                    "name": s.name,
                    "mass_g": s.mass_g,
                    "area_cm2": s.area_cm2,
                    "ce_mode": s.ce_mode,
                    "nominal_mAh_g": s.nominal_mAh_g,
                    "retention_ref": int(s.retention_ref),
                    "rate_label_map": dict(s.rate_label_map),
                    "color": s.color,
                    "peak_windows": pw_data,
                },
            })
        o, g = self.opts, self.opts.gitt
        return {
            "files": files_data,
            "current": int(self.current),
            "options": {
                "cycles_text": o.cycles_text,
                "heat_cycles_text": o.heat_cycles_text,
                "heat_clip": float(o.heat_clip),
                "dqdv": {
                    "dv_mV": float(o.dqdv.dv_mV),
                    "smooth_window": int(o.dqdv.smooth_window),
                    "smooth_order": int(o.dqdv.smooth_order),
                    "negate_discharge": bool(o.dqdv.negate_discharge),
                },
                "peaks": {
                    "ref_cycle": int(o.peaks.ref_cycle),
                    "prominence": float(o.peaks.prominence),
                    "min_sep_mV": float(o.peaks.min_sep_mV),
                    "half_width_mV": float(o.peaks.half_width_mV),
                    "min_rel_height": float(o.peaks.min_rel_height),
                },
                "gitt": {
                    "max_pulse_h": float(g.max_pulse_h),
                    "min_run": int(g.min_run),
                    "dEt_method": g.dEt_method,
                    "fit_lo": float(g.fit_lo),
                    "fit_hi": float(g.fit_hi),
                    "length_mode": g.length_mode,
                    "density_g_cm3": g.density_g_cm3,
                    "molar_mass_g_mol": g.molar_mass_g_mol,
                    "molar_volume_cm3_mol": g.molar_volume_cm3_mol,
                    "radius_um": g.radius_um,
                    "length_cm": g.length_cm,
                    "kinds": list(g.kinds),
                    "cycles": list(g.cycles) if g.cycles is not None else None,
                },
            },
            "view_ui": {
                "show_discharge": bool(self.chk_dchg.isChecked()),
                "show_charge": bool(self.chk_chg.isChecked()),
                "show_ce": bool(self.chk_ce.isChecked()),
                "overlay_curves": bool(self.chk_overlay_curves.isChecked()),
                "overlay_dqdv": bool(self.chk_overlay_dqdv.isChecked()),
                "vlim_lo": self.ed_vlo.text().strip(),
                "vlim_hi": self.ed_vhi.text().strip(),
                "peak_view": int(self.cb_peak_view.currentIndex()),
                "gitt_x": str(self.cb_gx.currentData() or "voltage"),
                "origin": bool(self.chk_origin.isChecked()),
            },
        }

    def reset_project_state(self):
        self._timer.stop()
        self._pending = None
        self._export_after = None
        self._pending_project_load = None
        self.entries.clear()
        self.current = -1
        self.last_zip = None
        self.bt_open.setEnabled(False)
        self.banner.hide()
        self.opts = AnalysisOptions()
        self._load_settings()
        self._syncing = True
        try:
            self.chk_dchg.setChecked(True)
            self.chk_chg.setChecked(True)
            self.chk_ce.setChecked(True)
            self.chk_overlay_curves.setChecked(False)
            self.chk_overlay_dqdv.setChecked(False)
            self.ed_vlo.clear()
            self.ed_vhi.clear()
            self.cb_peak_view.setCurrentIndex(0)
            self.cb_gx.setCurrentIndex(0)
        finally:
            self._syncing = False
        self._refresh_files()
        self._select(-1)
        self.redraw()

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes

        def _fnum(val, default, label, lo=None, hi=None, allow_none=False):
            if val is None:
                if allow_none:
                    return None
                notes.append(f"充放电：{label}无效，已用默认")
                return default
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                notes.append(f"充放电：{label}无效，已用默认")
                return default
            v = float(val)
            if not math.isfinite(v) or (lo is not None and v < lo) or (hi is not None and v > hi):
                notes.append(f"充放电：{label}无效，已用默认")
                return default
            return v

        def _inum(val, default, label, lo=None, hi=None):
            if isinstance(val, bool) or not isinstance(val, int):
                notes.append(f"充放电：{label}无效，已用默认")
                return default
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                notes.append(f"充放电：{label}无效，已用默认")
                return default
            return val

        def _bval(val, default, label):
            if isinstance(val, bool):
                return val
            notes.append(f"充放电：{label}无效，已用默认")
            return default

        # 恢复 AnalysisOptions（不覆盖 QSettings，不经文本框截断精度）
        d_opt = AnalysisOptions()
        o = AnalysisOptions()
        opt_raw = state.get("options") if isinstance(state.get("options"), dict) else {}
        if "cycles_text" in opt_raw:
            ct = opt_raw["cycles_text"]
            if isinstance(ct, str):
                o.cycles_text = ct
            else:
                notes.append("充放电：圈号无效，已用默认")
        if "heat_cycles_text" in opt_raw:
            ht = opt_raw["heat_cycles_text"]
            if isinstance(ht, str):
                o.heat_cycles_text = ht
            else:
                notes.append("充放电：热图圈号无效，已用默认")
        if "heat_clip" in opt_raw:
            o.heat_clip = _fnum(opt_raw["heat_clip"], d_opt.heat_clip, "热图色标裁剪", lo=0.0, hi=49.0)

        dq_raw = opt_raw.get("dqdv") if isinstance(opt_raw.get("dqdv"), dict) else {}
        if "dv_mV" in dq_raw:
            o.dqdv.dv_mV = _fnum(dq_raw["dv_mV"], d_opt.dqdv.dv_mV, "dQ/dV 电压间隔", lo=0.1, hi=100.0)
        if "smooth_window" in dq_raw:
            sw = _inum(dq_raw["smooth_window"], d_opt.dqdv.smooth_window, "dQ/dV 平滑窗口", lo=1, hi=101)
            o.dqdv.smooth_window = sw if sw % 2 == 1 else sw + 1
        if "smooth_order" in dq_raw:
            o.dqdv.smooth_order = _inum(dq_raw["smooth_order"], d_opt.dqdv.smooth_order, "dQ/dV 平滑阶数", lo=1, hi=5)
        if "negate_discharge" in dq_raw:
            o.dqdv.negate_discharge = _bval(dq_raw["negate_discharge"], d_opt.dqdv.negate_discharge, "放电取负")

        pk_raw = opt_raw.get("peaks") if isinstance(opt_raw.get("peaks"), dict) else {}
        if "ref_cycle" in pk_raw:
            o.peaks.ref_cycle = _inum(pk_raw["ref_cycle"], d_opt.peaks.ref_cycle, "找峰参考圈", lo=1)
        if "prominence" in pk_raw:
            o.peaks.prominence = _fnum(pk_raw["prominence"], d_opt.peaks.prominence, "峰显著度", lo=0.0, hi=1.0)
        if "min_sep_mV" in pk_raw:
            o.peaks.min_sep_mV = _fnum(pk_raw["min_sep_mV"], d_opt.peaks.min_sep_mV, "最小峰距", lo=0.0)
        if "half_width_mV" in pk_raw:
            o.peaks.half_width_mV = _fnum(pk_raw["half_width_mV"], d_opt.peaks.half_width_mV, "峰半宽", lo=0.1)
        if "min_rel_height" in pk_raw:
            o.peaks.min_rel_height = _fnum(pk_raw["min_rel_height"], d_opt.peaks.min_rel_height, "峰高下限比例", lo=0.0, hi=1.0)

        g_raw = opt_raw.get("gitt") if isinstance(opt_raw.get("gitt"), dict) else {}
        dg = d_opt.gitt
        if "max_pulse_h" in g_raw:
            o.gitt.max_pulse_h = _fnum(g_raw["max_pulse_h"], dg.max_pulse_h, "GITT 脉冲最长时长", lo=0.001, hi=1000.0)
        if "min_run" in g_raw:
            o.gitt.min_run = _inum(g_raw["min_run"], dg.min_run, "GITT 最少连续脉冲数", lo=1)
        if "dEt_method" in g_raw:
            dm = g_raw["dEt_method"]
            if dm in ("endpoints", "sqrt"):
                o.gitt.dEt_method = dm
            else:
                notes.append("充放电：GITT ΔEt 取法无效，已用默认")
        if "fit_lo" in g_raw:
            o.gitt.fit_lo = _fnum(g_raw["fit_lo"], dg.fit_lo, "GITT 拟合窗口下限", lo=0.0, hi=0.95)
        if "fit_hi" in g_raw:
            o.gitt.fit_hi = _fnum(g_raw["fit_hi"], dg.fit_hi, "GITT 拟合窗口上限", lo=0.05, hi=1.0)
        if o.gitt.fit_hi <= o.gitt.fit_lo:
            o.gitt.fit_hi = min(1.0, o.gitt.fit_lo + 0.05)
            notes.append("充放电：GITT 拟合窗口上下限无效，已调整")
        if "length_mode" in g_raw:
            lm = g_raw["length_mode"]
            if lm in ("electrode", "particle", "direct"):
                o.gitt.length_mode = lm
            else:
                notes.append("充放电：GITT 扩散长度模式无效，已用默认")
        for attr, label in (("density_g_cm3", "密度 ρ"), ("molar_mass_g_mol", "摩尔质量 M"),
                            ("molar_volume_cm3_mol", "摩尔体积 V_M"), ("radius_um", "颗粒半径 r"),
                            ("length_cm", "扩散长度 L")):
            if attr in g_raw:
                v = _fnum(g_raw[attr], None, f"GITT {label}", lo=0.0, allow_none=True)
                setattr(o.gitt, attr, v if (v is not None and v > 0) else None)
        if "kinds" in g_raw:
            kd = g_raw["kinds"]
            if isinstance(kd, list) and kd and all(x in ("discharge", "charge") for x in kd):
                o.gitt.kinds = tuple(kd)
            else:
                notes.append("充放电：GITT 方向无效，已用默认")
        if "cycles" in g_raw:
            cy = g_raw["cycles"]
            if cy is None:
                o.gitt.cycles = None
            elif isinstance(cy, list) and all(isinstance(x, int) and not isinstance(x, bool) and x >= 1 for x in cy):
                o.gitt.cycles = tuple(cy)
            else:
                notes.append("充放电：GITT 圈号无效，已用默认")

        self.opts = o

        # 同步到控件（不触发保存 QSettings）
        v_raw = state.get("view_ui") if isinstance(state.get("view_ui"), dict) else {}
        self._syncing = True
        try:
            self._opts_to_ui()
            for key, label, chk in (
                ("show_discharge", "显示放电容量", self.chk_dchg),
                ("show_charge", "显示充电容量", self.chk_chg),
                ("show_ce", "显示库仑效率", self.chk_ce),
                ("overlay_curves", "充放电曲线叠加", self.chk_overlay_curves),
                ("overlay_dqdv", "dQ/dV 叠加", self.chk_overlay_dqdv),
                ("origin", "导出 Origin 脚本", self.chk_origin),
            ):
                if key in v_raw:
                    chk.setChecked(_bval(v_raw[key], chk.isChecked(), label))
            if "vlim_lo" in v_raw:
                if isinstance(v_raw["vlim_lo"], str):
                    self.ed_vlo.setText(v_raw["vlim_lo"])
                else:
                    notes.append("充放电：dQ/dV 横轴下限无效，已清空")
            if "vlim_hi" in v_raw:
                if isinstance(v_raw["vlim_hi"], str):
                    self.ed_vhi.setText(v_raw["vlim_hi"])
                else:
                    notes.append("充放电：dQ/dV 横轴上限无效，已清空")
            if "peak_view" in v_raw:
                pv = _inum(v_raw["peak_view"], 0, "峰位视图", lo=0, hi=1)
                self.cb_peak_view.setCurrentIndex(pv)
            if "gitt_x" in v_raw:
                idx = self.cb_gx.findData(v_raw["gitt_x"])
                if idx >= 0:
                    self.cb_gx.setCurrentIndex(idx)
                else:
                    notes.append("充放电：GITT 横轴选项无效，已用默认")
        finally:
            self._syncing = False

        # 解析文件列表和每个文件的 CellSettings
        raw_files = state.get("files") if isinstance(state.get("files"), list) else []
        raw_cur = state.get("current", 0)
        if isinstance(raw_cur, bool) or not isinstance(raw_cur, int):
            raw_cur = 0
        files_to_load: list[Path] = []
        by_key: dict[str, tuple[bool, CellSettings]] = {}
        mapped_cur = -1
        for orig_i, item in enumerate(raw_files):
            if not isinstance(item, dict):
                continue
            fid = item.get("file")
            s_raw = item.get("settings") if isinstance(item.get("settings"), dict) else {}
            hint_name = s_raw.get("name") if isinstance(s_raw.get("name"), str) else ""
            if not (isinstance(fid, str) and fid in paths):
                notes.append(f"充放电：找不到数据文件“{hint_name or fid}”，已跳过")
                continue
            fpath = Path(paths[fid])
            k = _key(fpath)
            if k in by_key:
                continue
            checked = _bval(item.get("checked", True), True, f"{hint_name or fpath.name} 勾选")
            mass_g = _fnum(s_raw.get("mass_g"), None, f"{hint_name or fpath.name} 质量", lo=0.0, allow_none=True)
            if mass_g is not None and mass_g <= 0:
                mass_g = None
            area_cm2 = _fnum(s_raw.get("area_cm2"), None, f"{hint_name or fpath.name} 面积", lo=0.0, allow_none=True)
            if area_cm2 is not None and area_cm2 <= 0:
                area_cm2 = None
            nominal = _fnum(s_raw.get("nominal_mAh_g"), None, f"{hint_name or fpath.name} 标称比容量", lo=0.0, allow_none=True)
            if nominal is not None and nominal <= 0:
                nominal = None
            ce_mode = s_raw.get("ce_mode", "auto")
            if ce_mode not in ("auto", "discharge_first", "charge_first"):
                notes.append(f"充放电：{hint_name or fpath.name} 库仑效率方向无效，已用默认")
                ce_mode = "auto"
            ret_ref = _inum(s_raw.get("retention_ref", 1), 1, f"{hint_name or fpath.name} 参考圈", lo=1)
            rmap_raw = s_raw.get("rate_label_map")
            rate_map = {}
            if isinstance(rmap_raw, dict):
                rate_map = {str(rk): str(rv) for rk, rv in rmap_raw.items() if isinstance(rv, str)}
            elif rmap_raw is not None:
                notes.append(f"充放电：{hint_name or fpath.name} 倍率标注无效，已用默认")
            pw_raw = s_raw.get("peak_windows")
            peak_windows = None
            if isinstance(pw_raw, list):
                peak_windows = []
                for pw in pw_raw:
                    if not isinstance(pw, dict):
                        continue
                    pk_kind = pw.get("kind")
                    if pk_kind not in ("charge", "discharge"):
                        notes.append(f"充放电：{hint_name or fpath.name} 存在无效的峰窗口，已跳过")
                        continue
                    try:
                        lo_v = float(pw["lo"])
                        hi_v = float(pw["hi"])
                        ref_v = float(pw.get("ref_v", (lo_v + hi_v) / 2))
                        ref_h = float(pw.get("ref_h", 0.0))
                        min_h = float(pw.get("min_h", 0.0))
                        if not all(math.isfinite(x) for x in (lo_v, hi_v, ref_v, ref_h, min_h)):
                            raise ValueError
                    except (KeyError, TypeError, ValueError):
                        notes.append(f"充放电：{hint_name or fpath.name} 存在无效的峰窗口，已跳过")
                        continue
                    lo_v, hi_v = min(lo_v, hi_v), max(lo_v, hi_v)
                    peak_windows.append(PeakWindow(pk_kind, lo_v, hi_v, ref_v, ref_h, min_h))
            elif pw_raw is not None:
                notes.append(f"充放电：{hint_name or fpath.name} 峰窗口设置无效，已用自动找峰")

            color = s_raw.get("color") or ""
            if not (isinstance(color, str) and (not color or re.fullmatch(r"#[0-9A-Fa-f]{6}", color))):
                notes.append(f"充放电：{hint_name or fpath.name} 颜色无效，已自动给一个")
                color = ""

            cs = CellSettings(
                name=hint_name,
                mass_g=mass_g,
                area_cm2=area_cm2,
                ce_mode=ce_mode,
                nominal_mAh_g=nominal,
                retention_ref=ret_ref,
                rate_label_map=rate_map,
                peak_windows=peak_windows,
                color=color,
            )
            if orig_i == raw_cur:
                mapped_cur = len(files_to_load)
            files_to_load.append(fpath)
            by_key[k] = (checked, cs)

        if files_to_load:
            if mapped_cur < 0:
                mapped_cur = 0
            self._pending_project_load = {"by_key": by_key, "current": mapped_cur}

            def job(log, progress, should_stop):
                cells, errors = [], []
                for k_i, f in enumerate(files_to_load):
                    if should_stop():
                        break
                    try:
                        c = load_cell(f)
                        cells.append((_key(f), c))
                        log(f"已读取 {f.name}：{len(c)} 个数据点，{c.n_cycles} 圈")
                    except Exception as e:
                        errors.append(f"{f.name}：{e}")
                        log(f"读取失败 {f.name}：{e}")
                    progress(k_i + 1, len(files_to_load))
                return cells, errors

            self._start(job, self._on_loaded, "load", f"正在读取 {len(files_to_load)} 个文件…")
        else:
            self._refresh_files()
            self._select(-1)
            self.redraw()
        return notes
